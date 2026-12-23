#!/usr/bin/env python3
"""统计图表用的内联 SVG 图元：频数分布直方图、箱线图、扭曲纵轴的柱形图、扇形统计图。

只使用 currentColor 与页内路径，不引用外网；每个图自带 viewBox。
供 scripts/add_figures.py 的 CATALOG 调用。所有数值来自题目题干本身，
所以图与题目、与答案必然一致（不引入题干没有的信息）。
"""
from __future__ import annotations

import math

import fig_draw as D

AXIS = 'stroke="currentColor" stroke-width="1.6" fill="none"'


def _axis_frame(x0, y0, w, h, yticks, ylabel=None, xlabels=None, x0lab=None):
    """画 L 形坐标轴 + 刻度标签。y0 是横轴 y 坐标，h 是绘图高度。"""
    body = []
    body.append(D.line((x0, y0), (x0, y0 - h), AXIS))              # 纵轴
    body.append(D.line((x0, y0), (x0 + w, y0), AXIS))              # 横轴
    for val, frac in yticks:
        yy = y0 - frac * h
        body.append(D.line((x0 - 5, yy), (x0, yy), AXIS))
        body.append(D.text(x0 - 9, yy + 5, str(val), size=13, anchor="end"))
    if xlabels:
        for cx, lab in xlabels:
            body.append(D.text(cx, y0 + 19, lab, size=12))
    if ylabel:
        body.append(D.text(x0 - 30, y0 - h + 10, ylabel, size=12, anchor="start"))
    return "".join(body)


def histogram(bins, heights, ylabel="频数", ymax=None, ystep=None, title=None):
    """频数分布直方图。

    bins      —— 区间标签列表，如 ["60~70","70~80","80~90","90~100"]
    heights   —— 各组频数（与 bins 等长）
    相邻柱子贴合（直方图的特征：组距相等时柱宽相同、无间隙）。
    """
    assert len(bins) == len(heights) and bins
    if ymax is None:
        ymax = max(heights)
    if ystep is None:
        # 选一个能让 ymax 落在整刻度上的步长
        for cand in (1, 2, 3, 4, 5, 10, 20, 25, 50, 100):
            if ymax % cand == 0 and ymax / cand <= 6:
                ystep = cand
                break
        if ystep is None:
            ystep = max(1, ymax // 5)

    x0, y0, h = 52, 196, 132
    w = 196
    n = len(bins)
    bw = w / n
    yticks = [(v, v / ymax) for v in range(0, ymax + 1, ystep)]
    xlabels = [(x0 + bw * (i + 0.5), lab) for i, lab in enumerate(bins)]

    body = [_axis_frame(x0, y0, w, h, yticks, ylabel=ylabel, xlabels=xlabels)]
    for i, hv in enumerate(heights):
        bh = h * hv / ymax
        bx = x0 + bw * i
        by = y0 - bh
        body.append('<rect x="%s" y="%s" width="%s" height="%s" fill="currentColor" fill-opacity="0.16" stroke="none"/>' % (
            D.n(bx), D.n(by), D.n(bw), D.n(bh)))
        body.append('<rect x="%s" y="%s" width="%s" height="%s" fill="none" stroke="currentColor" stroke-width="2.2"/>' % (
            D.n(bx), D.n(by), D.n(bw), D.n(bh)))
        body.append(D.text(bx + bw / 2, by - 7, str(hv), size=13))
    total_w = x0 + w + 22
    head = D.text(total_w / 2, 22, title, size=15) if title else ""
    return D.svg(total_w, 244, head + "".join(body))


def boxplot(lo, q1, q2, q3, hi, vmin=None, vmax=None, labels=None, title=None):
    """箱线图：晶须到 min/max，箱体 q1~q3，中线 q2。"""
    if vmin is None:
        vmin = lo
    if vmax is None:
        vmax = hi
    assert vmin <= lo <= q1 <= q2 <= q3 <= hi <= vmax
    if vmax == vmin:
        vmax = vmin + 1

    x0, x1 = 44, 232
    cy = 108
    bh = 46  # 箱体高度（上下各 23）

    def xp(v):
        return x0 + (x1 - x0) * (v - vmin) / (vmax - vmin)

    body = []
    # 轴线：从 vmin 到 vmax，刻度每 5 或按范围取
    span = vmax - vmin
    step = 1
    for cand in (5, 10, 20, 25, 50, 2, 1):
        if span % cand == 0 and span / cand <= 9:
            step = cand
            break
    body.append(D.line((x0, 176), (x1, 176), AXIS))
    v = vmin
    while v <= vmax:
        xx = xp(v)
        body.append(D.line((xx, 176), (xx, 181), AXIS))
        body.append(D.text(xx, 199, str(v), size=12))
        v += step
    # 晶须
    body.append(D.line((xp(lo), cy), (xp(q1), cy), AXIS))
    body.append(D.line((xp(q3), cy), (xp(hi), cy), AXIS))
    body.append(D.line((xp(lo), cy - 13), (xp(lo), cy + 13), AXIS))
    body.append(D.line((xp(hi), cy - 13), (xp(hi), cy + 13), AXIS))
    # 箱体
    bx, bw = xp(q1), xp(q3) - xp(q1)
    body.append('<rect x="%s" y="%s" width="%s" height="%s" fill="currentColor" fill-opacity="0.16" stroke="currentColor" stroke-width="2.2"/>' % (
        D.n(bx), D.n(cy - bh / 2), D.n(bw), D.n(bh)))
    # 中位数线
    body.append(D.line((xp(q2), cy - bh / 2), (xp(q2), cy + bh / 2), D.edge(2.6)))
    # 数值标注
    body.append(D.text(xp(lo), cy - 22, "min", size=11))
    body.append(D.text(xp(q1) + 2, cy - bh / 2 - 8, "Q1", size=11, anchor="start"))
    body.append(D.text(xp(q2), cy + 4, "中位数", size=11))
    body.append(D.text(xp(q3) - 2, cy - bh / 2 - 8, "Q3", size=11, anchor="end"))
    body.append(D.text(xp(hi), cy - 22, "max", size=11))
    head = D.text(138, 22, title, size=15) if title else ""
    return D.svg(276, 236, head + "".join(body))


def bar_truncated(values, labels, axis_start, ylabel=None, title=None):
    """从 axis_start（非 0）起画的柱形图——用于「统计图的误导」题。

    柱高与 (值 - axis_start) 成正比，这正是题干要读者看出来的效果。
    """
    assert len(values) == len(labels) and values
    top = max(values)
    span = top - axis_start
    if span <= 0:
        span = 1
    x0, y0, h = 56, 196, 132
    w = 168
    n = len(values)
    bw = 46
    gap = (w - bw * n) / (n + 1)
    ticks = [(axis_start, 0)]
    step = 1
    for cand in (10, 20, 25, 50, 5, 1):
        if span % cand == 0 and span / cand <= 5:
            step = cand
            break
    if step == 1:
        step = max(1, span // 5)
    v = axis_start + step
    while v <= top + 1e-9:
        ticks.append((v, (v - axis_start) / span))
        v += step
    xlabels = [(x0 + gap + bw / 2 + i * (bw + gap), lab) for i, lab in enumerate(labels)]
    body = [_axis_frame(x0, y0, w, h, ticks, ylabel=ylabel, xlabels=xlabels)]
    for i, hv in enumerate(values):
        bh = h * (hv - axis_start) / span
        bx = x0 + gap + i * (bw + gap)
        by = y0 - bh
        body.append('<rect x="%s" y="%s" width="%s" height="%s" fill="currentColor" fill-opacity="0.16" stroke="none"/>' % (
            D.n(bx), D.n(by), D.n(bw), D.n(bh)))
        body.append('<rect x="%s" y="%s" width="%s" height="%s" fill="none" stroke="currentColor" stroke-width="2.2"/>' % (
            D.n(bx), D.n(by), D.n(bw), D.n(bh)))
        body.append(D.text(bx + bw / 2, by - 7, str(hv), size=13))
    head = D.text(138, 22, title, size=15) if title else ""
    return D.svg(276, 244, head + "".join(body))


def sector_chart(parts, title=None):
    """扇形统计图。parts = [(label, percent), ...]，百分比之和应为 100。"""
    assert parts and abs(sum(p for _, p in parts) - 100) < 1e-6
    cx, cy, r = 138, 122, 72
    body = []
    ang = -90.0
    pal = ("0.26", "0.16", "0.09", "0.3")
    for i, (label, pct) in enumerate(parts):
        sweep = 360.0 * pct / 100.0
        a2 = ang + sweep
        r1 = math.radians(ang)
        r2 = math.radians(a2)
        x1, y1 = cx + r * math.cos(r1), cy + r * math.sin(r1)
        x2, y2 = cx + r * math.cos(r2), cy + r * math.sin(r2)
        large = 1 if sweep > 180 else 0
        d = "M%s,%s L%s,%s A%s,%s 0 %d 1 %s,%s Z" % (
            D.n(cx), D.n(cy), D.n(x1), D.n(y1), D.n(r), D.n(r), large, D.n(x2), D.n(y2))
        body.append('<path d="%s" fill="currentColor" fill-opacity="%s" stroke="currentColor" stroke-width="2.2"/>' % (
            d, pal[i % len(pal)]))
        # 标签放在扇形角平分线上
        mid = math.radians((ang + a2) / 2.0)
        lx = cx + r * 0.62 * math.cos(mid)
        ly = cy + r * 0.62 * math.sin(mid)
        body.append(D.text(lx, ly + 4, "%s %s%%" % (label, ("%g" % pct)), size=12))
        ang = a2
    head = D.text(138, 22, title, size=15) if title else ""
    return D.svg(276, 232, head + "".join(body))


def boxplot_iqr_only(q1, q3, title=None):
    """只有 Q1、Q3（题干没给 min/max/中位数）时，只画箱体与两端，不编造其余统计量。"""
    assert q1 < q3
    vmin = q1 - (q3 - q1) * 0.25
    vmax = q3 + (q3 - q1) * 0.25
    x0, x1 = 44, 232
    cy, bh = 108, 46

    def xp(v):
        return x0 + (x1 - x0) * (v - vmin) / (vmax - vmin)

    body = []
    body.append(D.line((x0, 176), (x1, 176), AXIS))
    body.append(D.line((x0, 176), (x0, 172), AXIS))
    bx, bw = xp(q1), xp(q3) - xp(q1)
    body.append('<rect x="%s" y="%s" width="%s" height="%s" fill="currentColor" fill-opacity="0.16" stroke="currentColor" stroke-width="2.2"/>' % (
        D.n(bx), D.n(cy - bh / 2), D.n(bw), D.n(bh)))
    body.append(D.text(bx, 196, "Q1", size=12))
    body.append(D.text(bx, 210, str(q1), size=12))
    body.append(D.text(bx + bw, 196, "Q3", size=12))
    body.append(D.text(bx + bw, 210, str(q3), size=12))
    head = D.text(138, 22, title, size=15) if title else ""
    return D.svg(276, 236, head + "".join(body))


def boxplot_pair(name_a, q1a, q3a, name_b, q1b, q3b, title=None):
    """两组箱线图并排对比（只画 Q1/Q3 箱体，题干未给中位数时）。"""
    assert q1a < q3a and q1b < q3b
    vals = [q1a, q3a, q1b, q3b]
    vmin = min(vals) - (max(vals) - min(vals)) * 0.2
    vmax = max(vals) + (max(vals) - min(vals)) * 0.2
    if vmax == vmin:
        vmax = vmin + 1
    x0, x1 = 44, 252
    bw = 34
    rows = [(name_a, q1a, q3a, 74), (name_b, q1b, q3b, 132)]

    def xp(v):
        return x0 + (x1 - x0) * (v - vmin) / (vmax - vmin)

    body = [D.line((x0, 186), (x1, 186), AXIS)]
    for name, q1, q3, cy in rows:
        body.append(D.line((x0, cy), (x1, cy), D.thin(1.4)))
        bx, w = xp(q1), xp(q3) - xp(q1)
        body.append('<rect x="%s" y="%s" width="%s" height="%s" fill="currentColor" fill-opacity="0.16" stroke="currentColor" stroke-width="2.2"/>' % (
            D.n(bx), D.n(cy - bw / 2), D.n(w), D.n(bw)))
        body.append(D.text(x0 - 8, cy + 5, name, size=13, anchor="end"))
        body.append(D.text(bx, cy - bw / 2 - 6, str(q1), size=12))
        body.append(D.text(bx + w, cy - bw / 2 - 6, str(q3), size=12))
    head = D.text(140, 22, title, size=15) if title else ""
    return D.svg(284, 212, head + "".join(body))


def pie_by_angles(angles_deg, labels):
    """按圆心角画扇形图（用于概率与统计综合题）。angles 之和应为 360。"""
    assert abs(sum(angles_deg) - 360) < 1e-6
    cx, cy, r = 138, 122, 72
    body = []
    ang = -90.0
    pal = ("0.26", "0.16", "0.09", "0.3")
    for i, (deg, lab) in enumerate(zip(angles_deg, labels)):
        a2 = ang + deg
        r1, r2 = math.radians(ang), math.radians(a2)
        x1, y1 = cx + r * math.cos(r1), cy + r * math.sin(r1)
        x2, y2 = cx + r * math.cos(r2), cy + r * math.sin(r2)
        large = 1 if deg > 180 else 0
        d = "M%s,%s L%s,%s A%s,%s 0 %d 1 %s,%s Z" % (
            D.n(cx), D.n(cy), D.n(x1), D.n(y1), D.n(r), D.n(r), large, D.n(x2), D.n(y2))
        body.append('<path d="%s" fill="currentColor" fill-opacity="%s" stroke="currentColor" stroke-width="2.2"/>' % (
            d, pal[i % len(pal)]))
        mid = math.radians((ang + a2) / 2.0)
        body.append(D.text(cx + r * 0.62 * math.cos(mid), cy + r * 0.62 * math.sin(mid) + 4,
                           "%s %s°" % (lab, ("%g" % deg)), size=12))
        ang = a2
    return D.svg(276, 232, "".join(body))
