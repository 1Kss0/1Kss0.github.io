"""PUBG 小地图测距 · 识别核心

只做图像处理：读一张截图，找出右下角小地图、量出 100m 网格的像素间距、
再找到你标在地图上的 pin，算出「人 → 落点」的米数与方位。

不接触游戏进程、不注入、不联网。
"""
import math
import numpy as np
from PIL import Image, ImageDraw

CELL_M = 100.0          # 小地图一格 = 100 米


# ---------------------------------------------------------------- 基础工具
def top_peaks(arr, n=12, min_gap=6):
    idx = np.argsort(arr)[::-1]
    out = []
    for i in idx:
        i = int(i)
        if all(abs(i - j) > min_gap for j in out):
            out.append(i)
        if len(out) >= n:
            break
    return out


def find_minimap(gray):
    """在右下角寻找小地图的方形边框，返回 (L, T, R, B) 或 None

    枚举「左+右」「上+下」两对边，要求宽≈高（正方形）+ 贴右下角，
    取「四条边梯度得分之和」最高的那个。比只取最强的一对稳健得多。
    """
    H, W = gray.shape
    x0, y0 = int(W * 0.45), int(H * 0.45)
    sub = gray[y0:H, x0:W]
    colS = np.abs(np.diff(sub, axis=1)).sum(axis=0)
    rowS = np.abs(np.diff(sub, axis=0)).sum(axis=1)

    cp = sorted(x0 + i for i in top_peaks(colS, 40, 5))
    rp = sorted(y0 + i for i in top_peaks(rowS, 40, 5))
    cval = {c: float(colS[c - x0]) for c in cp}
    rval = {r: float(rowS[r - y0]) for r in rp}

    vp = []
    for a in range(len(cp)):
        for b in range(a + 1, len(cp)):
            w = cp[b] - cp[a]
            if 0.12 * W < w < 0.45 * W:
                vp.append((cval[cp[a]] + cval[cp[b]], cp[a], cp[b], w))
    hp = []
    for a in range(len(rp)):
        for b in range(a + 1, len(rp)):
            h = rp[b] - rp[a]
            if 0.12 * H < h < 0.45 * H:
                hp.append((rval[rp[a]] + rval[rp[b]], rp[a], rp[b], h))

    mx, my = int(W * 0.06), int(H * 0.06)      # 小地图贴着右下角
    best = None
    for sv, L, R, w in vp:
        if R < W - mx:
            continue
        for sh, T, B, h in hp:
            if B < H - my:
                continue
            if abs(h - w) <= 0.03 * w:
                tot = sv + sh
                if best is None or tot > best[0]:
                    best = (tot, L, T, R, B)
    if best is None:
        return None
    return (best[1], best[2], best[3], best[4])


def grid_spacing(gray, box):
    """返回 (一格像素间距, 竖线, 横线)"""
    L, T, R, B = box
    x0, x1 = L + 3, R - 3
    y0, y1 = T + 3, B - 3
    inner = gray[y0:y1, x0:x1]
    if inner.shape[0] < 40 or inner.shape[1] < 40:
        return 0.0, [], []

    mid = inner[:, 2:-2]
    d = mid - (inner[:, :-4] + inner[:, 4:]) / 2
    colscore = np.median(d, axis=0)

    midr = inner[2:-2, :]
    dr = midr - (inner[:-4, :] + inner[4:, :]) / 2
    rowscore = np.median(dr, axis=1)

    def lines(score, offset, min_gap=25, ratio=0.40):
        s = score - np.median(score)
        peak = float(s.max())
        if peak <= 0.8:
            return []
        cand = [i for i in range(1, len(s) - 1)
                if s[i] > ratio * peak and s[i] >= s[i - 1] and s[i] >= s[i + 1]]
        out = []
        for i in cand:
            if all(abs(i - j) > min_gap for j in out):
                out.append(i)
        return sorted(offset + i for i in out)

    xs = lines(colscore, x0 + 2)
    ys = lines(rowscore, y0 + 2)

    diffs = []
    for arr in (xs, ys):
        for i in range(len(arr) - 1):
            dd = arr[i + 1] - arr[i]
            if 18 <= dd <= 400:
                diffs.append(dd)
    spacing = float(np.median(diffs)) if diffs else 0.0
    return spacing, xs, ys


def label_blobs(mask):
    """8 邻域连通域"""
    pts = set(zip(*np.nonzero(mask)))
    pts = {(int(y), int(x)) for y, x in pts}
    blobs = []
    while pts:
        seed = pts.pop()
        comp = [seed]
        stack = [seed]
        while stack:
            cy, cx = stack.pop()
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    if dy == 0 and dx == 0:
                        continue
                    q = (cy + dy, cx + dx)
                    if q in pts:
                        pts.discard(q)
                        comp.append(q)
                        stack.append(q)
        yy = [p[0] for p in comp]
        xx = [p[1] for p in comp]
        blobs.append({
            "y0": min(yy), "y1": max(yy), "x0": min(xx), "x1": max(xx),
            "area": len(comp),
            "cy": sum(yy) / len(comp), "cx": sum(xx) / len(comp),
            "comp": comp,
        })
    return blobs


def vivid_mask(rgb, box):
    """高饱和高亮像素：标记 pin 与玩家圆点都是鲜艳色，地形是低饱和的"""
    L, T, R, B = box
    r = rgb[:, :, 0]; g = rgb[:, :, 1]; b = rgb[:, :, 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    m = ((mx - mn) > 70) & (mx > 150)
    keep = np.zeros_like(m)
    keep[T:B, L:R] = m[T:B, L:R]
    return keep


# 队伍标记颜色：1 号黄、2 号橙、3 号蓝、4 号绿
SLOTS = (
    (1, "黄", 54.0),
    (2, "橙", 32.0),
    (3, "蓝", 210.0),
    (4, "绿", 128.0),
)
SLOT_TOL = 45.0          # 色相偏离超过这个度数就不算这四个队标色


def hue_of(r, g, b):
    """返回 0-360 的色相；灰色返回 None"""
    mx = max(r, g, b)
    mn = min(r, g, b)
    d = mx - mn
    if d <= 1e-6:
        return None
    if mx == r:
        h = ((g - b) / d) % 6.0
    elif mx == g:
        h = (b - r) / d + 2.0
    else:
        h = (r - g) / d + 4.0
    return (h * 60.0) % 360.0


def blob_hue(rgb, comp):
    """连通域内的中位色相（抗 JPEG 噪点）"""
    hs = []
    step = max(1, len(comp) // 600)
    for i in range(0, len(comp), step):
        y, x = comp[i]
        c = rgb[y, x]
        if max(c) - min(c) < 60:
            continue
        h = hue_of(float(c[0]), float(c[1]), float(c[2]))
        if h is None:
            continue
        hs.append(h - 360.0 if h > 330.0 else h)     # 红色回绕
    if not hs:
        return None
    hs.sort()
    return (hs[len(hs) // 2] + 360.0) % 360.0


def slot_of(h):
    """把色相归到队伍编号，返回 (编号, 中文色名) 或 (None, None)"""
    if h is None:
        return None, None
    best, bestd = None, 1e9
    for no, name, center in SLOTS:
        d = abs(((h - center + 180.0) % 360.0) - 180.0)
        if d < bestd:
            best, bestd = (no, name), d
    if bestd > SLOT_TOL:
        return None, None
    return best


def blob_shape(b):
    """按形状区分「标点 pin」和「队友圆点」。

    标点 = 水滴形，底下有尖尖；队友 = 圆形（中间常压着白色数字，所以看每行
    「最左到最右」的跨度，而不是像素个数，避免被数字挖空干扰）。
    返回 0-3 分，>=2 判为标点。
    """
    w = b["x1"] - b["x0"] + 1
    h = b["y1"] - b["y0"] + 1
    span = {}
    for (y, x) in b["comp"]:
        r = span.get(y)
        if r is None:
            span[y] = [x, x]
        else:
            if x < r[0]:
                r[0] = x
            if x > r[1]:
                r[1] = x
    ext = [(span[y][1] - span[y][0] + 1) if y in span else 0
           for y in range(b["y0"], b["y1"] + 1)]
    mx = max(ext) or 1
    hw = h / float(w)
    i78 = int((len(ext) - 1) * 0.78)
    i90 = int((len(ext) - 1) * 0.90)
    taper78 = ext[i78] / float(mx)
    taper90 = ext[i90] / float(mx)
    score = 0
    if hw >= 1.15:
        score += 1
    if taper78 <= 0.70:
        score += 1
    if taper90 <= 0.50:
        score += 1
    return {
        "hw": round(hw, 2), "taper78": round(taper78, 2),
        "taper90": round(taper90, 2),
        "score": score, "is_pin": score >= 2,
    }


def analyze(path, anchor="tip", cell_m=CELL_M, box=None):
    img = Image.open(path).convert("RGB")
    rgb = np.asarray(img).astype(np.float32)
    gray = rgb.mean(axis=2)

    res = {
        "ok": False, "file": str(path), "size": list(img.size),
        "box": None, "spacing": 0.0, "px_per_m": 0.0, "cells": 0.0,
        "pins": [], "chosen": None, "warnings": [], "box_source": None,
        "dots": 0,
    }

    found = find_minimap(gray)
    if found:
        res["box_source"] = "auto"
    elif box:
        found = tuple(int(v) for v in box)
        res["box_source"] = "config"
    if not found:
        res["warnings"].append("没找到小地图框（是不是按 M 开着大地图？关掉再截）")
        return res
    box = found
    res["box"] = list(box)
    L, T, R, B = box

    spacing, xs, ys = grid_spacing(gray, box)
    if spacing <= 0:
        res["warnings"].append("没检测到网格线，无法换算比例尺")
        return res
    res["spacing"] = round(spacing, 2)
    res["px_per_m"] = spacing / cell_m
    res["cells"] = round((R - L) / spacing, 2)
    res["grid_x"], res["grid_y"] = xs, ys
    res["view_m"] = round((R - L) / res["px_per_m"], 1)

    if not (2.5 <= res["cells"] <= 16):
        res["warnings"].append("网格数异常（%.1f 格），比例尺可能不准，可在设置里改「一格米数」" % res["cells"])
    if spacing < 12:
        res["warnings"].append("网格太密（%.0fpx），建议按 N 放大一级小地图" % spacing)

    cx, cy = (L + R) / 2.0, (T + B) / 2.0
    res["center"] = [round(cx, 1), round(cy, 1)]

    blobs = [b for b in label_blobs(vivid_mask(rgb, box)) if 120 <= b["area"] <= 4000]

    pins = []
    dots = []
    for b in blobs:
        w = b["x1"] - b["x0"] + 1
        h = b["y1"] - b["y0"] + 1
        if not (12 <= w <= 70 and 16 <= h <= 70):
            continue
        if math.hypot(b["cx"] - cx, b["cy"] - cy) < 22:   # 玩家自己的圆点
            continue
        tip_y = b["y1"]
        tip_x = float(np.mean([p[1] for p in b["comp"] if p[0] == tip_y]))
        hue = blob_hue(rgb, b["comp"])
        no, cname = slot_of(hue)
        shape = blob_shape(b)
        rec = {
            "area": b["area"], "w": w, "h": h,
            "cx": round(b["cx"], 1), "cy": round(b["cy"], 1),
            "tip": [round(tip_x, 1), float(tip_y)],
            "head": [round(b["cx"], 1), round(b["y0"] + h * 0.30, 1)],
            "d_center": round(math.hypot(b["cx"] - cx, b["cy"] - cy), 1),
            "hue": None if hue is None else round(hue, 1),
            "slot": no, "color": cname,
            "shape": shape,
        }
        if shape["is_pin"]:
            pins.append(rec)
        else:
            dots.append(rec)

    res["dots"] = len(dots)
    res["dot_list"] = dots

    for p in pins:
        ax, ay = (p["tip"] if anchor == "tip" else p["head"])
        dpx = math.hypot(ax - cx, ay - cy)
        p["dist_m"] = round(dpx / res["px_per_m"], 1)
        deg = math.degrees(math.atan2(ax - cx, -(ay - cy)))
        p["bearing"] = round((deg + 360) % 360, 1)

    pins.sort(key=lambda p: p["d_center"])
    res["pins"] = pins

    # 按 1/2/3/4 号颜色归类，同色多个取最近的一个
    slots = {}
    for p in pins:
        if p["slot"] is None:
            continue
        cur = slots.get(p["slot"])
        if cur is None or p["d_center"] < cur["d_center"]:
            slots[p["slot"]] = p
    res["slots"] = {str(k): v for k, v in slots.items()}

    if not pins:
        res["warnings"].append("小地图里没有标记 pin（目标可能在范围外，或还没标点）")
        return res

    res["chosen"] = pins[0]
    others = [p for p in pins if p["slot"] is None]
    if others:
        res["warnings"].append("有 %d 个标记不是 1–4 号队色" % len(others))
    if pins[0]["d_center"] > (R - L) * 0.44:
        res["warnings"].append("标记贴近小地图边缘，可能被裁切；按 N 缩小地图再截图更准")

    res["ok"] = True
    return res


def annotate(path, out, anchor="tip", cell_m=CELL_M):
    """画一张调试图，方便肉眼核对"""
    r = analyze(path, anchor, cell_m)
    img = Image.open(path).convert("RGB")
    d = ImageDraw.Draw(img)
    if r["box"]:
        L, T, R, B = r["box"]
        d.rectangle([L, T, R, B], outline=(0, 255, 128), width=3)
        if r["spacing"]:
            x = L + 4
            while x < R - 4:
                d.line([x, T + 2, x, B - 2], fill=(0, 200, 100), width=1)
                x += r["spacing"]
        cx, cy = r["center"]
        d.ellipse([cx - 6, cy - 6, cx + 6, cy + 6], outline=(0, 200, 255), width=2)
        for p in r["pins"]:
            tx, ty = p["tip"]
            d.line([cx, cy, tx, ty], fill=(255, 0, 0), width=2)
            d.ellipse([tx - 8, ty - 8, tx + 8, ty + 8], outline=(255, 0, 0), width=2)
            d.text((tx + 12, ty - 24), "%.0fm" % p["dist_m"], fill=(255, 60, 60))
    img.save(out)
    return r
