#!/usr/bin/env python3
"""图谱结构审计：把"哪里该改"变成可执行的候选清单。

这是持续训练闭环里的**提议器（proposer）**：不直接改数据，而是产出带证据的问题清单，
交给 LLM / 人工去核实并提 PR，再由 gate.py 验证是否真的变好。

用法：
  python scripts/train/audit.py                    # 全部检查
  python scripts/train/audit.py --subject math     # 只看数学
  python scripts/train/audit.py --json out.json    # 机器可读，供自动修流程消费

检查项：
  A. 跨学段倒挂      —— 先修的 grade+册 排在后修之后（教材顺序矛盾）
  B. hard 边缺理由   —— strength=hard 但 reason 为空（强度无依据）
  C. 单点孤岛        —— 既无先修也无人依赖（挂在图里没起作用）
  D. 题库难度失衡    —— 某知识点只有 basic，或 advanced 占比异常
  E. 平均先修过疏    —— 高年级知识点只有 1 条先修（多半漏了并列前置）
  F. 同册互推可疑    —— 同一册内 A→B 且 B→A 的间接环迹象
  G. 课标覆盖缺口    —— 有课标条目却没有任何知识点引用它
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 册的顺序键：数值越小越早。用于判断"先修排在后修之后"。
VOL_ORDER = {
    "一上": 10, "一下": 20, "二上": 30, "二下": 40, "三上": 50, "三下": 60,
    "四上": 70, "四下": 80, "五上": 90, "五下": 100, "六上": 110, "六下": 120,
    "七上": 130, "七下": 140, "八上": 150, "八下": 160, "九上": 170, "九下": 180, "九全": 175,
    "必修一": 200, "必修二": 210, "必一": 200, "必二": 210, "必三": 220,
    "选必一": 230, "选必二": 240, "选必三": 250,
}


def load(name):
    with open(os.path.join(ROOT, "data", name), encoding="utf-8") as f:
        return json.load(f)


def vol_key(t):
    """返回一个可比较的排序键；无法判定时返回 None。"""
    v = (t.get("volume") or t.get("book") or "").strip()
    if v in VOL_ORDER:
        return VOL_ORDER[v]
    g, sem = t.get("grade"), t.get("semester")
    if isinstance(g, int):
        base = g * 10
        return base + (0 if str(sem) in ("上", "first", "1") else 5)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--subject", default=None)
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    topics = load("topics.json")
    deps = load("dependencies.json")
    questions = load("questions.json")
    if isinstance(questions, dict):
        questions = [q for v in questions.values() if isinstance(v, list) for q in v]

    by_id = {t["id"]: t for t in topics if not t.get("external")}
    if args.subject:
        by_id = {k: v for k, v in by_id.items() if (v.get("subject") or "math") == args.subject}
    ids = set(by_id)
    dep_list = [d for d in deps if d["topicId"] in ids and d["prerequisiteId"] in ids]

    prereqs = defaultdict(list)
    dependents = defaultdict(list)
    for d in dep_list:
        prereqs[d["topicId"]].append(d)
        dependents[d["prerequisiteId"]].append(d)

    qcount = defaultdict(lambda: defaultdict(int))
    for q in questions:
        if q.get("topicId") in ids:
            qcount[q["topicId"]][q.get("difficulty", "?")] += 1

    findings = {}

    # A. 跨学段倒挂
    inv = []
    for d in dep_list:
        a, b = by_id[d["topicId"]], by_id[d["prerequisiteId"]]
        ka, kb = vol_key(a), vol_key(b)
        if ka is None or kb is None:
            continue
        if kb > ka:
            inv.append({"topic": d["topicId"], "topic_name": a.get("name"),
                        "prereq": d["prerequisiteId"], "prereq_name": b.get("name"),
                        "topic_vol": a.get("volume"), "prereq_vol": b.get("volume"),
                        "strength": d.get("strength")})
    findings["A_先修排在后修之后"] = inv

    # B. hard 边缺理由
    no_reason = [d for d in dep_list
                 if d.get("strength") == "hard" and not (d.get("reason") or "").strip()]
    findings["B_hard边无reason"] = [{"topic": d["topicId"], "prereq": d["prerequisiteId"]}
                                   for d in no_reason]

    # C. 孤岛
    islands = [t for tid, t in by_id.items()
               if not prereqs.get(tid) and not dependents.get(tid)]
    findings["C_孤岛知识点"] = [{"id": t["id"], "name": t.get("name"),
                                "grade": t.get("grade"), "volume": t.get("volume")}
                               for t in islands]

    # D. 难度失衡：只有 basic（区分度不足）
    skew = []
    for tid, cnts in qcount.items():
        total = sum(cnts.values())
        if total and len(cnts) == 1 and "basic" in cnts:
            skew.append({"id": tid, "name": by_id[tid].get("name"), "n": total})
    findings["D_仅basic题（缺区分度）"] = skew

    # E. 高年级只有 1 条先修
    thin = []
    for tid, t in by_id.items():
        g = t.get("grade")
        if isinstance(g, int) and g >= 8 and len(prereqs.get(tid, [])) == 1:
            p = prereqs[tid][0]["prerequisiteId"]
            thin.append({"id": tid, "name": t.get("name"), "grade": g, "only_prereq": by_id[p].get("name")})
    findings["E_高年级单先修（疑漏并列前置）"] = thin

    # F. 双向边（A→B 且 B→A）
    pair = {(d["topicId"], d["prerequisiteId"]) for d in dep_list}
    two_cycle = sorted({tuple(sorted([a, b])) for (a, b) in pair if (b, a) in pair})
    findings["F_双向边"] = [{"a": x[0], "b": x[1]} for x in two_cycle]

    # G. 未被引用的课标条目
    std_path = os.path.join(ROOT, "data", "cn-curriculum-standards.json")
    if os.path.exists(std_path):
        std = load("cn-curriculum-standards.json")
        items = std.get("items") if isinstance(std, dict) else std
        used = set()
        for t in by_id.values():
            for s in (t.get("standards") or []):
                used.add(s.get("id"))
        all_ids = [it.get("id") for it in (items or []) if it.get("id")]
        unused = [i for i in all_ids if i not in used]
        findings["G_课标条目无对应知识点"] = unused[:200]
        findings["_G_total_unused"] = len(unused)

    # ---- 输出 ----
    print("=== 图谱结构审计%s ===" % (" subject=" + args.subject if args.subject else ""))
    print("知识点 %d，先修边 %d\n" % (len(ids), len(dep_list)))
    order = ["A_先修排在后修之后", "F_双向边", "C_孤岛知识点", "B_hard边无reason",
             "E_高年级单先修（疑漏并列前置）", "D_仅basic题（缺区分度）", "G_课标条目无对应知识点"]
    for k in order:
        v = findings.get(k, [])
        flag = "!!" if v else "  "
        extra = ""
        if k.startswith("G") and "_G_total_unused" in findings:
            extra = "（共 %d）" % findings["_G_total_unused"]
        print("%s %-34s %4d 条%s" % (flag, k, len(v), extra))
        for row in v[:8]:
            print("      " + json.dumps(row, ensure_ascii=False)[:150])
        if len(v) > 8:
            print("      ... 另有 %d 条" % (len(v) - 8))
    print("\n说明：本脚本只提出候选问题，不修改数据。核实后用 scripts/train/add_edges.py 打补丁（会拦传递冗余边），再跑 gate.py 验证指标未退化。")
    print("注意 E 项不等于缺陷：实测给必修一第一章单链补 11 条并列前置后 root_hit 反而 −0.087，")
    print("     因为 9/11 是已间接可达的冗余边，且多先修会稀释能力传导。详见 docs/continuous-training.md。")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(findings, f, ensure_ascii=False, indent=1)
        print("已写出 %s" % args.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
