#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""webui 自检：不依赖真实数据，检查事件帧预览的极性映射与 PNG 字节输出。

    python webui/selftest.py
"""
from __future__ import annotations

import os
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

from rawio import png_bytes, write_png          # noqa: E402
from server import check_environment, event_frame_preview   # noqa: E402
from verify_dataset import read_png_gray16      # noqa: E402


def _decode_rgb_preview(data: bytes) -> np.ndarray:
    """把预览 PNG 解回 (H, W, 3)，只为断言颜色用（标准库 zlib 解）。"""
    import struct
    import zlib
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "不是 PNG"
    pos, idat, w, h, depth, ctype = 8, b"", 0, 0, 0, 0
    while pos < len(data):
        ln = int.from_bytes(data[pos:pos + 4], "big")
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + ln]
        if tag == b"IHDR":
            w = int.from_bytes(body[0:4], "big")
            h = int.from_bytes(body[4:8], "big")
            depth, ctype = body[8], body[9]
        elif tag == b"IDAT":
            idat += body
        pos += 12 + ln
    assert (depth, ctype) == (8, 2), f"预览应为 8 位真彩色，实际 depth={depth} ctype={ctype}"
    raw = zlib.decompress(idat)
    stride = w * 3
    out = np.zeros((h, w, 3), np.uint8)
    for i in range(h):
        row = raw[i * (stride + 1) + 1:(i + 1) * (stride + 1)]
        out[i] = np.frombuffer(row, dtype=np.uint8).reshape(w, 3)
    return out


def main() -> None:
    h, w = 8, 8
    tmp = tempfile.mkdtemp(prefix="webui_selftest_")

    # 造一张已知的事件帧：(2H, W) 16 位灰度，上半 OFF、下半 ON
    off = np.zeros((h, w), np.uint16)
    on = np.zeros((h, w), np.uint16)
    off[2, 3] = 5              # OFF 事件在 (y=2, x=3)
    on[6, 1] = 40              # ON 事件在 (y=6, x=1)
    on[1, 1] = 900             # ON 热像素：不能让它把整幅图压黑
    stacked = np.concatenate([off, on], axis=0).astype(np.uint16)
    png_path = os.path.join(tmp, "ev.png")
    write_png(png_path, stacked)

    # 1) 预览读的是 16 位 PNG，不是重算的
    back = read_png_gray16(png_path)
    assert back.shape == (2 * h, w)
    assert np.array_equal(back[:h], off), "OFF 半区被截断"
    assert np.array_equal(back[h:], on), "ON 半区被截断"

    # 2) 预览：上半 = OFF(红)，下半 = ON(蓝)
    rgb = _decode_rgb_preview(event_frame_preview(png_path))
    assert rgb.shape == (h, w, 3), rgb.shape
    off_px = rgb[2, 3].astype(int)
    on_px = rgb[6, 1].astype(int)
    assert off_px[0] > off_px[2], f"OFF 应偏红：{off_px}"
    assert on_px[2] > on_px[0], f"ON 应偏蓝：{on_px}"
    assert rgb[4, 4].sum() == 0, "空像素应为纯黑"

    # 3) 热像素不会压黑其余像素
    assert rgb[2, 3].max() > 0 and rgb[6, 1].max() > 0

    # 4) png_bytes 与 write_png 产出一致
    assert png_bytes(stacked) == open(png_path, "rb").read(), "png_bytes != write_png"

    # 5) 环境预检：缺 cv2 时必须报出「用哪个解释器装」，而不是让它跑到一半崩
    env = check_environment()
    assert isinstance(env["ok"], bool)
    assert env["python"] == sys.executable
    if not env["ok"]:
        assert env["problems"], "ok=False 但没给出任何原因"
        assert any(sys.executable in p for p in env["problems"]), \
            f"报错里应指明当前解释器：{env['problems']}"

    print("webui selftest OK — 事件帧预览极性映射 / PNG 字节输出一致 / 环境预检")


if __name__ == "__main__":
    main()
