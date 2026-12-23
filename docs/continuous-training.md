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

## 5. 下一步：接真实学生数据

合成模型只能替代"教学直觉"这一层。仓库已有孩子档案（`children/`，localStorage），
真正的信号在这里：

1. 让档案导出**匿名作答序列**（知识点 id、对错、题号、耗时），本地一键导出 JSON。
2. 用真实序列拟合每题的经验正确率与区分度，替换模拟器里的 `b_d` 先验——
   这一步把"我认为这题难"变成"数据显示这题难"。
3. 以真实诊断为金标准重算 `recall` / `root_hit`，此时指标才有对外解释力。
4. 数据不出本机（沿用现有隐私设计），只在本地做拟合与门控。

在此之前，`simulate.py` 的绝对数值仅供相对比较（改动前后同种子对比才有意义），
不要当成真实准确率对外宣称。
