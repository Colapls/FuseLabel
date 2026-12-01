# -*- coding: utf-8 -*-
"""
raw / mp4 / PNG 的最小 IO 支撑，只依赖标准库 + numpy。

  * raw 是 Dvsense DVSync 的 **EVT 3.0** 文本头 + 小端 16 位字流（见 evtio.py）
  * mp4 容器元数据自己解析（分辨率 / fps / 帧数 / **每帧 PTS**），避免为了看元数据就装 OpenCV
  * PNG 写出用 zlib 手写，避免为了存事件帧就装 PIL
"""
from __future__ import annotations

import os
import struct
import subprocess
import sys
import zlib
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

import numpy as np


# --------------------------------------------------------------------------- #
# PNG 写出
# --------------------------------------------------------------------------- #
def write_png(path: str, arr: np.ndarray) -> None:
    """写 PNG。"""
    with open(path, "wb") as f:
        f.write(png_bytes(arr))


def png_bytes(arr: np.ndarray) -> bytes:
    """把数组编码成 PNG 字节（内存里出图，供 Web 端直接返回）。

    支持：
      * (H, W) uint8  -> 8 位灰度
      * (H, W) uint16 -> **16 位灰度**（事件帧用，计数无损）
      * (H, W, 3) uint8 -> 8 位真彩色（RGB 预览）

    注意：PNG 规范虽允许 16 位真彩色，但 PIL / OpenCV 都无法正确读回，
    因此 16 位数据一律用灰度图承载（事件帧按 OFF/ON 纵向堆叠成 (2H, W)）。
    """
    arr = np.asarray(arr)
    if arr.ndim == 2:
        h, w = arr.shape
        ctype, ch = 0, 1
    elif arr.ndim == 3 and arr.shape[2] == 3:
        h, w, _ = arr.shape
        ctype, ch = 2, 3
        if arr.dtype == np.uint16:
            raise ValueError("16 位真彩色 PNG 无法被 PIL/OpenCV 正确读回，"
                             "请改用 16 位灰度（事件帧按 OFF/ON 纵向堆叠）")
    else:
        raise ValueError(f"unsupported array shape {arr.shape}")

    if arr.dtype == np.uint8:
        depth, flat = 8, np.ascontiguousarray(arr).tobytes()
    elif arr.dtype == np.uint16:
        depth, flat = 16, np.ascontiguousarray(arr).astype(">u2").tobytes()
    else:
        raise ValueError("dtype must be uint8/uint16")

    stride = w * ch * (depth // 8)
    raw = b"".join(b"\x00" + flat[i * stride:(i + 1) * stride] for i in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", w, h, depth, ctype, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


def read_png_info(path: str) -> Dict:
    """只读 PNG 头，返回 (width, height, bit_depth, color_type)。"""
    with open(path, "rb") as f:
        head = f.read(33)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"{path} 不是 PNG")
    w, h, depth, ctype = struct.unpack(">IIBB", head[16:26])
    return {"width": w, "height": h, "bit_depth": depth, "color_type": ctype}


# --------------------------------------------------------------------------- #
# raw 头
# --------------------------------------------------------------------------- #
@dataclass
class RawHeader:
    fields: Dict[str, str]
    data_offset: int

    def num(self, key: str) -> Optional[float]:
        try:
            return float(self.fields[key])
        except (KeyError, TypeError, ValueError):
            return None


def parse_raw_header(path: str) -> RawHeader:
    """解析 '% key value' 文本头，返回字段字典与二进制数据起始偏移。"""
    fields: Dict[str, str] = {}
    offset = 0
    with open(path, "rb") as f:
        for line in f:
            if not line.startswith(b"%"):
                break
            offset += len(line)
            text = line.decode("latin1").strip()
            if text == "% end":
                break
            key, _, value = text[1:].strip().partition(" ")
            fields[key.strip()] = value.strip()
    return RawHeader(fields, offset)


def read_words(path: str, offset: int, max_words: Optional[int] = None) -> np.ndarray:
    """读取 raw 中的 32 位小端字（仅旧格式/调试用）。"""
    with open(path, "rb") as f:
        f.seek(offset)
        buf = f.read()
    n = len(buf) // 4
    if max_words is not None:
        n = min(n, max_words)
    return np.frombuffer(buf[:n * 4], dtype="<u4")


def read_u16_words(path: str, offset: int, max_words: Optional[int] = None) -> np.ndarray:
    """读取 raw 数据区为 16 位小端字（EVT 3.0）。"""
    with open(path, "rb") as f:
        f.seek(offset)
        buf = f.read()
    n = len(buf) // 2
    if max_words is not None:
        n = min(n, max_words)
    return np.frombuffer(buf[:n * 2], dtype="<u2")


# --------------------------------------------------------------------------- #
# mp4 容器元数据（自己解析 box 树）
# --------------------------------------------------------------------------- #
@dataclass
class VideoInfo:
    path: str
    width: int = 0
    height: int = 0
    fps: float = 0.0
    n_frames: int = 0
    duration_s: float = 0.0
    timescale: int = 0
    frame_pts_us: List[int] = field(default_factory=list)   # 每帧起始 PTS（µs，相对片头）
    frame_dur_us: List[int] = field(default_factory=list)   # 每帧时长（µs）

    @property
    def frame_mid_us(self) -> List[int]:
        """每帧曝光中心时刻（µs，相对片头）。"""
        return [p + d // 2 for p, d in zip(self.frame_pts_us, self.frame_dur_us)]


def _iter_boxes(data: bytes, start: int, end: int) -> Iterator[Tuple[str, int, int]]:
    pos = start
    while pos + 8 <= end:
        size = struct.unpack(">I", data[pos:pos + 4])[0]
        typ = data[pos + 4:pos + 8].decode("latin1", "replace")
        hdr = 8
        if size == 1:
            if pos + 16 > end:
                return
            size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr:
            return
        yield typ, pos + hdr, pos + size
        pos += size


def _find(data: bytes, path: Tuple[str, ...], start: int = 0, end: int = 0) -> Optional[Tuple[int, int]]:
    """按 box 路径查找，返回 (payload_start, payload_end)。"""
    if end == 0:
        end = len(data)
    want = path[0]
    for typ, s, e in _iter_boxes(data, start, end):
        if typ == want:
            if len(path) == 1:
                return s, e
            sub = _find(data, path[1:], s, e)
            if sub:
                return sub
    return None


def mp4_info(path: str) -> VideoInfo:
    """解析 mp4 元数据：分辨率 / fps / 帧数 / 每帧 PTS。

    * 分辨率取自 tkhd（16.16 定点）
    * fps 由 stts 的**平均帧间隔**推出（不是 n_frames/duration —— 编码器尾部
      常见的 0 时长样本会把均值算歪）
    * 每帧 PTS 直接来自 stts，是视频的真实节奏（这里 timescale = 1e6，即 µs）
    """
    info = VideoInfo(path=path)
    with open(path, "rb") as f:
        data = f.read()

    pos = 0
    while True:
        moov = _find(data, ("moov",), pos)
        if not moov:
            break
        s, e = moov
        for typ, ts, te in _iter_boxes(data, s, e):
            if typ != "trak":
                continue
            tkhd = _find(data, ("tkhd",), ts, te)
            if tkhd:
                ts0, te0 = tkhd
                ver = data[ts0]
                # tkhd payload: version+flags(4) [creation(4|8) mod(4|8) track(4)
                #   reserved(4) duration(4|8)] reserved(8) layer(2) alt(2)
                #   volume(2) reserved(2) matrix(36) width(4) height(4)
                off = ts0 + 4 + (32 if ver == 1 else 20) + 16 + 36
                if off + 8 <= te0:
                    w, h = struct.unpack(">II", data[off:off + 8])
                    info.width, info.height = w >> 16, h >> 16
            mdhd = _find(data, ("mdia", "mdhd"), ts, te)
            stts = _find(data, ("mdia", "minf", "stbl", "stts"), ts, te)
            stsz = _find(data, ("mdia", "minf", "stbl", "stsz"), ts, te)
            timescale, duration = 0, 0
            if mdhd:
                ms, me = mdhd
                ver = data[ms]
                if ver == 1:
                    timescale = struct.unpack(">I", data[ms + 20:ms + 24])[0]
                    duration = struct.unpack(">Q", data[ms + 24:ms + 32])[0]
                else:
                    timescale = struct.unpack(">I", data[ms + 12:ms + 16])[0]
                    duration = struct.unpack(">I", data[ms + 16:ms + 20])[0]
            entries: List[Tuple[int, int]] = []
            if stts:
                ss, se = stts
                n_entries = struct.unpack(">I", data[ss + 4:ss + 8])[0]
                p = ss + 8
                for _ in range(n_entries):
                    cnt, delta = struct.unpack(">II", data[p:p + 8])
                    entries.append((cnt, delta))
                    p += 8
            n_samples = 0
            if stsz:
                ss, se = stsz
                ss_size, ss_count = struct.unpack(">II", data[ss + 4:ss + 12])
                if ss_size == 0:
                    n_samples = ss_count
            if not n_samples:
                n_samples = sum(c for c, _ in entries)

            if timescale:
                info.timescale = timescale
                # 每帧 PTS / 时长（统一换算到 µs）
                pts: List[int] = []
                durs: List[int] = []
                cur = 0
                for cnt, delta in entries:
                    for _ in range(cnt):
                        pts.append(cur)
                        durs.append(delta)
                        cur += delta
                scale = 1_000_000 / timescale
                pts_us = [int(round(p * scale)) for p in pts]
                dur_us = [int(round(d * scale)) for d in durs]
                # 去掉尾部 0 时长样本（编码器尾包），它们不是真实帧
                while len(pts_us) > 1 and dur_us[-1] == 0:
                    pts_us.pop()
                    dur_us.pop()
                info.frame_pts_us = pts_us
                info.frame_dur_us = dur_us
                info.n_frames = len(pts_us)
                if info.n_frames > 1:
                    diffs = np.diff(np.array(pts_us, dtype=np.int64))
                    info.duration_s = float(pts_us[-1]) / 1e6
                    info.fps = 1e6 / float(diffs.mean())
                elif duration:
                    info.duration_s = duration / timescale
                    info.fps = float(info.n_frames) / info.duration_s if info.duration_s else 0.0
            if info.width and info.fps:
                return info
        pos = e
    return info


# --------------------------------------------------------------------------- #
# 视频帧读取：OpenCV 优先，退化到 ffmpeg rawvideo
# --------------------------------------------------------------------------- #
def find_ffmpeg() -> Optional[str]:
    exe = os.environ.get("FFMPEG_BINARY")
    if exe and os.path.exists(exe):
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    for cand in ("ffmpeg", "ffmpeg.exe"):
        try:
            subprocess.run([cand, "-version"], capture_output=True, check=True)
            return cand
        except Exception:
            continue
    return None


class FrameSource:
    """按帧号顺序取 RGB 帧。wanted 必须是递增的帧号列表。"""

    def __init__(self, path: str, info: Optional[VideoInfo] = None):
        self.path = path
        self.info = info or mp4_info(path)
        self._backend = None
        self._cap = None
        self._proc = None
        self._fh = None
        self._frame_no = 0
        self._cv2 = None
        try:
            import cv2
            self._cv2 = cv2
            self._backend = "cv2"
            self._cap = cv2.VideoCapture(path)
            if not self._cap.isOpened():
                self._backend = None
                self._cap.release()
                self._cap = None
        except ImportError:
            self._cv2 = None
        if self._backend is None:
            exe = find_ffmpeg()
            if exe is None:
                raise RuntimeError(
                    f"没有可用的视频解码器（当前解释器 {sys.executable}）。\n"
                    f"  装 OpenCV（写 jpg 也需要它）："
                    f'"{sys.executable}" -m pip install opencv-python-headless\n'
                    f"  或装 ffmpeg 后端："
                    f'"{sys.executable}" -m pip install imageio-ffmpeg')
            self._backend = "ffmpeg"
            self._ffmpeg = exe
            self._proc = subprocess.Popen(
                [exe, "-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                stdout=subprocess.PIPE, bufsize=10 ** 8)
            self._fh = self._proc.stdout
            self._frame_size = self.info.width * self.info.height * 3
            if self._frame_size <= 0:
                raise RuntimeError("无法确定 mp4 分辨率")

    def close(self) -> None:
        if self._cap is not None:
            self._cap.release()
        if self._proc is not None:
            try:
                self._proc.kill()
            except Exception:
                pass

    def __enter__(self) -> "FrameSource":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def frames(self, wanted: Sequence[int]) -> Iterator[Tuple[int, np.ndarray]]:
        """依次产出 wanted 中的帧号（递增）。返回 RGB uint8。"""
        need = set(wanted)
        if not need:
            return
        target = max(need)
        if self._backend == "cv2":
            cv2 = self._cv2
            while self._frame_no <= target:
                ok, frame = self._cap.read()
                if not ok:
                    break
                idx = self._frame_no
                self._frame_no += 1
                if idx in need:
                    yield idx, cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        else:
            while self._frame_no <= target:
                buf = self._fh.read(self._frame_size)
                if len(buf) < self._frame_size:
                    break
                idx = self._frame_no
                self._frame_no += 1
                if idx in need:
                    frame = np.frombuffer(buf, np.uint8).reshape(
                        self.info.height, self.info.width, 3)
                    yield idx, frame[:, :, ::-1].copy()
