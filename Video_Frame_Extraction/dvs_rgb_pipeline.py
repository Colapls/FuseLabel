#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
DVS+RGB 融合相机数据拆帧管线 —— 技术方案 §3

    python dvs_rgb_pipeline.py diagnose --seq "./data"
    python dvs_rgb_pipeline.py extract  --seq "./data" --out ./fgbg_dataset
    python dvs_rgb_pipeline.py selftest

拆帧口径（方案 §3.2 / §3.3）：
  * 事件解析为四元组 (t, x, y, pol)；t 为 µs，**序列内从 0 起算**；
    坐标原点在左上、x 右 y 下；ON=+1 / OFF=-1；越界丢弃并计数。
  * 33 ms 窗口（默认，等效 30.3 fps，与评测侧 FRAME_WIN 33,333 µs 对齐）；
    窗内事件按极性分通道计数，积累为 (2, H, W) 事件帧（OFF 通道、ON 通道）。
  * **因果对齐**：取"窗末之后最近的一帧 RGB"配对，绝不偷看未来。
  * RGB 帧时间戳 = 曝光中心时刻（用 mp4 的 stts 真实 PTS，不用 n_frames/duration 估算）。
  * 空窗（< 10 事件）直接跳过。

时间轴对齐（§3.3）：Dvsense 的 EVT3 时间戳是**自由运行的 24 位 µs 计数器**
（每 16.777216 s 回绕），raw 头的 `dvs_start_timestamp` 是其绝对值。因此
    L = round((dvs_start_timestamp - t_first) / 2**24)
    t_abs = t_evt3 + L * 2**24
再以首事件为原点重定基（§3.2「序列内从 0 起算」），RGB 帧时刻按
    t_rgb = aps_start_timestamp + PTS + 时长/2 - origin
换算到同一时间轴。offset = t_rgb_start - t_ev_start 记入 calibration/time_offset.yaml。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
import time
import zlib
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

import numpy as np

from detect import (hexdump, load_json_fields, record_size_tests, verify_evt3,
                    verify_header)
from evtio import TIME_LOOP, Evt3Decoder, Events, iter_evt3_blocks
from rawio import (FrameSource, RawHeader, VideoInfo, mp4_info, parse_raw_header,
                   read_png_info, read_u16_words, write_png)

WINDOW_US = 50_000
MIN_EVENTS = 10

DATASET_DIRS = ("events", "rgb_frames", "ev_frames", "annotations",
                "calibration", "tools", "splits", "manifests")


# --------------------------------------------------------------------------- #
# 序列发现
# --------------------------------------------------------------------------- #
def find_raws(seq_path) -> List[str]:
    """找 .raw 文件。

    seq_path 可以是：
      * 单个 .raw 文件路径 -> [它]
      * 一个目录 -> 递归找目录下的所有 .raw
      * 以上两类的**列表** -> 合并去重（Web 端多选序列用）
    """
    paths = [seq_path] if isinstance(seq_path, str) else list(seq_path)
    out = []
    for p in paths:
        if os.path.isfile(p):
            out.append(p)
            continue
        for dirpath, _, names in os.walk(p):
            for n in sorted(names):
                if n.lower().endswith(".raw"):
                    out.append(os.path.join(dirpath, n))
    return sorted(set(out))


def sensor_size(header: RawHeader) -> Tuple[int, int]:
    """从 '% format EVT3; height = 720; width = 1280' 取传感器分辨率。"""
    fmt = header.fields.get("format", "")
    h = w = None
    for part in fmt.split(";"):
        part = part.strip()
        if part.startswith("height"):
            h = int(part.split("=")[1].strip())
        elif part.startswith("width"):
            w = int(part.split("=")[1].strip())
    if w and h:
        return w, h
    geo = header.fields.get("geometry", "")
    if "x" in geo:
        a, b = geo.split("x")
        return int(b), int(a)
    return 1280, 720


# --------------------------------------------------------------------------- #
# 时间轴对齐
# --------------------------------------------------------------------------- #
@dataclass
class TimeBase:
    """事件 ↔ RGB 的公共时间轴解析结果。"""

    dvs_start: Optional[int]      # raw 头：DVS 流的绝对起始（24 位计数器绝对值）
    aps_start: Optional[int]      # raw 头：APS 流的绝对起始
    loops: int                    # EVT3 24 位计数器已回绕的圈数
    origin_abs: int               # 事件时间轴原点（= 第一个事件的绝对时间）
    t_first_abs: int
    t_last_abs: int
    offset_us: int                # offset = t_rgb_start - t_ev_start（§3.3）
    residual_us: int              # 首事件 - dvs_start（诊断用，应为毫秒级）
    method: str

    def to_relative(self, t_evt3: np.ndarray) -> np.ndarray:
        """EVT3 原始时间戳 -> 序列内相对时间（首事件 = 0）。

        t_abs = t_evt3 + loops * TIME_LOOP；t_rel = t_abs - origin_abs
        """
        return t_evt3 + self.loops * TIME_LOOP - self.origin_abs

    def to_json(self) -> Dict:
        return {
            "dvs_start_timestamp": self.dvs_start,
            "aps_start_timestamp": self.aps_start,
            "evt3_timestamp_loops": self.loops,
            "event_origin_abs_us": self.origin_abs,
            "event_first_abs_us": self.t_first_abs,
            "event_last_abs_us": self.t_last_abs,
            "offset_us": self.offset_us,
            "first_event_minus_dvs_start_us": self.residual_us,
            "method": self.method,
        }


def resolve_timebase(header: RawHeader, ev_stats: Dict,
                      video: Optional[VideoInfo]) -> TimeBase:
    """求解事件与 RGB 的公共时间轴。

    EVT3 时间戳是自由运行的 24 位 µs 计数器（周期 2**24 µs = 16.777216 s），
    raw 头的 dvs_start_timestamp 是它的绝对值。解包：

        L      = round((dvs_start_timestamp - t_first) / 2**24)
        t_abs  = t_evt3 + L * 2**24
    """
    t_first = ev_stats.get("t_first_us")
    t_last = ev_stats.get("t_last_us")
    dvs_start = header.num("dvs_start_timestamp")
    aps_start = header.num("aps_start_timestamp")
    dvs_start = int(dvs_start) if dvs_start is not None else None
    aps_start = int(aps_start) if aps_start is not None else None

    if t_first is None:
        raise SystemExit("没有解出任何事件")

    if dvs_start is not None:
        loops = int(round((dvs_start - t_first) / TIME_LOOP))
        t_first_abs = t_first + loops * TIME_LOOP
        t_last_abs = t_last + loops * TIME_LOOP
        origin = t_first_abs
        residual = t_first_abs - dvs_start
        method = "evt3_24bit_counter_unwrap"
    elif aps_start is not None:
        # 没有 dvs_start：退化为"事件起点对齐视频起点"
        loops = 0
        t_first_abs = t_first
        t_last_abs = t_last
        origin = t_first_abs
        residual = 0
        method = "fallback_events_start_at_video_start"
    else:
        loops = 0
        t_first_abs = t_first
        t_last_abs = t_last
        origin = t_first_abs
        residual = 0
        method = "fallback_relative_only"

    # §3.3: offset = t_rgb_start - t_ev_start
    if aps_start is not None and dvs_start is not None:
        offset = aps_start - dvs_start
    else:
        offset = 0

    return TimeBase(dvs_start=dvs_start, aps_start=aps_start, loops=loops,
                    origin_abs=origin, t_first_abs=t_first_abs,
                    t_last_abs=t_last_abs, offset_us=offset,
                    residual_us=residual, method=method)


def rgb_frame_times(video: VideoInfo, tb: TimeBase) -> np.ndarray:
    """每帧曝光中心时刻（µs，换算到事件时间轴：事件首事件 = 0）。"""
    if not video.frame_pts_us:
        return np.zeros(0, np.int64)
    mid = np.asarray(video.frame_mid_us, dtype=np.int64)
    # aps_start 缺失时退化为"视频起点 == 事件原点"
    base = tb.aps_start if tb.aps_start is not None else tb.origin_abs
    return base + mid - tb.origin_abs


# --------------------------------------------------------------------------- #
# 事件解码 + 窗口切分（流式）
# --------------------------------------------------------------------------- #
def decode_sequence(raw_path: str, data_offset: int, width: int,
                    height: int) -> Tuple[Events, Dict]:
    """流式解码整个 raw，返回事件与统计（时间戳仍是 EVT3 原始值）。"""
    dec = Evt3Decoder(width, height)
    T: List[np.ndarray] = []
    X: List[np.ndarray] = []
    Y: List[np.ndarray] = []
    P: List[np.ndarray] = []
    for words in iter_evt3_blocks(raw_path, data_offset):
        ev = dec.process(words)
        if len(ev):
            T.append(ev.t_us)
            X.append(ev.x)
            Y.append(ev.y)
            P.append(ev.p)
    if T:
        t = np.concatenate(T)
        x = np.concatenate(X)
        y = np.concatenate(Y)
        p = np.concatenate(P)
    else:
        t = np.zeros(0, np.int64); x = np.zeros(0, np.uint16)
        y = np.zeros(0, np.uint16); p = np.zeros(0, np.int8)
    return Events(t, x, y, p, dec.stats), dec.stats


def iter_windows(t: np.ndarray, win_us: int) -> Iterator[Tuple[int, int, int]]:
    """按窗口长度切分（默认 33 ms；t 已重定基到 0 且单调不减），产出 (k, lo, hi)。"""
    if t.size == 0:
        return
    k = (t // win_us).astype(np.int64)
    edges = np.flatnonzero(np.diff(k)) + 1
    starts = np.concatenate(([0], edges))
    ends = np.concatenate((edges, [t.size]))
    for s, e in zip(starts, ends):
        yield int(k[s]), int(s), int(e)


def build_event_frame(x: np.ndarray, y: np.ndarray, p: np.ndarray,
                      width: int, height: int) -> Tuple[np.ndarray, np.ndarray]:
    """窗内事件按极性分通道计数 -> (off_map, on_map)，均为 (H, W)。"""
    idx = y.astype(np.int64) * width + x.astype(np.int64)
    on = np.bincount(idx[p > 0], minlength=width * height).reshape(height, width)
    off = np.bincount(idx[p <= 0], minlength=width * height).reshape(height, width)
    return off.astype(np.uint16), on.astype(np.uint16)


def stack_event_frame(off: np.ndarray, on: np.ndarray) -> np.ndarray:
    """(OFF, ON) 两通道拼成单张 16 位灰度 PNG：(2H, W)，上半 OFF、下半 ON。"""
    return np.concatenate([off, on], axis=0).astype(np.uint16)


# --------------------------------------------------------------------------- #
# 标定输出（§3.4 calibration/）
# --------------------------------------------------------------------------- #
def _yaml_dump(obj, indent: int = 0) -> str:
    sp = "  " * indent
    lines = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, dict):
                lines.append(f"{sp}{k}:")
                lines.append(_yaml_dump(v, indent + 1))
            elif isinstance(v, (list, tuple)):
                lines.append(f"{sp}{k}:")
                for row in v:
                    if isinstance(row, (list, tuple)):
                        lines.append(f"{sp}  - [{', '.join(str(x) for x in row)}]")
                    else:
                        lines.append(f"{sp}  - {row}")
            elif v is None:
                lines.append(f"{sp}{k}: null")
            elif isinstance(v, bool):
                lines.append(f"{sp}{k}: {str(v).lower()}")
            elif isinstance(v, float):
                lines.append(f"{sp}{k}: {v:.12g}")
            else:
                lines.append(f"{sp}{k}: {v}")
    return "\n".join(lines)


def _mat3(data: List[float], rows: int, cols: int) -> List[List[float]]:
    return [[float(data[r * cols + c]) for c in range(cols)] for r in range(rows)]


def _affine2(data: List[float], rows: int, cols: int) -> List[List[float]]:
    return [[float(data[r * cols + c]) for c in range(cols)] for r in range(rows)]


def write_calibration(out_dir: str, js: Dict, tb: TimeBase, seq: str) -> Dict:
    """按 §3.4 写出标定 yaml。

    * `calibration/<seq>/` 放该序列的完整 4 个 yaml（offset 每序列不同，不能互相覆盖）；
    * `calibration/` 根目录另放一份设备级标定（内参/外参/首序列 offset），
      与方案 §3.4 的目录树一致；根目录的 time_offset.yaml 之后会追加
      各序列的 offset 汇总。
    """
    cal_dir = os.path.join(out_dir, "calibration")
    seq_dir = os.path.join(cal_dir, seq)
    os.makedirs(seq_dir, exist_ok=True)

    dvs = js.get("0", {}) if isinstance(js, dict) else {}
    rgb = js.get("1", {}) if isinstance(js, dict) else {}

    # --- intrinsics_dvs.yaml ---
    cm = dvs.get("camera_matrix")
    dc = dvs.get("dist_coeffs")
    fs = dvs.get("frame_size", {})
    dvs_doc = {
        "camera": "dvs",
        "image_size": [int(fs.get("cols", 0)), int(fs.get("rows", 0))],
        "camera_matrix": _mat3(cm["data"], cm["rows"], cm["cols"]) if cm else None,
        "distortion_coefficients": (dc["data"] if dc else None),
        "distortion_model": "plumb_bob" if dc and dc.get("rows", 0) == 5 else None,
        "source": f"{seq}.json",
    }
    p = os.path.join(seq_dir, "intrinsics_dvs.yaml")
    with open(p, "w", encoding="utf-8") as f:
        f.write("# DVS 内参（来自厂商标定 json，方案 §3.4）\n")
        f.write(_yaml_dump(dvs_doc) + "\n")

    # --- intrinsics_rgb.yaml ---
    fs1 = rgb.get("frame_size", {})
    rgb_doc = {
        "camera": "rgb",
        "image_size": [int(fs1.get("cols", 0)), int(fs1.get("rows", 0))],
        "camera_matrix": None,   # 厂商 json 未提供 RGB 内参，待标定板补齐
        "distortion_coefficients": None,
        "note": "厂商标定 json 未提供 RGB 内参（intrinsics_rgb.yaml 待标定板补齐）",
        "source": f"{seq}.json",
    }
    p = os.path.join(seq_dir, "intrinsics_rgb.yaml")
    with open(p, "w", encoding="utf-8") as f:
        f.write("# RGB 内参（方案 §3.4）\n")
        f.write(_yaml_dump(rgb_doc) + "\n")

    # --- extrinsics_dvs_rgb.yaml ---
    aff = dvs.get("affine_matrix", {})
    key = next(iter(aff), None) if aff else None
    d2r = aff.get(key) if key else None
    aff1 = rgb.get("affine_matrix", {})
    key1 = next(iter(aff1), None) if aff1 else None
    r2d = aff1.get(key1) if key1 else None
    ext_doc = {
        "model": "affine_2d",
        "dvs_to_rgb": {
            "matrix": _affine2(d2r["data"], d2r["rows"], d2r["cols"]) if d2r else None,
            "note": "x_rgb = A · [x_dvs, y_dvs, 1]，A 来自厂商标定 json 的仿射项"
                    "（原样保存；这批相机的 DVS 事件图相对 RGB 是**左右镜像**的，"
                    "用的时候要改正，见 cvat_sync.py 的 mirror_affine_x）",
        },
        "rgb_to_dvs": {
            "matrix": _affine2(r2d["data"], r2d["rows"], r2d["cols"]) if r2d else None,
        },
        "dvs_image_size": [int(fs.get("cols", 0)), int(fs.get("rows", 0))],
        "rgb_image_size": [int(fs1.get("cols", 0)), int(fs1.get("rows", 0))],
        "source": f"{seq}.json",
    }
    p = os.path.join(seq_dir, "extrinsics_dvs_rgb.yaml")
    with open(p, "w", encoding="utf-8") as f:
        f.write("# DVS <-> RGB 外参（方案 §3.4）\n")
        f.write(_yaml_dump(ext_doc) + "\n")

    # --- time_offset.yaml ---
    to_doc = time_offset_doc(tb.to_json())
    p = os.path.join(seq_dir, "time_offset.yaml")
    with open(p, "w", encoding="utf-8") as f:
        f.write("# 事件 / RGB 时间轴偏移（方案 §3.4）\n")
        f.write(_yaml_dump(to_doc) + "\n")

    # 设备级标定写一份到根目录（仅首个序列，之后不覆盖）
    for name in ("intrinsics_dvs.yaml", "intrinsics_rgb.yaml", "extrinsics_dvs_rgb.yaml"):
        dst = os.path.join(cal_dir, name)
        if not os.path.exists(dst):
            shutil.copyfile(os.path.join(seq_dir, name), dst)
    return to_doc


def time_offset_doc(tb: Dict) -> Dict:
    """由 TimeBase（或其 to_json 结果）生成 time_offset.yaml 的内容。"""
    return {
        "offset_us": tb["offset_us"],
        "definition": "offset = t_rgb_start - t_ev_start（方案 §3.3）",
        "dvs_start_timestamp": tb["dvs_start_timestamp"],
        "aps_start_timestamp": tb["aps_start_timestamp"],
        "evt3_timestamp_wrap_us": TIME_LOOP,
        "evt3_timestamp_loops": tb["evt3_timestamp_loops"],
        "event_origin_abs_us": tb["event_origin_abs_us"],
        "first_event_minus_dvs_start_us": tb["first_event_minus_dvs_start_us"],
        "method": tb["method"],
    }


# --------------------------------------------------------------------------- #
# diagnose（§3.1）
# --------------------------------------------------------------------------- #
def cmd_diagnose(args) -> None:
    raws = find_raws(args.seq)
    if args.limit:
        raws = raws[:args.limit]
    if not raws:
        raise SystemExit(f"没找到 .raw：{' '.join(args.seq)}")

    for raw_path in raws:
        seq = os.path.splitext(os.path.basename(raw_path))[0]
        base = os.path.splitext(raw_path)[0]
        json_path = base + ".json"
        mp4_path = base + ".mp4"
        header = parse_raw_header(raw_path)
        width, height = sensor_size(header)

        print("=" * 78)
        print(f"序列 {seq}")
        print("\n--- [1] raw 前 128 字节十六进制 ---")
        print(hexdump(raw_path, 128))

        print("\n--- [2] 候选记录长度的整除测试 ---")
        for t in record_size_tests(os.path.getsize(raw_path), header.data_offset):
            flag = "✓整除" if t["divides"] else "✗有余数"
            print(f"    {t['record_bytes']:>2} 字节/记录 : {flag}  "
                  f"数据区 {t['data_bytes']} 字节, 余 {t['remainder']}, "
                  f"记录数 {t['n_records']}")

        print("\n--- [3] json 全部字段 ---")
        js = load_json_fields(json_path)
        if js:
            print(json.dumps(js, ensure_ascii=False, indent=1))
        else:
            print(f"    （没有 {json_path}）")

        print("\n--- [4] mp4 的 fps / 帧数 / 分辨率 ---")
        video = mp4_info(mp4_path) if os.path.exists(mp4_path) else None
        if video:
            print(f"    分辨率 {video.width}x{video.height}, "
                  f"fps={video.fps:.4f} (由 stts 平均帧间隔推出), "
                  f"帧数={video.n_frames}, 时长={video.duration_s:.6f}s, "
                  f"timescale={video.timescale}")
            print(f"    首 5 帧 PTS(µs)={video.frame_pts_us[:5]}, "
                  f"曝光中心={video.frame_mid_us[:5]}")
        else:
            print("    （没有 mp4）")

        print("\n--- [5] EVT3 格式校验 ---")
        print(f"    头自述: {verify_header(header.fields)}")
        sample = read_u16_words(raw_path, header.data_offset, max_words=2_000_000)
        ok, rep = verify_evt3(sample, width, height)
        for k, v in rep.items():
            print(f"    {k}: {v}")

        print("\n--- [6] 时间轴对齐 ---")
        dec = Evt3Decoder(width, height)
        first = last = None
        n_ev = 0
        for words in iter_evt3_blocks(raw_path, header.data_offset):
            ev = dec.process(words)
            if len(ev):
                if first is None:
                    first = int(ev.t_us[0])
                last = int(ev.t_us[-1])
                n_ev += len(ev)
        stats = {"t_first_us": first, "t_last_us": last, "n_events": n_ev}
        tb = resolve_timebase(header, stats, video)
        print(f"    {json.dumps(tb.to_json(), ensure_ascii=False)}")
        if tb.residual_us is not None:
            ok_res = -5000 <= tb.residual_us <= 50_000
            print(f"    首事件 - dvs_start = {tb.residual_us} µs "
                  f"({'✓ 合理' if ok_res else '✗ 异常'})")
        print()


# --------------------------------------------------------------------------- #
# extract
# --------------------------------------------------------------------------- #
def cmd_extract(args) -> None:
    raws = find_raws(args.seq)
    if args.limit:
        raws = raws[:args.limit]
    if not raws:
        raise SystemExit(f"没找到 .raw：{' '.join(args.seq)}")

    out = os.path.abspath(args.out)
    dirs = {k: os.path.join(out, k) for k in DATASET_DIRS}
    for d in dirs.values():
        os.makedirs(d, exist_ok=True)

    # 先按时间排序列，给 train/val 做**连续块**划分（相邻序列同场景，防泄漏）
    metas = []
    for raw_path in raws:
        header = parse_raw_header(raw_path)
        aps = header.num("aps_start_timestamp")
        metas.append((int(aps) if aps is not None else 0, raw_path))
    metas.sort()
    ordered = [m[1] for m in metas]
    split_map, excluded = assign_splits(
        [os.path.splitext(os.path.basename(p))[0] for p in ordered],
        args.val_ratio, args.guard)

    summary = {
        "dataset": "fgbg_dataset",
        "spec": "DVS+RGB 融合相机数据拆帧与前后景分离技术方案 §3",
        "window_us": args.window_ms * 1000,
        "min_events": args.min_events,
        "polarity": {"ON": 1, "OFF": -1},
        "timestamp_unit": "us",
        "timestamp_origin": "sequence-local (first event = 0)",
        "event_frame": {"layout": "OFF/ON 纵向堆叠的 16 位灰度 PNG", "shape": "(2,H,W)",
                        "png_size": "(2H,W)"},
        "sync": "causal: 取窗末之后最近的一帧 RGB",
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "sequences": {},
        "failed": {},
        "splits": {"train": [], "val": [], "excluded": []},
    }

    t0 = time.time()
    for i, raw_path in enumerate(ordered, 1):
        seq = os.path.splitext(os.path.basename(raw_path))[0]
        print(f"[{i}/{len(ordered)}] {seq}", flush=True)
        info = load_done(dirs, seq, args)
        reused = info is not None
        if info is None:
            try:
                info = process_sequence(raw_path, seq, out, dirs, args)
            except SystemExit as e:
                # 单个序列解不出（如空 raw）不该带崩整批拆帧
                info = {"n_windows": 0, "n_valid_windows": 0,
                        "n_skipped_windows": 0, "n_events": 0, "error": str(e)}
        if info.get("error"):
            # 解不出事件的序列（如空 raw）不进 sequences（那里每条都要有
            # manifests/<seq>.json），单独记在 failed 里
            summary["failed"][seq] = info["error"]
            print(f"    跳过：{info['error']}", flush=True)
            continue
        info["split"] = split_map.get(seq, "train")
        summary["sequences"][seq] = info
        summary["splits"][info["split"]].append(seq)
        print(f"    有效窗 {info['n_valid_windows']} / 总窗 {info['n_windows']}，"
              f"事件 {info['n_events']}，跳过空窗 {info['n_skipped_windows']}"
              + ("（复用已有结果）" if reused else ""), flush=True)

    summary["elapsed_s"] = round(time.time() - t0, 2)

    # 根目录 time_offset.yaml：设备级代表值 + 各序列 offset 汇总（每序列不同，不能覆盖）
    offsets = {seq: info["timebase"] for seq, info in summary["sequences"].items()
               if info.get("timebase")}
    if offsets:
        first_seq = next(iter(offsets))
        doc = time_offset_doc(offsets[first_seq])
        doc["per_sequence"] = {
            s: {"offset_us": v["offset_us"],
                "dvs_start_timestamp": v["dvs_start_timestamp"],
                "aps_start_timestamp": v["aps_start_timestamp"],
                "evt3_timestamp_loops": v["evt3_timestamp_loops"],
                "first_event_minus_dvs_start_us": v["first_event_minus_dvs_start_us"]}
            for s, v in offsets.items()
        }
        p = os.path.join(dirs["calibration"], "time_offset.yaml")
        with open(p, "w", encoding="utf-8") as f:
            f.write("# 事件 / RGB 时间轴偏移（方案 §3.4）\n")
            f.write(_yaml_dump(doc) + "\n")

    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    for name in ("train", "val", "excluded"):
        seqs = summary["splits"][name]
        with open(os.path.join(dirs["splits"], f"{name}.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(seqs) + ("\n" if seqs else ""))

    shutil.copyfile(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "verify_dataset.py"),
                    os.path.join(dirs["tools"], "verify_dataset.py"))
    print(f"完成，用时 {time.time() - t0:.1f}s -> {out}")


def load_done(dirs: Dict[str, str], seq: str, args) -> Optional[Dict]:
    """已抽完且参数一致的序列直接复用结果，不重算（断点续跑）。

    manifests/<seq>.json 是序列处理完才写的，存在即代表该序列完整落盘。
    参数（窗口长度 / 最少事件数）变了就必须重算，否则口径会混。
    """
    p = os.path.join(dirs["manifests"], f"{seq}.json")
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf8") as f:
            m = json.load(f)
    except Exception:
        return None
    if (m.get("window_us") != args.window_ms * 1000
            or m.get("min_events") != args.min_events
            or not m.get("n_windows")):
        return None
    return {
        "n_windows": m["n_windows"], "n_valid_windows": m["n_valid_windows"],
        "n_skipped_windows": m["n_skipped_windows"],
        "n_events": m.get("n_events_total", 0),
        "sensor": m.get("sensor"), "rgb_resolution": m.get("rgb_resolution"),
        "fps": m.get("fps"), "n_video_frames": m.get("n_video_frames"),
        "timebase": m["timebase"], "time_offset_us": m["timebase"].get("offset_us"),
        "frames": m.get("frames", []), "reused": True,
    }


def assign_splits(seqs: List[str], val_ratio: float,
                  guard: int = 1) -> Tuple[Dict[str, str], List[str]]:
    """按**序列**划分 train/val（§3.4 防泄漏原则）。

    本数据集相邻序列往往只隔几十秒，多为同一场景的连续拍摄，因此：
      1. 先按时间排序，把序列切成**连续块**（块内不拆开）；
      2. 整块划入 val；
      3. 与 val 块在时间上紧邻的序列进入 holdout（excluded），不进 train/val，
         避免"同一个场景横跨两个集合"造成的指标虚高。
    """
    n = len(seqs)
    out: Dict[str, str] = {}
    excluded: List[str] = []
    if n == 0:
        return out, excluded
    if n == 1 or val_ratio <= 0:
        return {s: "train" for s in seqs}, excluded

    block = max(1, int(round(n * val_ratio)))
    n_blocks = int(math.ceil(n / block))
    stride = max(2, int(round(1.0 / max(val_ratio, 1e-6))))
    val_blocks = {i for i in range(n_blocks) if i % stride == stride - 1}
    if not val_blocks:
        val_blocks = {n_blocks - 1}

    block_of = [i // block for i in range(n)]
    val_idx = {i for i in range(n) if block_of[i] in val_blocks}
    # 保护带：val 块前后各 guard 个序列
    guard_idx = set()
    for i in val_idx:
        for k in range(1, guard + 1):
            if i - k >= 0 and i - k not in val_idx:
                guard_idx.add(i - k)
            if i + k < n and i + k not in val_idx:
                guard_idx.add(i + k)

    for i, s in enumerate(seqs):
        if i in val_idx:
            out[s] = "val"
        elif i in guard_idx:
            out[s] = "excluded"
            excluded.append(s)
        else:
            out[s] = "train"
    if not any(v == "val" for v in out.values()):
        out[seqs[-1]] = "val"
    return out, excluded


def process_sequence(raw_path: str, seq: str, out: str, dirs: Dict[str, str],
                     args) -> Dict:
    header = parse_raw_header(raw_path)
    width, height = sensor_size(header)
    base = os.path.splitext(raw_path)[0]
    mp4_path = base + ".mp4"
    json_path = base + ".json"
    if not os.path.exists(mp4_path):
        return {"n_windows": 0, "n_valid_windows": 0, "n_skipped_windows": 0,
                "n_events": 0, "error": "缺少同名 mp4"}

    video = mp4_info(mp4_path)
    win = args.window_ms * 1000

    # ---- 解码 + 求时间轴 ----
    ev, stats = decode_sequence(raw_path, header.data_offset, width, height)
    tb = resolve_timebase(header, stats, video)
    # 重定基到 0（§3.2「序列内从 0 起算」）
    ev.t_us = tb.to_relative(ev.t_us)
    if len(ev) == 0:
        return {"n_windows": 0, "n_valid_windows": 0, "n_skipped_windows": 0,
                "n_events": 0, "error": "没有解码出事件"}

    t = ev.t_us                      # 序列内从 0 起算，且单调不减
    x, y, p = ev.x, ev.y, ev.p

    # ---- 切窗 ----
    windows = list(iter_windows(t, win))
    n_win = len(windows)

    # ---- RGB 帧时刻（曝光中心） ----
    frame_times = rgb_frame_times(video, tb)
    n_frames = int(video.n_frames)
    if n_frames == 0:
        return {"n_windows": n_win, "n_valid_windows": 0, "n_skipped_windows": n_win,
                "n_events": int(t.size), "error": "mp4 里没有可用的帧"}

    # 因果配对：窗末之后最近的一帧
    win_ends = np.array([(k + 1) * win for k, _, _ in windows], dtype=np.int64)
    want = np.searchsorted(frame_times, win_ends, side="left")

    # ---- 输出目录 ----
    ev_dir = os.path.join(dirs["events"], seq)
    rgb_dir = os.path.join(dirs["rgb_frames"], seq)
    evf_dir = os.path.join(dirs["ev_frames"], seq)
    for d in (ev_dir, rgb_dir, evf_dir):
        os.makedirs(d, exist_ok=True)

    # ---- 逐窗产出 ----
    manifest_frames = []
    annot_frames = []
    ts_lines = []
    n_valid = 0
    n_skipped = 0
    wid = 0
    cur_frame_idx = -1
    cur_frame = None
    fs = FrameSource(mp4_path, video)
    try:
        frame_iter = fs.frames(range(n_frames))
        for (k, lo, hi), fi in zip(windows, want):
            fi = int(fi)
            n_ev = hi - lo
            if n_ev < args.min_events:
                n_skipped += 1
                continue
            if fi < 0 or fi >= n_frames:
                n_skipped += 1
                continue
            # 取 RGB 帧（帧号递增，单次顺序读）
            while cur_frame_idx < fi:
                nxt = next(frame_iter, None)
                if nxt is None:
                    break
                cur_frame_idx, cur_frame = nxt
            if cur_frame_idx != fi or cur_frame is None:
                n_skipped += 1
                continue

            t0w = k * win
            t1w = t0w + win
            sl = slice(lo, hi)
            off, on = build_event_frame(x[sl], y[sl], p[sl], width, height)
            fid = f"{wid:06d}"

            # RGB 帧
            rgb_path = os.path.join(rgb_dir, fid + "_rgb.jpg")
            save_rgb(rgb_path, cur_frame)
            # 事件帧 PNG：(2H, W) 16 位灰度，上半 OFF、下半 ON
            ev_png = os.path.join(evf_dir, fid + "_evframe.png")
            write_png(ev_png, stack_event_frame(off, on))
            # 原始事件 npz
            npz_path = os.path.join(ev_dir, fid + ".npz")
            np.savez_compressed(
                npz_path,
                t=t[sl].astype(np.int64),                 # 序列内绝对时刻（µs，从 0 起算）
                t_rel=(t[sl] - t0w).astype(np.int64),     # 相对窗起点（µs）
                x=x[sl].astype(np.uint16), y=y[sl].astype(np.uint16),
                p=p[sl].astype(np.int8))                  # ON=+1 / OFF=-1

            rgb_time = int(frame_times[fi])
            manifest_frames.append({
                "id": wid, "window_start_us": int(t0w), "window_end_us": int(t1w),
                "n_events": int(n_ev), "n_on": int((p[sl] > 0).sum()),
                "n_off": int((p[sl] <= 0).sum()),
                "rgb_frame_index": fi, "rgb_time_us": rgb_time,
                "sync_gap_us": rgb_time - int(t1w),
                "rgb": os.path.relpath(rgb_path, out).replace("\\", "/"),
                "ev_frame": os.path.relpath(ev_png, out).replace("\\", "/"),
                "events": os.path.relpath(npz_path, out).replace("\\", "/"),
            })
            annot_frames.append({
                "frame_id": f"{seq}_{wid:06d}",
                "timestamp_us": int(t0w),
                "integration_time_us": int(win),
                "n_events": int(n_ev),
                "annotations": [],
            })
            ts_lines.append(f"{fid}\t{fi}\t{rgb_time}\t{int(t0w)}\t{int(t1w)}\t{n_ev}")
            n_valid += 1
            wid += 1
            # 窗级进度（一段要几分钟，没有进度条会以为卡住了）
            if n_valid % 20 == 0 or n_valid == n_win:
                print(f"[窗 {n_valid}/{n_win}] {seq}", flush=True)
    finally:
        fs.close()

    # ---- 落盘 manifest / annotation / timestamps ----
    manifest = {
        "sequence_id": seq,
        "raw": os.path.basename(raw_path),
        "mp4": os.path.basename(mp4_path),
        "sensor": [width, height],
        "rgb_resolution": [video.width, video.height],
        "window_us": win, "min_events": args.min_events,
        "fps": video.fps, "n_video_frames": n_frames,
        "video_duration_us": int(video.duration_s * 1e6),
        "timebase": tb.to_json(),
        "n_events_total": int(t.size),
        "n_windows": n_win, "n_valid_windows": n_valid,
        "n_skipped_windows": n_skipped,
        "frames": manifest_frames,
    }
    with open(os.path.join(dirs["manifests"], f"{seq}.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    with open(os.path.join(dirs["annotations"], f"{seq}.json"), "w", encoding="utf-8") as f:
        json.dump({"sequence_id": seq, "frames": annot_frames}, f,
                  ensure_ascii=False, indent=2)
    with open(os.path.join(rgb_dir, "timestamps.txt"), "w", encoding="utf-8") as f:
        f.write("# id\trgb_frame_index\trgb_time_us\twindow_start_us\twindow_end_us\tn_events\n")
        f.write("\n".join(ts_lines) + ("\n" if ts_lines else ""))

    # ---- 标定 ----
    js = load_json_fields(json_path)
    write_calibration(out, js, tb, seq)

    # 越界事件计数告警（方案 §3.2：越界记录直接丢弃并计数告警）
    dropped = int(stats.get("n_dropped_out_of_range", 0))
    if dropped:
        print(f"    ⚠ 越界事件已丢弃 {dropped} 条（x/y 超出 {width}x{height}）",
              flush=True)

    return {
        "n_windows": n_win, "n_valid_windows": n_valid,
        "n_skipped_windows": n_skipped, "n_events": int(t.size),
        "n_dropped_out_of_range": dropped,
        "sensor": [width, height], "rgb_resolution": [video.width, video.height],
        "fps": video.fps, "n_video_frames": n_frames,
        "timebase": tb.to_json(),
        "time_offset_us": tb.offset_us,
        # 每窗时间戳与事件数也并入总览 manifest（方案 §3.3：供同步质量审计）
        "frames": manifest_frames,
    }


def imread_unicode(path, flags=None):
    """读图（**认非 ASCII 路径**）。

    Windows 上 `cv2.imread` 走的是 ANSI 文件名 API，中文目录（如 `./output`）
    一律读不到，必须走 `np.fromfile` + `cv2.imdecode`。
    """
    import cv2
    try:
        buf = np.fromfile(str(path), dtype=np.uint8)
    except OSError:
        return None
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, cv2.IMREAD_COLOR if flags is None else flags)


def imwrite_unicode(path, img, params=None) -> bool:
    """写图（**认非 ASCII 路径**）。同理，`cv2.imwrite` 在中文目录下必失败。"""
    import cv2
    ext = os.path.splitext(str(path))[1] or ".png"
    ok, buf = cv2.imencode(ext, img, params or [])
    if not ok:
        return False
    with open(str(path), "wb") as f:
        f.write(buf.tobytes())
    return True


def save_rgb(path: str, rgb: np.ndarray) -> None:
    """写 RGB jpg（方案 §3.3 要求 {id:06d}_rgb.jpg）。"""
    import cv2
    ok = imwrite_unicode(path, cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR),
                          [int(cv2.IMWRITE_JPEG_QUALITY), 95])
    if not ok:
        raise RuntimeError(f"写 jpg 失败：{path}")


# --------------------------------------------------------------------------- #
# selftest
# --------------------------------------------------------------------------- #
def _encode_evt3(events: Sequence[Tuple[int, int, int, int]]) -> bytes:
    """把 (t_us, x, y, pol) 序列编成 EVT 3.0 16 位字流（仅测试用）。"""
    words: List[int] = []
    cur_hi = -1
    cur_lo = -1
    for (t, x, y, pol) in events:
        hi = t >> 12
        lo = t & 0x0FFF
        if hi != cur_hi:
            words.append(0x8000 | (hi & 0x0FFF))
            cur_hi = hi
        if lo != cur_lo:
            words.append(0x6000 | (lo & 0x0FFF))
            cur_lo = lo
        words.append((y & 0x07FF) | 0x0000)
        words.append((x & 0x07FF) | ((1 if pol > 0 else 0) << 11) | 0x2000)
    return np.array(words, dtype="<u2").tobytes()


def _read_png_gray16(path: str) -> np.ndarray:
    """最小 16 位灰度 PNG 读取器（只用于自检，验证写出无截断）。"""
    with open(path, "rb") as f:
        data = f.read()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    idat = b""
    w = h = depth = 0
    while pos < len(data):
        ln = int.from_bytes(data[pos:pos + 4], "big")
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + ln]
        if tag == b"IHDR":
            w = int.from_bytes(body[0:4], "big")
            h = int.from_bytes(body[4:8], "big")
            depth = body[8]
        elif tag == b"IDAT":
            idat += body
        pos += 12 + ln
    raw = zlib.decompress(idat)
    stride = w * 2
    out = np.zeros((h, w), np.uint16)
    for i in range(h):
        row = raw[i * (stride + 1) + 1:(i + 1) * (stride + 1)]
        out[i] = np.frombuffer(row, dtype=">u2").astype(np.uint16)
    assert depth == 16
    return out


def cmd_selftest(_args) -> None:
    """造一个已知内容的 EVT3 raw，端到端检查解码、切窗、事件帧与 PNG 无损。"""
    import tempfile

    tmp = tempfile.mkdtemp(prefix="evt_selftest_")
    raw = os.path.join(tmp, "synthetic.raw")

    w, h = 1280, 720
    truth: List[Tuple[int, int, int, int]] = []
    for i in range(5000):
        t = 1_000_000 + i * 997          # µs
        x = (i * 7) % w
        y = (i * 13) % h
        pol = 1 if (i % 3) else -1
        truth.append((t, x, y, pol))
    with open(raw, "wb") as f:
        f.write(b"% evt 3.0\n% format EVT3; height = 720; width = 1280\n"
                b"% dvs_start_timestamp 1000000\n% aps_start_timestamp 900000\n% end\n")
        f.write(_encode_evt3(truth))

    header = parse_raw_header(raw)
    assert header.data_offset > 0 and "format" in header.fields
    sw, sh = sensor_size(header)
    assert (sw, sh) == (w, h)

    words = read_u16_words(raw, header.data_offset)
    ok, rep = verify_evt3(words, sw, sh)
    assert ok, f"EVT3 校验没过：{rep}"

    dec = Evt3Decoder(sw, sh)
    got = []
    for blk in iter_evt3_blocks(raw, header.data_offset):
        ev = dec.process(blk)
        if len(ev):
            got.append(ev)
    t = np.concatenate([g.t_us for g in got])
    x = np.concatenate([g.x for g in got])
    y = np.concatenate([g.y for g in got])
    p = np.concatenate([g.p for g in got])
    assert t.size == len(truth), f"事件数不对：{t.size} != {len(truth)}"
    for k in (0, 1, 2500, 4999):
        et, ex, ey, ep = truth[k]
        assert int(t[k]) == et, f"时间戳不对 @{k}: {t[k]} != {et}"
        assert int(x[k]) == ex and int(y[k]) == ey, f"坐标不对 @{k}"
        assert int(p[k]) == ep, f"极性不对 @{k}"

    # 切窗 + (2,H,W) 事件帧
    win = WINDOW_US
    origin = int(t[0])
    k0 = (int(t[100]) - origin) // win
    t0w = origin + k0 * win
    sel = (t >= t0w) & (t < t0w + win)
    off, on = build_event_frame(x[sel], y[sel], p[sel], w, h)
    assert off.shape == on.shape == (h, w)
    assert off.sum() + on.sum() == int(sel.sum()), "ON/OFF 计数与事件数对不上"

    # PNG 无损（16 位灰度，(2H, W)）
    png = os.path.join(tmp, "evframe.png")
    stacked = stack_event_frame(off, on)
    write_png(png, stacked)
    back = _read_png_gray16(png)
    assert back.shape == (2 * h, w), f"PNG 尺寸不对：{back.shape}"
    assert np.array_equal(back[:h], off), "OFF 通道被截断"
    assert np.array_equal(back[h:], on), "ON 通道被截断"
    info = read_png_info(png)
    assert info["bit_depth"] == 16 and info["color_type"] == 0, info

    # 16 位真彩色必须被拒绝（PNG 生态读不回）
    try:
        write_png(os.path.join(tmp, "bad.png"),
                  np.zeros((4, 4, 3), np.uint16))
        raise AssertionError("16 位真彩色应当报错")
    except ValueError:
        pass

    # **中文路径**必须能写能读（Windows 上 cv2.imwrite/imread 认不了 ANSI 文件名，
    # 输出目录带中文时原来直接「写 jpg 失败」）
    cn_dir = os.path.join(tmp, "中文目录")
    os.makedirs(cn_dir, exist_ok=True)
    cn_jpg = os.path.join(cn_dir, "帧.jpg")
    save_rgb(cn_jpg, np.zeros((8, 12, 3), np.uint8))
    assert os.path.isfile(cn_jpg), f"中文路径写 jpg 失败：{cn_jpg}"
    back_img = imread_unicode(cn_jpg)
    assert back_img is not None and back_img.shape[:2] == (8, 12), "中文路径读不回来"

    print("selftest OK：EVT3 解码 / 切窗 / (2,H,W) 事件帧 / 16 位 PNG 无损 / 中文路径 全部通过")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: Optional[List[str]] = None) -> None:
    # Windows 控制台默认 GBK，输出 ✓/⚠ 会 UnicodeEncodeError
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="DVS+RGB 拆帧管线")
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("diagnose", help="诊断 raw 格式 / mp4 信息 / 时间轴对齐（§3.1）")
    d.add_argument("--seq", required=True, nargs="+",
                   help="数据目录或 .raw 文件（可多选）")
    d.add_argument("--limit", type=int, default=0, help="只处理前 N 个序列")

    e = sub.add_parser("extract", help="拆帧落盘")
    e.add_argument("--seq", required=True, nargs="+",
                   help="数据目录或 .raw 文件（可多选，Web 端按序列多选用）")
    e.add_argument("--out", required=True, help="输出根目录")
    e.add_argument("--window-ms", type=int, default=33)
    e.add_argument("--min-events", type=int, default=MIN_EVENTS)
    e.add_argument("--limit", type=int, default=0)
    e.add_argument("--val-ratio", type=float, default=0.2,
                   help="验证集序列占比（按序列划分，相邻序列同块 + 保护带，防泄漏）")
    e.add_argument("--guard", type=int, default=1,
                   help="val 块两侧各排除多少个相邻序列（holdout，防同场景泄漏）")

    sub.add_parser("selftest", help="自检")

    args = ap.parse_args(argv)
    if args.cmd == "diagnose":
        cmd_diagnose(args)
    elif args.cmd == "extract":
        cmd_extract(args)
    else:
        cmd_selftest(args)


if __name__ == "__main__":
    main()
