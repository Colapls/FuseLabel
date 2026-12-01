#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
数据集质检（方案 §3.4 tools/，对应 §4.3 的质检规则）。

用法：
    python verify_dataset.py --dataset ./fgbg_dataset            # 快速体检
    python verify_dataset.py --dataset ./fgbg_dataset --deep     # 逐窗重算事件帧比对

检查项：
  1. 目录结构与 manifest.json 是否齐全；
  2. 每个窗的 npz / png / jpg 是否存在，编号是否连续；
  3. **事件帧无损**：由 npz 重算 (2,H,W) 事件帧，与写出的 16 位 PNG 逐像素比对；
  4. npz 的事件数、极性分布是否与 manifest 一致；
  5. 因果性：RGB 帧的曝光中心必须 ≥ 窗末时刻（不偷看未来）；
  6. **train/val 无序列级泄漏**（§3.4 防泄漏原则）；
  7. 空窗过滤：manifest 里不应出现事件数 < min_events 的窗。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import zlib
from typing import List, Tuple

import numpy as np

REQUIRED_DIRS = ("events", "rgb_frames", "ev_frames", "annotations",
                 "calibration", "tools")
REQUIRED_CAL = ("intrinsics_dvs.yaml", "intrinsics_rgb.yaml",
                "extrinsics_dvs_rgb.yaml", "time_offset.yaml")


def read_png_gray16(path: str) -> np.ndarray:
    """最小 16 位灰度 PNG 读取器（不依赖 PIL）。"""
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"{path} 不是 PNG")
    pos = 8
    idat = b""
    w = h = depth = 0
    ctype = 0
    while pos < len(data):
        ln = int.from_bytes(data[pos:pos + 4], "big")
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + ln]
        if tag == b"IHDR":
            w = int.from_bytes(body[0:4], "big")
            h = int.from_bytes(body[4:8], "big")
            depth = body[8]
            ctype = body[9]
        elif tag == b"IDAT":
            idat += body
        pos += 12 + ln
    if depth != 16 or ctype != 0:
        raise ValueError(f"{path} 不是 16 位灰度 PNG（depth={depth} color_type={ctype}）")
    raw = zlib.decompress(idat)
    stride = w * 2
    out = np.zeros((h, w), np.uint16)
    for i in range(h):
        row = raw[i * (stride + 1) + 1:(i + 1) * (stride + 1)]
        out[i] = np.frombuffer(row, dtype=">u2").astype(np.uint16)
    return out


def build_event_frame(x: np.ndarray, y: np.ndarray, p: np.ndarray,
                      width: int, height: int) -> Tuple[np.ndarray, np.ndarray]:
    idx = y.astype(np.int64) * width + x.astype(np.int64)
    on = np.bincount(idx[p > 0], minlength=width * height).reshape(height, width)
    off = np.bincount(idx[p <= 0], minlength=width * height).reshape(height, width)
    return off.astype(np.uint16), on.astype(np.uint16)


def main() -> int:
    # Windows 控制台默认 GBK，输出 µ/✓ 会 UnicodeEncodeError
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--deep", action="store_true", help="逐窗重算事件帧比对")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    root = os.path.abspath(args.dataset)
    problems: List[str] = []
    warnings: List[str] = []

    # ---- 1. 目录结构 ----
    for d in REQUIRED_DIRS:
        if not os.path.isdir(os.path.join(root, d)):
            problems.append(f"缺目录 {d}/")
    cal = os.path.join(root, "calibration")
    if os.path.isdir(cal):
        for f in REQUIRED_CAL:
            if not os.path.exists(os.path.join(cal, f)):
                problems.append(f"缺标定文件 calibration/{f}")

    mpath = os.path.join(root, "manifest.json")
    if not os.path.exists(mpath):
        problems.append("缺 manifest.json")
        print("\n".join(problems))
        return 1
    with open(mpath, encoding="utf-8") as f:
        manifest = json.load(f)

    seqs = manifest.get("sequences", {})
    min_events = manifest.get("min_events", 10)
    win = manifest.get("window_us", 50_000)
    print(f"数据集 {root}")
    print(f"序列数 {len(seqs)}，窗口 {win} µs，最少事件 {min_events}")

    # ---- 6. train/val 泄漏 ----
    splits = manifest.get("splits", {})
    tr, va = set(splits.get("train", [])), set(splits.get("val", []))
    overlap = tr & va
    if overlap:
        problems.append(f"train/val 序列重叠（泄漏）：{sorted(overlap)}")
    print(f"split: train {len(tr)} 序列, val {len(va)} 序列, 重叠 {len(overlap)}")

    total_valid = 0
    total_windows = 0
    total_skipped = 0

    for seq in sorted(seqs):
        man_path = os.path.join(root, "manifests", f"{seq}.json")
        if not os.path.exists(man_path):
            problems.append(f"{seq}: 缺 manifests/{seq}.json")
            continue
        with open(man_path, encoding="utf-8") as f:
            sm = json.load(f)
        frames = sm.get("frames", [])
        total_valid += len(frames)
        total_windows += sm.get("n_windows", 0)
        total_skipped += sm.get("n_skipped_windows", 0)

        sensor = sm.get("sensor", [1280, 720])
        w, h = int(sensor[0]), int(sensor[1])

        ids = [f["id"] for f in frames]
        if ids != list(range(len(ids))):
            problems.append(f"{seq}: 窗 id 不连续")

        for fr in frames:
            fid = f"{fr['id']:06d}"
            for key in ("events", "ev_frame", "rgb"):
                p = os.path.join(root, fr[key])
                if not os.path.exists(p):
                    problems.append(f"{seq}/{fid}: 缺文件 {fr[key]}")
            # ---- 7. 空窗过滤 ----
            if fr["n_events"] < min_events:
                problems.append(f"{seq}/{fid}: 事件数 {fr['n_events']} < {min_events}（空窗未过滤）")
            # ---- 5. 因果性 ----
            if fr["rgb_time_us"] < fr["window_end_us"]:
                problems.append(f"{seq}/{fid}: RGB 时刻 {fr['rgb_time_us']} 早于窗末 "
                                f"{fr['window_end_us']}（偷看未来）")

            if not args.deep:
                continue
            # ---- 3/4. 事件帧无损 + 计数一致 ----
            npz_path = os.path.join(root, fr["events"])
            png_path = os.path.join(root, fr["ev_frame"])
            if not (os.path.exists(npz_path) and os.path.exists(png_path)):
                continue
            z = np.load(npz_path)
            x, y, p = z["x"], z["y"], z["p"]
            if x.size != fr["n_events"]:
                problems.append(f"{seq}/{fid}: npz 事件数 {x.size} != manifest {fr['n_events']}")
            n_on = int((p > 0).sum())
            n_off = int((p <= 0).sum())
            if n_on != fr.get("n_on", n_on) or n_off != fr.get("n_off", n_off):
                problems.append(f"{seq}/{fid}: ON/OFF 计数与 manifest 不符")
            if not np.isin(p, (-1, 1)).all():
                problems.append(f"{seq}/{fid}: 极性不是 ±1")
            off, on = build_event_frame(x, y, p, w, h)
            back = read_png_gray16(png_path)
            if back.shape != (2 * h, w):
                problems.append(f"{seq}/{fid}: 事件帧尺寸 {back.shape} != {(2 * h, w)}")
                continue
            if not np.array_equal(back[:h], off):
                problems.append(f"{seq}/{fid}: 事件帧 OFF 通道与 npz 不一致（PNG 截断）")
            if not np.array_equal(back[h:], on):
                problems.append(f"{seq}/{fid}: 事件帧 ON 通道与 npz 不一致（PNG 截断）")

        # timestamps.txt
        tsp = os.path.join(root, "rgb_frames", seq, "timestamps.txt")
        if not os.path.exists(tsp):
            problems.append(f"{seq}: 缺 rgb_frames/{seq}/timestamps.txt")
        elif not args.deep:
            with open(tsp, encoding="utf-8") as f:
                lines = [ln for ln in f.read().splitlines() if ln and not ln.startswith("#")]
            if len(lines) != len(frames):
                problems.append(f"{seq}: timestamps.txt 有 {len(lines)} 行，"
                                f"但 manifest 有 {len(frames)} 窗")
        # annotations
        if not os.path.exists(os.path.join(root, "annotations", f"{seq}.json")):
            problems.append(f"{seq}: 缺 annotations/{seq}.json")

    print(f"窗：有效 {total_valid} / 总 {total_windows}，跳过空窗 {total_skipped} "
          f"（有效率 {total_valid / max(total_windows, 1):.1%}）")
    if total_valid and total_valid / max(total_windows, 1) < 0.5:
        warnings.append("有效窗占比 < 50%：近静止序列，§4.3 要求单独存档，不要扔")

    print()
    if warnings:
        print("⚠ 警告：")
        for w_ in warnings:
            print("   ", w_)
    if problems:
        print(f"✗ 发现 {len(problems)} 个问题：")
        for p_ in problems[:60]:
            print("   ", p_)
        if len(problems) > 60:
            print(f"    ...（另有 {len(problems) - 60} 条）")
        return 1
    print("✓ 质检通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
