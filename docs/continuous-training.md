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

## 4. 一轮迭代怎么做

```bash
# a) 找问题
python scripts/train/audit.py --json data/findings.json

# b) 核实并修改（先修边在各学科的 *_edges.py / hs_*_edges.py 里；题目在 questions.json）
#    例：给 cnm_116 直角三角形两锐角互余 补上「直角三角形性质」之外的并列前置
python scripts/hs_book1_edges.py          # 重生成该学科数据

# c) 看是否真的变好
python scripts/train/gate.py --trials 300

# d) 变好了就固化基线，提 PR；退化了就回滚这次改动
python scripts/train/gate.py --update-baseline
```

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
