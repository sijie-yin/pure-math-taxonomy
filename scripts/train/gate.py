#!/usr/bin/env python3
"""质量门禁：把三道校验 + 模拟指标回归检查串成一个命令，供 CI 与本地 pre-commit 使用。

用法：
  python scripts/train/gate.py                 # 全部门禁
  python scripts/train/gate.py --quick         # 跳过 verify_questions（较慢）
  python scripts/train/gate.py --update-baseline   # 通过后用当前指标覆盖基线

门禁项：
  1) scripts/validate.py            —— 数据结构、课标对齐、DAG（必须 PASS）
  2) node tests/test_engine.js      —— 诊断引擎行为（必须 0 failed）
  3) scripts/verify_questions.py    —— 题目答案自动核验（mismatch 必须为 0）
  4) scripts/train/simulate.py      —— 模拟诊断指标不得比基线明显退化

第 4 项是"持续训练"的核心：任何改动先修边 / 难度标注 / 题库的 PR，
都会在这里被同一套合成学习者重新评估，指标退化就拦下来。
阈值写在 data/train_baseline.json，允许的回退幅度见 TOLERANCE。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BASELINE = os.path.join(ROOT, "data", "train_baseline.json")

# 允许的退化幅度（绝对值）。recall / root_hit 越高越好，avg_questions 越低越好。
TOLERANCE = {
    "recall_weak": -0.05,
    "root_hit_rate": -0.05,
    "precision_weak": -0.08,
}


def run(cmd, **kw):
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", **kw)
    return p


def step(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (("  — " + detail) if detail else ""))
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--update-baseline", action="store_true")
    ap.add_argument("--trials", type=int, default=200)
    ap.add_argument("--seeds", default="7,21,99", help="逗号分隔的随机种子；门禁比较的是它们的均值")
    args = ap.parse_args()

    results = []
    print("=== 质量门禁 pure-math-taxonomy ===")

    # 1) validate.py
    p = run([sys.executable, "scripts/validate.py"])
    results.append(step("validate.py（结构与课标）", p.returncode == 0,
                        "" if p.returncode == 0 else (p.stdout or p.stderr)[-500:]))

    # 2) engine tests
    p = run(["node", "tests/test_engine.js"])
    out = p.stdout or ""
    tail = out.strip().splitlines()[-1] if out.strip() else (p.stderr or "")[-300:]
    results.append(step("test_engine.js（诊断引擎）", p.returncode == 0 and "0 failed" in out, tail))

    # 3) verify_questions
    if not args.quick:
        p = run([sys.executable, "scripts/verify_questions.py"])
        rep_path = os.path.join(ROOT, "data", "verification_report.json")
        mism = None
        if os.path.exists(rep_path):
            try:
                mism = json.load(open(rep_path, encoding="utf-8")).get("mismatch")
            except Exception:
                mism = None
        detail = "mismatch=%s" % mism
        ok = (mism == 0)
        if mism is None:
            ok = p.returncode == 0
        results.append(step("verify_questions.py（答案核验）", ok, detail))
        if not ok and mism:
            for line in (p.stdout or "").splitlines():
                if "MISMATCH" in line:
                    print("        " + line.strip())

    # 4) simulation regression
    # 单种子 200 trials 的 root_hit 分母只有 ~20 个根因，种子间波动可达 ±0.15（曾见 0.647 与 1.000）；
    # 用它做回归门禁既会误报也会漏报。这里对多个种子取均值，并保留逐种子明细。
    seeds = [int(s) for s in str(args.seeds).split(",") if s.strip()]
    per_seed = []
    metrics = None
    sim_err = ""
    for sd in seeds:
        sim = run([sys.executable, "scripts/train/simulate.py", "--trials", str(args.trials),
                   "--seed", str(sd), "--out", os.path.join(ROOT, "data", "train_metrics.json")])
        one = {}
        for line in (sim.stdout or "").splitlines():
            if line.startswith("JSON:"):
                one = json.loads(line[5:])
        if not one:
            sim_err = (sim.stderr or "")[-400:]
            break
        per_seed.append({"seed": sd, "metrics": one})
    if per_seed:
        keys = set().union(*[set(x["metrics"]) for x in per_seed])
        metrics = {}
        for k in keys:
            vals = [x["metrics"].get(k) for x in per_seed if isinstance(x["metrics"].get(k), (int, float))]
            if vals:
                metrics[k] = sum(vals) / len(vals)
    if not metrics:
        results.append(step("simulate.py（模拟指标）", False, sim_err))
    else:
        base = json.load(open(BASELINE, encoding="utf-8")) if os.path.exists(BASELINE) else None
        if not base:
            print("  INFO  无基线文件 data/train_baseline.json —— 用 --update-baseline 生成")
            results.append(step("simulate.py（模拟指标）", True, json.dumps(
                {k: round(v, 3) for k, v in metrics.items() if isinstance(v, float)}, ensure_ascii=False)))
        else:
            bm = base.get("metrics", base)
            bad = []
            for k, tol in TOLERANCE.items():
                cur, prev = metrics.get(k), bm.get(k)
                if cur is None or prev is None:
                    continue
                if cur < prev + tol:
                    bad.append("%s %.3f → %.3f (限 %.3f)" % (k, prev, cur, prev + tol))
            results.append(step("simulate.py（指标回归）", not bad, "; ".join(bad)))
            print("        recall=%.3f precision=%.3f avg_q=%.2f root_hit=%.3f" % (
                metrics.get("recall_weak", 0), metrics.get("precision_weak", 0),
                metrics.get("avg_questions", 0), metrics.get("root_hit_rate", 0)))
            if len(per_seed) > 1:
                print("        多 seeds %d 个取均值：root_hit 逐种子 %s" % (
                    len(per_seed), ", ".join("%.3f" % x["metrics"]["root_hit_rate"] for x in per_seed)))

    if args.update_baseline and all(results):
        json.dump({"metrics": metrics, "trials": args.trials, "seeds": seeds,
                   "per_seed": per_seed},
                  open(BASELINE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("\n基线已更新 -> data/train_baseline.json")

    ok = all(results)
    print("\n" + ("GATE PASSED" if ok else "GATE FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
