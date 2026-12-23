# 持续训练与优化闭环

这个项目没有神经网络要训，但它的"模型"是**知识图谱 + 题库 + 诊断引擎**。
所以"训练"= 反复评估这套结构判得准不准，然后改边、改难度标注、补题，并保证不退化。

本目录提供四个可自动运行的部件，构成一个闭环。

```
        ┌──────────────────────────────────────────────┐
        │  audit.py   提议器：找出该改的地方（带证据）    │
        └───────────────────┬──────────────────────────┘
                            │ 候选问题清单（JSON）
                            ▼
        ┌──────────────────────────────────────────────┐
        │  LLM / 人工核实 → 改 scripts/*_edges.py 或题库 │
        └───────────────────┬──────────────────────────┘
                            │ 重生成 data/*.json
                            ▼
        ┌──────────────────────────────────────────────┐
        │  simulate.py  评估器：合成学习者跑真实引擎      │
        │               → recall / precision / 根因命中  │
        └───────────────────┬──────────────────────────┘
                            │ 指标
                            ▼
        ┌──────────────────────────────────────────────┐
        │  gate.py      门禁：四道校验 + 指标回归拦截     │
        │               （CI 每次 push / PR 自动跑）      │
        └──────────────────────────────────────────────┘
```

## 1. 质量门禁 `gate.py`

一条命令跑完所有校验，任何一项不过就退出码非 0：

```bash
python scripts/train/gate.py                 # 完整
python scripts/train/gate.py --quick         # 跳过较慢的答案核验
python scripts/train/gate.py --update-baseline   # 确认当前更好，刷新基线
```

| 门禁项 | 脚本 | 判定 |
|---|---|---|
| 数据结构与课标对齐 | `scripts/validate.py` | 必须 `VALIDATION PASSED` |
| 诊断引擎行为 | `node tests/test_engine.js` | 必须 0 failed |
| 题目答案自动核验 | `scripts/verify_questions.py` | `mismatch` 必须为 0 |
| 模拟指标回归 | `scripts/train/simulate.py` | 不得比 `data/train_baseline.json` 明显退化 |

`.github/workflows/quality-gate.yml` 在每次 push / PR 上自动执行它，并把
`train_metrics.json`、`verification_report.json` 作为构建产物上传，便于看趋势。

## 2. 无头模拟器 `simulate.py` + `engine_runner.js`

`diagnose/engine.js` 是纯函数、无 DOM，Node 里直接 `require` 就能跑，因此可以离线批量评估。

合成学习者模型：

- 按先修拓扑序采样潜在能力 `theta_i = base + 0.55·mean(theta_先修) + N(0, sd)`
  ——先修越强本点越容易，但权重 <1，留出"前置会了这点仍不会"的空间。
- `P(答对 | 知识点 i, 难度 d) = sigmoid(slope · (theta_i − b_d))`，
  `b_basic=-0.45, b_standard=0.25, b_advanced=1.0`。
- 真值：`theta_i < cut` 即"确实不会"。
- 目标知识点取**叶子节点**（真实用户从在学的册/章进入，回溯才真正发生）。
- 模拟器调用引擎真实的 `nextItem` / `applyAnswer` / `summarize`，不是自己猜流程。

输出指标：

| 指标 | 含义 | 越高/低越好 |
|---|---|---|
| `recall_weak` | 真不会的点中被判 weak/shaky 的比例 | 高 |
| `precision_weak` | 被判 weak 中真不会的比例 | 高 |
| `root_hit_rate` | 薄弱根因确实是学生不会的点 | 高 |
| `avg_questions` | 平均诊断题量（用户成本） | 低 |
| `untested_topic_share` | 从未被问到的知识点占比（盲区） | 低 |

`worst_topics` 给出漏诊最多的知识点——通常意味着**缺难题**或**难度标注偏低**，
是最直接的补题队列。

```bash
python scripts/train/simulate.py --trials 300 --seed 7
python scripts/train/simulate.py --subject math --grade 7 --trials 300
node scripts/train/engine_runner.js --trials 200 --confirm 2   # 直接调参
```

### 已实测的权衡曲线（trials=200, seed=7）

| confirm | recall | precision | avg_q | root_hit |
|---|---|---|---|---|
| 1 | 0.419 | 0.562 | 2.60 | 0.667 |
| 2 | 0.500 | 0.378 | 5.30 | 0.750 |
| **3（默认）** | **0.714** | **0.541** | **7.12** | **0.950** |
| 5 | 0.820 | 0.353 | 10.36 | 0.292 |

结论：**现有默认 confirm=3 已在拐点附近**——根因命中率最高（0.95），
再往上加题只是拿更高的召回换更差的精确率和两倍题量，且根因质量崩塌。
改动这个默认值之前，先看这张表。

## 3. 结构审计 `audit.py`（提议器）

不改数据，只产出**带证据的候选问题清单**：

```bash
python scripts/train/audit.py
python scripts/train/audit.py --json findings.json --subject math
```

检查跨学段倒挂、双向边、孤岛、hard 边无理由、高年级单先修、只有 basic 题、课标条目无对应知识点。

首轮结果（全库 2321 点 / 3596 边）：

- 倒挂 0、双向边 0、孤岛 0、hard 无边理由 0、仅 basic 题 0 —— **图的骨架是干净的**
- **576 个** 八年级以上知识点只有 1 条先修（疑漏并列前置）→ 第一批改进队列
- **33 条** 课标条目没有任何知识点引用 → 覆盖缺口

## 4. 一轮迭代怎么做（含一次真实的失败记录）

```bash
# a) 找问题
python scripts/train/audit.py --json data/findings.json

# b) 核实并修改。注意 hs_build.py 等脚本是一次性的（"已经有 cnm_h001，不能重复编译"），
#    后续修订走补丁工具：去重、拦跨学科边、跑环路检测，并默认拦下传递冗余边。
python scripts/train/add_edges.py --file scripts/train/patches/ch1_sets_logic.json --dry-run
python scripts/train/add_edges.py --file scripts/train/patches/ch1_sets_logic.json

# c) 看是否真的变好
python scripts/train/gate.py --trials 300

# d) 变好了就固化基线，提 PR；退化了就回滚这次改动
python scripts/train/gate.py --update-baseline
```

### 已验证的结论：单链不是缺陷，随手加边会变差

`E_高年级单先修` 那 576 条看着像"漏了并列前置"。**实测证明这个直觉是错的。**

以必修一第一章（集合与常用逻辑用语 `cnm_h001`–`cnm_h015`）做对照实验：
同种子、`--scope` 限定到被改章节、5 个种子取均值。

| 改动 | recall | root_hit | precision |
|---|---|---|---|
| 基线（单链） | 0.772 | 0.846 | 0.518 |
| +11 条并列前置边 | −0.051 | **−0.087** | −0.063 |
| 只留 2 条非冗余边 | −0.060 | **−0.079** | −0.072 |
| 那 2 条改成 soft | −0.060 | −0.079 | −0.072 |

三个机制解释了为什么：

1. **祖先推断使直连边成为纯噪声。** `engine.js` 中某点连续答对会把 `ancestorSet()`
   全标为掌握，所以指向"已间接可达祖先"的边不增加任何诊断信息——提议的 11 条里有
   **9 条属于这种传递冗余**，`add_edges.py` 现在默认拦下并在 dry-run 里点名。
2. **多先修稀释能力传导。** 学习者模型的 `theta_i` 是先修 theta 的均值；把"一个强先修"
   换成"强先修 + 一个弱初中点"，均值被拉低，真值判定随之偏移。把 `propWeight` 设为 0
   （各点独立）后损失基本消失（root_hit 仅 −0.034），说明退化主要来自这一项。
3. **hard 边抢占回溯栈。** `buildGraph` 按 `(strength==='hard'?0:1)*1e6 + index` 排序，
   薄弱时 hard 先修先进栈，新增一条通向初中点的边会把回溯引向本批目标之外。
   但改 soft 并没有救回来——说明主因还是 1 和 2。

另外确认：高中 271 个知识点的祖先集里，**没有一个**缺少初中连接，跨学段断层为 0；
图比我以为的更完整。

**所以不要把 `E_高年级单先修` 当成待加边的清单。** 它只有在配合内容判断、
且新先修确实不在现有祖先集内时才成立。更值得查的信号是：某个点只有一个先修，
而那个先修自身题库很薄——那才是回溯会真正断掉的地方。

### 方法上的教训（已固化进工具）

- 全库随机目标信噪比极低：每会话才约 2 个根因，root_hit 在不同种子间能从 0.71 跳到 0.90。
  **必须用 `--scope` 限定被改动的章节**，否则什么都测不出来。
- `add_edges.py` 的 `.bak` 会在第二次打补丁时被**已打补丁的数据**覆盖，导致 A/B 两边完全相同
  （我就踩了一次，得到"改动零影响"的假结果）。做 A/B 前先另存真正的基线副本。
- PowerShell 的 `>` 写出 UTF-16，Python 读不了；runner 提供 `--out` 自行写 UTF-8。
- `hs_build.py` 不可重跑，因此"改脚本再重生成"这条路对已有数据无效，只能直接改 JSON。

## 5. 题库扩充值不值得做（实测：默认配置下几乎无收益）

直觉上「题目越多越好」，但先看引擎怎么用题。`pickQuestion` 的规则是：

- **掌握确认**（还没错过）：`cand.filter(rankOf(q) < 2)` —— **主动排除 advanced**；
- **错过之后的确认题**：按 `basic → 同难度 → 更容易` 分层取，advanced 排在最后。

于是跑 400 个会话（50% 错误率）统计实际出题分布：

| basic | standard | advanced |
|---|---|---|
| 1550 | 917 | **13**（占 0.52%）|

给每个知识点合成 1–3 道 advanced 题后，在 `confirm=3`（默认）下各项指标**完全不变**
（recall / root_hit / precision / avg_q 逐位相同），因为那些题根本不会被选中。
低能力（base=0.45）与高能力（base=1.6）学生场景同样无变化。

只有把 `confirm` 调到 5 时补题才有效果，但方向不划算：

| confirm=5 | recall | precision | root_hit | avg_q |
|---|---|---|---|---|
| 基线 | 0.867 | 0.381 | 0.354 | 10.28 |
| +3 advanced | 0.924 | 0.317 | 0.448 | 11.71 |

召回涨、精确率反而降，而 root_hit 仍远低于 `confirm=3` 的 0.859。
且 `needConfirm()` 会把 confirm clamp 到题库长度，2174 个知识点只有 4 题，
选 5 实际只要求连对 4 题——那个选项目前是空转的。

**结论：不要为了「提高可用性」批量加 advanced 题。** 瓶颈不在题量。

### 真正的缺口在哪

| 缺口 | 数量 | 说明 |
|---|---|---|
| choice 题无 `verify` | **464**（全在数学） | 答案从未自动核验过。其中仅 9 题选项是纯数值可机器补写，其余 391 题是概念题（如「下列关于 0 的说法正确的是」），表达式核验天生不适用 |
| `short` / `self` 题 | 23 / 6 | 无法自动判分，走人工 |
| 带配图 | 216 / 9431 | 几何、函数、物理受力题占比低 |
| 课标条目未被引用 | 33 | 覆盖缺口 |

优先级建议：

1. **英语/语文/物理先把干扰项质量提上去**（已有 `rewrite_en_distractors.py` 的做法：
   把乱序非词改成同一形式的典型错误）。这三科 choice 题都有 verify，改动可被门禁验证。
2. **数学那 464 道概念选择题**不适合补 verify 表达式，改用**第二遍盲解**流程
   （`second_pass.py prepare --prefix b`）覆盖，成本比造新题低。
3. **配图题**才是真正扩大可用性的方向：几何与物理受力分析没有图基本没法做，
   而这类题现在只有 216 道。
4. 若确实要加题，加 **basic/standard**（会被真实选中），不要加 advanced。

## 6. 下一步：接真实学生数据

合成模型只能替代"教学直觉"这一层。仓库已有孩子档案（`children/`，localStorage），
真正的信号在这里：

1. 让档案导出**匿名作答序列**（知识点 id、对错、题号、耗时），本地一键导出 JSON。
2. 用真实序列拟合每题的经验正确率与区分度，替换模拟器里的 `b_d` 先验——
   这一步把"我认为这题难"变成"数据显示这题难"。
3. 以真实诊断为金标准重算 `recall` / `root_hit`，此时指标才有对外解释力。
4. 数据不出本机（沿用现有隐私设计），只在本地做拟合与门控。

在此之前，`simulate.py` 的绝对数值仅供相对比较（改动前后同种子对比才有意义），
不要当成真实准确率对外宣称。

## 7. advanced 题的重新定位：建议为什么这样改、怎么改

### 证据

| 事实 | 数值 |
|---|---|
| 全库 advanced 题 | 355 / 9431（3.8%） |
| 诊断实际出到 advanced 的比例 | **0.52%**（400 会话统计） |
| 有 advanced 题的知识点 | 353 / 2321（15.2%） |
| 默认 confirm=3 下给每题补 advanced 的影响 | recall / precision / root_hit **逐位不变** |
| confirm=5 + 补 3 道 advanced | recall ↑ 0.057，但 precision ↓ 0.064、root_hit 仍仅 0.448 |

机制：`pickQuestion` 在「掌握确认」阶段用 `cand.filter(rankOf(q) < 2)` 主动排除 advanced；
「错过后的确认题」按 `basic → 同难度 → 更容易` 分层，advanced 排最后。两条路径都到不了它。

所以现状是：**约 355 道 advanced 题被写进题库、参与核验与加载，却在诊断里几乎不会被问到。**
这是账实不符——要么让 advanced 发挥作用，要么明确它不参与诊断。

### 三个可选方向

**方案 A：把 advanced 改造成「拓展练习」，不进诊断。**（推荐）
- 诊断只用 basic / standard，语义清晰：「诊断测的是是否达标」。
- 结果页新增「学有余力？」区，按薄弱/掌握情况推荐该知识点或后继的 advanced 题，
  作答只记录、不影响掌握判定。
- 改动集中在 `pickQuestion`（去掉 advanced 分支）与结果页 UI；引擎会话语义不变。
- 优点：不牺牲诊断准确率，把那 355 道题从"沉睡"变成"加餐"；
  也顺带让「每知识点几道题」不再被 advanced 灌水。
- 风险：需要确认 advanced 题的答案质量——它们中 53 道无 verify，建议一并走第二遍盲解。

**方案 B：让 advanced 参与区分。**
- 只在**答对 basic+standard 全部后**追加 1 道 advanced 作为「拔高认定」，
  答错不算薄弱（避免误伤），答对可标「精通」。
- 代价：题量上升、且模拟显示 confirm=5 时精确率反降（0.317），
  说明提高难度门槛会把"会但没做到拔高"的学生误标。**不推荐**，除非有真实数据支撑。
- `needConfirm` 的 clamp 已在本次修复中如实暴露；如果走 B，需要先解决 93.7% 的点只有 4 题的问题。

**方案 C：把 advanced 从题库里删掉。**
- 最省事，但会损失 355 道已有核验的题，且「难度」字段失去上界，不建议。
- 若采纳，应同时删掉题目、更新统计与 `verification_report`。

### 我的判断

**选 A。** 理由是：advanced 目前是"隐性死代码"——零收益、增加维护面。
A 把它变成正向资产，且不改动诊断语义；B 用模拟就能看到会降低精确率；C 丢信息。

落地前有两件小事该先做：
1. 统计 advanced 题中无 verify 的 53 道，纳入第二遍盲解（`second_pass.py prepare --prefix b`）。
2. 结果页推荐逻辑先做最小版：只按「该知识点 advanced 题」列出来，不做推荐排序——
   排序需要真实学生数据。

### 顺带说明一句

「每知识点 3 题就够用」这件事本身可复核：模拟里 confirm=3 是 root_hit 的拐点（0.95），
confirm=5 跌到 0.29。所以真正该优化的是"给适合的人做适合的题"，不是"加更多题"。

## 8. 方案 A 已落地：advanced 改为「拓展练习」（不进诊断）

### 引擎（diagnose/engine.js）

- `diagnosticPool(graph, id)`：只返回 rank < 2（basic / standard）的题；**诊断永不选 advanced**。
  旧实现只在「掌握确认」阶段避开 advanced，若某点的非 advanced 题都出过了，第 4 题仍可能是 advanced
  ——这违反了「确认题应同级或更容易」的设计。
- `extendedQuestions(graph, id)`：返回该点全部 advanced 题，供结果页拓展练习。
- `diagnosticCount(graph, id)`：诊断可用题数；`needConfirm` 与 `isTestable` 都以它为准
  （不再看题库总长度，避免「只剩 advanced 的题点被选中后 nextItem 返回 null 导致会话提前结束」）。
- **诊断题用尽时的判定**：某点诊断题用完、学生已答过至少 1 题正确、再答错（没有确认题可出）→ 判 `shaky`（「不稳」，不向先修回溯），不再误判为薄弱根因。
  - 这修掉了「错一题就回溯先修、把本来会这个点的学生标成薄弱」的假阳性。
  - 同时 `isUnconfirmed` 会把它标为未复测（`status.unconfirmed = true`）。
- 只答错一次、且没有任何正确记录（单题知识点）→ 仍按 weak（与既有规则一致）。

### 界面（diagnose/app.js）

- 结果页新增可折叠卡片 **「学有余力？拓展练习（N 个知识点，M 道提高题）」**（`#extended`）：
  列出已掌握知识点上的 advanced 题，含题干、选项、配图、参考答案折叠块；
  说明文字明确写着「不参与诊断，答对答错都不影响掌握判定」。
- 修复一个既有 bug：`childBar()` 在 demo 模式返回 null，`page.append(null)` 会渲染出字面量 "null"（演示页曾出现）。

### 质量门禁（scripts/train/gate.py）

- 改为**多种子取均值**（默认 seeds `7,21,99`）：单种子 200 trials 的 `root_hit` 分母只有约 20 个根因，
  种子间波动可达 ±0.15（最低 0.647，最高 1.000），用它判回归会误报或漏报。
- 基线 `data/train_baseline.json` 改为多种子均值 + 逐种子明细。

### 实测结果（200 trials × 3 seeds 均值）

| 指标 | 旧行为（advanced 仍可能进诊断） | 新行为 |
|---|---|---|
| root_hit_rate | 0.866 | **0.947** |
| recall_weak | 0.784 | 0.746 |
| precision_weak | 0.494 | 0.481 |
| avg_questions | 7.34 | 7.45 |
| advanced_share | 0.25% | **0** |

召回略降是因为「已答对、只错一次」被正确地从「薄弱根因」里拿掉了（不再错误归因），根因准确率上升；
整体仍是大幅改善。`advanced_share` 现在恒为 0，全部 355 道 advanced 题改为拓展练习。

### 验证

- `node tests/test_engine.js`：**100 passed, 0 failed**（新增 advanced 诊断隔离、诊断题用尽 → shaky、needConfirm 上限等用例）
- `python scripts/train/gate.py`：四道门禁全部 PASS
- 无头 Chrome（CDP）端到端：
  - 真实诊断会话 16 题，全程无 advanced 标签，到结果页；演示结果页出现 #extended 卡片（54 个知识点/54 道拓展题）、有「查看参考答案」、写明不参与诊断
  - 选择 confirm=5 时会显示「实际按连续答对 N 题判掌握」的提示，题目卡显示 `本知识点第 1 / N 题`
  - 无 console error、无 4xx 资源
- 复现命令：`CHROME=... node scripts/verify_extended_ui.js` 与 `CHROME=... node scripts/verify_confirm5_ui.js`
