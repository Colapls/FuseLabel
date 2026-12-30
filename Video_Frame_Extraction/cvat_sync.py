# -*- coding: utf-8 -*-
"""CVAT 任务打包 / 导出回填。

CVAT 是给评测集做人工标注用的。这里只干两件事：

1. `pack`    —— 把数据集切成「可直接上传到 CVAT 的 zip」，并留下帧映射表。
2. `convert` —— 把 CVAT 导出的 annotations.xml 回填成数据集自己的标注文件。

坐标约定（关键）：
  * DS 序列：RGB 是 3840x2160，DVS 是 1280x720，两者不是同一个视场。
    打包时把 RGB **仿射到 DVS 像素网格**（用 calibration/<seq>/extrinsics_dvs_rgb.yaml
    的 dvs_to_rgb 矩阵），所以在 CVAT 里画的坐标**就是 DVS 坐标**，
    跟算法输出的掩膜同一套坐标系，不用再换算。
    RGB 视场之外的 DVS 边缘会显示为黑色（那部分 RGB 拍不到）。
  * FRED 序列：RGB 与事件帧同为 1280x720 且逐帧 1:1，坐标直接通用。

**左右画面（并排等大）**：
每个素材帧做成一张 2560x720 的画布：左边是同一时刻的 DVS 极性面板（1280x720），
右边是仿射到 DVS 网格的 RGB（1280x720）。两幅画面**像素尺寸完全一致**，
都在同一个 CVAT 画布里，天然按帧同步，不依赖 CVAT 的 contextual image 面板
（那个面板的显示尺寸由 CVAT 前端控制，无法保证等大）。
**标注口径：只在左侧 DVS 上画框** —— DVS 才是算法掩膜所在的坐标系，
右侧 RGB 仅用于对照确认目标类别（RGB 视场比 DVS 小，黑边区域一律以 DVS 为准）。
右半边画的框会在 convert 时自动平移 -1280 归回 DVS 网格。

时间同步：数据集里的事件窗是 33 ms 网格（默认 window_ms=33），而 RGB 约
13.75 fps（72.7 ms 一帧），所以「某个事件窗配哪张 RGB」并不是同一时刻
（管线用的是因果配对，滞后 0~76 ms）。关联图**不以事件窗为准，而是以 RGB
帧的曝光时刻为准**：取 [T_rgb-win/2, T_rgb+win/2) 的事件重新积分，保证
左右两幅图说的是同一瞬间。

**打包单位（pack_unit，2026-12-30）**：
  * `rgb`（默认，旧行为）：一张画布 = 一张去重 RGB 画面，左侧 DVS 面板以
    T_rgb 为中心重新积分，右侧是配对 RGB。窗口切得再细（如 5 ms）也不会
    增加可标注画面，真值时间精度受 RGB 帧率限制（约 100 ms 级）。
    靠 `window_group` 把一张图的标注**广播**到复用同一 RGB 的全部事件窗。
  * `window`：一张画布 = 一个 DVS 事件窗，左侧直接取该窗落盘的
    `ev_frames/<seq>/<id>_evframe.png`（OFF/ON 计数图着色），右侧仍是
    该窗因果配对的 RGB（**仅作对照**）。标注与事件窗一一对应，
    `window_group` 退化为单窗，真值时间精度 = 窗长（5 ms 时 200 等效 fps），
    适合高速 FPV 目标。左面板不再以 RGB 曝光时刻为中心积分，因此拖影
    严格限制在一个事件窗内。
  * `window_stride`（仅 window 模式）：每 N 个事件窗抽一张画布（折中人工量）。
    被抽中的窗作为锚点，其 `window_group` = 从该锚到下一个锚之间的
    **连续事件窗**。convert 默认 `anchor_interp=auto`：在相邻锚点形状之间
    按窗序号**线性插值**补出中间窗（不是复制同一组框）；`--anchor-interp copy`
    可退回旧的复制广播。此时真值精度 ≈ N × 窗长，仍覆盖全部事件窗，不丢窗。

**分段打包（group_size）**：
CVAT 的 `chunk_size` 是按**单帧面积**自动算的（2560x720 -> 每块 40 帧），
浏览器会累积已加载的 chunk，所以浏览器内存是**随任务总帧数**增长的。
因此长序列不做一个大任务，而是按**连续时间**切成若干段，每段一个 CVAT 任务
（默认每段 100 帧）。分段而不是抽样：每个 RGB 画面仍被打包（只是分到不同段），
`window_group` 扩散后**仍覆盖全部事件窗**，全量真值不打折。

**帧数自动计算 + 全量真值（2026-11-27）**：
  * 打包帧数不再写死 20，而是从 manifests 实测读出完整视频帧数、事件窗总数、
    去重后不同 RGB 帧数，按 `clamp(ceil(n_unique_rgb × ratio), min, max)` 自动算。
    ratio 默认 1.0 = 打包全部不同画面；计算过程写进 plan.json / tasks.csv，
    并在 WebUI 前端逐项展示。
  * 全量模式配合 CVAT 的 **Track 插值**：建任务时把 Task mode 设为
    Interpolation（有序图片序列），用 Track 在关键帧画框，CVAT 自动插值到全部帧。
    convert 支持解析 `<track>` 的逐帧 shape，并把标注按 rgb_frame_index
    扩散到复用同一张 RGB 的**全部事件窗**，得到全量真值。
    CVAT 只导出关键帧时还有一层兜底插值。

回填时同一份标注会出两份：一份 DVS 网格坐标、一份 RGB 原生坐标（dvs_to_rgb 仿射）。

用法：
  python cvat_sync.py pack --dataset ../fgbg_dataset --out ../cvat_tasks
  python cvat_sync.py convert --dataset ../fgbg_dataset \\
      --tasks ../cvat_tasks --export ~/Downloads/task_export.zip
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import math
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:          # 允许 python -I 跑（-I 会去掉脚本目录）
    sys.path.insert(0, str(_HERE))

from dvs_rgb_pipeline import (build_event_frame, imread_unicode,   # noqa: E402
                               imwrite_unicode)

DVS_W = 1280
DVS_H = 720
DEFAULT_RATIO = 1.0
# 每个序列的打包帧数预算上限。浏览器内存由 group_size 分段控制（每段一个
# CVAT 任务），因此这里给得宽一些：5 ms 窗的一条 240 s 序列有 2006 个窗，
# 若上限仍是 2000，window 单位全量打包会被静默截掉 6 个窗。
DEFAULT_MAX_FRAMES = 10000
DEFAULT_MIN_FRAMES = 1
# 每段（= 一个 CVAT 任务）的帧数上限。CVAT 的 chunk_size 按单帧面积自动算
# （2560x720 -> 40 帧/块），浏览器会累积已加载 chunk，内存随任务总帧数增长，
# 所以长序列按连续时间切成若干段，每段一个任务。
DEFAULT_GROUP_SIZE = 100
# 柔性分段：尾段小于该阈值时并入前一个满段，避免出现「只有 1 帧」的任务包。
# 与 group_size 组合的含义：单段最多允许 group_size + min_tail 帧（默认 110）。
DEFAULT_MIN_TAIL = 10
# 打包单位：rgb = 去重 RGB 画面（旧行为）；window = DVS 事件窗（每窗一张画布）
DEFAULT_PACK_UNIT = "rgb"
VALID_PACK_UNITS = ("rgb", "window")
# window 模式下「每 N 个事件窗抽一张」，1 = 每窗都打包
DEFAULT_WINDOW_STRIDE = 1


def normalize_pack_unit(value) -> str:
    """命令行 / HTTP 传来的打包单位 -> 规范值，非法值一律退回 rgb（旧行为）。"""
    v = str(value or "").strip().lower()
    if v in ("window", "windows", "dvs", "event", "events", "窗", "事件窗"):
        return "window"
    return "rgb"


def segment_sizes(n: int, group_size: int = DEFAULT_GROUP_SIZE,
                  min_tail: int = DEFAULT_MIN_TAIL):
    """把 n 帧按**连续时间**切成若干段，返回每段的帧数列表。

    柔性规则（避免极小尾包）：
      * group_size <= 0                -> 不分段，整段返回；
      * n <= group_size + min_tail     -> 单段（允许略超 group_size）；
      * 否则按 group_size 切满，余数 r：
          r == 0         -> 全部是满段；
          r >= min_tail  -> 尾段独立成包；
          0 < r < min_tail -> 并入最后一个满段（该段 group_size + r 帧）。

    例（group_size=100, min_tail=10）：
      101 -> [101]；110 -> [110]；111 -> [100, 11]；210 -> [100, 100, 10]；
      205 -> [100, 105]；200 -> [100, 100]。
    分段不丢数据：所有帧仍在某个段中，只是分布变了。
    """
    gs = int(group_size or 0)
    mt = max(0, int(min_tail or 0))
    n = max(0, int(n or 0))
    if gs <= 0 or n <= gs + mt:
        return [n] if n else []
    full, r = divmod(n, gs)
    sizes = [gs] * full
    if r:
        if r >= mt:
            sizes.append(r)
        else:
            sizes[-1] += r
    return sizes

# ---------------------------------------------------------------- 标注形状
# 一个 shape = {label, shape, points[[x,y],..], bbox[x1,y1,x2,y2]}
def _shape_from_xml(el, tag, default_label=""):
    """CVAT XML 的一个 <box>/<polygon> -> 统一的 shape 字典。

    <track> 下的 shape 通常不带 label（label 在 track 上），用 default_label 补。
    """
    label = el.get("label") or default_label
    if tag == "polygon":
        pts = [tuple(float(v) for v in p.split(","))
               for p in el.get("points", "").split() if p]
        if len(pts) < 3:
            return None
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return {"label": label, "shape": "polygon", "points": pts,
                "bbox": [min(xs), min(ys), max(xs), max(ys)]}
    if tag == "box":
        x1, y1 = float(el.get("xtl", 0)), float(el.get("ytl", 0))
        x2, y2 = float(el.get("xbr", 0)), float(el.get("ybr", 0))
        return {"label": label, "shape": "rectangle",
                "points": [[x1, y1], [x2, y2]], "bbox": [x1, y1, x2, y2]}
    if tag == "points":
        pts = [tuple(float(v) for v in p.split(","))
               for p in el.get("points", "").split() if p]
        if not pts:
            return None
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return {"label": label, "shape": "points", "points": pts,
                "bbox": [min(xs), min(ys), max(xs), max(ys)]}
    return None


def read_cvat_xml(path: Path):
    """读 CVAT 导出的 annotations.xml -> {image_name: [shape, ...]}

    同时支持三种标注来源，合并成同一份逐帧结果：
      1) `<image>` 下的独立 `<box>/<polygon>/<points>`（普通 shape 模式）
      2) `<track>` 下的逐帧 shape（**Track / 插值模式**）：CVAT 导出时已经把
         关键帧之间的插值结果展开成每帧一条 shape，用 `frame` 属性对应
         `<image id="N">`，`outside="1"` 表示该帧目标在画面外，跳过。
      3) zip 里的 annotations.xml

    CVAT 2.x 的 images 任务导出可能**只有 `<track>` 没有 `<image>`**，此时
    按导出包内图片文件名排序（配合 `meta/job/start_frame`）建立
    `frame -> image_name` 映射，否则所有 Track 形状都会被丢弃。

    CVAT 的 `TaskMode.INTERPOLATION` 对 images 任务同样有效
    （后端 models.py: "task is an ordered sequence of MediaType elements"），
    所以多图任务也能用 Track。

    **path 可以是文件，也可以是目录**：目录里所有 `*.zip` / `*.xml` 都会被
    读进来并按图片名合并。分段打包后一个序列有多个 CVAT 任务，各自导出的
    zip 放一起即可一次 convert 完。
    """
    import xml.etree.ElementTree as ET
    path = Path(path)
    if path.is_dir():
        zips = sorted([p for p in path.rglob("*.zip") if p.is_file()])
        xmls = sorted([p for p in path.rglob("*.xml") if p.is_file()])
        if not zips and not xmls:
            raise SystemExit(f"{path} 里没有找到任何导出的 zip / xml")
        merged = {}
        # zip 优先（CVAT 导出的原生形态）；同名图片已存在时 xml 不再重复叠加，
        # 否则同一个任务解压出的 annotations.xml 会把形状数翻倍。
        for f in zips:
            for k, v in read_cvat_xml(f).items():
                merged.setdefault(k, []).extend(v)
        for f in xmls:
            for k, v in read_cvat_xml(f).items():
                if k not in merged:
                    merged[k] = v
        print(f"[info] 合并了 {len(zips)} 个 zip + {len(xmls)} 个 xml "
              f"-> {len(merged)} 张图", flush=True)
        return merged

    img_ext = (".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff")
    media = []
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.endswith("annotations.xml")]
            if not names:
                raise SystemExit(f"{path} 里没有 annotations.xml")
            data = z.read(names[0])
            media = sorted(Path(n).name for n in z.namelist()
                           if n.lower().endswith(img_ext))
        root = ET.fromstring(data)
    else:
        root = ET.parse(path).getroot()
        # 单独传 xml 时，图片通常在同级 images/ 或 images/images/ 下
        for d in (path.parent / "images", path.parent / "images" / "images"):
            if d.is_dir():
                media = sorted(p.name for p in d.iterdir()
                               if p.suffix.lower() in img_ext and p.is_file())
                if media:
                    break

    images = root.findall("image")
    frame_to_name = {}
    if images:
        for idx, img in enumerate(images):
            name = Path(img.get("name") or "").name
            try:
                fid = int(img.get("id"))
            except (TypeError, ValueError):
                fid = idx
            frame_to_name[fid] = name
    elif media:
        # **CVAT 2.x 的 images 任务导出只有 <track>，没有 <image>**：
        # box 的 frame 是任务内绝对帧号，与导出包里按文件名排序的图片一一对应。
        # 不补这层映射会把所有 Track 形状丢弃（convert 静默得到 0 条标注）。
        start = 0
        job = root.find("./meta/job")
        if job is not None:
            try:
                start = int(job.findtext("start_frame") or 0)
            except (TypeError, ValueError):
                start = 0
        for idx, name in enumerate(media):
            frame_to_name[start + idx] = name
        print(f"[info] 导出无 <image> 元素：按包内 {len(media)} 张图片顺序映射 "
              f"frame -> 图片名（start_frame={start}）", flush=True)
    elif root.findall("track"):
        print(f"[warn] {path.name} 只有 <track> 且找不到图片，Track 形状无法映射",
              flush=True)

    out = {n: [] for n in frame_to_name.values()}
    for img in images:
        name = Path(img.get("name") or "").name
        for tag in ("polygon", "box", "points"):
            for el in img.findall(tag):
                s = _shape_from_xml(el, tag)
                if s:
                    out.setdefault(name, []).append(s)

    n_track = 0
    n_track_shapes = 0
    for tr in root.findall("track"):
        n_track += 1
        label = tr.get("label") or ""
        for tag in ("polygon", "box", "points"):
            for el in tr.findall(tag):
                if el.get("outside") == "1":
                    continue
                try:
                    frame = int(el.get("frame"))
                except (TypeError, ValueError):
                    continue
                name = frame_to_name.get(frame)
                if name is None:
                    continue
                s = _shape_from_xml(el, tag, default_label=label)
                if s:
                    out.setdefault(name, []).append(s)
                    n_track_shapes += 1
    if n_track:
        print(f"[info] CVAT Track: {n_track} 条轨迹 / {n_track_shapes} 个逐帧 shape "
              f"（CVAT 插值结果已展开）", flush=True)
    return out


# ---------------------------------------------------------------- DVS 事件面板
def polarity_image(off: np.ndarray, on: np.ndarray) -> np.ndarray:
    """(OFF, ON) 两张计数图 -> 一张极性着色图（BGR）。

    深灰底；OFF 事件画绿、ON 事件画品红。强度按 log1p(count)/log1p(6) 压，
    免得个别热点像素把整幅图冲白。
    """
    def inten(a):
        return np.clip(np.log1p(a.astype(np.float32)) / np.log1p(6.0), 0, 1)

    io, ino = inten(off), inten(on)
    vis = np.full(off.shape + (3,), 30, np.uint8)
    vis[:, :, 1] = np.maximum(vis[:, :, 1], (io * 225).astype(np.uint8))   # OFF 绿
    vis[:, :, 2] = np.maximum(vis[:, :, 2], (ino * 225).astype(np.uint8))  # ON  品红
    vis[:, :, 0] = np.maximum(vis[:, :, 0], (ino * 120).astype(np.uint8))
    return vis


def event_panel_at(dataset: Path, seq: str, t_us: int, half_us: int,
                   win_us: int, win_index, width: int = DVS_W, height: int = DVS_H):
    """[t-half, t+half) 的事件 -> 极性着色图。

    **以 RGB 帧的曝光时刻 t 为中心**，这是 RGB/DVS 时间同步的保证：
    左边的 RGB 拍于 t，右边这张图就是 t 前后各 win/2 的事件。
    事件从数据集的 events/<seq>/<窗口>.npz 里按时间戳重新取（不用事件窗的
    现成图，因为事件窗与 RGB 帧不是同一时刻）。
    """
    lo, hi = t_us - half_us, t_us + half_us
    xs, ys, ps = [], [], []
    for ws, wid in win_index:                 # win_index: [(窗口起点µs, 窗口号), ...]
        if ws >= hi or ws + win_us <= lo:      # 不重叠
            continue
        z = np.load(dataset / "events" / seq / f"{wid:06d}.npz")
        t = z["t"]
        m = (t >= lo) & (t < hi)
        if m.any():
            xs.append(z["x"][m])
            ys.append(z["y"][m])
            ps.append(z["p"][m])
    if not xs:
        return None
    off, on = build_event_frame(np.concatenate(xs), np.concatenate(ys),
                                np.concatenate(ps), width, height)
    return polarity_image(off, on)


def event_panel_from_png(dataset: Path, seq: str, wid: int,
                         width: int = DVS_W, height: int = DVS_H):
    """某**事件窗自己**落盘的事件帧 -> 极性着色图（window 打包单位专用）。

    `ev_frames/<seq>/<id:06d>_evframe.png` 是 (2H, W) 的 16 位灰度 PNG，
    上半 OFF 计数图、下半 ON 计数图（见 dvs_rgb_pipeline.stack_event_frame）。
    直接拆成 (off, on) 交给 polarity_image，配色与 event_panel_at 完全一致。

    与 event_panel_at 的区别：这里**不会**从相邻窗借事件，也不会以 RGB 曝光
    时刻为中心重新积分 —— 画面严格等于该窗 [window_start_us, window_end_us)
    内的事件，所以窗长 5 ms 时拖影也被限制在 5 ms 内。
    """
    p = Path(dataset) / "ev_frames" / seq / f"{int(wid):06d}_evframe.png"
    img = imread_unicode(p, cv2.IMREAD_UNCHANGED)
    if img is None or img.ndim != 2 or img.shape[0] < 2:
        return None
    h = img.shape[0] // 2
    off, on = img[:h], img[h:]
    if off.shape[:2] != (height, width):
        off = cv2.resize(off, (width, height), interpolation=cv2.INTER_NEAREST)
        on = cv2.resize(on, (width, height), interpolation=cv2.INTER_NEAREST)
    return polarity_image(off, on)


# ---------------------------------------------------------------- 打包辅助
def mirror_affine_x(m: np.ndarray, dvs_width: int = DVS_W) -> np.ndarray:
    """把厂商的 dvs_to_rgb 仿射在 x 方向改正（左右镜像）。

    **实测（真机采集数据）：厂商标定给的仿射在 x 上是反的。**
    DVS 事件图相对 RGB 是**左右镜像**的，三处独立证据：
      1. 篮球架背板：RGB 在 DVS 网格 x∈[230,460]，事件边缘却在 x∈[770,1010]
         （≈ 1280 减去前者）；
      2. 树冠：RGB 在左，事件在右；
      3. 无人机：RGB 里从右往左飞，事件里从左往右飞（镜像后方向一致）。

    真实关系：x_rgb = -a·x_dvs + (a·W + b)，W = DVS 宽度（DVS 中心仍对 RGB 中心）。
    标定 yaml 里存的仍是厂商原值（那是「厂商给了什么」的记录），改正在这里做。
    """
    out = np.array(m, dtype=np.float64).copy()
    a, b = out[0, 0], out[0, 2]
    out[0, 0] = -a
    out[0, 2] = a * dvs_width + b
    return out


def uniform_pick(n_total: int, n_want: int):
    """从 range(n_total) 里均匀取 n_want 个下标（不重复）。"""
    if n_want >= n_total:
        return list(range(n_total))
    if n_want <= 0:
        return []
    step = n_total / n_want
    return sorted({min(n_total - 1, int(i * step)) for i in range(n_want)})


def load_extrinsics(path: Path) -> np.ndarray:
    """读 dvs_to_rgb 的 2x3 仿射矩阵（**已做左右镜像改正**，见 mirror_affine_x）。

    兼容性处理（2026-11-27）：厂商标定 json 未提供 affine_matrix 时，
    dvs_rgb_pipeline.write_calibration 会写出 `matrix: null`。旧实现直接
    np.array(None) 得到 0 维数组，下一步 mirror_affine_x 取 out[0, 0] 就抛
    `IndexError: too many indices for array: array is 0-dimensional`，打包中断。

    这里在缺外参时退化为「按图像尺寸等比缩放」的近似 2x3 矩阵，并打印醒目
    警告：**不改写 yaml 数据**（补齐全标定后重跑即自动回到精确矩阵）。
    这样任务能生成，但标注坐标只是近似，不能用于需要精确 DVS 坐标的评测。
    """
    try:
        import yaml
    except ModuleNotFoundError:
        raise SystemExit(
            "当前 Python 缺 PyYAML，无法读取标定 yaml。\n"
            "  推荐：用 WebUI 的解释器运行  "
            "python cvat_sync.py pack ...\n"
            f"  或给当前解释器安装：\"{sys.executable}\" -m pip install PyYAML "
            "-i https://mirrors.huaweicloud.com/repository/pypi/simple "
            "--trusted-host mirrors.huaweicloud.com") from None
    with open(path, encoding="utf8") as f:
        d = yaml.safe_load(f) or {}

    raw = (d.get("dvs_to_rgb") or {}).get("matrix")
    dvs_size = d.get("dvs_image_size") or [DVS_W, DVS_H]
    rgb_size = d.get("rgb_image_size") or [3840, 2160]
    w = int(dvs_size[0]) or DVS_W
    h = int(dvs_size[1]) or DVS_H
    rw = int(rgb_size[0]) or 3840
    rh = int(rgb_size[1]) or 2160

    if raw:
        m = np.array(raw, dtype=np.float64)
    else:
        m = np.array([[rw / w, 0.0, 0.0],
                      [0.0, rh / h, 0.0]], dtype=np.float64)
        print(f"[warn] {path.name}: 缺外参 matrix，退化为缩放矩阵 "
              f"({rw}x{rh} -> {w}x{h})；标注坐标仅为近似，"
              f"请补齐 calibration 后重新打包", flush=True)

    return mirror_affine_x(m, w)


def zip_dir(src: Path, dst: Path):
    """把 src 打成 zip，压缩包根目录直接是 images/ 和 mapping.csv。"""
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        for p in sorted(src.rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(src))


def _clamp_pack(n_unique: int, ratio: float, lo: int, hi: int) -> int:
    """clamp(ceil(n_unique × ratio), lo, hi)，n_unique=0 时返回 0。"""
    if n_unique <= 0:
        return 0
    n = int(math.ceil(n_unique * float(ratio)))
    return max(int(lo), min(int(hi), n))


def compute_pack_plan(dataset: Path, seqs, ratio: float = DEFAULT_RATIO,
                      max_frames: int = DEFAULT_MAX_FRAMES,
                      min_frames: int = DEFAULT_MIN_FRAMES,
                      pack_unit: str = DEFAULT_PACK_UNIT,
                      window_stride: int = DEFAULT_WINDOW_STRIDE) -> dict:
    """根据 manifests 的**实测值**自动算打包帧数，并把中间量与公式全部返回。

    基础量全部从 manifests/<seq>.json 实测读出，不做任何估算：
      n_video_frames  完整视频帧数（mp4 的 stts 帧数）
      n_windows       有效事件窗总数
      n_unique_rgb    按 rgb_frame_index 去重后的不同画面数
      duration_s/fps  视频时长与帧率

    打包单位：
      * rgb    （默认）：候选 = 去重 RGB 画面，n_candidates = n_unique_rgb；
      * window        ：候选 = 每个事件窗一张，配合 window_stride 每 N 窗抽一张，
                        n_candidates = ceil(有效事件窗数 / stride)。

    公式：每序列 n_pack = clamp(ceil(n_candidates × ratio), min_frames, max_frames)
          ratio 默认 1.0（全量），配合 CVAT Track 插值得到全量真值。
    """
    dataset = Path(dataset)
    rgb_root = dataset / "rgb_frames"
    all_seqs = (sorted(d.name for d in rgb_root.iterdir() if d.is_dir())
                if rgb_root.is_dir() else [])
    seqs = [s for s in (list(seqs) if seqs else all_seqs) if s in all_seqs]
    unit = normalize_pack_unit(pack_unit)
    stride = max(1, int(window_stride or 1)) if unit == "window" else 1

    per_seq = {}
    n_video_frames = 0
    n_windows = 0
    n_unique_rgb = 0
    n_candidates = 0
    duration_s = 0.0
    fps_list = []
    window_us = None

    for seq in seqs:
        mp = dataset / "manifests" / f"{seq}.json"
        if not mp.exists():
            continue
        man = json.loads(mp.read_text(encoding="utf8"))
        frames = man.get("frames", [])
        uniq = len({int(f["rgb_frame_index"]) for f in frames})
        n_win = int(man.get("n_valid_windows") or len(frames))
        cand = uniq if unit == "rgb" else int(math.ceil(len(frames) / stride))
        n_pack = _clamp_pack(cand, ratio, min_frames, max_frames)
        dur = int(man.get("video_duration_us") or 0) / 1e6
        per_seq[seq] = {
            "n_video_frames": int(man.get("n_video_frames") or 0),
            "n_windows": n_win,
            "n_unique_rgb": uniq,
            "n_candidates": cand,
            "n_pack": n_pack,
            "fps": round(float(man.get("fps") or 0), 4),
            "duration_s": round(dur, 6),
        }
        n_video_frames += per_seq[seq]["n_video_frames"]
        n_windows += n_win
        n_unique_rgb += uniq
        n_candidates += cand
        duration_s += dur
        if man.get("fps"):
            fps_list.append(float(man["fps"]))
        if window_us is None:
            window_us = int(man.get("window_us") or 33000)

    n_pack_total = sum(v["n_pack"] for v in per_seq.values())
    fps = round(sum(fps_list) / len(fps_list), 4) if fps_list else 0.0
    reuse = n_windows / n_unique_rgb if n_unique_rgb else 0.0
    # 每打包帧实际要覆盖几个事件窗：衡量真值时间精度的关键量
    windows_per_frame = n_windows / n_pack_total if n_pack_total else 0.0
    wus = window_us or 33000

    parts = "；".join(
        "%s: ceil(%d×%.2f)=%d" % (s, v["n_candidates"], ratio, v["n_pack"])
        for s, v in per_seq.items()) or "（无可用序列）"
    head = (
        "打包单位：去重 RGB 画面（rgb）；左 DVS 面板以 RGB 曝光时刻为中心积分，"
        "真值时间精度受 RGB 帧率限制\n"
        "打包帧数 = Σ 每序列 clamp(ceil(该序列不同 RGB 帧数 × 比例), 下限, 上限)\n"
        if unit == "rgb" else
        "打包单位：DVS 事件窗（window）；左侧直接取该窗自己的 ev_frames，"
        "右侧 RGB 仅作对照，真值时间精度 = 抽窗间隔 × 窗长\n"
        "抽窗间隔 window_stride = %d（每 %d 个事件窗抽一张画布）\n"
        "打包帧数 = Σ 每序列 clamp(ceil(ceil(有效事件窗数 / stride) × 比例), 下限, 上限)\n"
        % (stride, stride))
    if unit == "rgb":
        tail = (
            "全量真值口径（ratio=1.0）：\n"
            "  打包全部 %d 张不同画面 → CVAT 建任务时把 Task mode 设为 Interpolation，\n"
            "  用 Track 模式标关键帧，CVAT 自动插值补全每一帧 → 导出后 convert 把标注\n"
            "  按 rgb_frame_index 扩散到全部 %d 个事件窗，得到全量真值。\n"
            "  注意：约 %.2f 个事件窗共用一张图的标注，高速目标会滞后/错位。"
            % (n_unique_rgb, n_windows, windows_per_frame))
    else:
        tail = (
            "全量真值口径（ratio=1.0）：\n"
            "  打包 %d 张画布（每窗一张，间隔 %d）→ CVAT Track 插值 → 导出后\n"
            "  convert 按 window_group 在相邻锚点间线性插值（默认）或复制广播，\n"
            "  仍覆盖全部 %d 个事件窗；每帧覆盖 %.2f 个窗，精度 = %.1f ms。"
            % (n_pack_total, stride, n_windows, windows_per_frame,
               windows_per_frame * wus / 1000.0))
    formula = (
        head
        + "  比例 ratio = %.2f，下限 min_frames = %d，上限 max_frames = %d\n"
          "  逐序列：%s\n"
          "  合计 n_pack = %d（候选 n_candidates = %d）\n"
          "\n"
          "基础量（全部从 manifests 实测读出，不是估算）：\n"
          "  完整视频帧数 n_video_frames = %d（时长 %.3f s，平均 %.4f fps）\n"
          "  有效事件窗   n_windows      = %d（窗口 %d µs，等效 %.2f fps）\n"
          "  去重后不同画面 n_unique_rgb = %d（同一 RGB 帧被约 %.2f 个事件窗复用）\n"
          "  每打包帧覆盖事件窗        = %.2f 窗/帧\n"
          "\n"
        % (ratio, min_frames, max_frames, parts, n_pack_total, n_candidates,
           n_video_frames, duration_s, fps,
           n_windows, wus, 1e6 / wus, n_unique_rgb, reuse, windows_per_frame)
        + tail
    )
    return {
        "n_video_frames": n_video_frames,
        "n_windows": n_windows,
        "n_unique_rgb": n_unique_rgb,
        "n_candidates": n_candidates,
        "n_pack": n_pack_total,
        "duration_s": round(duration_s, 6),
        "fps": fps,
        "window_us": wus,
        "reuse_ratio": round(reuse, 4),
        "windows_per_frame": round(windows_per_frame, 4),
        "pack_unit": unit,
        "window_stride": stride,
        "ratio": ratio,
        "min_frames": min_frames,
        "max_frames": max_frames,
        "per_seq": per_seq,
        "formula": formula,
    }


def _ensure_size(img, w: int = DVS_W, h: int = DVS_H) -> np.ndarray:
    """保证是 (h, w, 3) 的 uint8 BGR；不是就 resize / 补通道 / 造灰底。

    左右两幅画面必须**像素尺寸完全一致**，这是「CVAT 里两个画面大小一致」的硬保证。
    """
    if img is None:
        return np.full((h, w, 3), 30, np.uint8)
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    if img.shape[:2] != (h, w):
        img = cv2.resize(img, (w, h), interpolation=cv2.INTER_LINEAR)
    if img.dtype != np.uint8:
        img = np.clip(img, 0, 255).astype(np.uint8)
    return img


def _pack_readme(plan: dict, layout: str) -> str:
    return (
        "FuseLabel CVAT 任务说明\n"
        "======================\n\n"
        + plan["formula"] + "\n\n"
        "画面布局\n"
        "--------\n"
        + ("左：DVS 事件面板 1280x720 | 右：RGB（已仿射到 DVS 网格）1280x720，\n"
           "     并排合成 2560x720 的同一张画布，两幅画面像素尺寸完全一致。\n"
           "     **标注只在左侧 DVS 上画**：DVS 才是算法掩膜所在的坐标系，\n"
           "     右侧 RGB 仅用于对照确认目标类别（RGB 视场比 DVS 小，\n"
           "     右侧出现黑边的区域一律以左侧 DVS 为准）。\n"
           "     若在右侧画，convert 时会自动平移 -1280 归回 DVS 网格。\n"
           if layout == "side-by-side" else
           "左：RGB 主图画布 | 右：CVAT contextual image（related_images）面板。\n")
        + "\n"
        "标注步骤（全量真值 / CVAT Track 插值）\n"
        "--------------------------------------\n"
        "1. CVAT 新建「图片任务」，上传本 zip，帧数填 %d。\n"
        "2. 建任务的「高级配置」里把 Task mode 设为 Interpolation（有序序列），\n"
        "   否则不能用 Track。CVAT v2.83 的 TaskMode.INTERPOLATION 对 images\n"
        "   任务有效（后端 models.py 明确写着 ordered sequence）。\n"
        "3. 标注时切到 Track 模式：只在关键帧画框/多边形，CVAT 自动把形状\n"
        "   插值到中间每一帧，无需逐帧手标。\n"
        "4. 导出选「CVAT for images 1.1」，导出文件里含 <track> 的逐帧 shape。\n"
        "5. 执行：\n"
        "     python cvat_sync.py convert --dataset <数据集> \\\n"
        "         --tasks <任务输出目录> --export <导出的 zip/xml>\n"
        "   convert 会解析 Track，并把标注按 window_group 扩散到全部 %d 个\n"
        "   事件窗，输出 annotations/<seq>.json（DVS 坐标）与\n"
        "   annotations/rgb/<seq>.json（RGB 原生坐标）两份全量真值。\n\n"
        "说明：CVAT 若只导出关键帧（未展开插值帧），convert 会自动做一层线性\n"
        "兜底插值，保证每张图都有标注。\n\n"
        "打包单位：%s\n"
        % (plan.get("n_frames_actual") or plan["n_pack"], plan["n_windows"],
           plan["formula"].splitlines()[0])
    )


def normalize_shapes_x(shapes, dvs_width: int = DVS_W,
                       canvas_width: int = 2 * DVS_W):
    """并排画布（左 DVS / 右 RGB）导出坐标 -> DVS 网格坐标。

    **纯位置语义**：只看框落在画布的哪一半，与哪一半是 DVS、哪一半是 RGB 无关。

    * 形状完全落在右半边（x ≥ dvs_width）：整体平移 -dvs_width，
      因为右半幅与左半幅是同一张 DVS 网格图（RGB 已仿射到 DVS 网格）。
    * 形状跨越中线：跳过并警告（左右各画了一半，不是有效标注）。
    * 形状在左半边：原样保留（本来就是 DVS 网格坐标）。
    """
    out = []
    for s in shapes:
        pts = s.get("points") or []
        if not pts:
            continue
        xs = [p[0] for p in pts]
        if min(xs) >= dvs_width and max(xs) <= canvas_width:
            t = dict(s)
            t["points"] = [[x - dvs_width, y] for x, y in pts]
            b = s.get("bbox")
            if b:
                t["bbox"] = [b[0] - dvs_width, b[1], b[2] - dvs_width, b[3]]
            out.append(t)
        elif max(xs) > dvs_width:
            # 跨中线：按形状中心归属到一侧并裁剪，避免直接丢标注导致真值空洞
            cx = (min(xs) + max(xs)) / 2.0
            shift = dvs_width if cx >= dvs_width else 0.0
            t = dict(s)
            t["points"] = [[max(0.0, min(float(dvs_width), x - shift)), y]
                           for x, y in pts]
            b = s.get("bbox")
            if b:
                t["bbox"] = [max(0.0, min(float(dvs_width), b[0] - shift)), b[1],
                             max(0.0, min(float(dvs_width), b[2] - shift)), b[3]]
            print(f"[warn] 形状跨越左右画面中线，按中心归属到"
                  f"{'右' if shift else '左'}侧并裁剪：{s.get('label')}", flush=True)
            out.append(t)
        else:
            out.append(s)
    return out


def _same_shape_layout(a, b) -> bool:
    if len(a) != len(b):
        return False
    return all(x.get("label") == y.get("label")
               and x.get("shape") == y.get("shape")
               and len(x.get("points", [])) == len(y.get("points", []))
               for x, y in zip(a, b))


def _lerp_shape(x, y, w):
    out = dict(x)
    out["points"] = [[px + (qx - px) * w, py + (qy - py) * w]
                     for (px, py), (qx, qy) in zip(x["points"], y["points"])]
    xs = [p[0] for p in out["points"]]
    ys = [p[1] for p in out["points"]]
    out["bbox"] = [min(xs), min(ys), max(xs), max(ys)]
    return out


def read_cvat_outside_frames(export: Path):
    """CVAT 导出里 Track 的 `outside="1"` 帧号集合（目标在画面外的**硬边界**）。

    这些帧表示「轨迹到此结束」，不能跨过去插值，否则会在目标缺席的帧上
    凭空补出标注框。返回的是 CVAT 任务内绝对帧号。
    """
    import xml.etree.ElementTree as ET
    export = Path(export)
    if export.is_dir():
        files = sorted(export.rglob("*.zip")) + sorted(export.rglob("*.xml"))
    else:
        files = [export]
    out = set()
    for f in files:
        if f.suffix.lower() == ".zip":
            with zipfile.ZipFile(f) as z:
                root = None
                for n in z.namelist():
                    if n.endswith("annotations.xml"):
                        root = ET.fromstring(z.read(n))
                        break
                if root is None:
                    continue
        elif f.suffix.lower() == ".xml":
            root = ET.parse(f).getroot()
        else:
            continue
        for tr in root.findall("track"):
            for tag in ("polygon", "box", "points"):
                for el in tr.findall(tag):
                    if el.get("outside") == "1":
                        try:
                            out.add(int(el.get("frame")))
                        except (TypeError, ValueError):
                            pass
    return out


def interpolate_frame_shapes(ordered_names, shapes_by_name, boundaries=None):
    """CVAT 只导出 Track 关键帧时的兜底插值：把空缺帧补全。

    返回 (补全后的 {name: shapes}, 补了几帧)。

    * 默认（无 `outside` 边界）沿用「复制最近锚帧」，兼容只有单个关键帧的
      Track；一旦导出里出现轨迹终点边界，切到**严格模式**：只在两个锚帧
      之间补，不向前/向后外推，也不跨界。
    * `boundaries`（可选）：`outside="1"` 对应的图片名集合，是硬边界，
      轨迹不能跨界插值；边界之间按段独立处理。
    """
    filled = {n: list(shapes_by_name.get(n) or []) for n in ordered_names}
    bounds = set(boundaries or ())
    strict = bool(bounds)
    # 按硬边界把序列拆成互不跨越的连续段
    runs, cur = [], []
    for n in ordered_names:
        cur.append(n)
        if n in bounds:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)

    n_filled = 0
    for run in runs:
        anchors = [i for i, n in enumerate(run) if filled[n]]
        if not anchors or len(anchors) == len(run):
            continue
        for i, name in enumerate(run):
            if filled[name]:
                continue
            prev = max((a for a in anchors if a < i), default=None)
            nxt = min((a for a in anchors if a > i), default=None)
            if strict and (prev is None or nxt is None):
                continue                  # 目标缺席区间：保持空标注
            src = None
            if prev is not None and nxt is not None:
                a, b = filled[run[prev]], filled[run[nxt]]
                if _same_shape_layout(a, b):
                    w = (i - prev) / float(nxt - prev)
                    src = [_lerp_shape(x, y, w) for x, y in zip(a, b)]
            if src is None:
                ref = prev if prev is not None else nxt
                src = copy.deepcopy(filled[run[ref]])
            if src:
                filled[name] = src
                n_filled += 1
    return filled, n_filled


def _window_id(frame_id: str) -> int:
    """`<seq>_<6位窗序号>` -> 窗序号（事件窗网格上的绝对时间轴）。"""
    try:
        return int(str(frame_id).rsplit("_", 1)[-1])
    except (TypeError, ValueError):
        return -1


def anchor_interpolation(maps, frames):
    """「DVS 事件窗 + 抽窗间隔 > 1」时，在相邻锚点之间线性插值出中间窗的真值。

    * 输入 `maps`：`image_name -> mapping.csv 行`；`frames`：已归一/兜底插值过的
      `image_name -> [shapes]`。
    * 返回 `{frame_id: [shapes]}`，只包含**被插值/被复制出来**的窗；锚点窗本身
      不出现在结果里，继续用它自己的标注。
    * 时间轴用窗序号（事件窗等间隔，序号差 ∝ 时间差），因此跨 CVAT 任务段也
      能连续插值，不会在段边界留空洞。
    * 只有相邻锚点**形状布局一致**（label / shape / 点数相同）才做线性插值；
      目标缺席（一侧为空）时保守复制前锚点的形状，绝不跨缺席区间造框。
    * stride=1 时每个 `window_group` 只有一个窗，直接返回空 dict，
      与旧版复制广播的输出完全一致。
    """
    by_seq = {}
    for name, row in maps.items():
        if row.get("pack_unit") != "window":
            continue
        grp = [x for x in (row.get("window_group") or "").split("|") if x]
        if not grp:
            continue
        fid = row.get("frame_id") or ""
        wid = _window_id(fid)
        if wid < 0:
            continue
        by_seq.setdefault(row.get("seq") or "", []).append((wid, name, grp))

    out = {}
    for _seq, anchors in by_seq.items():
        anchors.sort(key=lambda a: a[0])
        # 全是单窗分组（stride=1）：没有可插值的中间窗
        if all(len(g) <= 1 for _w, _n, g in anchors):
            continue
        for i, (a_wid, a_name, a_grp) in enumerate(anchors):
            a_shapes = frames.get(a_name) or []
            nxt = anchors[i + 1] if i + 1 < len(anchors) else None
            b_wid = nxt[0] if nxt else None
            b_shapes = frames.get(nxt[1]) or [] if nxt else None
            linear = (b_wid is not None and b_wid > a_wid
                      and a_shapes and b_shapes
                      and _same_shape_layout(a_shapes, b_shapes))
            for tf in a_grp:
                t_wid = _window_id(tf)
                if t_wid == a_wid:
                    continue                      # 锚点窗用自己的标注
                if linear:
                    w = (t_wid - a_wid) / float(b_wid - a_wid)
                    w = min(1.0, max(0.0, w))
                    out[tf] = [_lerp_shape(x, y, w)
                               for x, y in zip(a_shapes, b_shapes)]
                elif b_shapes is None or a_shapes:
                    # 尾段锚点 / 目标在一侧缺席：保守复制前锚点，不凭空造框
                    out[tf] = copy.deepcopy(a_shapes)
    return out


# ---------------------------------------------------------------- pack: DS
def pack_ds(dataset: Path, out: Path, seqs, per_seq=None, *,
            ratio: float = DEFAULT_RATIO,
            max_frames: int = DEFAULT_MAX_FRAMES,
            min_frames: int = DEFAULT_MIN_FRAMES,
            layout: str = "side-by-side",
            auto_frames: bool = True,
            task_name: str = None,
            group_size: int = DEFAULT_GROUP_SIZE,
            min_tail: int = DEFAULT_MIN_TAIL,
            pack_unit: str = DEFAULT_PACK_UNIT,
            window_stride: int = DEFAULT_WINDOW_STRIDE):
    """把数据集里的 DS 序列合成 CVAT 任务（images 任务）。

    **任务名 / zip 名 = 原序列（视频）文件名**：WebUI 按单序列打包时显式传
    `task_name=seq`；命令行未指定时退化为数据集目录名（保持旧行为）。

    * 打包帧数由 `compute_pack_plan()` 按完整视频真实帧数自动算（默认全量）。
    * **按连续时间切成若干段**（`group_size`，默认 100 帧/段），每段一个
      CVAT 任务。尾段若小于 `min_tail`（默认 10 帧）就并入前一段，避免出现
      只有几帧的任务包；因此单段最多 group_size + min_tail 帧。CVAT 的 chunk_size 按单帧面积自动算（2560x720 -> 40 帧/块），
      浏览器会累积已加载 chunk，内存随任务总帧数增长，所以长序列必须分段。
      分段**不丢数据**：所有 RGB 画面仍被打包（分到不同段），window_group
      扩散后仍覆盖全部事件窗，全量真值不打折。
    * 每个素材帧 = 左右并排等大的画布（**左 DVS / 右 RGB**，各 1280x720）。
    * `pack_unit="rgb"`（默认）：候选 = 去重 RGB 画面，左面板以 RGB 曝光时刻
      为中心积分；`pack_unit="window"`：候选 = 每个事件窗，左面板直接取该窗
      的 ev_frames，右侧 RGB 仅作对照，`window_stride` 可每 N 窗抽一张。
    * 图片名带全局序号前缀，保证 CVAT 的帧序 = 时间序（Track 插值的前提）。
    * mapping.csv 里带 `window_group`：rgb 单位下是该 RGB 帧对应的**全部事件窗**；
      window 单位下是锚点窗负责的**连续事件窗**（stride=1 时退化为单窗）。
      convert 靠它把标注扩散成全量真值；`window_group_times` 给出每窗各自
      的 RGB 曝光时刻，避免广播后时间字段被锚点覆盖。
    """
    dataset = Path(dataset)
    rgb_root = dataset / "rgb_frames"
    if not rgb_root.is_dir():
        raise SystemExit(f"{dataset} 里没有 rgb_frames/，不是数据集目录")
    all_seqs = sorted(d.name for d in rgb_root.iterdir() if d.is_dir())
    seqs = [s for s in (list(seqs) if seqs else all_seqs) if s in all_seqs]
    if not seqs:
        raise SystemExit(f"{dataset} 里没有可用序列")

    plan = compute_pack_plan(dataset, seqs, ratio, max_frames, min_frames,
                             pack_unit=pack_unit, window_stride=window_stride)
    unit = plan["pack_unit"]
    stride = plan["window_stride"]
    plan["layout"] = layout
    plan["auto_frames"] = bool(auto_frames)
    plan["manual_per_seq"] = None if auto_frames else int(per_seq or 0)
    plan["group_size"] = int(group_size or 0)
    plan["min_tail"] = max(0, int(min_tail or 0))

    # 任务名 = 原序列（视频）文件名，保证 CVAT 里一个任务对应一段原始视频
    base_name = (task_name or "").strip() or dataset.name or "DS"
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)

    results = []
    for seq in seqs:
        man_path = dataset / "manifests" / f"{seq}.json"
        extr = dataset / "calibration" / seq / "extrinsics_dvs_rgb.yaml"
        if not man_path.exists() or not extr.exists():
            print(f"[skip] {seq}: 缺 manifest 或标定")
            continue

        M = load_extrinsics(extr)
        man = json.loads(man_path.read_text(encoding="utf8"))
        win_us = int(man["window_us"])
        frames = man["frames"]

        frames = sorted(frames, key=lambda f: int(f["id"]))
        win_index = sorted((int(f["window_start_us"]), int(f["id"])) for f in frames)
        by_rgb = {}
        rgb_group = {}
        for fr in frames:
            ri = int(fr["rgb_frame_index"])
            by_rgb.setdefault(ri, fr)
            rgb_group.setdefault(ri, []).append(f"{seq}_{int(fr['id']):06d}")

        if unit == "window":
            # 一个事件窗 = 一张画布；抽窗间隔在「窗序号」网格上取样
            cand = frames
            grid = list(range(0, len(cand), stride))
        else:
            cand = sorted(by_rgb.values(), key=lambda f: int(f["rgb_time_us"]))
            grid = list(range(len(cand)))

        n_want = (plan["per_seq"][seq]["n_pack"] if auto_frames
                  else int(per_seq or 0))
        # 在候选网格上均匀取样；rgb / stride=1 时与旧的 uniform_pick 完全一致
        pick = [grid[i] for i in uniform_pick(len(grid), n_want)]
        # 每个锚点负责到「下一个锚点」之前的连续事件窗（跨段也不断），
        # 保证 window_stride>1 时广播后仍覆盖全部事件窗
        next_anchor = {}
        for _j, _i in enumerate(pick):
            next_anchor[_i] = pick[_j + 1] if _j + 1 < len(pick) else len(cand)

        # 按连续时间柔性分段：每段最多 gs 帧，过小尾段并入上一段
        gs = int(group_size or 0)
        sizes = segment_sizes(len(pick), gs, min_tail)
        segs, off = [], 0
        for k in sizes:
            segs.append(pick[off:off + k])
            off += k

        # 一个序列 = 一个任务家族。序列只有一个时用原序列名（与旧行为一致）；
        # 多个序列时按序列名分开（一个 CVAT 任务本来就只该是一条有序序列）。
        multi_seq = len(seqs) > 1
        gidx = 0          # 跨段连续的全局帧号：保证 convert 的时间序不乱
        for si, seg in enumerate(segs, 1):
            if multi_seq:
                task_name_i = seq if len(segs) == 1 else f"{seq}_p{si:02d}"
            else:
                task_name_i = base_name if len(segs) == 1 else f"{base_name}_p{si:02d}"
            work = out / task_name_i
            if work.exists():
                shutil.rmtree(work)
            (work / "images").mkdir(parents=True)

            rows = []
            for i in seg:
                fr = cand[i]
                wid = int(fr["id"])
                t_rgb = int(fr["rgb_time_us"])
                img = imread_unicode(dataset / "rgb_frames" / seq / f"{wid:06d}_rgb.jpg")
                if img is None:
                    continue
                # dst(dvs_x,dvs_y) = rgb(M · [dvs_x, dvs_y, 1])。
                # warpAffine 默认会把矩阵取逆，所以要显式加 WARP_INVERSE_MAP。
                comp = cv2.warpAffine(img, M, (DVS_W, DVS_H),
                                      flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                                      borderMode=cv2.BORDER_CONSTANT,
                                      borderValue=(0, 0, 0))
                comp = _ensure_size(comp)
                if unit == "window":
                    # 该事件窗自己的事件帧：严格 [窗起, 窗末) 的事件，不借邻窗、
                    # 不以 RGB 曝光时刻为中心，拖影被限制在一个窗长内
                    panel = event_panel_from_png(dataset, seq, wid)
                else:
                    panel = event_panel_at(dataset, seq, t_rgb, win_us // 2,
                                           win_us, win_index)
                panel = _ensure_size(panel)
                # panel 为 None 时 _ensure_size 会造一张深灰底，左右依然等大

                if layout == "side-by-side":
                    # **左 DVS / 右 RGB**：标注只在左侧 DVS 画（算法掩膜坐标系），
                    # 右侧 RGB 仅作对照。坐标归一是纯位置语义，左右互换不影响。
                    canvas = np.hstack([panel, comp])
                    cv2.line(canvas, (DVS_W, 0), (DVS_W, DVS_H - 1),
                             (255, 255, 255), 1)
                    main_img, canvas_w = canvas, 2 * DVS_W
                else:
                    main_img, canvas_w = comp, DVS_W

                ri = int(fr["rgb_frame_index"])
                name = (f"{gidx:06d}__{seq}__w{wid:06d}.jpg" if unit == "window"
                        else f"{gidx:06d}__{seq}__{ri:06d}.jpg")
                imwrite_unicode(work / "images" / name, main_img,
                                [cv2.IMWRITE_JPEG_QUALITY, 92])

                if layout == "related":
                    stem = name[:-len(".jpg")]
                    d = work / "images" / "related_images" / f"{stem}_jpg"
                    d.mkdir(parents=True, exist_ok=True)
                    imwrite_unicode(d / f"{stem}_dvs.png", panel)

                if unit == "window":
                    # 锚点窗 -> 负责的连续事件窗（stride=1 时就是自己）
                    k_end = next_anchor[i]
                    group = [f"{seq}_{int(cand[k]['id']):06d}"
                             for k in range(i, k_end)]
                    times = [str(int(cand[k]["rgb_time_us"]))
                             for k in range(i, k_end)]
                    home_id, fid = wid, f"{seq}_{wid:06d}"
                    group_str, times_str = "|".join(group), "|".join(times)
                else:
                    home = min(frames, key=lambda f: abs(
                        int(f["window_start_us"]) + win_us // 2 - t_rgb))
                    home_id = int(home["id"])
                    fid = f"{seq}_{home_id:06d}"
                    group_str, times_str = "|".join(rgb_group[ri]), ""
                rows.append([name, seq, ri, t_rgb, wid, home_id,
                             fid, gidx, layout,
                             DVS_W, canvas_w, group_str,
                             len(cand), n_want,
                             task_name_i, unit, times_str])
                gidx += 1
                if len(rows) % 100 == 0:
                    print(f"[pack] {task_name_i}: 已生成 {len(rows)} 帧…", flush=True)

            with open(work / "mapping.csv", "w", newline="", encoding="utf8") as f:
                w = csv.writer(f)
                w.writerow(["image_name", "seq", "rgb_frame_index", "rgb_time_us",
                            "window_id", "home_window_id", "frame_id", "global_frame",
                            "layout", "dvs_width", "canvas_width", "window_group",
                            "n_unique_rgb", "n_pack_seq", "task_name",
                            "pack_unit", "window_group_times"])
                for r in rows:
                    w.writerow(r)

            plan_i = dict(plan)
            plan_i["task_name"] = task_name_i
            plan_i["seq"] = seq
            plan_i["segment_index"] = si
            plan_i["n_segments"] = len(segs)
            plan_i["n_frames_actual"] = len(rows)
            (work / "plan.json").write_text(
                json.dumps(plan_i, ensure_ascii=False, indent=2), encoding="utf8")
            (work / "README.txt").write_text(_pack_readme(plan_i, layout),
                                             encoding="utf8")

            zip_path = out / f"{task_name_i}.zip"
            zip_dir(work, zip_path)
            print(f"[ok] {task_name_i}: 段 {si}/{len(segs)} · {len(rows)} 帧 "
                  f"({layout}) -> {zip_path}", flush=True)
            results.append({"task_name": task_name_i, "n_frames": len(rows),
                            "segment_index": si, "n_segments": len(segs),
                            "zip": str(zip_path), "plan": plan_i})

    if not results:
        raise SystemExit(f"{dataset} 里没有可打包的序列")
    plan["n_frames_actual"] = sum(r["n_frames"] for r in results)
    plan["tasks"] = [{"task_name": r["task_name"], "n_frames": r["n_frames"],
                      "segment_index": r["segment_index"],
                      "n_segments": r["n_segments"], "zip": r["zip"]}
                     for r in results]
    (out / "plan.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf8")
    print(plan["formula"], flush=True)
    print(f"[ok] 共 {len(results)} 个 CVAT 任务 / {plan['n_frames_actual']} 帧 "
          f"-> {out}", flush=True)
    return results


# ---------------------------------------------------------------- pack: FRED
def pack_fred(fred_root: Path, out: Path, seq: str, n_frames: int, n_runs: int = 4):
    """FRED：RGB 与事件帧逐帧 1:1，直接用 RGB 原图标注。

    帧映射表里带上事件帧 µs 与上游 coordinates.txt 的时间戳，
    convert 时可以把新标注写回 FRED 的 coordinates 格式喂给 FB_Separation。

    取帧方式：**连续段**（默认 4 段 × 每段 n_frames/n_runs 帧），且优先落在
    上游有标注（无人机在场）的区间。必须连续——稀疏抽样标注会让「簇在 ±2 帧内
    匹配不到标注」的虚警判据把未标注区段全算成虚警，FA 就不可比了。
    """
    # FRED 解压后可能是 <root>/110/110/RGB（官方 zip 自带一层同名目录）
    root = fred_root / seq
    for cand in (root, root / seq):
        if (cand / "RGB").is_dir() and (cand / "Event" / "Frames").is_dir():
            root = cand
            break
    else:
        raise SystemExit(f"{fred_root / seq} 下找不到 RGB/ 与 Event/Frames/")

    rgb_dir = root / "RGB"
    ev_dir = root / "Event" / "Frames"

    rgbs = sorted(p for p in rgb_dir.glob("*.jpg"))
    evs = sorted((int(re.search(r"_(\d+)\.png$", p.name).group(1))
                  for p in ev_dir.glob("*.png")))
    if len(rgbs) != len(evs):
        raise SystemExit(f"RGB({len(rgbs)}) 与事件帧({len(evs)}) 数量不一致")

    # 上游标注：<秒>: x1,y1,x2,y2,class_id,class_name
    upstream = {}
    cpath = root / "coordinates.txt"
    if cpath.exists():
        for line in cpath.read_text(encoding="utf8").splitlines():
            line = line.strip()
            if not line:
                continue
            ts, rest = line.split(":", 1)
            upstream[round(float(ts) * 1e6)] = [
                float(v) for v in rest.split(",")[:4]]

    # 连续段：优先落在上游有标注（无人机在场）的帧区间内
    ann = [i for i, us in enumerate(evs) if us in upstream]
    run_len = max(1, n_frames // max(1, n_runs))
    picks = []
    if len(ann) >= run_len:
        for r in range(n_runs):
            s = ann[int(r * (len(ann) - run_len) / max(1, n_runs - 1))]
            picks.extend(range(s, s + run_len))
    else:
        picks = uniform_pick(len(rgbs), n_frames)
    picks = sorted(set(picks))

    work = out / f"FRED_{seq}"
    if work.exists():
        shutil.rmtree(work)
    (work / "images").mkdir(parents=True)

    rows = []
    for i in picks:
        us = evs[i]
        shutil.copyfile(rgbs[i], work / "images" / f"frame_{us:09d}.jpg")
        box = upstream.get(us)
        rows.append([f"frame_{us:09d}.jpg", i, us,
                     "" if box is None else
                     ",".join(f"{v:.2f}" for v in box)])

    with open(work / "mapping.csv", "w", newline="", encoding="utf8") as f:
        w = csv.writer(f)
        w.writerow(["image_name", "event_index", "time_us", "upstream_box"])
        w.writerows(rows)

    zip_dir(work, out / f"FRED_{seq}.zip")
    n_pos = sum(1 for r in rows if r[3])
    print(f"[ok] FRED {seq}: {len(rows)} 帧（{n_runs} 段连续，其中 {n_pos} 帧"
          f"上游有标注）-> {out / f'FRED_{seq}.zip'}")
    return [{"task_name": f"FRED_{seq}", "n_frames": len(rows), "plan": None}]


# ---------------------------------------------------------------- convert
def _to_rgb(shape: dict, M: np.ndarray) -> dict:
    """DVS 网格坐标 -> RGB 原生坐标（dvs_to_rgb 仿射）。"""
    out = dict(shape)
    out["points"] = [[float(M[0, 0] * x + M[0, 1] * y + M[0, 2]),
                      float(M[1, 0] * x + M[1, 1] * y + M[1, 2])]
                     for x, y in shape["points"]]
    xs = [p[0] for p in out["points"]]
    ys = [p[1] for p in out["points"]]
    out["bbox"] = [min(xs), min(ys), max(xs), max(ys)]
    return out


def _seq_doc(dataset: Path, seq: str, per_frame: dict,
             overwrite_all: bool = False,
             scope: Optional[set] = None) -> dict:
    """序列的标注文档：帧清单优先用数据集自己的 annotations/<seq>.json。

    overwrite_all=True（全量真值模式）时**显式覆盖每一帧**（包括空标注），
    避免重复 convert 时旧标注残留；False 保持旧行为（只在有新标注时覆盖）。

    **scope**（可选）：本次 convert 真正覆盖到的 frame_id 集合。分段打包后
    一个序列有多个 CVAT 任务，可能只导出了其中几段 —— 此时段外的帧不属于
    本次结果，必须保留上一次 convert 写入的标注，不能被清空。
    """
    p = dataset / "annotations" / f"{seq}.json"
    if p.exists():
        doc = json.loads(p.read_text(encoding="utf8"))
        for fr in doc["frames"]:
            fid = fr["frame_id"]
            if scope is not None and fid not in scope:
                continue          # 不在本次范围内：保留既有标注
            ss = per_frame.get(fid)
            if overwrite_all:
                fr["annotations"] = list(ss or [])
            elif ss:
                fr["annotations"] = ss
        return doc
    return {"sequence_id": seq,
            "frames": [{"frame_id": fid, "annotations": ss}
                       for fid, ss in sorted(per_frame.items())]}


def convert(dataset: Path, tasks: Path, export: Path, out: Path,
            full_gt: bool = True, interpolate: bool = True,
            anchor_interp: str = "auto"):
    """CVAT 导出 -> 数据集标注文件（**两份**：DVS 坐标 + RGB 坐标）。

    * `read_cvat_xml()` 解析普通 shape 与 CVAT Track 的逐帧 shape。
    * 并排布局的导出坐标用 `normalize_shapes_x()` 归一回 DVS 网格。
    * 全量真值（full_gt=True）：把每张图的标注按 mapping.csv 的 `window_group`
      扩散到**复用同一张 RGB 的全部事件窗**（rgb 打包单位），或扩散到锚点窗
      负责的连续事件窗（window 打包单位 + 抽窗间隔），并显式覆盖所有帧。
      stride=1 时 `window_group` 只有一个窗，相当于不做广播但仍是全量真值。
      `anchor_interp=auto|linear` 时，window+stride>1 的锚点之间不再复制同一组
      框，而是按窗序号在相邻锚点形状之间**线性插值**（`anchor_interpolation()`）。
    * CVAT 只导出关键帧时，`interpolate_frame_shapes()` 做线性兜底插值。
    * DS 序列：回填 annotations/<seq>.json（DVS 网格）+ annotations/rgb/
      <seq>.json（RGB 原生）；汇总 out/dvs.json 与 out/rgb.json。
    * FRED 序列：另写一份 FRED coordinates 格式（秒: x1,y1,x2,y2,...）
    """
    frames = read_cvat_xml(export)

    # 读所有 mapping.csv：image_name -> 行
    maps = {}
    for m in tasks.rglob("mapping.csv"):
        with open(m, encoding="utf8") as f:
            for row in csv.DictReader(f):
                maps[row["image_name"]] = row

    # **先做并排画布的坐标归一，再做帧间插值**。顺序不能反：
    # 否则「左关键帧 -> 右关键帧」的插值中间态会横跨中线被判为无效形状丢弃，
    # 全量真值就会出现空洞。归一后所有形状都在同一套 DVS 网格坐标里插值。
    for name in list(frames.keys()):
        row = maps.get(name)
        if row and row.get("layout") == "side-by-side":
            frames[name] = normalize_shapes_x(
                frames[name], int(row.get("dvs_width") or DVS_W),
                int(row.get("canvas_width") or 2 * DVS_W))

    # 任务帧顺序（按 global_frame，其次文件名）＝时间序，插值与 Track 都依赖它
    ordered = sorted((n for n in frames if n in maps),
                     key=lambda n: (int(maps[n].get("global_frame") or 0), n))
    if interpolate and ordered:
        # **按任务（= 段）分组插值**：分段打包后每段是独立的 CVAT 任务，
        # 跨段插值会把上一段的形状拖到下一段，产生不存在的标注。
        by_task = {}
        for n in ordered:
            by_task.setdefault(maps[n].get("task_name") or "_", []).append(n)
        # outside="1" 的帧是轨迹终点，转成图片名作为插值的硬边界
        outside = read_cvat_outside_frames(export)
        boundaries = set()
        for n, row in maps.items():
            try:
                gf = int(row.get("global_frame") or -1)
            except (TypeError, ValueError):
                gf = -1
            if gf in outside:
                boundaries.add(n)
        if boundaries:
            print(f"[info] Track 终点边界 {len(boundaries)} 帧：不跨越插值", flush=True)
        filled_total = 0
        for _tk, names in by_task.items():
            # 注意：interpolate_frame_shapes 只返回本组的帧，**不能**用它整体
            # 替换 frames，否则其它段的帧会被丢掉。逐组回填即可。
            sub, n_filled = interpolate_frame_shapes(names, frames, boundaries)
            for _k, _v in sub.items():
                frames[_k] = _v
            filled_total += n_filled
        if filled_total:
            print(f"[ok] 关键帧兜底插值补全 {filled_total} 帧", flush=True)

    interp = (anchor_interpolation(maps, frames)
              if anchor_interp in ("auto", "linear") else {})
    if interp:
        print(f"[info] 锚点线性插值补全 {len(interp)} 个中间事件窗"
              f"（{anchor_interp} 模式，不再是复制广播）", flush=True)

    grouped = {}    # seq -> {frame_id: [shapes]}   （DS 用，DVS 网格坐标）
    scope = {}      # seq -> set(frame_id)          本次 convert 覆盖到的帧
    t_by_frame = {}  # frame_id -> RGB 曝光时刻（µs，序列内）
    fred_rows = []  # (time_us, bbox, label)        （FRED 用）
    for name, shapes in frames.items():
        row = maps.get(name)
        if row is None:
            continue
        if "time_us" in row:          # FRED
            if not shapes:
                continue
            us = int(row["time_us"])
            for s in shapes:
                fred_rows.append((us, s["bbox"], s["label"]))
        else:                          # DS
            seq = row["seq"]
            fid = row.get("frame_id") or f"{seq}_{row.get('window_id', 0):06d}"
            if full_gt and row.get("window_group"):
                targets = [x for x in row["window_group"].split("|") if x]
            else:
                targets = [fid]
            # window 打包单位下，每个目标窗有各自的 RGB 曝光时刻；广播时不能
            # 让锚点的时间覆盖掉被扩散窗自己的时间（旧 mapping.csv 无此列）
            times = ([x for x in (row.get("window_group_times") or "").split("|") if x]
                     if row.get("pack_unit") == "window" else [])
            for j, tf in enumerate(targets):
                bucket = grouped.setdefault(seq, {}).setdefault(tf, [])
                bucket.extend(interp.get(tf, shapes))
                scope.setdefault(seq, set()).add(tf)
                if j < len(times) and re.fullmatch(r"-?\d+", times[j]):
                    t_by_frame[tf] = int(times[j])
                elif row.get("rgb_time_us"):
                    t_by_frame[tf] = int(row["rgb_time_us"])

    out.mkdir(parents=True, exist_ok=True)
    rgb_dir = dataset / "annotations" / "rgb"
    rgb_dir.mkdir(parents=True, exist_ok=True)

    docs_dvs, docs_rgb = {}, {}
    coverage = {}
    for seq, per_frame in grouped.items():
        # DVS 网格坐标：回填数据集自己的 annotations/<seq>.json
        doc = _seq_doc(dataset, seq, per_frame, overwrite_all=full_gt,
                       scope=scope.get(seq))
        docs_dvs[seq] = doc
        n_lab = sum(1 for f in doc["frames"] if f.get("annotations"))
        coverage[seq] = {"labeled": n_lab, "total": len(doc["frames"])}
        apath = dataset / "annotations" / f"{seq}.json"
        if apath.exists():
            apath.write_text(json.dumps(doc, ensure_ascii=False, indent=2),
                             encoding="utf8")
            print(f"[ok] {apath}: 全量真值 {n_lab}/{len(doc['frames'])} 帧",
                  flush=True)

        # RGB 原生坐标：dvs_to_rgb 仿射（缺标定的序列就当 1:1）
        extr = dataset / "calibration" / seq / "extrinsics_dvs_rgb.yaml"
        M = load_extrinsics(extr) if extr.exists() else np.array(
            [[1, 0, 0], [0, 1, 0]], dtype=np.float64)
        rdoc = json.loads(json.dumps(doc))
        for fr in rdoc["frames"]:
            if fr.get("annotations"):
                fr["annotations"] = [_to_rgb(s, M) for s in fr["annotations"]]
        docs_rgb[seq] = rdoc
        rpath = rgb_dir / f"{seq}.json"
        rpath.write_text(json.dumps(rdoc, ensure_ascii=False, indent=2),
                         encoding="utf8")

    # 两份汇总：DVS 坐标 / RGB 坐标（带 RGB 曝光时刻，方便按时间对齐评测）
    for fname, docs, cs in (
            ("dvs.json", docs_dvs, "dvs_grid 1280x720（= 算法掩膜坐标系）"),
            ("rgb.json", docs_rgb,
             "rgb native（RGB 原生分辨率，用 dvs_to_rgb 仿射换算）"),
    ):
        seqs = {}
        for seq, doc in docs.items():
            frames_out = []
            for fr in doc["frames"]:
                fr = dict(fr)
                if fr["frame_id"] in t_by_frame:
                    fr["rgb_time_us"] = t_by_frame[fr["frame_id"]]
                frames_out.append(fr)
            seqs[seq] = {"sequence_id": seq, "frames": frames_out}
        p = out / fname
        p.write_text(json.dumps({
            "coordinate_system": cs,
            "source": "CVAT export",
            "full_ground_truth": full_gt,
            "coverage": coverage,
            "sequences": seqs,
        }, ensure_ascii=False, indent=2), encoding="utf8")
        print(f"[ok] {p}: {len(seqs)} 个序列", flush=True)

    if fred_rows:
        fp = out / "fred_coordinates.txt"
        fp.write_text("\n".join(
            f"{us / 1e6:.6f}: " + ",".join(f"{v:.2f}" for v in bbox)
            + f",0,{label}" for us, bbox, label in sorted(fred_rows)),
            encoding="utf8")
        print(f"[ok] {fp}: {len(fred_rows)} 行", flush=True)


# ---------------------------------------------------------------- selftest
def selftest():
    """convert 的往返自检：造一份 CVAT 导出 xml + mapping.csv，验证回填结果。

    覆盖：DVS 网格坐标回填、DVS -> RGB 仿射换算、RGB 曝光时刻随标注落盘、
    两份汇总，以及新增的 Track 解析 / 并排坐标归一 / 全量真值扩散 / 兜底插值。
    """
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        ds = td / "ds"
        (ds / "annotations").mkdir(parents=True)

        def mk_seq(seq, n=2):
            (ds / "annotations" / f"{seq}.json").write_text(json.dumps({
                "sequence_id": seq,
                "frames": [
                    {"frame_id": f"{seq}_{i:06d}", "timestamp_us": i * 50000,
                     "annotations": []}
                    for i in range(n)
                ],
            }), encoding="utf8")

        # SEQ_A 有标定（厂商原值 + 左右镜像改正），SEQ_B 无标定 -> RGB 就是 1:1
        mk_seq("SEQ_A")
        mk_seq("SEQ_B")
        cal = ds / "calibration" / "SEQ_A"
        cal.mkdir(parents=True)
        (cal / "extrinsics_dvs_rgb.yaml").write_text(
            "dvs_to_rgb:\n  matrix:\n"
            "    - [3.3517241379310345, 0.0, -225.103448]\n"
            "    - [0.0, 3.3517241379310345, -126.620689655]\n"
            "dvs_image_size:\n  - 1280\n  - 720\n", encoding="utf8")

        # mapping.csv：任务帧名用 RGB 帧号，frame_id 指向归档用的事件窗
        for task, seq in (("DS", "SEQ_A"), ("DS_b", "SEQ_B")):
            d = td / "tasks" / task
            d.mkdir(parents=True)
            with open(d / "mapping.csv", "w", newline="", encoding="utf8") as f:
                w = csv.writer(f)
                w.writerow(["image_name", "seq", "rgb_frame_index",
                            "rgb_time_us", "window_id", "home_window_id",
                            "frame_id"])
                w.writerow([f"{seq}__000000.jpg", seq, 0, 74114, 0, 0,
                            f"{seq}_000000"])
                w.writerow([f"{seq}__000001.jpg", seq, 1, 141118, 1, 1,
                            f"{seq}_000001"])

        xml = """<?xml version="1.0" encoding="utf-8"?>
<annotations><version>1.1</version><meta/>
 <image id="0" name="SEQ_A__000000.jpg" width="1280" height="720">
  <polygon label="drone" occluded="0" points="600.0,300.0 660.0,300.0 660.0,360.0 600.0,360.0" z_order="0"/>
 </image>
 <image id="1" name="SEQ_A__000001.jpg" width="1280" height="720">
  <box label="person" occluded="0" xtl="700.00" ytl="400.00" xbr="760.00" ybr="460.00" z_order="0"/>
 </image>
 <image id="2" name="SEQ_B__000000.jpg" width="1280" height="720">
  <polygon label="drone" occluded="0" points="10.0,20.0 30.0,20.0 30.0,40.0" z_order="0"/>
 </image>
 <image id="3" name="SEQ_B__000001.jpg" width="1280" height="720">
  <box label="person" occluded="0" xtl="5.00" ytl="6.00" xbr="15.00" ybr="16.00" z_order="0"/>
 </image>
</annotations>"""
        xp = td / "annotations.xml"
        xp.write_text(xml, encoding="utf8")

        convert(ds, td / "tasks", xp, td / "out", full_gt=False,
                interpolate=False)

        def ann(seq, i):
            doc = json.loads((ds / "annotations" / f"{seq}.json")
                             .read_text(encoding="utf8"))
            return doc["frames"][i]["annotations"]

        a0, a1 = ann("SEQ_A", 0), ann("SEQ_A", 1)
        assert len(a0) == 1 and a0[0]["label"] == "drone", a0
        assert a0[0]["shape"] == "polygon" and len(a0[0]["points"]) == 4, a0
        assert a0[0]["bbox"] == [600.0, 300.0, 660.0, 360.0], a0
        assert len(a1) == 1 and a1[0]["label"] == "person", a1
        assert a1[0]["shape"] == "rectangle", a1
        assert a1[0]["bbox"] == [700.0, 400.0, 760.0, 460.0], a1
        b0, b1 = ann("SEQ_B", 0), ann("SEQ_B", 1)
        assert b0[0]["bbox"] == [10.0, 20.0, 30.0, 40.0], b0
        assert b1[0]["bbox"] == [5.0, 6.0, 15.0, 16.0], b1

        # RGB 坐标：SEQ_A 走「厂商仿射 + 左右镜像改正」，
        #   x_rgb = -3.351724*x_dvs + 3.351724*1280 - 225.103448
        #   y_rgb =  3.351724*y_dvs - 126.620690
        def rann(seq, i):
            doc = json.loads((ds / "annotations" / "rgb" / f"{seq}.json")
                             .read_text(encoding="utf8"))
            return doc["frames"][i]["annotations"]

        def r2(xs):
            c = 3.3517241379310345 * 1280 - 225.103448
            return [-3.3517241379310345 * x + c for x in xs]

        def y2(ys):
            return [3.3517241379310345 * y - 126.620689655 for y in ys]

        def close(a, b):
            return all(abs(x - y) < 0.01 for x, y in zip(a, b))

        r0 = rann("SEQ_A", 0)[0]
        assert close(r0["points"][0], [r2([600.0])[0], y2([300.0])[0]]), r0
        assert close(r0["bbox"], [r2([660.0])[0], y2([300.0])[0],
                                  r2([600.0])[0], y2([360.0])[0]]), r0
        r1 = rann("SEQ_A", 1)[0]
        assert close(r1["bbox"], [r2([760.0])[0], y2([400.0])[0],
                                  r2([700.0])[0], y2([460.0])[0]]), r1
        # SEQ_B 无标定 -> 1:1
        assert rann("SEQ_B", 0)[0]["bbox"] == [10.0, 20.0, 30.0, 40.0]
        assert rann("SEQ_B", 1)[0]["bbox"] == [5.0, 6.0, 15.0, 16.0]

        # 两份汇总（带 RGB 曝光时刻）
        agg_d = json.loads((td / "out" / "dvs.json").read_text(encoding="utf8"))
        agg_r = json.loads((td / "out" / "rgb.json").read_text(encoding="utf8"))
        assert set(agg_d["sequences"]) == {"SEQ_A", "SEQ_B"}, agg_d
        assert set(agg_r["sequences"]) == {"SEQ_A", "SEQ_B"}, agg_r
        f0 = agg_d["sequences"]["SEQ_A"]["frames"][0]
        assert f0["rgb_time_us"] == 74114, f0
        assert f0["annotations"][0]["bbox"] == [600.0, 300.0, 660.0, 360.0], f0
        r0 = agg_r["sequences"]["SEQ_A"]["frames"][0]["annotations"][0]
        assert close(r0["bbox"], [r2([660.0])[0], y2([300.0])[0],
                                  r2([600.0])[0], y2([360.0])[0]]), r0

    selftest_track()
    selftest_pack_name()
    selftest_segment()
    selftest_flex_segment()
    selftest_export_no_image()
    selftest_window_unit()
    selftest_anchor_interp()
    print("selftest OK")


def selftest_window_unit():
    """window 打包单位自检：一窗一张、真值精度 = 窗长；stride 广播仍覆盖全部窗。

    模拟 5 ms 窗 + 约 10 fps RGB：12 个事件窗只复用 3 张 RGB 画面
    （复用比 4 窗/帧）。验证：
      * rgb 单位仍只打 3 帧（旧行为不回归）；
      * window 单位 stride=1 打 12 帧，window_group 退化为单窗；
      * window 单位 stride=2 打 6 帧，锚点广播后仍覆盖 12 个事件窗；
      * event_panel_from_png 能读真实的 16 位 (2H,W) 事件帧 PNG；
      * convert 回填后每个窗有自己的 rgb_time_us（不被锚点覆盖）。
    """
    import tempfile
    from unittest import mock
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        seq = "SEQ_FPV"
        ds = td / "ds_win"
        n = 12
        for d in (f"rgb_frames/{seq}", "manifests", f"calibration/{seq}",
                  f"ev_frames/{seq}", "annotations"):
            (ds / d).mkdir(parents=True, exist_ok=True)
        (ds / "calibration" / seq / "extrinsics_dvs_rgb.yaml").write_text(
            "dvs_to_rgb:\n  matrix:\n    - [1, 0, 0]\n    - [0, 1, 0]\n"
            "dvs_image_size: [1280, 720]\nrgb_image_size: [1280, 720]\n",
            encoding="utf8")
        # 每个 RGB 画面被连续 4 个事件窗复用
        frames = [{"id": i, "window_start_us": i * 5000,
                   "rgb_frame_index": i // 4,
                   "rgb_time_us": i * 5000 + 4000}
                  for i in range(n)]
        (ds / "manifests" / f"{seq}.json").write_text(json.dumps({
            "window_us": 5000, "fps": 10.0, "n_video_frames": 3,
            "video_duration_us": 60000, "n_valid_windows": n,
            "frames": frames,
        }), encoding="utf8")
        (ds / "annotations" / f"{seq}.json").write_text(json.dumps({
            "sequence_id": seq,
            "frames": [{"frame_id": f"{seq}_{i:06d}", "annotations": []}
                       for i in range(n)],
        }), encoding="utf8")
        for i in range(n):
            (ds / "rgb_frames" / seq / f"{i:06d}_rgb.jpg").write_bytes(b"x")

        # 真实 16 位 (2H,W) 事件帧 -> 极性着色
        stack = np.zeros((2 * DVS_H, DVS_W), np.uint16)
        stack[100, 200] = 3                 # OFF
        stack[DVS_H + 100, 201] = 5        # ON
        ok, buf = cv2.imencode(".png", stack)
        assert ok
        (ds / "ev_frames" / seq / "000000_evframe.png").write_bytes(buf.tobytes())
        panel = event_panel_from_png(ds, seq, 0)
        assert panel is not None and panel.shape == (DVS_H, DVS_W, 3), \
            None if panel is None else panel.shape

        # --- 计划层面 ---
        p_rgb = compute_pack_plan(ds, [seq])
        p_win = compute_pack_plan(ds, [seq], pack_unit="window")
        p_st2 = compute_pack_plan(ds, [seq], pack_unit="window", window_stride=2)
        assert p_rgb["n_pack"] == 3, p_rgb
        assert p_win["n_pack"] == n and p_win["windows_per_frame"] == 1.0, p_win
        assert p_st2["n_pack"] == 6 and p_st2["windows_per_frame"] == 2.0, p_st2
        assert p_win["pack_unit"] == "window" and p_win["window_stride"] == 1

        mod = sys.modules[__name__]
        img = np.zeros((DVS_H, DVS_W, 3), np.uint8)
        ctx = (mock.patch.object(mod, "imread_unicode", return_value=img),
               mock.patch.object(mod, "event_panel_at", return_value=img),
               mock.patch.object(mod, "event_panel_from_png", return_value=img),
               mock.patch.object(mod, "imwrite_unicode", return_value=None),
               mock.patch("cv2.warpAffine",
                          lambda src, M, size, **kw: src, create=True),
               mock.patch("cv2.line", lambda *a, **kw: None, create=True))

        def read_rows(out):
            rows = []
            for mp in sorted(out.rglob("mapping.csv")):
                with open(mp, encoding="utf8") as f:
                    rows += list(csv.DictReader(f))
            return rows

        all_fids = [f"{seq}_{i:06d}" for i in range(n)]
        for stride, expect in ((1, n), (2, 6)):
            out = td / f"tasks_w{stride}"
            out.mkdir()
            with ctx[0], ctx[1], ctx[2], ctx[3], ctx[4], ctx[5]:
                pack_ds(ds, out, [seq], task_name=seq, pack_unit="window",
                        window_stride=stride, group_size=5, min_tail=0)
            rows = read_rows(out)
            assert len(rows) == expect, (stride, len(rows))
            assert all(r["pack_unit"] == "window" for r in rows)
            assert [int(r["global_frame"]) for r in rows] == list(range(expect))
            covered = set()
            for r in rows:
                grp = [x for x in r["window_group"].split("|") if x]
                tms = [x for x in r["window_group_times"].split("|") if x]
                assert len(grp) == len(tms) == stride
                assert r["frame_id"] == grp[0]
                assert r["home_window_id"] == r["window_id"]
                covered.update(grp)
            assert covered == set(all_fids), (stride, sorted(covered))
            if stride == 1:
                assert all(r["window_group"] == r["frame_id"] for r in rows)
            else:
                # 广播出去的窗，时间必须是它自己的 RGB 曝光时刻
                rows_by_gidx = {int(r["global_frame"]): r for r in rows}
                for r in rows_by_gidx.values():
                    grp = [x for x in r["window_group"].split("|") if x]
                    tms = [x for x in r["window_group_times"].split("|") if x]
                    for fid, t in zip(grp, tms):
                        assert int(t) == frames[int(fid[-6:])]["rgb_time_us"]

                # --- convert 往返：6 张画布的标注广播到 12 个事件窗 ---
                xml = ['<?xml version="1.0" encoding="utf-8"?>',
                       '<annotations><version>1.1</version><meta/>']
                for r in rows:
                    xml.append(
                        '<image id="%s" name="%s" width="%d" height="720">'
                        '<box label="drone" occluded="0" xtl="100" ytl="100"'
                        ' xbr="120" ybr="120" z_order="0"/></image>'
                        % (r["global_frame"], r["image_name"], 2 * DVS_W))
                xml.append('</annotations>')
                xp = td / "export_w2.xml"
                xp.write_text("\n".join(xml), encoding="utf8")
                convert(ds, out, xp, td / "out_w2", full_gt=True,
                        interpolate=False)
                agg = json.loads((td / "out_w2" / "dvs.json").read_text(encoding="utf8"))
                cov = agg["coverage"][seq]
                assert cov == {"labeled": n, "total": n}, cov
                fs = agg["sequences"][seq]["frames"]
                assert len(fs) == n
                for fr in fs:
                    assert len(fr["annotations"]) == 1, fr
                    assert fr["rgb_time_us"] == frames[int(fr["frame_id"][-6:])]["rgb_time_us"]

                # --- 锚点间线性插值 vs 旧复制广播：让相邻锚点的框位置不同 ---
                xml2 = ['<?xml version="1.0" encoding="utf-8"?>',
                        '<annotations><version>1.1</version><meta/>']
                for r in rows:
                    x = 100 + int(r["global_frame"]) * 10
                    xml2.append(
                        '<image id="%s" name="%s" width="%d" height="720">'
                        '<box label="drone" occluded="0" xtl="%d" ytl="100"'
                        ' xbr="%d" ybr="120" z_order="0"/></image>'
                        % (r["global_frame"], r["image_name"], 2 * DVS_W, x, x + 20))
                xml2.append('</annotations>')
                xp2 = td / "export_grad.xml"
                xp2.write_text("\n".join(xml2), encoding="utf8")
                got = {}
                for mode in ("linear", "copy"):
                    od = td / f"out_grad_{mode}"
                    convert(ds, out, xp2, od, full_gt=True, interpolate=False,
                            anchor_interp=mode)
                    agg = json.loads((od / "dvs.json").read_text(encoding="utf8"))
                    assert agg["coverage"][seq] == {"labeled": n, "total": n}
                    got[mode] = {f["frame_id"]: f["annotations"][0]["bbox"][0]
                                 for f in agg["sequences"][seq]["frames"]}
                # 窗 1 夹在锚点 0(x=100) 与锚点 2(x=110) 之间
                assert abs(got["linear"][f"{seq}_000001"] - 105) < 1e-6, got["linear"]
                assert got["copy"][f"{seq}_000001"] == 100, got["copy"]
                assert abs(got["linear"][f"{seq}_000003"] - 115) < 1e-6, got["linear"]
                assert got["copy"][f"{seq}_000003"] == 110, got["copy"]

    print("[ok] selftest_window_unit", flush=True)


def selftest_anchor_interp():
    """锚点线性插值：只标锚点，中间窗按窗序号线性过渡；缺席不造框；stride=1 不触发。"""
    seq = "SEQ_INTERP"
    fid = lambda i: f"{seq}_{i:06d}"
    def shapes(x):
        return [{"label": "drone", "shape": "box",
                 "points": [[x, 100], [x + 20, 100], [x + 20, 120], [x, 120]],
                 "bbox": [x, 100, x + 20, 120]}]

    def build(blank=(), stride=1):
        maps, frames = {}, {}
        anchors = list(range(0, 16, stride))
        for i, a in enumerate(anchors):
            name = f"{i:06d}__{seq}__w{a:06d}.jpg"
            end = anchors[i + 1] if i + 1 < len(anchors) else 16
            grp = "|".join(fid(k) for k in range(a, end))
            maps[name] = {"frame_id": fid(a), "window_group": grp, "seq": seq,
                          "pack_unit": "window", "task_name": f"{seq}_p{1 + i // 2:02d}",
                          "global_frame": str(i)}
            frames[name] = [] if a in blank else shapes(100 + a * 10)
        return maps, frames

    # stride=4：4 个锚点（0/4/8/12），中间各 3 个窗
    maps, frames = build(stride=4)
    out = anchor_interpolation(maps, frames)
    assert fid(0) not in out and fid(4) not in out     # 锚点用自己的标注
    for a in (0, 4, 8):
        # 窗 a+1..a+3 从 100+a*10 线性过渡到 100+(a+4)*10
        for k in range(1, 4):
            bbox = out[fid(a + k)][0]["bbox"]
            assert abs(bbox[0] - (100 + (a + k) * 10)) < 1e-6, (a, k, bbox)
    # 跨任务段（p01 / p02）也连续，不在段边界断开
    assert abs(out[fid(5)][0]["bbox"][0] - 150) < 1e-6
    # 尾部锚点没有下一锚点：保守复制
    assert abs(out[fid(15)][0]["bbox"][0] - 220) < 1e-6

    # 锚点 8 缺席：8 之前的窗按 4->8 插值会造框，改为复制锚点 4 的形状；
    # 关键是绝不跨缺席区间凭空生成新位置
    maps2, frames2 = build(blank=(8,), stride=4)
    out2 = anchor_interpolation(maps2, frames2)
    assert out2[fid(7)][0]["bbox"][0] == out2[fid(6)][0]["bbox"][0] == 140
    # 8 缺席、12 才出现：9..11 保持空标注，不向前外推造假框
    assert fid(9) not in out2 and fid(10) not in out2 and fid(11) not in out2

    # stride=1：没有任何中间窗，输出为空（旧行为完全不变）
    assert anchor_interpolation(*build(stride=1)) == {}
    print("[ok] selftest_anchor_interp", flush=True)


def selftest_pack_name():
    """单序列打包：任务目录 / zip 名必须等于原序列（视频）文件名。"""
    import tempfile
    from unittest import mock
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        seq = "demo_seq_0001"
        ds = td / "ds_named"
        for d in (f"rgb_frames/{seq}", "manifests", f"calibration/{seq}"):
            (ds / d).mkdir(parents=True, exist_ok=True)
        (ds / "calibration" / seq / "extrinsics_dvs_rgb.yaml").write_text(
            "dvs_to_rgb:\n  matrix:\n    - [1, 0, 0]\n    - [0, 1, 0]\n"
            "dvs_image_size: [1280, 720]\nrgb_image_size: [1280, 720]\n",
            encoding="utf8")
        (ds / "manifests" / f"{seq}.json").write_text(json.dumps({
            "window_us": 33000, "fps": 30.0, "n_video_frames": 1,
            "video_duration_us": 33000, "n_valid_windows": 1,
            "frames": [{"id": 0, "window_start_us": 0,
                        "rgb_frame_index": 0, "rgb_time_us": 16500}],
        }), encoding="utf8")
        out = td / "tasks"
        out.mkdir()
        mod = sys.modules[__name__]
        img = np.zeros((DVS_H, DVS_W, 3), np.uint8)
        with mock.patch.object(mod, "imread_unicode", return_value=img), \
             mock.patch.object(mod, "event_panel_at", return_value=img), \
             mock.patch.object(mod, "imwrite_unicode", return_value=None), \
             mock.patch("cv2.warpAffine", lambda src, M, size, **kw: src,
                        create=True), \
             mock.patch("cv2.line", lambda *a, **kw: None, create=True):
            tasks = pack_ds(ds, out, [seq], task_name=seq)
        assert tasks[0]["task_name"] == seq, tasks
        assert (out / f"{seq}.zip").is_file(), list(out.iterdir())
        assert (out / seq / "mapping.csv").is_file()


def selftest_segment():
    """分段打包自检：切成 N 段后，**全部事件窗仍被覆盖**（全量真值不打折）。

    这是分段方案的核心保证：分段不丢数据，只是把画面分到不同 CVAT 任务，
    window_group 扩散后仍覆盖每个事件窗。
    """
    import tempfile
    from unittest import mock
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        seq = "SEQ_G"
        ds = td / "ds_seg"
        for d in (f"rgb_frames/{seq}", "manifests", f"calibration/{seq}"):
            (ds / d).mkdir(parents=True, exist_ok=True)
        (ds / "calibration" / seq / "extrinsics_dvs_rgb.yaml").write_text(
            "dvs_to_rgb:\n  matrix:\n    - [1, 0, 0]\n    - [0, 1, 0]\n"
            "dvs_image_size: [1280, 720]\nrgb_image_size: [1280, 720]\n",
            encoding="utf8")
        # 10 个事件窗，每个复用 1 个 RGB 帧 -> 10 个不同 RGB 画面
        frames = [{"id": i, "window_start_us": i * 33000,
                   "rgb_frame_index": i, "rgb_time_us": i * 33000}
                  for i in range(10)]
        (ds / "manifests" / f"{seq}.json").write_text(json.dumps({
            "window_us": 33000, "fps": 30.0, "n_video_frames": 10,
            "video_duration_us": 330000, "n_valid_windows": 10,
            "frames": frames,
        }), encoding="utf8")
        # 造 10 张假的 RGB 图
        for i in range(10):
            (ds / "rgb_frames" / seq / f"{i:06d}_rgb.jpg").write_bytes(b"x")

        out = td / "tasks"
        out.mkdir()
        mod = sys.modules[__name__]
        img = np.zeros((DVS_H, DVS_W, 3), np.uint8)
        with mock.patch.object(mod, "imread_unicode", return_value=img), \
             mock.patch.object(mod, "event_panel_at", return_value=img), \
             mock.patch.object(mod, "imwrite_unicode", return_value=None), \
             mock.patch("cv2.warpAffine", lambda src, M, size, **kw: src,
                        create=True), \
             mock.patch("cv2.line", lambda *a, **kw: None, create=True):
            # min_tail=1 关闭柔性合并：自检沿用严格切段，验证旧行为不回归
            tasks = pack_ds(ds, out, [seq], task_name=seq,
                            group_size=4, min_tail=1)

        # 10 帧 / 每段 4 帧 -> 3 段（4 + 4 + 2）
        assert len(tasks) == 3, [t["task_name"] for t in tasks]
        assert [t["n_frames"] for t in tasks] == [4, 4, 2], tasks
        assert tasks[0]["task_name"] == f"{seq}_p01", tasks
        assert tasks[2]["task_name"] == f"{seq}_p03", tasks
        for t in tasks:
            assert (out / f"{t['task_name']}.zip").is_file(), list(out.iterdir())

        # **所有 window_group 合起来必须覆盖全部 10 个事件窗**
        covered = set()
        for t in tasks:
            mp = out / t["task_name"] / "mapping.csv"
            assert mp.is_file(), mp
            with open(mp, encoding="utf8") as f:
                for row in csv.DictReader(f):
                    covered.update(x for x in row["window_group"].split("|") if x)
                    assert row["task_name"] == t["task_name"], row
        assert len(covered) == 10, sorted(covered)

        # 全局帧号跨段连续（convert 的插值依赖时间序）
        gids = []
        for t in tasks:
            with open(out / t["task_name"] / "mapping.csv", encoding="utf8") as f:
                gids += [int(r["global_frame"])
                         for r in csv.DictReader(f)]
        assert gids == list(range(10)), gids


def selftest_flex_segment():
    """柔性分段自检：尾包过小必须并入前一段，且总帧数/覆盖率不打折。"""
    # 1) 纯函数规则表（group_size=100, min_tail=10）
    cases = {0: [], 1: [1], 100: [100], 101: [101], 110: [110],
             111: [100, 11], 200: [100, 100], 205: [100, 105],
             210: [100, 100, 10], 309: [100, 100, 109],
             310: [100, 100, 100, 10]}
    for n, want in cases.items():
        got = segment_sizes(n, 100, 10)
        assert got == want, (n, got, want)
        assert sum(got) == n, (n, got)          # 分段不丢帧
    # 关闭柔性分段（min_tail=0）与不分段（group_size=0）行为不变
    assert segment_sizes(101, 100, 0) == [100, 1]
    assert segment_sizes(101, 0, 10) == [101]
    assert segment_sizes(11, 4, 2) == [4, 4, 3]

    # 2) 真实打包回归：101 帧 + 每组 100 -> 只出 1 个包（101 帧），无孤立 1 帧包
    import tempfile
    from unittest import mock
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        seq, n = "SEQ_FLEX", 101
        ds = td / "ds_flex"
        for d in (f"rgb_frames/{seq}", "manifests", f"calibration/{seq}"):
            (ds / d).mkdir(parents=True, exist_ok=True)
        (ds / "calibration" / seq / "extrinsics_dvs_rgb.yaml").write_text(
            "dvs_to_rgb:\n  matrix:\n    - [1, 0, 0]\n    - [0, 1, 0]\n"
            "dvs_image_size: [1280, 720]\nrgb_image_size: [1280, 720]\n",
            encoding="utf8")
        frames = [{"id": i, "window_start_us": i * 33000,
                   "rgb_frame_index": i, "rgb_time_us": i * 33000}
                  for i in range(n)]
        (ds / "manifests" / f"{seq}.json").write_text(json.dumps({
            "window_us": 33000, "fps": 30.0, "n_video_frames": n,
            "video_duration_us": n * 33000, "n_valid_windows": n,
            "frames": frames,
        }), encoding="utf8")
        for i in range(n):
            (ds / "rgb_frames" / seq / f"{i:06d}_rgb.jpg").write_bytes(b"x")
        out = td / "tasks"
        out.mkdir()
        mod = sys.modules[__name__]
        img = np.zeros((DVS_H, DVS_W, 3), np.uint8)
        with mock.patch.object(mod, "imread_unicode", return_value=img), \
             mock.patch.object(mod, "event_panel_at", return_value=img), \
             mock.patch.object(mod, "imwrite_unicode", return_value=None), \
             mock.patch("cv2.warpAffine", lambda src, M, size, **kw: src,
                        create=True), \
             mock.patch("cv2.line", lambda *a, **kw: None, create=True):
            tasks = pack_ds(ds, out, [seq], task_name=seq,
                            group_size=100, min_tail=10)
        assert len(tasks) == 1 and tasks[0]["n_frames"] == 101, tasks
        assert tasks[0]["task_name"] == seq                    # 单段不追加 _p01
        assert not list(out.glob(f"{seq}_p02.zip")), list(out.iterdir())
        assert tasks[0]["plan"]["min_tail"] == 10
        covered = set()
        with open(out / seq / "mapping.csv", encoding="utf8") as f:
            for row in csv.DictReader(f):
                covered.update(x for x in row["window_group"].split("|") if x)
        assert len(covered) == n, len(covered)                 # 全量真值不打折


def selftest_export_no_image():
    """CVAT 2.x 只有 <track> 没有 <image> 的导出：形状必须能映射回图片名。"""
    import tempfile, zipfile
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        names = [f"{i:06d}__SEQ_E__{i:06d}.jpg" for i in range(4)]
        xml = ('<?xml version="1.0" encoding="utf-8"?>\n<annotations>'
               '<version>1.1</version><meta><job><size>4</size>'
               '<mode>annotation</mode><start_frame>0</start_frame></job></meta>'
               '<track id="0" label="UAV">'
               '<box frame="1" keyframe="1" outside="0" xtl="10" ytl="10" '
               'xbr="20" ybr="20"></box>'
               '<box frame="2" keyframe="1" outside="1" xtl="11" ytl="11" '
               'xbr="21" ybr="21"></box></track></annotations>')
        z = td / "export.zip"
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("annotations.xml", xml)
            for n in names:
                f.writestr("images/images/" + n, b"x")
        d = read_cvat_xml(z)
        assert set(d) == set(names), d
        assert d[names[1]][0]["bbox"] == [10.0, 10.0, 20.0, 20.0], d[names[1]]
        assert not d[names[0]] and not d[names[2]] and not d[names[3]]
        assert read_cvat_outside_frames(z) == {2}
        # 不跨越轨迹终点、也不往后外推（目标离场帧保持空标注）
        filled, n_filled = interpolate_frame_shapes(names, d, {names[2]})
        assert n_filled == 0 and not filled[names[3]], (filled, n_filled)


def selftest_track():
    """新增能力自检：Track 解析 / 并排坐标归一 / 全量真值扩散 / 兜底插值。"""
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        ds = td / "ds"
        (ds / "annotations").mkdir(parents=True)
        # 4 个事件窗，其中 0/1 复用 rgb 帧 0，2/3 复用 rgb 帧 1
        (ds / "annotations" / "SEQ_T.json").write_text(json.dumps({
            "sequence_id": "SEQ_T",
            "frames": [{"frame_id": f"SEQ_T_{i:06d}",
                        "timestamp_us": i * 33000, "annotations": []}
                       for i in range(4)],
        }), encoding="utf8")
        tasks = td / "tasks" / "T"
        tasks.mkdir(parents=True)
        with open(tasks / "mapping.csv", "w", newline="", encoding="utf8") as f:
            w = csv.writer(f)
            w.writerow(["image_name", "seq", "rgb_frame_index", "rgb_time_us",
                        "window_id", "home_window_id", "frame_id", "global_frame",
                        "layout", "dvs_width", "canvas_width", "window_group",
                        "n_unique_rgb", "n_pack_seq"])
            w.writerow(["000000__SEQ_T__000000.jpg", "SEQ_T", 0, 33000, 0, 0,
                        "SEQ_T_000000", 0, "side-by-side", 1280, 2560,
                        "SEQ_T_000000|SEQ_T_000001", 2, 2])
            w.writerow(["000001__SEQ_T__000001.jpg", "SEQ_T", 1, 99000, 2, 2,
                        "SEQ_T_000002", 1, "side-by-side", 1280, 2560,
                        "SEQ_T_000002|SEQ_T_000003", 2, 2])

        # 第 0 帧画在左半边（DVS 区），第 1 帧画在右半边（RGB 区）
        # 坐标归一是**纯位置语义**：右半边 -1280，左半边原样，与左右内容无关
        xml = """<?xml version="1.0" encoding="utf-8"?>
<annotations><version>1.1</version><meta/>
 <image id="0" name="000000__SEQ_T__000000.jpg" width="2560" height="720"/>
 <image id="1" name="000001__SEQ_T__000001.jpg" width="2560" height="720"/>
 <track id="0" label="drone">
  <box frame="0" outside="0" occluded="0" keyframe="1"
       xtl="100.00" ytl="50.00" xbr="140.00" ybr="90.00" z_order="0"/>
  <box frame="1" outside="0" occluded="0" keyframe="1"
       xtl="1380.00" ytl="50.00" xbr="1420.00" ybr="90.00" z_order="0"/>
 </track>
</annotations>"""
        xp = td / "annotations.xml"
        xp.write_text(xml, encoding="utf8")

        convert(ds, td / "tasks", xp, td / "out", full_gt=True,
                interpolate=False)
        doc = json.loads((ds / "annotations" / "SEQ_T.json")
                         .read_text(encoding="utf8"))
        # 4 个窗全部有标注（全量真值扩散）
        assert len(doc["frames"]) == 4, doc
        for i, fr in enumerate(doc["frames"]):
            assert len(fr["annotations"]) == 1, (i, fr)
        # 左右两侧画的框归一后都落在 DVS 网格 [100,140] / [100,140]
        assert doc["frames"][0]["annotations"][0]["bbox"] == [100.0, 50.0, 140.0, 90.0]
        assert doc["frames"][2]["annotations"][0]["bbox"] == [100.0, 50.0, 140.0, 90.0]
        agg = json.loads((td / "out" / "dvs.json").read_text(encoding="utf8"))
        assert agg["full_ground_truth"] is True
        assert agg["coverage"]["SEQ_T"] == {"labeled": 4, "total": 4}, agg["coverage"]

        # 兜底插值：只标第 0 帧，中间空帧应被补齐
        shapes = {"a": [{"label": "drone", "shape": "rectangle",
                         "points": [[0.0, 0.0], [10.0, 10.0]],
                         "bbox": [0.0, 0.0, 10.0, 10.0]}], "b": [], "c": [],
                  "d": [{"label": "drone", "shape": "rectangle",
                         "points": [[30.0, 30.0], [40.0, 40.0]],
                         "bbox": [30.0, 30.0, 40.0, 40.0]}]}
        filled, n = interpolate_frame_shapes(["a", "b", "c", "d"], shapes)
        assert n == 2, n
        assert filled["b"][0]["bbox"] == [10.0, 10.0, 20.0, 20.0], filled["b"]
        assert filled["c"][0]["bbox"] == [20.0, 20.0, 30.0, 30.0], filled["c"]

        # 自动帧数计算
        ds2 = td / "ds2"
        (ds2 / "rgb_frames" / "S").mkdir(parents=True)
        (ds2 / "manifests").mkdir(parents=True)
        (ds2 / "manifests" / "S.json").write_text(json.dumps({
            "n_video_frames": 575, "fps": 13.7525,
            "video_duration_us": 41737872, "window_us": 33000,
            "n_valid_windows": 1253,
            "frames": [{"id": i, "rgb_frame_index": i // 2,
                        "window_start_us": i * 33000, "rgb_time_us": i * 33000}
                       for i in range(1253)],
        }), encoding="utf8")
        plan = compute_pack_plan(ds2, None, 1.0, 2000, 1)
        assert plan["n_video_frames"] == 575, plan
        assert plan["n_windows"] == 1253, plan
        assert plan["n_unique_rgb"] == 627, plan
        assert plan["n_pack"] == 627, plan
        assert "n_pack = 627" in plan["formula"], plan["formula"]
        plan2 = compute_pack_plan(ds2, None, 0.2, 2000, 1)
        assert plan2["n_pack"] == 126, plan2

        # 回归：并排布局下「左关键帧 -> 右关键帧」。必须先归一再插值，
        # 否则插值中间态跨中线会被丢弃，全量真值出现空洞。
        ds3 = td / "ds3"
        (ds3 / "annotations").mkdir(parents=True)
        (ds3 / "annotations" / "SEQ_M.json").write_text(json.dumps({
            "sequence_id": "SEQ_M",
            "frames": [{"frame_id": "SEQ_M_%06d" % i,
                        "timestamp_us": i * 33000, "annotations": []}
                       for i in range(4)],
        }), encoding="utf8")
        t3 = td / "tasks" / "M"
        t3.mkdir(parents=True)
        with open(t3 / "mapping.csv", "w", newline="", encoding="utf8") as f:
            w = csv.writer(f)
            w.writerow(["image_name", "seq", "rgb_frame_index", "rgb_time_us",
                        "window_id", "home_window_id", "frame_id", "global_frame",
                        "layout", "dvs_width", "canvas_width", "window_group",
                        "n_unique_rgb", "n_pack_seq"])
            w.writerow(["000000__SEQ_M__000000.jpg", "SEQ_M", 0, 33000, 0, 0,
                        "SEQ_M_000000", 0, "side-by-side", 1280, 2560,
                        "SEQ_M_000000", 3, 3])
            w.writerow(["000001__SEQ_M__000001.jpg", "SEQ_M", 1, 66000, 1, 1,
                        "SEQ_M_000001", 1, "side-by-side", 1280, 2560,
                        "SEQ_M_000001|SEQ_M_000002", 3, 3])
            w.writerow(["000002__SEQ_M__000002.jpg", "SEQ_M", 2, 99000, 3, 3,
                        "SEQ_M_000003", 2, "side-by-side", 1280, 2560,
                        "SEQ_M_000003", 3, 3])
        xml3 = """<?xml version="1.0" encoding="utf-8"?>
<annotations><version>1.1</version><meta/>
 <image id="0" name="000000__SEQ_M__000000.jpg" width="2560" height="720"/>
 <image id="1" name="000001__SEQ_M__000001.jpg" width="2560" height="720"/>
 <image id="2" name="000002__SEQ_M__000002.jpg" width="2560" height="720"/>
 <track id="0" label="drone">
  <box frame="0" outside="0" keyframe="1" xtl="100" ytl="50" xbr="140" ybr="90" z_order="0"/>
  <box frame="2" outside="0" keyframe="1" xtl="1380" ytl="150" xbr="1420" ybr="190" z_order="0"/>
 </track>
</annotations>"""
        xp3 = td / "annotations3.xml"
        xp3.write_text(xml3, encoding="utf8")
        convert(ds3, td / "tasks", xp3, td / "out3", full_gt=True,
                interpolate=True)
        dm = json.loads((ds3 / "annotations" / "SEQ_M.json")
                        .read_text(encoding="utf8"))
        assert len(dm["frames"]) == 4, dm
        assert all(fr.get("annotations") for fr in dm["frames"]), \
            "先归一后插值回归失败：存在未标注帧"
        # 中间帧插值后仍应落在 DVS 网格内（不会跨中线）
        assert 0 <= dm["frames"][1]["annotations"][0]["bbox"][0] <= 1280, dm

        # 回归：分段回填时**分组插值不能丢帧**。
        # 曾犯的错：用 interpolate_frame_shapes 的返回值整体替换 frames，
        # 而它只返回本组的帧 -> 其它段的帧被清空，全量真值出现空洞。
        ds4 = td / "ds4"
        (ds4 / "annotations").mkdir(parents=True)
        (ds4 / "annotations" / "SEQ_S.json").write_text(json.dumps({
            "sequence_id": "SEQ_S",
            "frames": [{"frame_id": "SEQ_S_%06d" % i,
                        "timestamp_us": i * 33000, "annotations": []}
                       for i in range(4)],
        }), encoding="utf8")
        for task, gid0 in (("S1", 0), ("S2", 2)):
            d = td / "tasks4" / task
            d.mkdir(parents=True)
            with open(d / "mapping.csv", "w", newline="", encoding="utf8") as f:
                w = csv.writer(f)
                w.writerow(["image_name", "seq", "rgb_frame_index", "rgb_time_us",
                            "window_id", "home_window_id", "frame_id",
                            "global_frame", "layout", "dvs_width", "canvas_width",
                            "window_group", "n_unique_rgb", "n_pack_seq",
                            "task_name"])
                for k in range(2):
                    gid = gid0 + k
                    w.writerow(["%06d__SEQ_S__%06d.jpg" % (gid, gid), "SEQ_S",
                                gid, gid * 33000, gid, gid,
                                "SEQ_S_%06d" % gid, gid, "side-by-side", 1280,
                                2560, "SEQ_S_%06d" % gid, 4, 2, task])
        # 两段各标一帧：段 1 的第 0 帧、段 2 的第 1 帧（global_frame=3）
        xml4 = """<?xml version="1.0" encoding="utf-8"?>
<annotations><version>1.1</version><meta/>
 <image id="0" name="000000__SEQ_S__000000.jpg" width="2560" height="720">
  <box label="drone" outside="0" xtl="100" ytl="50" xbr="140" ybr="90" z_order="0"/>
 </image>
 <image id="1" name="000001__SEQ_S__000001.jpg" width="2560" height="720"/>
 <image id="2" name="000002__SEQ_S__000002.jpg" width="2560" height="720"/>
 <image id="3" name="000003__SEQ_S__000003.jpg" width="2560" height="720">
  <box label="drone" outside="0" xtl="200" ytl="60" xbr="240" ybr="100" z_order="0"/>
 </image>
</annotations>"""
        xp4 = td / "annotations4.xml"
        xp4.write_text(xml4, encoding="utf8")
        convert(ds4, td / "tasks4", xp4, td / "out4", full_gt=True,
                interpolate=True)
        d4 = json.loads((ds4 / "annotations" / "SEQ_S.json")
                        .read_text(encoding="utf8"))
        # 4 帧必须全有标注（段 1 的 2 帧 + 段 2 的 2 帧）
        assert len(d4["frames"]) == 4, d4
        assert all(fr.get("annotations") for fr in d4["frames"]), \
            "分段分组插值回归失败：存在未标注帧（段间丢帧）"


# ---------------------------------------------------------------- CLI
def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("pack", help="生成可上传到 CVAT 的任务 zip")
    p.add_argument("--dataset", type=Path, default=Path("../fgbg_dataset"),
                   help="数据集目录（产物 zip 与它同名）")
    p.add_argument("--out", type=Path, default=Path("../cvat_tasks"))
    p.add_argument("--seqs", nargs="*", help="只处理这些 DS 序列（默认全部）")
    p.add_argument("--task-name", default=None,
                   help="CVAT 任务/zip 名（默认数据集目录名；按单序列打包时传原视频名）")
    p.add_argument("--per-seq", type=int, default=None,
                   help="手动指定每个 DS 序列抽多少帧（默认自动计算）")
    p.add_argument("--no-auto-frames", action="store_true",
                   help="关闭自动帧数，改用 --per-seq 手动值")
    p.add_argument("--frame-ratio", type=float, default=DEFAULT_RATIO,
                   help="打包比例 = ceil(不同 RGB 帧数 × ratio)，默认 1.0 全量")
    p.add_argument("--max-frames", type=int, default=DEFAULT_MAX_FRAMES,
                   help="自动帧数上限（预算），默认 2000")
    p.add_argument("--min-frames", type=int, default=DEFAULT_MIN_FRAMES,
                   help="自动帧数下限，默认 1")
    p.add_argument("--layout", choices=["side-by-side", "related"],
                   default="side-by-side",
                   help="左 DVS / 右 RGB 并排等大（默认）或旧的 related_images 面板")
    p.add_argument("--group-size", type=int, default=DEFAULT_GROUP_SIZE,
                   help="每段（= 一个 CVAT 任务）的帧数上限，默认 %d；"
                        "0 表示不切段（整个序列一个任务）" % DEFAULT_GROUP_SIZE)
    p.add_argument("--min-tail", type=int, default=DEFAULT_MIN_TAIL,
                   help="尾段小于该帧数就并入上一段（默认 %d，可避免 1 帧的"
                        "孤立任务包；0 = 关闭柔性分段）" % DEFAULT_MIN_TAIL)
    p.add_argument("--pack-unit", choices=list(VALID_PACK_UNITS),
                   default=DEFAULT_PACK_UNIT,
                   help="打包单位：rgb=去重 RGB 画面（默认，旧行为）；"
                        "window=每个 DVS 事件窗一张，左侧取该窗自己的事件帧，"
                        "真值时间精度 = 窗长，适合高速目标")
    p.add_argument("--window-stride", type=int, default=DEFAULT_WINDOW_STRIDE,
                   help="仅 window 单位有效：每 N 个事件窗抽一张画布（默认 1，"
                        "即每窗都打包）；抽中的窗广播覆盖到下一个锚点之前，"
                        "仍覆盖全部事件窗，真值精度 = N × 窗长")
    p.add_argument("--fred-root", type=Path, default=Path("./FRED"))
    p.add_argument("--fred-seq", default="110", help="FRED 段号；空字符串则跳过")
    p.add_argument("--fred-frames", type=int, default=400)
    p.add_argument("--fred-runs", type=int, default=4,
                   help="FRED 取几段连续帧（每段 fred-frames/fred-runs 帧）")

    c = sub.add_parser("convert", help="CVAT 导出 -> 数据集标注")
    c.add_argument("--dataset", type=Path, default=Path("../fgbg_dataset"))
    c.add_argument("--tasks", type=Path, default=Path("../cvat_tasks"))
    c.add_argument("--export", type=Path, required=True,
                   help="CVAT 导出的 zip / annotations.xml，或装着多个导出的目录"
                        "（分段打包时把各段的 zip 放同一目录，一次 convert 完）")
    c.add_argument("--out", type=Path, default=None,
                   help="汇总标注的输出目录（默认 <dataset>/annotations）")
    c.add_argument("--no-full-gt", action="store_true",
                   help="关闭全量真值扩散，只回填命中的事件窗")
    c.add_argument("--no-interpolate", action="store_true",
                   help="关闭关键帧兜底插值")
    c.add_argument("--anchor-interp", choices=("auto", "linear", "copy"),
                   default="auto",
                   help="window 打包 + 抽窗间隔 > 1 时中间窗的补全方式："
                        "auto/linear = 相邻锚点间线性插值（默认），copy = 复制锚点框")

    sub.add_parser("selftest", help="自检（convert 往返 / Track / 全量真值）")

    a = ap.parse_args()
    if a.cmd == "pack":
        a.out.mkdir(parents=True, exist_ok=True)
        tasks = pack_ds(a.dataset, a.out, a.seqs, a.per_seq,
                        ratio=a.frame_ratio, max_frames=a.max_frames,
                        min_frames=a.min_frames, layout=a.layout,
                        auto_frames=not a.no_auto_frames,
                        task_name=a.task_name, group_size=a.group_size,
                        min_tail=a.min_tail, pack_unit=a.pack_unit,
                        window_stride=a.window_stride)
        if a.fred_seq:
            tasks += pack_fred(a.fred_root, a.out, a.fred_seq, a.fred_frames,
                               a.fred_runs)
        # CVAT 建 images 任务时要填帧数，照着 tasks.csv 填；
        # 同时把帧数计算的中间量与公式留档，便于审计「怎么算出来的」。
        with open(a.out / "tasks.csv", "w", newline="", encoding="utf8") as f:
            w = csv.writer(f)
            w.writerow(["task_name", "zip", "n_frames", "n_video_frames",
                        "n_windows", "n_unique_rgb", "n_pack", "ratio",
                        "formula"])
            for t in tasks:
                pl = t.get("plan") or {}
                w.writerow([t["task_name"], f"{t['task_name']}.zip",
                            t["n_frames"],
                            pl.get("n_video_frames", ""), pl.get("n_windows", ""),
                            pl.get("n_unique_rgb", ""), pl.get("n_pack", ""),
                            pl.get("ratio", ""),
                            (pl.get("formula", "") or "").replace("\n", " | ")])
        for t in tasks:
            print(f"[plan] {t['task_name']}: n_frames={t['n_frames']}",
                  flush=True)
    elif a.cmd == "convert":
        convert(a.dataset, a.tasks, a.export,
                a.out or (a.dataset / "annotations"),
                full_gt=not a.no_full_gt,
                interpolate=not a.no_interpolate,
                anchor_interp=a.anchor_interp)
    else:
        selftest()


if __name__ == "__main__":
    main()
