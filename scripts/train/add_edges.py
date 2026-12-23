#!/usr/bin/env python3
"""先修边补丁工具：把一批边的增删做成可审阅、可回滚的改动。

数据文件（data/dependencies.json）由各学科的 *_build.py 首次编译生成，但 hs_build.py
之类的脚本是**一次性的**（"已经有 cnm_h001，不能重复编译"），所以后续修订直接改 JSON。
本工具保证改动安全：去重、拒绝自环、跨学科拦截，并在写入前跑一次环路检测。

用法：
  python scripts/train/add_edges.py --file edges.json --dry-run    # 先看影响
  python scripts/train/add_edges.py --file edges.json              # 写入
  python scripts/train/add_edges.py --file edges.json --rollback   # 撤销上一次

edges.json 格式：
  {"add":   [{"topicId":"cnm_h006","prerequisiteId":"cnm_078",
              "strength":"soft","reason":"..."}],
   "remove":[{"topicId":"...","prerequisiteId":"..."}]}
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEPS = os.path.join(ROOT, "data", "dependencies.json")
TOPICS = os.path.join(ROOT, "data", "topics.json")
BACKUP = os.path.join(ROOT, "data", "dependencies.json.bak")


def load(path):
    # utf-8-sig：Windows 上 PowerShell / 记事本存出的 JSON 常带 BOM
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def subject_of(t):
    return t.get("subject") or ("chinese" if str(t.get("id", "")).startswith("cnc_") else "math")


def detect_cycle(ids, adj):
    """DFS 三色标记，返回环上的节点列表（无环则 None）。"""
    WHITE, GREY, BLACK = 0, 1, 2
    color = {i: WHITE for i in ids}
    stack_repr = []

    def visit(u):
        color[u] = GREY
        stack_repr.append(u)
        for v in adj.get(u, ()):
            if color.get(v, BLACK) == GREY:
                k = stack_repr.index(v)
                return stack_repr[k:] + [v]
            if color.get(v, WHITE) == WHITE:
                r = visit(v)
                if r:
                    return r
        stack_repr.pop()
        color[u] = BLACK
        return None

    for n in ids:
        if color[n] == WHITE:
            r = visit(n)
            if r:
                return r
    return None


def ancestors(node, adj_direct):
    """沿 prerequisiteId 方向的全部可达点（即已有的间接先修）。"""
    seen, stack = set(), [node]
    while stack:
        for p in adj_direct.get(stack.pop(), ()):
            if p not in seen:
                seen.add(p)
                stack.append(p)
    return seen


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    ap.add_argument("--allow-redundant", action="store_true",
                    help="允许加入已间接可达的边。默认拦下：这类边对诊断不增加信息，"
                         "却会让祖先入栈顺序变脏、稀释能力传导，实测拉低根因命中率。")
    args = ap.parse_args()

    if args.rollback:
        if not os.path.exists(BACKUP):
            print("没有备份可回滚：%s" % BACKUP)
            return 1
        shutil.move(BACKUP, DEPS)
        print("已回滚 dependencies.json")
        return 0

    if not args.file:
        print("需要 --file edges.json")
        return 1

    patch = load(args.file)
    adds = patch.get("add", [])
    rems = patch.get("remove", [])
    deps = load(DEPS)
    topics = {t["id"]: t for t in load(TOPICS) if not t.get("external")}
    existing = {(d["topicId"], d["prerequisiteId"]) for d in deps}

    problems, new_rows = [], []
    # 已有图的直接边，用于判断"这条边是不是已经间接可达"
    adj_direct = defaultdict(set)
    for d in deps:
        adj_direct[d["topicId"]].add(d["prerequisiteId"])
    redundant = []
    for e in adds:
        a, b = e["topicId"], e["prerequisiteId"]
        if a == b:
            problems.append("自环：%s" % a); continue
        if a not in topics:
            problems.append("未知 topicId：%s" % a); continue
        if b not in topics:
            problems.append("未知 prerequisiteId：%s" % b); continue
        sa, sb = subject_of(topics[a]), subject_of(topics[b])
        if sa != sb:
            problems.append("跨学科边：%s(%s) -> %s(%s)" % (a, sa, b, sb)); continue
        if e.get("strength") not in ("hard", "soft"):
            problems.append("%s->%s strength 非法" % (a, b)); continue
        if (a, b) in existing:
            problems.append("已存在，跳过：%s -> %s" % (a, b)); continue
        if not (e.get("reason") or "").strip():
            problems.append("%s->%s 缺 reason" % (a, b)); continue
        if not args.allow_redundant and b in ancestors(a, adj_direct):
            redundant.append((a, b))
            continue
        new_rows.append({"topicId": a, "prerequisiteId": b,
                         "strength": e["strength"], "reason": e["reason"].strip()})
        existing.add((a, b))
        adj_direct[a].add(b)

    rem_set = {(r["topicId"], r["prerequisiteId"]) for r in rems}
    merged = [d for d in deps if (d["topicId"], d["prerequisiteId"]) not in rem_set] + new_rows

    # 环路检测（按 topicId -> prerequisiteId 的反向即依赖方向）
    adj = defaultdict(list)
    for d in merged:
        adj[d["topicId"]].append(d["prerequisiteId"])
    cyc = detect_cycle(set(topics), adj)
    if cyc:
        names = " -> ".join("%s(%s)" % (c, topics[c]["name"]) for c in cyc)
        print("!! 加入后会出现环路，拒绝写入：\n   %s" % names)
        return 1

    per = defaultdict(int)
    for e in new_rows:
        per[e["topicId"]] += 1
    print("=== 先修边补丁 ===")
    print("现有 %d 条 -> 变为 %d 条（+%d，-%d）" % (len(deps), len(merged), len(new_rows), len(rem_set)))
    for e in new_rows:
        print("  + %-9s <- %-9s [%s] %s" % (
            e["topicId"], e["prerequisiteId"], e["strength"], topics[e["prerequisiteId"]]["name"]))
        print("      %s" % e["reason"])
    if problems:
        print("\n!! 被拦下 %d 条：" % len(problems))
        for p in problems:
            print("   - " + p)
    if redundant:
        print("\n~~ 跳过 %d 条**传递冗余**边（该先修已间接可达，直连不增加诊断信息反而有害）：" % len(redundant))
        for a, b in redundant:
            print("   - %s -> %s（%s）" % (a, b, topics[b]["name"]))
        print("   若确实要直连（如为了前端显示），加 --allow-redundant。")

    if args.dry_run:
        print("\n（--dry-run，未写入）")
        return 0

    shutil.copy2(DEPS, BACKUP)
    with open(DEPS, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print("\n已写入 data/dependencies.json（备份 dependencies.json.bak）")
    print("下一步：python scripts/train/gate.py --trials 200")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
