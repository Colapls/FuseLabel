# -*- coding: utf-8 -*-
"""
事件流解析：Dvsense DVSync 的 .raw 是 **EVT 3.0**（Prophesee 向量化事件编码），
数据区是连续的**小端 16 位字**流，不是 32 位字流。

实测依据（<序列>.raw，241MB / 1.21 亿字）：
  * 类型码在 bits15:12，类型分布 0x0=49.3% 0x2=45.3% 0x6=4.9% 0x8=0.3%，
    与 EVT3 规范完全吻合；
  * ADDR_Y 的 bits10:0 恒 <720、ADDR_X 的 bits10:0 恒 <1280，正好等于传感器分辨率；
  * 与官方参考解码器（evt3 crate 0.4.1）逐事件比对：x/y/polarity/时间戳完全一致。

EVT 3.0 记录类型（bits15:12）与载荷（bits11:0）：
  0x0 EVT_ADDR_Y     y = bits10:0（bit11 为 master/slave 标记）
  0x2 EVT_ADDR_X     x = bits10:0，bit11 = 极性
  0x3 VECT_BASE_X    后续向量事件的基准 x 与极性
  0x4 VECT_12        12 位有效掩码，事件 x = base_x + 置位序号
  0x5 VECT_8         8 位有效掩码
  0x6 EVT_TIME_LOW   时间戳低 12 位
  0x8 EVT_TIME_HIGH  时间戳高位（<<12 生效一次，带回绕检测）
  0xA EXT_TRIGGER    外部触发（独立于 CD 事件）

时间戳 = (TIME_HIGH << 12) | TIME_LOW，单位 µs；高位回绕按 TIME_LOOP 累加。

解码语义严格对齐官方参考实现（evt3-core/src/decoder.rs）：
  * 首个 TIME_HIGH 之前的所有字一律丢弃（时间基准未建立）；
  * TIME_HIGH 置 time_base = (val<<12) + loops*TIME_LOOP，current_time = time_base；
  * TIME_LOW 置 current_time = time_base + low；
  * ADDR_Y 只更新当前 y；VECT_BASE_X 只更新基准 x 与极性；
  * VECT_12 / VECT_8 按掩码置位升序展开，随后 base_x += 12 / 8；
  * 事件严格按词序输出。

本模块是**纯 numpy 的向量化实现**，不依赖官方 crate；Evt3Decoder 支持分块流式解码，
内存占用与文件大小无关。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional

import numpy as np

# --------------------------------------------------------------------------- #
# EVT 3.0 常量
# --------------------------------------------------------------------------- #
EVT_ADDR_Y = 0x0
EVT_ADDR_X = 0x2
EVT_VECT_BASE_X = 0x3
EVT_VECT_12 = 0x4
EVT_VECT_8 = 0x5
EVT_TIME_LOW = 0x6
EVT_TIME_HIGH = 0x8
EVT_EXT_TRIGGER = 0xA

# 时间戳高位回绕：24 位计数器（12 位高 + 12 位低），回绕周期 16777216 µs
TIME_LOOP = 1 << 24
MAX_TIMESTAMP_BASE = ((1 << 12) - 1) << 12      # 16773120 µs
LOOP_THRESHOLD = 10 << 12                        # 回绕判定阈值 40960 µs


@dataclass
class Events:
    """解码后的事件流。"""

    t_us: np.ndarray      # int64，时间戳（µs）
    x: np.ndarray         # uint16
    y: np.ndarray         # uint16
    p: np.ndarray         # int8，ON=+1 / OFF=-1（方案 §3.2）
    stats: Dict = field(default_factory=dict)

    def __len__(self) -> int:
        return int(self.t_us.size)

    def __repr__(self) -> str:
        return (f"Events(n={len(self)}, t=[{self.t_us[0] if len(self) else '-'}, "
                f"{self.t_us[-1] if len(self) else '-'}] us)")


class Evt3Decoder:
    """EVT 3.0 流式解码器。

    状态跨块保持，可对超大 raw 分块解码而不爆内存；输出保持词序（与参考实现一致）。
    """

    def __init__(self, width: int, height: int) -> None:
        self.width = int(width)
        self.height = int(height)
        # 时间轴状态
        self._time_base = 0         # 最近一次 TIME_HIGH 建立的基准（参考实现 time_base）
        self._time = 0              # current_time
        self._loops = 0             # TIME_HIGH 回绕计数
        self._time_base_set = False  # 是否已见过首个 TIME_HIGH
        # 地址状态
        self._y = 0                 # 当前 y（ADDR_Y）
        self._base_x = 0            # 向量基准 x
        self._pol = 0               # 向量极性
        # 统计
        self.n_words = 0
        self.n_events = 0
        self.n_dropped = 0
        self.n_on = 0
        self.n_off = 0
        self.n_triggers = 0
        self.t_first: Optional[int] = None
        self.t_last: Optional[int] = None

    # ------------------------------------------------------------------ #
    @property
    def stats(self) -> Dict:
        span = 0
        if self.t_first is not None and self.t_last is not None:
            span = self.t_last - self.t_first
        return {
            "n_words": int(self.n_words),
            "n_events": int(self.n_events),
            "n_dropped_out_of_range": int(self.n_dropped),
            "n_on": int(self.n_on),
            "n_off": int(self.n_off),
            "n_trigger": int(self.n_triggers),
            "t_first_us": self.t_first,
            "t_last_us": self.t_last,
            "span_us": int(span),
            "n_time_high_loops": int(self._loops),
        }

    def _empty(self) -> Events:
        return Events(np.zeros(0, np.int64), np.zeros(0, np.uint16),
                      np.zeros(0, np.uint16), np.zeros(0, np.int8), self.stats)

    # ------------------------------------------------------------------ #
    def _advance_time_base(self, hi_val: np.ndarray) -> np.ndarray:
        """按参考实现的语义建立每个 TIME_HIGH 的基准（含回绕检测）。"""
        base = np.empty(hi_val.size, np.int64)
        prev = self._time_base
        loops = self._loops
        for i in range(hi_val.size):
            new_base = (int(hi_val[i]) << 12) + loops * TIME_LOOP
            if prev > new_base and (prev - new_base) >= (MAX_TIMESTAMP_BASE - LOOP_THRESHOLD):
                new_base += TIME_LOOP
                loops += 1
            base[i] = new_base
            prev = new_base
        self._loops = loops
        self._time_base = prev
        return base

    # ------------------------------------------------------------------ #
    def process(self, words: np.ndarray) -> Events:
        """解码一批 16 位字，返回本批产生的事件（保持词序）。"""
        n = int(words.size)
        if n == 0:
            return self._empty()
        self.n_words += n

        types = (words >> 12) & 0xF
        payload = words & 0x0FFF

        # --- 参考实现语义：首个 TIME_HIGH 之前的所有字一律丢弃 ---
        if not self._time_base_set:
            hi_all = np.flatnonzero(types == EVT_TIME_HIGH)
            if hi_all.size == 0:
                return self._empty()
            first = int(hi_all[0])
            self._time_base = int(payload[first]) << 12
            self._time_base_set = True
            self._time = self._time_base
            start = first + 1
            if start >= n:
                return self._empty()
        else:
            start = 0

        w = words[start:]
        ty = types[start:]
        pl = payload[start:]
        prev_time = self._time      # 本块时间字之前的时间（跨块继承）
        prev_base = self._time_base  # 本块时间字之前的基准（跨块继承）

        # ---------------- 时间字：TIME_HIGH / TIME_LOW ----------------
        hi_idx = np.flatnonzero(ty == EVT_TIME_HIGH)
        lo_idx = np.flatnonzero(ty == EVT_TIME_LOW)
        hi_base = self._advance_time_base(pl[hi_idx].astype(np.int64))

        if lo_idx.size:
            if hi_idx.size:
                b = np.searchsorted(hi_idx, lo_idx, side="right") - 1
                # b<0 的 TIME_LOW 位于本块第一个 TIME_HIGH 之前，须用上一块的基准
                base_for_lo = np.where(b >= 0, hi_base[np.clip(b, 0, None)], prev_base)
            else:
                base_for_lo = np.full(lo_idx.size, prev_base, np.int64)
            lo_time = base_for_lo + pl[lo_idx].astype(np.int64)
        else:
            lo_time = np.zeros(0, np.int64)

        # 统一时间字时间线：TIME_HIGH → 基准本身；TIME_LOW → 基准 + 低位
        tw_pos = np.concatenate([hi_idx, lo_idx])
        tw_time = np.concatenate([hi_base, lo_time])
        if tw_pos.size > 1:
            o = np.argsort(tw_pos, kind="stable")
            tw_pos = tw_pos[o]
            tw_time = tw_time[o]

        # ---------------- 事件字 ----------------
        ev_mask = ((ty == EVT_ADDR_X) | (ty == EVT_VECT_12) |
                   (ty == EVT_VECT_8) | (ty == EVT_VECT_BASE_X))
        ev_idx = np.flatnonzero(ev_mask)
        self.n_triggers += int((ty == EVT_EXT_TRIGGER).sum())

        # 事件时刻：取其之前最近一个时间字所确定的时间
        if tw_pos.size:
            ti = np.searchsorted(tw_pos, ev_idx, side="right") - 1
            ev_time = np.where(ti >= 0, tw_time[np.clip(ti, 0, None)], prev_time)
        else:
            ev_time = np.full(ev_idx.size, prev_time, dtype=np.int64)

        # 事件 y：取其之前最近一次 ADDR_Y
        y_idx = np.flatnonzero(ty == EVT_ADDR_Y)
        if y_idx.size:
            y_val = (w[y_idx] & 0x07FF).astype(np.int64)
            yb = np.searchsorted(y_idx, ev_idx, side="right") - 1
            ev_y = np.where(yb >= 0, y_val[np.clip(yb, 0, None)], self._y)
            self._y = int(y_val[-1])
        else:
            ev_y = np.full(ev_idx.size, self._y, dtype=np.int64)

        if ev_idx.size == 0:
            # 仍然推进时间状态
            if tw_pos.size:
                self._time = int(tw_time[-1])
            return self._empty()

        # ---------------- 组装事件（保持词序） ----------------
        out_pos: List[np.ndarray] = []
        out_x: List[np.ndarray] = []
        out_y: List[np.ndarray] = []
        out_p: List[np.ndarray] = []
        out_t: List[np.ndarray] = []

        is_x = ty[ev_idx] == EVT_ADDR_X
        sel_x = np.flatnonzero(is_x)
        if sel_x.size:
            q = ev_idx[sel_x]
            out_pos.append(q.astype(np.int64))
            out_x.append((w[q] & 0x07FF).astype(np.int64))
            out_y.append(ev_y[sel_x])
            out_p.append(((w[q] >> 11) & 1).astype(np.int64))
            out_t.append(ev_time[sel_x])

        # 向量事件：VECT_BASE_X 设定基准 x 与极性，VECT_12 / VECT_8 展开并推进基准
        vec_sel = np.flatnonzero(~is_x)
        if vec_sel.size:
            vx: List[np.ndarray] = []
            vy: List[np.ndarray] = []
            vp: List[np.ndarray] = []
            vt: List[np.ndarray] = []
            vpos: List[np.ndarray] = []
            for k in vec_sel:
                q = int(ev_idx[k])
                tq = int(ty[q])
                wq = int(w[q])
                if tq == EVT_VECT_BASE_X:
                    self._base_x = wq & 0x07FF
                    self._pol = (wq >> 11) & 1
                    continue
                if tq == EVT_VECT_12:
                    mask, cnt = wq & 0x0FFF, 12
                else:
                    mask, cnt = wq & 0x00FF, 8
                bits = [b for b in range(cnt) if (mask >> b) & 1]
                if bits:
                    xs = self._base_x + np.asarray(bits, dtype=np.int64)
                    vx.append(xs)
                    vy.append(np.full(xs.size, ev_y[k], dtype=np.int64))
                    vp.append(np.full(xs.size, self._pol, dtype=np.int64))
                    vt.append(np.full(xs.size, ev_time[k], dtype=np.int64))
                    vpos.append(np.full(xs.size, q, dtype=np.int64))
                self._base_x += cnt
            if vx:
                out_pos.append(np.concatenate(vpos))
                out_x.append(np.concatenate(vx))
                out_y.append(np.concatenate(vy))
                out_p.append(np.concatenate(vp))
                out_t.append(np.concatenate(vt))

        # 推进时间状态
        if tw_pos.size:
            self._time = int(tw_time[-1])

        if not out_x:
            return self._empty()

        all_pos = np.concatenate(out_pos)
        all_x = np.concatenate(out_x)
        all_y = np.concatenate(out_y)
        all_p = np.concatenate(out_p)
        all_t = np.concatenate(out_t)

        # 恢复词序（ADDR_X 与向量事件交织；同一向量字内按置位升序）
        if all_pos.size > 1:
            order = np.argsort(all_pos, kind="stable")
            all_x = all_x[order]
            all_y = all_y[order]
            all_p = all_p[order]
            all_t = all_t[order]

        # ---------------- 范围校验（方案 §3.2：越界丢弃并计数） ----------------
        inside = ((all_x >= 0) & (all_x < self.width) &
                  (all_y >= 0) & (all_y < self.height))
        dropped = int((~inside).sum())
        all_x, all_y = all_x[inside], all_y[inside]
        all_p, all_t = all_p[inside], all_t[inside]

        # ON=+1 / OFF=-1（方案 §3.2）
        all_p = np.where(all_p > 0, 1, -1).astype(np.int8)

        self.n_events += int(all_t.size)
        self.n_dropped += dropped
        self.n_on += int((all_p > 0).sum())
        self.n_off += int((all_p <= 0).sum())
        if all_t.size:
            if self.t_first is None:
                self.t_first = int(all_t[0])
            self.t_last = int(all_t[-1])

        return Events(all_t.astype(np.int64), all_x.astype(np.uint16),
                      all_y.astype(np.uint16), all_p, self.stats)


# --------------------------------------------------------------------------- #
# 便捷函数
# --------------------------------------------------------------------------- #
def decode_evt3(words: np.ndarray, width: int, height: int) -> Events:
    """一次性解码整块字流。"""
    dec = Evt3Decoder(width, height)
    out = dec.process(words)
    out.stats = dec.stats
    return out


def read_evt3_words(path: str, data_offset: int) -> np.ndarray:
    """把 raw 数据区整体读为 16 位字数组（仅用于小文件 / 调试）。"""
    with open(path, "rb") as f:
        f.seek(data_offset)
        buf = f.read()
    n = len(buf) // 2
    return np.frombuffer(buf[:n * 2], dtype="<u2")


def iter_evt3_blocks(path: str, data_offset: int,
                     block_words: int = 1 << 22) -> Iterator[np.ndarray]:
    """按块读取 raw 数据区为 16 位字数组（内存占用与文件大小无关）。"""
    with open(path, "rb") as f:
        f.seek(data_offset)
        carry = b""
        while True:
            buf = f.read(block_words * 2)
            if not buf:
                break
            buf = carry + buf if carry else buf
            n = len(buf) // 2
            if n:
                yield np.frombuffer(buf[:n * 2], dtype="<u2")
            carry = buf[n * 2:]


def decode_evt3_file(path: str, width: int, height: int,
                     data_offset: int,
                     block_words: int = 1 << 22) -> Events:
    """从 raw 文件流式解码（内存占用与文件大小无关）。"""
    dec = Evt3Decoder(width, height)
    tx: List[np.ndarray] = []
    xx: List[np.ndarray] = []
    yy: List[np.ndarray] = []
    pp: List[np.ndarray] = []
    for words in iter_evt3_blocks(path, data_offset, block_words):
        ev = dec.process(words)
        if len(ev):
            tx.append(ev.t_us)
            xx.append(ev.x)
            yy.append(ev.y)
            pp.append(ev.p)
    if tx:
        t = np.concatenate(tx); x = np.concatenate(xx)
        y = np.concatenate(yy); p = np.concatenate(pp)
    else:
        t = np.zeros(0, np.int64); x = np.zeros(0, np.uint16)
        y = np.zeros(0, np.uint16); p = np.zeros(0, np.int8)
    return Events(t, x, y, p, dec.stats)
