#!/usr/bin/env python3
"""图谱质量的蒙特卡洛模拟评估（"持续训练"的离线目标函数）。

思路：真实学生数据还没有，先用一个**合成学习者模型**代替。
给每个知识点 i 一个潜在能力 theta_i ~ N(mu_i, s^2)，其中 mu_i 由先修链传递
（先修越强，本点越容易），答对概率 P(correct | i) = sigmoid(k * (theta_i - b_i))。
模拟器按诊断引擎的真实出题序列作答，于是可以度量：

  1. recall      —— 真正不会的点里，被诊断为 weak/shaky 的比例（漏诊率的补）
  2. precision   —— 被标为 weak 的点中，确实不会的比例（误报率的补）
  3. questions   —— 平均题量（诊断成本）
  4. root_hit    —— 薄弱根因是否落在真正的低能力祖先上（回溯质量）
  5. coverage    —— 有多少比例的知识点从未被任何会话问到（题库/图的盲区）

用法：
  python scripts/train/simulate.py --trials 200 --seed 7
  python scripts/train/simulate.py --subject math --grade 7 --trials 300
  python scripts/train/simulate.py --baseline            # 只跑基线并写 data/train_metrics.json

依赖 node（调用 diagnose/engine.js）。输出 JSON 指标，供 CI 阈值与趋势对比使用。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NODE_RUNNER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "engine_runner.js")


def run(trials: int, seed: int, subject: str | None, grade: str | None,
        difficulty_cut: float, theta_sd: float, slope: float) -> dict:
    payload = {
        "trials": trials,
        "seed": seed,
        "subject": subject,
        "grade": grade,
        "difficultyCut": difficulty_cut,
        "thetaSd": theta_sd,
        "slope": slope,
    }
    proc = subprocess.run(
        ["node", NODE_RUNNER],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
        timeout=1800,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr[-4000:])
        raise SystemExit(f"engine_runner.js failed with exit {proc.returncode}")
    return json.loads(proc.stdout)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=200)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--subject", default=None, help="math / chinese / english / physics")
    ap.add_argument("--grade", default=None, help="如 7 / 一年级 / 七上")
    ap.add_argument("--difficulty-cut", type=float, default=0.62)
    ap.add_argument("--theta-sd", type=float, default=0.9)
    ap.add_argument("--slope", type=float, default=2.2)
    ap.add_argument("--baseline", action="store_true")
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "train_metrics.json"))
    args = ap.parse_args()

    res = run(args.trials, args.seed, args.subject, args.grade,
              args.difficulty_cut, args.theta_sd, args.slope)

    m = res["metrics"]
    print("=== 模拟诊断质量 (%d trials, seed=%d%s) ===" % (
        args.trials, args.seed,
        " subject=%s grade=%s" % (args.subject, args.grade) if args.subject else ""))
    for k in ("recall_weak", "precision_weak", "avg_questions", "avg_questions_per_target",
              "root_hit_rate", "orphan_rate", "untested_topic_share", "topics", "sessions"):
        if k in m:
            v = m[k]
            print("  %-28s %s" % (k, ("%.4f" % v) if isinstance(v, float) else v))
    if res.get("worst_topics"):
        print("\n漏诊最多的知识点（前 10）：")
        for t in res["worst_topics"][:10]:
            print("  %-12s miss=%.2f  n=%d  %s" % (t["id"], t["miss_rate"], t["n"], t["name"]))
    if res.get("blind_topics"):
        print("\n从未被问到的知识点：%d 个" % len(res["blind_topics"]))
        for t in res["blind_topics"][:10]:
            print("  %-12s %s" % (t["id"], t["name"]))

    if args.baseline:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
        print("\n基线已写入 %s" % os.path.relpath(args.out, ROOT))
    else:
        # 机器可读，便于 CI / 优化循环解析
        print("\nJSON:" + json.dumps(m, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
