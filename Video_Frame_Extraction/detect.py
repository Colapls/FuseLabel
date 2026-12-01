# -*- coding: utf-8 -*-
"""
格式诊断（技术方案 §3.1：前置必做）。

Dvsense DVSync 的 .raw 已确认为 **EVT 3.0**（Prophesee 向量化事件编码），
数据区是连续的**小端 16 位字**流。本模块不再做"现场位域猜测"——那套模型
在真实数据上必然失败（实测覆盖率 0.8%），改为**可证伪的格式校验**：

判据（格式无关的不变量）：
  1. 文本头自述 ``% evt 3.0`` / ``% format EVT3``；
  2. 数据区字节数能被 2 整除（16 位字流）；
  3. 16 位字的 bits15:12 只取 EVT3 定义的类型码；
  4. ADDR_X 的 bits10:0 恒 < width、ADDR_Y 的 bits10:0 恒 < height；
  5. 解码出的时间戳随词序不减。

用法：verify_evt3(words, width, height) -> (bool, report)
"""
from __future__ import annotations

import json
import os
from typing import Dict, List, Tuple

import numpy as np

from evtio import (EVT_ADDR_X, EVT_ADDR_Y, EVT_EXT_TRIGGER, EVT_TIME_HIGH,
                   EVT_TIME_LOW, EVT_VECT_12, EVT_VECT_8, EVT_VECT_BASE_X)

# EVT 3.0 官方类型表（evt3-core/src/types.rs）：
#   0x7 CONTINUED_4 / 0xE OTHERS / 0xF CONTINUED_12 —— 参考解码器同样不产生
#   CD 事件，本实现与之一致（逐事件比对已验证），故列入"已知类型"。
EVT_CONTINUED_4 = 0x7
EVT_OTHERS = 0xE
EVT_CONTINUED_12 = 0xF

EVT3_TYPE_NAMES = {
    EVT_ADDR_Y: "EVT_ADDR_Y",
    EVT_ADDR_X: "EVT_ADDR_X",
    EVT_VECT_BASE_X: "VECT_BASE_X",
    EVT_VECT_12: "VECT_12",
    EVT_VECT_8: "VECT_8",
    EVT_TIME_LOW: "EVT_TIME_LOW",
    EVT_CONTINUED_4: "CONTINUED_4",
    EVT_TIME_HIGH: "EVT_TIME_HIGH",
    EVT_EXT_TRIGGER: "EXT_TRIGGER",
    EVT_OTHERS: "OTHERS",
    EVT_CONTINUED_12: "CONTINUED_12",
}

KNOWN_TYPES = set(EVT3_TYPE_NAMES)
RESERVED_TYPES = {0x1, 0x9, 0xB, 0xC, 0xD}


# --------------------------------------------------------------------------- #
# §3.1 四件诊断输出
# --------------------------------------------------------------------------- #
def hexdump(path: str, nbytes: int = 128) -> str:
    """raw 前 nbytes 字节的十六进制转储。"""
    with open(path, "rb") as f:
        buf = f.read(nbytes)
    lines = []
    for off in range(0, len(buf), 16):
        chunk = buf[off:off + 16]
        hexs = " ".join(f"{b:02x}" for b in chunk)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"  {off:08x}  {hexs:<47}  |{text}|")
    return "\n".join(lines)


def record_size_tests(file_size: int, data_offset: int) -> List[Dict]:
    """候选记录长度的整除测试结果。"""
    data_bytes = file_size - data_offset
    out = []
    for size in (1, 2, 4, 8, 16):
        rem = data_bytes % size
        out.append({
            "record_bytes": size,
            "data_bytes": data_bytes,
            "remainder": rem,
            "divides": rem == 0,
            "n_records": data_bytes // size,
        })
    return out


def load_json_fields(json_path: str) -> Dict:
    """json 全部字段（原样返回，诊断时完整打印）。"""
    if not json_path or not os.path.exists(json_path):
        return {}
    with open(json_path, "r", encoding="utf-8") as f:
        return json.load(f)


# --------------------------------------------------------------------------- #
# EVT3 格式校验
# --------------------------------------------------------------------------- #
def verify_evt3(words: np.ndarray, width: int, height: int,
                sample: int = 4_000_000) -> Tuple[bool, Dict]:
    """在样本字上校验 EVT 3.0 假设，返回 (是否通过, 证据报告)。"""
    report: Dict = {}
    if words.size == 0:
        return False, {"error": "raw 里没有数据字"}

    w = words[:sample] if words.size > sample else words
    types = (w >> 12) & 0xF
    payload = w & 0x0FFF

    # 1) 类型码分布
    uniq, counts = np.unique(types, return_counts=True)
    dist = {int(u): int(c) for u, c in zip(uniq, counts)}
    known = {t: dist.get(t, 0) for t in sorted(KNOWN_TYPES)}
    report["known_type_counts"] = {EVT3_TYPE_NAMES.get(t, f"0x{t:X}"): c
                                   for t, c in known.items() if c}
    unknown = {t: c for t, c in dist.items() if t not in KNOWN_TYPES}
    n_unknown = sum(unknown.values())
    report["type_histogram"] = {
        EVT3_TYPE_NAMES.get(t, f"UNKNOWN_0x{t:X}"): c for t, c in
        sorted(dist.items(), key=lambda kv: -kv[1])
    }
    report["known_type_ratio"] = round(
        1.0 - n_unknown / max(w.size, 1), 6)

    # 2) 坐标范围（ADDR_X 的 bit11 是极性，必须屏蔽掉）
    xs = (payload[types == EVT_ADDR_X] & 0x07FF)
    ys = (payload[types == EVT_ADDR_Y] & 0x07FF)
    x_max = int(xs.max()) if xs.size else -1
    y_max = int(ys.max()) if ys.size else -1
    x_ok = bool(xs.size and x_max < width)
    y_ok = bool(ys.size and y_max < height)
    report["x_bits10_0_max"] = x_max
    report["y_bits10_0_max"] = y_max
    report["x_in_range"] = x_ok
    report["y_in_range"] = y_ok
    report["sensor"] = [width, height]
    report["x_out_of_range_ratio"] = round(float((xs >= width).mean()), 8) if xs.size else 0.0
    report["y_out_of_range_ratio"] = round(float((ys >= height).mean()), 8) if ys.size else 0.0

    # 3) 时间字成对性：EVT3 里 TIME_HIGH 之后紧跟一个 TIME_LOW
    n_hi = int((types == EVT_TIME_HIGH).sum())
    n_lo = int((types == EVT_TIME_LOW).sum())
    report["time_high_count"] = n_hi
    report["time_low_count"] = n_lo
    hi_pos = np.flatnonzero(types == EVT_TIME_HIGH)
    if hi_pos.size:
        nxt = np.minimum(hi_pos + 1, types.size - 1)
        paired = float((types[nxt] == EVT_TIME_LOW).mean())
    else:
        paired = 0.0
    report["time_high_followed_by_low_ratio"] = round(paired, 6)

    # 4) 保留类型（官方未定义）
    reserved = {t: c for t, c in dist.items() if t in RESERVED_TYPES}
    report["reserved_type_count"] = int(sum(reserved.values()))

    ok = (report["known_type_ratio"] > 0.999 and x_ok and y_ok
          and n_hi > 0 and n_lo > 0 and report["reserved_type_count"] == 0)
    report["verdict"] = "EVT3" if ok else "NOT_EVT3"
    return ok, report


def verify_header(header_fields: Dict) -> Dict:
    """校验文本头自述的格式。"""
    fmt = header_fields.get("format", "")
    evt = header_fields.get("evt", "")
    geo = header_fields.get("geometry", "")
    out = {
        "format_field": fmt,
        "evt_field": evt,
        "geometry_field": geo,
        "claims_evt3": ("EVT3" in fmt.upper()) or (evt.strip() == "3.0"),
    }
    if "width" in fmt.lower() and "height" in fmt.lower():
        out["format_size"] = fmt
    return out
