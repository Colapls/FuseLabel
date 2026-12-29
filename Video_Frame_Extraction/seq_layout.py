#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""原始数据布局解析 —— 拆帧 WebUI 与 dvs_rgb_pipeline 共用的唯一口径。

支持两种组织方式：

A. **同名三件套**（旧数据）
       <任意目录>/<序列名>.raw + <序列名>.mp4 + <序列名>.json
   序列 ID = 文件名 stem，mp4/json 由同名拼出。

B. **片段目录**（20261223 起，按「录取 → 片段」两级组织）
       <录取>/<片段>/dvs.raw + rgb.mp4 + dvs.json
   每个片段算一条数据。三件套都是**通用名**，不能用文件名当序列 ID
   （否则 17 个片段全叫 "dvs"，输出目录/数据集/manifest 互相覆盖），
   因此序列 ID 由目录派生为 `<录取>_<片段>`，例如 `rec_b048_s55_seg_09`。

判定 B 的条件刻意收紧：raw 是通用名 **且** 同目录 mp4 是通用名 `rgb.mp4`，
旧布局绝不会误判。两边（server.py / dvs_rgb_pipeline.py）都 import 本模块，
避免序列 ID 与 mp4 定位逻辑漂移。
"""
from __future__ import annotations

import os
from typing import Tuple

GENERIC_RAW = {"dvs", "raw", "events", "data", "event"}
GENERIC_MP4 = {"rgb.mp4", "video.mp4"}
MP4_FALLBACKS = ("rgb.mp4", "video.mp4")
JSON_FALLBACKS = ("dvs.json", "calib.json", "meta.json")


def resolve_sequence(raw_path: str) -> Tuple[str, str, str]:
    """给定 .raw 路径，返回 (序列 ID, mp4 路径, json 路径)。

    路径可能不存在（例如前端扫描结果里标注「缺 mp4」），调用方自行判断
    `os.path.isfile()`；本函数只负责按布局给出**应该**去哪找。
    """
    raw_path = os.path.abspath(raw_path)
    d = os.path.dirname(raw_path)
    base = os.path.splitext(raw_path)[0]
    stem = os.path.basename(base)

    mp4 = base + ".mp4"
    if not os.path.isfile(mp4):
        for cand in MP4_FALLBACKS:
            p = os.path.join(d, cand)
            if os.path.isfile(p):
                mp4 = p
                break

    js = base + ".json"
    if not os.path.isfile(js):
        for cand in JSON_FALLBACKS:
            p = os.path.join(d, cand)
            if os.path.isfile(p):
                js = p
                break

    seg = os.path.basename(d)
    rec = os.path.basename(os.path.dirname(d))
    fragmented = (stem.lower() in GENERIC_RAW
                  and os.path.basename(mp4).lower() in GENERIC_MP4
                  and bool(seg) and bool(rec) and rec != seg)
    seq = f"{rec}_{seg}" if fragmented else stem
    return seq, mp4, js


def is_fragment_layout(raw_path: str) -> bool:
    """是否 B 类片段目录布局（供索引/展示按需分支）。"""
    seq, mp4, _ = resolve_sequence(raw_path)
    return seq != os.path.splitext(os.path.basename(os.path.abspath(raw_path)))[0]
