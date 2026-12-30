#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FuseLabel 拆帧可视化 —— 本地 Web 服务（纯标准库 + numpy，零新依赖）。

    python webui/server.py --port 8091

设计原则：**不重写拆帧逻辑**。
  * 拆帧 = 子进程调用既有的 `dvs_rgb_pipeline.py extract`（同一份代码、同一份口径）；
  * 展示 = 读既有的数据集产物（manifest.json / manifests/*.json / *.npz / *.png）；
  * 事件帧预览 = 读回 16 位灰度 PNG（证明落盘格式正确），再按 README 建议做对数归一化。

API:
    GET  /                      前端页面
    GET  /api/config            工作区配置（数据根目录 / 输出根目录）
    POST /api/config            保存配置
    POST /api/scan              扫描数据根目录，列出序列（.raw + .mp4 + .json 三件套）
    POST /api/run               发起拆帧（按序列多选），返回 job id
    GET  /api/job?id=           任务状态 + 实时日志
    GET  /api/datasets?root=    列出输出根目录下的数据集
    GET  /api/dataset?dir=      读数据集 manifest.json
    GET  /api/seq?dir=&seq=     读某序列的 manifests/<seq>.json
    GET  /api/seq-meta?dir=     各序列的源视频时长/分辨率/帧数与 mp4 路径
    GET  /api/video?path=       mp4 视频流（支持 HTTP Range / 206，供弹窗预览）
    GET  /api/img?dir=&seq=&id=&kind=  取图片（rgb / ev_raw / ev_preview）
    GET  /api/events?dir=&seq=&id=     取某窗的事件流（npz）
    GET  /api/pack-plan?dir=&ratio=&max=&min=&unit=&stride=
                                                 按完整视频真实帧数自动算打包帧数
    GET  /api/tasks-info?dir=                   扫任务目录的 mapping.csv，回报打包单位
    POST /api/pack              打包 CVAT 任务（auto_frames / frame_ratio / layout /
                                pack_unit=rgb|window / window_stride）
    GET  /api/browse?path=&filter=  浏览允许目录下的子目录/文件（给前端选文件、选输出目录）
    GET  /api/exports           列出浏览器上传上来的 CVAT 导出
    POST /api/upload-export     上传 CVAT 导出 zip/xml（原始字节，非 JSON）
    POST /api/autofill          发起自动补全（cvat_sync.py convert），返回 job id
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
PIPELINE_DIR = os.path.dirname(HERE)          # Video_Frame_Extraction/
sys.path.insert(0, PIPELINE_DIR)

from rawio import png_bytes                      # noqa: E402
from verify_dataset import read_png_gray16       # noqa: E402
from cvat_sync import DEFAULT_GROUP_SIZE, DEFAULT_MIN_TAIL, segment_sizes  # noqa: E402
from seq_layout import resolve_sequence          # noqa: E402

STATIC = os.path.join(HERE, "static")
WORKSPACE = os.path.join(HERE, "workspace.json")

DEFAULT_CONFIG = {
    "data_root": "./data",
    "out_root": "./output",
}


# --------------------------------------------------------------------------- #
# 工作区配置
# --------------------------------------------------------------------------- #
def load_config() -> Dict:
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(WORKSPACE):
        try:
            with open(WORKSPACE, "r", encoding="utf-8") as f:
                cfg.update(json.load(f))
        except (OSError, ValueError):
            pass
    return cfg


def save_config(cfg: Dict) -> None:
    with open(WORKSPACE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


# --------------------------------------------------------------------------- #
# 任务（拆帧进程）
# --------------------------------------------------------------------------- #
JOBS: Dict[str, Dict] = {}
JOBS_LOCK = threading.Lock()


def new_job_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid() % 1000:03d}"


def start_job(cfg: Dict) -> Dict:
    """拆帧：**一条数据一个数据集目录**，目录名 = 序列 ID。

    序列 ID 由 seq_layout.resolve_sequence 统一给出（旧数据 = 文件名，
    片段目录 = `<录取>_<片段>`），保证每个片段单独一个目录、互不覆盖。
    之前所有序列挤在一个 `run-<时间戳>/` 里，找数据不方便。
    """
    seqs: List[str] = cfg.get("seqs") or []
    out_root = cfg.get("out_root") or ""
    if not seqs:
        raise ValueError("没有选中任何序列")
    if not out_root:
        raise ValueError("输出根目录为空")

    jid = new_job_id()
    steps = []
    for raw in seqs:
        name = resolve_sequence(raw)[0]
        out_dir = os.path.join(out_root, name)
        cmd = [sys.executable, os.path.join(PIPELINE_DIR, "dvs_rgb_pipeline.py"),
               "extract", "--seq", raw, "--out", out_dir,
               "--window-ms", str(int(cfg.get("window_ms", 33))),
               "--min-events", str(int(cfg.get("min_events", 10))),
               "--val-ratio", str(float(cfg.get("val_ratio", 0.2))),
               "--guard", str(int(cfg.get("guard", 1)))]
        steps.append({"name": name, "out_dir": out_dir, "cmd": cmd})

    job = {"id": jid, "state": "running", "cmd": steps[0]["cmd"],
           "out_dir": steps[0]["out_dir"],
           "datasets": [s["out_dir"] for s in steps],
           "cmds": [s["cmd"] for s in steps],
           "log": [], "progress": "", "returncode": None,
           "started": time.time()}
    with JOBS_LOCK:
        JOBS[jid] = job

    threading.Thread(target=_pump_steps, args=(jid,), daemon=True).start()
    return job


def _pump_steps(jid: str) -> None:
    """按顺序把每个序列的拆帧跑一遍，日志合并到同一个 job 里。"""
    with JOBS_LOCK:
        job = JOBS[jid]
    steps = job["datasets"]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    failed = []
    for i, (out_dir, cmd) in enumerate(zip(steps, job["cmds"])):
        name = os.path.basename(out_dir)
        with JOBS_LOCK:
            job["progress"] = f"{i + 1}/{len(steps)} · {name}"
            job["log"].append(f"=== [{i + 1}/{len(steps)}] {name} ===")
        proc = subprocess.Popen(cmd, cwd=PIPELINE_DIR, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace", env=env,
                                bufsize=1)
        job["proc"] = proc
        for line in proc.stdout:
            line = line.rstrip("\n")
            with JOBS_LOCK:
                job["log"].append(line)
                if len(job["log"]) > 4000:
                    del job["log"][:1000]
                m = PROGRESS_RE.match(line.strip())
                if m:
                    job["progress"] = f"{i + 1}/{len(steps)} · {name} · {m.group(1)}/{m.group(2)}"
                    try:
                        job["pct"] = 100.0 * int(m.group(1)) / max(1, int(m.group(2)))
                    except (TypeError, ValueError, ZeroDivisionError):
                        pass
        proc.wait()
        if proc.returncode != 0:
            failed.append(name)
    with JOBS_LOCK:
        job["returncode"] = 1 if failed else 0
        job["state"] = "failed" if failed else "done"
        job["progress"] = ""
        job["ended"] = time.time()
        if failed:
            job["log"].append(f"--- 失败：{', '.join(failed)} ---")


PROGRESS_RE = re.compile(r"^\[(?:窗\s*)?(\d+)/(\d+)\]\s+(\S+)")


def start_pack_job(cfg: Dict) -> Dict:
    """把抽好的数据集打包成 CVAT 任务素材（左 DVS / 右 RGB 并排等大）。

    CVAT 本身**不吃 mp4 + raw 混合上传**（一个任务只能有一种媒体类型），
    所以这一段是必须的：mp4+raw → 数据集 → CVAT zip。

    打包帧数默认由 `cvat_sync.compute_pack_plan()` 按完整视频真实帧数自动算，
    前端用 /api/pack-plan 逐项展示计算过程；也可关掉自动、手动指定每序列帧数。
    一次一条序列；产物 zip 与该序列（原视频）同名，CVAT 任务名一一对应。
    未指定 seq 时退回旧行为（整个数据集打成一个包，zip 与数据集同名）。
    """
    dataset = (cfg.get("dataset") or "").strip()
    seq = (cfg.get("seq") or "").strip()
    out_dir = (cfg.get("out_dir") or "").strip()
    if not dataset:
        raise ValueError("请先选一个数据集")
    if not os.path.isfile(os.path.join(dataset, "manifest.json")):
        raise ValueError(f"{dataset} 里没有 manifest.json，不是数据集目录")
    if not out_dir:
        raise ValueError("任务输出目录为空")

    auto = bool(cfg.get("auto_frames", True))
    per_seq = cfg.get("per_seq")
    ratio = float(cfg.get("frame_ratio") or 1.0)
    max_frames = int(cfg.get("max_frames") or 10000)
    min_frames = int(cfg.get("min_frames") or 1)
    # 每段（= 一个 CVAT 任务）的帧数上限。浏览器内存随任务总帧数增长，
    # 所以长序列按连续时间切成若干段；分段不丢数据（全量真值仍覆盖全部事件窗）。
    group_size = int(cfg.get("group_size") or DEFAULT_GROUP_SIZE)
    # 柔性分段：尾段小于 min_tail 帧就并入上一段，避免「只有 1 帧」的任务包
    min_tail = int(cfg.get("min_tail") if cfg.get("min_tail") is not None
                   else DEFAULT_MIN_TAIL)
    layout = (cfg.get("layout") or "side-by-side").strip()
    # 打包单位：rgb=去重 RGB 画面（默认旧行为），window=每个 DVS 事件窗一张画布
    from cvat_sync import normalize_pack_unit   # noqa: E402
    pack_unit = normalize_pack_unit(cfg.get("pack_unit") or "rgb")
    window_stride = max(1, int(cfg.get("window_stride") or 1))

    jid = new_job_id()
    cmd = [sys.executable, os.path.join(PIPELINE_DIR, "cvat_sync.py"),
           "pack", "--dataset", dataset, "--out", out_dir,
           "--frame-ratio", str(ratio),
           "--max-frames", str(max_frames),
           "--min-frames", str(min_frames),
           "--group-size", str(group_size),
           "--min-tail", str(min_tail),
           "--layout", layout,
           "--pack-unit", pack_unit,
           "--window-stride", str(window_stride),
           "--fred-seq", ""]
    if seq:
        cmd += ["--seqs", seq, "--task-name", seq]
    if not auto:
        cmd += ["--no-auto-frames", "--per-seq", str(int(per_seq or 20))]
    task_name = seq or (os.path.basename(os.path.normpath(dataset)) or "DS")
    # 分段打包会产出多个 zip（seq_p01 / seq_p02 ...）；这里先放主名，
    # 打完包后由 _collect_zips 扫出全部产物。
    job = {"id": jid, "state": "running", "cmd": cmd, "out_dir": out_dir,
           "log": [], "progress": "", "returncode": None,
           "started": time.time(), "zip": os.path.join(out_dir, f"{task_name}.zip"),
           "zips": [], "task_name": task_name}
    with JOBS_LOCK:
        JOBS[jid] = job

    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen(cmd, cwd=PIPELINE_DIR, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace", env=env, bufsize=1)
    job["proc"] = proc
    threading.Thread(target=_pump, args=(jid,), daemon=True).start()
    return job


def _pump(jid: str) -> None:
    """把子进程输出搬进 job.log，并解析进度。"""
    with JOBS_LOCK:
        job = JOBS[jid]
    proc = job["proc"]
    for line in proc.stdout:
        line = line.rstrip("\n")
        with JOBS_LOCK:
            job["log"].append(line)
            if len(job["log"]) > 4000:
                del job["log"][:1000]
            m = PROGRESS_RE.match(line.strip())
            if m:
                job["progress"] = f"{m.group(1)}/{m.group(2)} · {m.group(3)}"
    proc.wait()
    with JOBS_LOCK:
        job["returncode"] = proc.returncode
        job["state"] = "done" if proc.returncode == 0 else "failed"
        job["progress"] = ""
        job["ended"] = time.time()
        job["zips"] = _collect_zips(job)
        if job.get("kind") == "autofill":
            job["summary"] = read_autofill_summary(job)


def _collect_zips(job: dict) -> List[str]:
    """列出这次打包实际产出的 zip（分段打包会有多个）。

    按「主名.zip / 主名_pNN.zip」的自然顺序返回，便于前端逐个给下载链接。
    """
    out_dir = job.get("out_dir") or ""
    base = job.get("task_name") or ""
    if not out_dir or not base:
        return []
    found = []
    try:
        for name in os.listdir(out_dir):
            if not name.endswith(".zip"):
                continue
            stem = name[:-4]
            if stem == base or stem.startswith(base + "_p"):
                found.append(os.path.join(out_dir, name))
    except OSError:
        return []
    found.sort(key=lambda p: os.path.basename(p))
    return found


# --------------------------------------------------------------------------- #
# 自动补全（CVAT 导出 -> 全量真值）的后端支撑
# --------------------------------------------------------------------------- #
# 页面上要「选文件」，但 CVAT 导出是下载到使用者本机的，服务却在服务器上。
# 所以给两条路：浏览器上传（uploads/）或从服务器已允许的目录里浏览挑选。
# 目录浏览只读目录项/文件属性，不返回文件内容，且严格限制在几个根目录内。
UPLOAD_DIR = os.path.join(HERE, "uploads")
EXPORT_EXTS = (".zip", ".xml")
MAX_UPLOAD = 512 * 1024 * 1024


def allowed_roots() -> List[str]:
    """允许浏览的根目录：数据根、输出根、以及浏览器上传目录。"""
    cfg = load_config()
    roots = []
    for key in ("data_root", "out_root"):
        p = cfg.get(key)
        if p and os.path.isdir(p):
            rp = os.path.realpath(p)
            if rp not in roots:
                roots.append(rp)
    try:
        os.makedirs(UPLOAD_DIR, exist_ok=True)
    except OSError:
        pass
    rp = os.path.realpath(UPLOAD_DIR)
    if rp not in roots:
        roots.append(rp)
    return roots


def _in_roots(path: str, roots: List[str]) -> bool:
    return any(path == r or path.startswith(r + os.sep) for r in roots)


def config_payload() -> Dict:
    """/api/config 的返回值：配置 + 环境预检 + 补全页要用的默认路径。"""
    cfg = load_config()
    cfg["env"] = check_environment()
    cfg["upload_dir"] = os.path.realpath(UPLOAD_DIR)
    cfg["default_tasks"] = os.path.join(
        os.path.realpath(cfg["out_root"] or "."), "cvat_tasks")
    return cfg


def browse(path: str, only: str = "all") -> Dict:
    """列目录：给前端文件选择器用。path 为空时把几个根目录作为快捷入口返回。

    only=dirs   只要子目录（选输出目录/导出目录）
    only=export 子目录 + CVAT 导出（zip/xml）
    only=all    子目录 + 全部文件（但只列名字与大小，不读内容）
    """
    roots = allowed_roots()
    empty = {"path": "", "parent": "", "roots": roots,
             "dirs": [{"name": r, "path": r} for r in roots],
             "files": [], "exists": True}
    if not path:
        return empty
    p = os.path.realpath(path)
    if not _in_roots(p, roots):
        raise PermissionError("只能浏览数据根目录 / 输出根目录 / 上传目录之下的路径")
    if not os.path.isdir(p):
        raise FileNotFoundError(f"目录不存在：{path}")
    dirs, files = [], []
    try:
        with os.scandir(p) as it:
            for e in it:
                if e.name.startswith("."):
                    continue
                ep = os.path.join(p, e.name)
                if e.is_dir():
                    dirs.append({"name": e.name, "path": ep})
                elif e.is_file() and only != "dirs":
                    ok = (only == "all") or e.name.lower().endswith(EXPORT_EXTS)
                    if ok:
                        try:
                            st = e.stat()
                        except OSError:
                            st = None
                        files.append({"name": e.name, "path": ep,
                                      "size": st.st_size if st else 0,
                                      "mtime": st.st_mtime if st else 0})
    except OSError as exc:
        raise OSError(f"读目录失败：{exc}") from exc
    dirs.sort(key=lambda d: d["name"])
    files.sort(key=lambda d: d["name"])
    # 根目录的「上一级」回到快捷入口，避免越出允许范围
    parent = "" if not any(p.startswith(r + os.sep) for r in roots) else os.path.dirname(p)
    return {"path": p, "parent": parent, "roots": roots,
            "dirs": dirs, "files": files, "exists": True}


def list_exports() -> List[Dict]:
    try:
        os.makedirs(UPLOAD_DIR, exist_ok=True)
        out = []
        for name in sorted(os.listdir(UPLOAD_DIR)):
            if not name.lower().endswith(EXPORT_EXTS):
                continue
            p = os.path.join(UPLOAD_DIR, name)
            if os.path.isfile(p):
                st = os.stat(p)
                out.append({"name": name, "path": p, "size": st.st_size,
                            "mtime": st.st_mtime})
        return out
    except OSError:
        return []


def start_autofill_job(cfg: Dict) -> Dict:
    """把 CVAT 导出回填成全量真值 = 命令行 `cvat_sync.py convert` 的网页版。

    与拆帧/打包共用 JOBS + _pump，前端轮询 /api/job 就能拿到日志与结果。
    """
    dataset = (cfg.get("dataset") or "").strip()
    tasks = (cfg.get("tasks") or "").strip()
    export = (cfg.get("export") or "").strip()
    out = (cfg.get("out") or "").strip() or (
        os.path.join(dataset, "annotations") if dataset else "")

    if not dataset:
        raise ValueError("请先选择要补全的数据集")
    if not os.path.isfile(os.path.join(dataset, "manifest.json")):
        raise ValueError(f"{dataset} 里没有 manifest.json，不是数据集目录")
    if not tasks:
        raise ValueError("请选择打包任务目录（含 mapping.csv）")
    if not os.path.isdir(tasks):
        raise ValueError(f"任务目录不存在：{tasks}")
    if not export:
        raise ValueError("请选择 CVAT 导出文件（zip / xml）或装着多个导出的目录")
    if not os.path.exists(export):
        raise ValueError(f"导出路径不存在：{export}")
    if os.path.isdir(export):
        n = sum(1 for f in os.listdir(export) if f.lower().endswith(EXPORT_EXTS))
        if not n:
            raise ValueError(f"导出目录里没有 zip / xml：{export}")
    elif not export.lower().endswith(EXPORT_EXTS):
        raise ValueError("导出请选 CVAT 的 .zip 或 annotations.xml")

    has_map = any(files and "mapping.csv" in files
                  for _root, _dirs, files in os.walk(tasks))
    if not has_map:
        raise ValueError(f"任务目录下没有找到 mapping.csv：{tasks}\n"
                         "（要在「拆帧 / 打包工具」里先打包 CVAT 任务，"
                         "convert 靠 mapping.csv 把标注对回事件窗）")

    cmd = [sys.executable, os.path.join(PIPELINE_DIR, "cvat_sync.py"),
           "convert", "--dataset", dataset, "--tasks", tasks,
           "--export", export, "--out", out]
    if not bool(cfg.get("full_gt", True)):
        cmd.append("--no-full-gt")
    if not bool(cfg.get("interpolate", True)):
        cmd.append("--no-interpolate")
    mode = str(cfg.get("anchor_interp") or "auto")
    if mode not in ("auto", "linear", "copy"):
        raise ValueError(f"补全方式不支持：{mode}")
    cmd += ["--anchor-interp", mode]

    jid = new_job_id()
    job = {"id": jid, "state": "running", "cmd": cmd, "out_dir": out,
           "log": [], "progress": "", "returncode": None,
           "started": time.time(), "kind": "autofill",
           "dataset": dataset, "tasks": tasks, "export": export,
           "summary_path": os.path.join(out, "dvs.json")}
    with JOBS_LOCK:
        JOBS[jid] = job

    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen(cmd, cwd=PIPELINE_DIR, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace", env=env, bufsize=1)
    job["proc"] = proc
    threading.Thread(target=_pump, args=(jid,), daemon=True).start()
    return job


def read_autofill_summary(job: Dict) -> Optional[Dict]:
    """完成后读汇总 dvs.json 的 coverage，让网页直接显示「补了多少窗」。"""
    p = job.get("summary_path")
    if not p or not os.path.isfile(p):
        return None
    try:
        doc = load_json(p)
    except (OSError, ValueError):
        return None
    out_dir = job.get("out_dir") or ""
    files = [os.path.join(out_dir, n) for n in ("dvs.json", "rgb.json")
             if os.path.isfile(os.path.join(out_dir, n))]
    return {"coverage": doc.get("coverage", {}),
            "full_ground_truth": doc.get("full_ground_truth"),
            "coordinate_system": doc.get("coordinate_system"),
            "files": files}


# --------------------------------------------------------------------------- #
# 环境预检
# --------------------------------------------------------------------------- #
def check_environment() -> Dict:
    """检查拆帧所需的依赖是否齐备。

    最容易踩的坑：服务是用某个 Python 启的，但那个 Python 缺 cv2
    （写 RGB jpg 需要它）——管线会跑到一半才抛 RuntimeError。
    这里提前查，好让网站直接告诉用户缺什么。
    """
    import importlib.util as util

    have_cv2 = util.find_spec("cv2") is not None
    # 2026-11-27 补：cvat_sync.pack 读 extrinsics_dvs_rgb.yaml 需要 PyYAML。
    # 之前只查 cv2，导致缺 yaml 时打包跑到一半才 ModuleNotFoundError。
    have_yaml = util.find_spec("yaml") is not None
    ffmpeg = None
    if not have_cv2:
        try:
            from rawio import find_ffmpeg
            ffmpeg = find_ffmpeg()
        except Exception:
            ffmpeg = None

    problems = []
    if not have_yaml:
        problems.append(
            f"当前 Python（{sys.executable}）没有 PyYAML，无法读标定 yaml / 打包 CVAT 任务。"
            f"请执行：\"{sys.executable}\" -m pip install PyYAML")
    if not have_cv2:
        # 无 cv2 就写不了 jpg（save_rgb 依赖 cv2.imwrite）
        problems.append(
            f"当前 Python（{sys.executable}）没有 cv2，无法写 RGB jpg。"
            f"请执行：\"{sys.executable}\" -m pip install opencv-python-headless")
    if not have_cv2 and not ffmpeg:
        problems.append("也没有 ffmpeg 可用于解码 mp4（pip install imageio-ffmpeg）")

    return {
        "python": sys.executable,
        "have_cv2": have_cv2,
        "have_yaml": have_yaml,
        "ffmpeg": ffmpeg,
        "ok": not problems,
        "problems": problems,
    }


# --------------------------------------------------------------------------- #
# 视频元信息（只读 mp4 的 moov 区，不整文件载入内存）
# --------------------------------------------------------------------------- #
# 现场这批 4K mp4 有 40~135 MB，且 moov 在文件尾部。rawio.mp4_info() 会
# f.read() 整个文件，扫描 13 条视频会读进去上 GB，所以这里单独写一个轻量探测：
# 只遍历顶层 box 找到 moov，把那几 KB 读出来解析 mvhd / tkhd / stts。
VIDEO_META_CACHE: Dict[str, tuple] = {}
VIDEO_META_LOCK = threading.Lock()
MP4_INDEX = {"ts": 0.0, "data": {}, "root": "", "skip": ""}


def _iter_mp4_boxes(buf, start: int, end: int, seek=None):
    """遍历 box。buf 为 bytes 时按内存偏移；传 seek 时为文件对象 + 文件偏移。"""
    pos = start
    while pos + 8 <= end:
        if seek is None:
            hdr = buf[pos:pos + 16]
        else:
            seek(pos)
            hdr = buf.read(16)
        if len(hdr) < 8:
            return
        size = struct.unpack(">I", hdr[:4])[0]
        typ = hdr[4:8].decode("latin1", "replace")
        hlen = 8
        if size == 1:
            if len(hdr) < 16:
                return
            size = struct.unpack(">Q", hdr[8:16])[0]
            hlen = 16
        elif size == 0:
            size = end - pos
        if size < hlen or pos + size > end:
            return
        yield typ, pos + hlen, pos + size
        pos += size


def _find_box(data: bytes, path, start: int = 0, end: int = 0):
    """在已读入内存的 box payload 里按路径查找子 box。"""
    if not end:
        end = len(data)
    want = path[0]
    for typ, s, e in _iter_mp4_boxes(data, start, end):
        if typ == want:
            if len(path) == 1:
                return s, e
            sub = _find_box(data, path[1:], s, e)
            if sub:
                return sub
    return None


def probe_video(path: str) -> Optional[Dict]:
    """探测 mp4 时长 / 分辨率 / 帧数 / fps，只读 moov 区，带 mtime 缓存。

    duration_s 取 mvhd 的容器总时长（与 ffprobe 的 duration 一致）；
    manifest 里的 video_duration_us 是「最后一帧 PTS」，会短一帧左右。
    """
    try:
        st = os.stat(path)
        key = os.path.realpath(path)
        with VIDEO_META_LOCK:
            hit = VIDEO_META_CACHE.get(key)
            if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
                return dict(hit[2])
        meta = {"duration_s": 0.0, "width": 0, "height": 0, "fps": 0.0,
                "n_frames": 0, "size_bytes": st.st_size,
                "moov_at_tail": False}
        with open(path, "rb") as f:
            moov = None
            for typ, s, e in _iter_mp4_boxes(f, 0, st.st_size, seek=f.seek):
                if typ == "moov":
                    moov = (s, e, e - s, s)
                    break
            if not moov:
                return None
            s, e, n, box_at = moov
            meta["moov_at_tail"] = box_at > st.st_size * 0.5
            if n > 64 * 1024 * 1024:
                return None
            f.seek(s)
            data = f.read(n)
        mvhd = _find_box(data, ("mvhd",))
        if mvhd:
            ms, me = mvhd
            ver = data[ms]
            if ver == 1 and ms + 32 <= me:
                ts = struct.unpack(">I", data[ms + 20:ms + 24])[0]
                dur = struct.unpack(">Q", data[ms + 24:ms + 32])[0]
            elif ms + 20 <= me:
                ts = struct.unpack(">I", data[ms + 12:ms + 16])[0]
                dur = struct.unpack(">I", data[ms + 16:ms + 20])[0]
            else:
                ts, dur = 0, 0
            if ts:
                meta["duration_s"] = float(dur) / ts
        for typ, ts, te in _iter_mp4_boxes(data, 0, len(data)):
            if typ != "trak":
                continue
            tkhd = _find_box(data, ("tkhd",), ts, te)
            if tkhd and not meta["width"]:
                q, qe = tkhd
                ver = data[q]
                off = q + 4 + (32 if ver == 1 else 20) + 16 + 36
                if off + 8 <= qe:
                    w, h = struct.unpack(">II", data[off:off + 8])
                    meta["width"], meta["height"] = w >> 16, h >> 16
            mdhd = _find_box(data, ("mdia", "mdhd"), ts, te)
            stts = _find_box(data, ("mdia", "minf", "stbl", "stts"), ts, te)
            stsz = _find_box(data, ("mdia", "minf", "stbl", "stsz"), ts, te)
            timescale = 0
            if mdhd:
                q, qe = mdhd
                ver = data[q]
                if ver == 1 and q + 32 <= qe:
                    timescale = struct.unpack(">I", data[q + 20:q + 24])[0]
                elif q + 20 <= qe:
                    timescale = struct.unpack(">I", data[q + 12:q + 16])[0]
            n_frames, total_ticks = 0, 0
            if stts:
                q, qe = stts
                if q + 8 <= qe:
                    cnt = struct.unpack(">I", data[q + 4:q + 8])[0]
                    p = q + 8
                    for _ in range(min(cnt, 200000)):
                        if p + 8 > qe:
                            break
                        c, d = struct.unpack(">II", data[p:p + 8])
                        n_frames += c
                        total_ticks += c * d
                        p += 8
            if not n_frames and stsz:
                q, qe = stsz
                if q + 12 <= qe:
                    n_frames = struct.unpack(">I", data[q + 8:q + 12])[0]
            if n_frames:
                meta["n_frames"] = n_frames
                if not meta["duration_s"] and timescale and total_ticks:
                    meta["duration_s"] = float(total_ticks) / timescale
                if meta["duration_s"]:
                    meta["fps"] = n_frames / meta["duration_s"]
            if meta["width"] and meta["n_frames"]:
                break
        if not meta["duration_s"]:
            return None
        with VIDEO_META_LOCK:
            VIDEO_META_CACHE[key] = (st.st_mtime, st.st_size, dict(meta))
        return meta
    except (OSError, ValueError, struct.error, IndexError):
        return None


def build_mp4_index(root: str, skip: str = "", ttl: float = 20.0) -> Dict[str, str]:
    """建立 序列名 -> mp4 路径 的索引；剪枝跳过拆帧产物目录（里面是几十万张图）。"""
    root = os.path.realpath(root) if root else ""
    skip_real = os.path.realpath(skip) if skip else ""
    now = time.time()
    with VIDEO_META_LOCK:
        if (MP4_INDEX["root"] == root and MP4_INDEX["skip"] == skip_real
                and now - MP4_INDEX["ts"] < ttl and MP4_INDEX["data"]):
            return dict(MP4_INDEX["data"])
    idx: Dict[str, str] = {}
    if root and os.path.isdir(root):
        for dirpath, dirnames, filenames in os.walk(root):
            if skip_real:
                dirnames[:] = [d for d in dirnames
                               if os.path.realpath(os.path.join(dirpath, d)) != skip_real]
            for n in filenames:
                if n.lower().endswith(".mp4"):
                    p = os.path.join(dirpath, n)
                    stem = os.path.splitext(n)[0]
                    idx.setdefault(stem, p)
                    idx.setdefault(os.path.basename(dirpath) + "/" + stem, p)
                    # 片段布局 <录取>/<片段>/rgb.mp4 -> 序列 ID "<录取>_<片段>"
                    if n.lower() in ("rgb.mp4", "video.mp4"):
                        seg = os.path.basename(dirpath)
                        rec = os.path.basename(os.path.dirname(dirpath))
                        if seg and rec and rec != seg:
                            idx.setdefault(rec + "_" + seg, p)
    with VIDEO_META_LOCK:
        MP4_INDEX.update({"ts": now, "data": idx, "root": root, "skip": skip_real})
    return dict(idx)


def locate_video(seq: str, dataset_dir: str = "") -> Optional[str]:
    """按序列名定位源 mp4：数据集目录 -> data_root 索引 -> 序列 manifest 记录的 mp4 名。"""
    cfg = load_config()
    data_root, out_root = cfg.get("data_root", ""), cfg.get("out_root", "")
    cands: List[str] = []
    if dataset_dir:
        d = os.path.realpath(dataset_dir)
        cands += [os.path.join(d, seq + ".mp4"),
                  os.path.join(os.path.dirname(d), seq + ".mp4")]
    idx = build_mp4_index(data_root, out_root)
    if idx.get(seq):
        cands.append(idx[seq])
    if dataset_dir:
        try:
            m = load_json(safe_join(dataset_dir, "manifests", seq + ".json"))
            n = m.get("mp4") or ""
            if n and idx.get(os.path.splitext(n)[0]):
                cands.append(idx[os.path.splitext(n)[0]])
        except (OSError, ValueError):
            pass
    for k, v in idx.items():          # 兼容 <序列名>/rgb.mp4 这类布局
        parts = k.split("/")
        if len(parts) == 2 and (parts[0] == seq or parts[1] == seq):
            cands.append(v)
    for c in cands:
        if c and c.lower().endswith(".mp4") and os.path.isfile(c):
            return c
    return None


def dataset_seq_meta(dataset_dir: str) -> Dict[str, Dict]:
    """数据集里每个序列的源视频元信息，供前端下拉显示时长与弹窗预览。"""
    out: Dict[str, Dict] = {}
    md = os.path.join(dataset_dir, "manifests") if dataset_dir else ""
    if not md or not os.path.isdir(md):
        return out
    for fn in sorted(os.listdir(md)):
        if not fn.endswith(".json"):
            continue
        seq = os.path.splitext(fn)[0]
        try:
            m = load_json(os.path.join(md, fn))
        except (OSError, ValueError):
            continue
        dur = float(m.get("video_duration_us") or 0) / 1e6
        vp = locate_video(seq, dataset_dir)
        vm = probe_video(vp) if vp else None
        if vm and vm.get("duration_s"):
            dur = vm["duration_s"]
        out[seq] = {
            "duration_s": dur,
            "n_video_frames": int(m.get("n_video_frames") or 0),
            "fps": float(m.get("fps") or 0),
            "rgb_resolution": m.get("rgb_resolution") or [],
            "video_path": vp or "",
            "video": vm,
        }
    return out


# --------------------------------------------------------------------------- #
# 扫描 / 读取
# --------------------------------------------------------------------------- #
def scan_sequences(root: str) -> List[Dict]:
    """列出 root 下的序列（递归），兼容两种布局。

    A. 同名三件套 `<序列名>.raw/.mp4/.json`；
    B. 片段目录 `<录取>/<片段>/dvs.raw + rgb.mp4 + dvs.json`，每个片段算一条，
       序列 ID = `<录取>_<片段>`（见 seq_layout.resolve_sequence）。

    顺带探测每条 mp4 的时长/分辨率（只读 moov 区），供前端列表展示与预览；
    剪枝跳过拆帧产物目录，那里是几十万张图片，遍历一次代价很高。
    """
    if not root or not os.path.isdir(root):
        return []
    skip = os.path.realpath(load_config().get("out_root") or "")
    out = []
    for dirpath, dirnames, names in os.walk(root):
        if skip:
            dirnames[:] = [d for d in dirnames
                           if os.path.realpath(os.path.join(dirpath, d)) != skip]
        for n in sorted(names):
            if not n.lower().endswith(".raw"):
                continue
            raw = os.path.join(dirpath, n)
            name, mp4, js = resolve_sequence(raw)
            has_mp4 = os.path.isfile(mp4)
            out.append({
                "name": name,
                "raw": raw,
                "mp4": mp4 if has_mp4 else None,
                "json": js if os.path.isfile(js) else None,
                "raw_bytes": os.path.getsize(raw),
                "mtime": os.path.getmtime(raw),
                "video": probe_video(mp4) if has_mp4 else None,
            })
    out.sort(key=lambda d: d["name"])
    return out


def list_datasets(root: str) -> List[Dict]:
    """列出输出根目录下的数据集目录（含 manifest.json 的）。

    返回按「最近拆帧」倒序：manifest.created（秒级）为主键，目录 mtime 为次键。
    前端默认选中第一条，即上一次拆帧产出或复用的数据集。
    """
    if not root or not os.path.isdir(root):
        return []
    out = []
    for name in sorted(os.listdir(root)):
        d = os.path.join(root, name)
        mf = os.path.join(d, "manifest.json")
        if os.path.isdir(d) and os.path.exists(mf):
            try:
                with open(mf, "r", encoding="utf-8") as f:
                    m = json.load(f)
                seqs = m.get("sequences", {})
                out.append({
                    "name": name, "path": d,
                    "n_sequences": len(seqs),
                    "n_windows": sum(s.get("n_valid_windows", 0)
                                     for s in seqs.values()),
                    "created": m.get("created", ""),
                    "mtime": os.path.getmtime(d),
                    "window_us": m.get("window_us"),
                })
            except (OSError, ValueError):
                pass
    out.sort(key=lambda x: (x.get("created") or "", x.get("mtime") or 0), reverse=True)
    return out


def scan_tasks_info(root: str) -> Dict:
    """扫任务目录的 mapping.csv / plan.json，回报**实际**打包单位与覆盖情况。

    自动补全页用它判断「这批导出是按 RGB 画面还是按 DVS 事件窗打包的」，
    从而正确显示标注源密度。旧任务没有 pack_unit 列 -> 一律视为 rgb（旧行为）。
    """
    info = {"pack_unit": "rgb", "window_stride": 1, "n_tasks": 0,
            "n_frames": 0, "n_covered_windows": 0, "n_seqs": 0,
            "source": "mapping.csv"}
    if not root or not os.path.isdir(root):
        return info
    units, strides, groups, seqs = set(), set(), set(), set()
    n_frames, n_tasks = 0, 0
    for dirpath, _dirnames, filenames in os.walk(root):
        if "mapping.csv" not in filenames:
            continue
        n_tasks += 1
        pp = os.path.join(dirpath, "plan.json")
        if os.path.isfile(pp):
            try:
                with open(pp, encoding="utf-8") as f:
                    pl = json.load(f)
                if pl.get("pack_unit"):
                    units.add(str(pl["pack_unit"]))
                    strides.add(max(1, int(pl.get("window_stride") or 1)))
            except (OSError, ValueError, TypeError):
                pass
        try:
            with open(os.path.join(dirpath, "mapping.csv"),
                      newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
        except (OSError, UnicodeError):
            continue
        n_frames += len(rows)
        for r in rows:
            if r.get("seq"):
                seqs.add(r["seq"])
            if r.get("pack_unit"):
                units.add(r["pack_unit"])
            g = [x for x in (r.get("window_group") or "").split("|") if x]
            if g:
                groups.update(g)
                if r.get("pack_unit") == "window":
                    strides.add(len(g))
    # 混合单位时以 window 为准（更安全：不会低估精度）
    info["pack_unit"] = "window" if "window" in units else "rgb"
    info["window_stride"] = max(strides) if strides else 1
    info["n_tasks"] = n_tasks
    info["n_frames"] = n_frames
    info["n_covered_windows"] = len(groups)
    info["n_seqs"] = len(seqs)
    return info


def safe_join(root: str, *parts: str) -> str:
    """把 parts 拼到 root 下，并确保结果没有跳出 root。"""
    root_real = os.path.realpath(root)
    target = os.path.realpath(os.path.join(root_real, *parts))
    if target != root_real and not target.startswith(root_real + os.sep):
        raise ValueError("路径越界")
    return target


def load_json(path: str):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# --------------------------------------------------------------------------- #
# 事件帧预览（16 位灰度 PNG -> 对数归一化的彩色 RGB）
# --------------------------------------------------------------------------- #
# 极性配色与前端图表一致：ON=蓝、OFF=红（dark 模式已校验的分类色对）
POL_ON = (0x39, 0x87, 0xE5)
POL_OFF = (0xE6, 0x67, 0x67)


def event_frame_preview(png_path: str) -> bytes:
    """把 (2H,W) 16 位灰度事件帧渲染成可看的 RGB PNG。

    上半 OFF、下半 ON（与数据集落盘口径一致），按对数归一化压制热像素。
    """
    img = read_png_gray16(png_path)
    h2, w = img.shape
    h = h2 // 2
    off = img[:h].astype(np.float64)
    on = img[h:].astype(np.float64)

    def norm(a: np.ndarray) -> np.ndarray:
        """对数归一化。用 99.5 分位而非最大值——否则个别热像素（README 提到
        单像素 50 ms 内 3 万事件）会把整幅图压成全黑。"""
        lg = np.log1p(a)
        m = np.percentile(lg, 99.5)
        return np.clip(lg / m, 0, 1) if m > 0 else lg

    off_n, on_n = norm(off), norm(on)
    # 极性分通道写色：OFF 只写红/绿，ON 只写绿/蓝。
    # 不能用逐通道 max —— 那样任何一个 OFF 像素都会盖掉同位置的 ON。
    rgb = np.zeros((h, w, 3), np.uint8)
    rgb[:, :, 0] = (off_n * POL_OFF[0]).astype(np.uint8)
    rgb[:, :, 2] = (on_n * POL_ON[2]).astype(np.uint8)
    rgb[:, :, 1] = np.clip(off_n * POL_OFF[1] + on_n * POL_ON[1], 0, 255).astype(np.uint8)
    return png_bytes(rgb)


def load_window_events(npz_path: str, max_points: int = 20000) -> Dict:
    """读一窗的事件流，给出统计 + 降采样后的点（前端画 x–t 散点）。"""
    with np.load(npz_path) as z:
        t = z["t"].astype(np.int64)
        t_rel = z["t_rel"].astype(np.int64)
        x = z["x"].astype(np.int32)
        y = z["y"].astype(np.int32)
        p = z["p"].astype(np.int8)
    n = int(t.size)
    on = int((p > 0).sum())
    step = max(1, n // max_points)
    sl = slice(None, None, step)
    return {
        "n": n, "n_on": on, "n_off": n - on,
        "t0": int(t[0]) if n else 0, "t1": int(t[-1]) if n else 0,
        "step": step,
        "t_rel": t_rel[sl].tolist(), "x": x[sl].tolist(),
        "y": y[sl].tolist(), "p": p[sl].tolist(),
    }


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
class Handler(BaseHTTPRequestHandler):
    server_version = "FuseLabel/1.0"
    # 视频弹窗要靠 Range 分段读取（这批 mp4 的 moov 在文件尾部），
    # HTTP/1.1 + 精确的 Content-Length 才能复用连接、正常拖动进度条。
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):        # 安静一点，只打错误
        pass

    def do_HEAD(self):
        # 浏览器在探测视频时可能先发 HEAD；复用 GET 逻辑，_send / _serve_video
        # 都会检查 self.command，不写响应体但仍给出正确的长度头。
        self.do_GET()

    # -- 响应工具 -------------------------------------------------------- #
    def _send(self, code: int, body: bytes, ctype: str,
              extra: Optional[Dict[str, str]] = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _error(self, msg: str, code: int = 400):
        self._json({"error": str(msg)}, code)

    def _body(self) -> Dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        raw = self.rfile.read(n)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("gbk")      # Windows 命令行客户端的常见编码
        return json.loads(text)

    # -- 路由 ------------------------------------------------------------ #
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        one = lambda k, d=None: (q.get(k) or [d])[0]   # noqa: E731
        try:
            if u.path in ("/", "/index.html"):
                return self._static("index.html", "text/html; charset=utf-8")
            if u.path == "/autofill.html":
                return self._static("autofill.html", "text/html; charset=utf-8")
            if u.path == "/api/config":
                return self._json(config_payload())
            if u.path == "/api/browse":
                try:
                    return self._json(browse(one("path", ""), one("only", "all")))
                except PermissionError as exc:
                    return self._error(str(exc), 403)
                except (OSError, FileNotFoundError) as exc:
                    return self._error(str(exc), 404)
            if u.path == "/api/exports":
                return self._json({"exports": list_exports(),
                                   "upload_dir": os.path.realpath(UPLOAD_DIR)})
            if u.path == "/api/autofill-file":
                jid, name = one("id", ""), one("name", "")
                with JOBS_LOCK:
                    job = JOBS.get(jid) or {}
                files = ((job.get("summary") or {}).get("files") or [])
                fp = next((p for p in files
                           if os.path.basename(p) == name), "")
                if not fp or not os.path.isfile(fp):
                    return self._error("汇总文件还没生成", 404)
                with open(fp, "rb") as f:
                    return self._send(200, f.read(), "application/json; charset=utf-8",
                                      {"Content-Disposition":
                                       f'attachment; filename="{name}"'})
            if u.path == "/api/job":
                with JOBS_LOCK:
                    job = JOBS.get(one("id", ""))
                if not job:
                    return self._error("任务不存在", 404)
                return self._json({k: v for k, v in job.items() if k != "proc"})
            if u.path == "/api/datasets":
                return self._json({"datasets": list_datasets(one("root", ""))})
            if u.path == "/api/dataset":
                d = one("dir", "")
                if not os.path.exists(os.path.join(d, "manifest.json")):
                    return self._error("该目录没有 manifest.json", 404)
                return self._json(load_json(os.path.join(d, "manifest.json")))
            if u.path == "/api/pack-plan":
                d = one("dir", "")
                if not os.path.isfile(os.path.join(d, "manifest.json")):
                    return self._error("该目录没有 manifest.json", 404)
                from cvat_sync import compute_pack_plan   # noqa: E402
                seq = one("seq", "")
                plan = compute_pack_plan(d, [seq] if seq else None,
                                         float(one("ratio", "1")),
                                         int(one("max", "10000")),
                                         int(one("min", "1")),
                                         pack_unit=one("unit", "rgb"),
                                         window_stride=int(one("stride", "1") or 1))
                plan["layout"] = one("layout", "side-by-side")
                gs = int(one("group", "0") or 0)
                mt = int(one("tail", str(DEFAULT_MIN_TAIL)) or 0)
                plan["group_size"] = gs
                plan["min_tail"] = mt
                # 分段数 / 每段帧数：与实际打包共用同一套柔性分段规则
                segs = []
                for v in (plan.get("per_seq") or {}).values():
                    n = int(v.get("n_pack") or 0)
                    segs += segment_sizes(n, gs, mt)
                plan["segments"] = segs
                plan["n_segments"] = len(segs) or 1
                return self._json(plan)
            if u.path == "/api/tasks-info":
                return self._json(scan_tasks_info(one("dir", "")))
            if u.path == "/api/seq":
                d, s = one("dir", ""), one("seq", "")
                p = safe_join(d, "manifests", s + ".json")
                return self._json(load_json(p))
            if u.path == "/api/seq-meta":
                return self._json({"sequences": dataset_seq_meta(one("dir", ""))})
            if u.path == "/api/video":
                return self._serve_video(one("path", ""))
            if u.path == "/api/img":
                return self._serve_image(one("dir", ""), one("seq", ""),
                                         one("id", "0"), one("kind", "rgb"))
            if u.path == "/api/events":
                d, s, i = one("dir", ""), one("seq", ""), one("id", "0")
                p = safe_join(d, "events", s, f"{int(i):06d}.npz")
                return self._json(load_window_events(p))
            if u.path == "/api/download":
                # 只发打包任务产出的那个 zip（按 job id 取，不接受任意路径）
                jid = one("id", "")
                with JOBS_LOCK:
                    job = JOBS.get(jid) or {}
                zips = job.get("zips") or []
                name = one("name", "")
                if name:
                    # 指定了具体产物（分段打包时逐个下载）
                    zp = next((z for z in zips
                               if os.path.basename(z) == name), "")
                else:
                    zp = zips[0] if zips else (job.get("zip") or "")
                if not zp or not os.path.isfile(zp):
                    return self._error("打包产物还没生成", 404)
                with open(zp, "rb") as f:
                    data = f.read()
                return self._send(200, data, "application/zip",
                                  {"Content-Disposition":
                                   f'attachment; filename="{os.path.basename(zp)}"'})
            return self._error("没有这个接口", 404)
        except Exception as exc:                       # noqa: BLE001
            self._error(f"{type(exc).__name__}: {exc}", 500)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        # 上传是原始字节，不能走 _body() 的 JSON 解析
        if u.path == "/api/upload-export":
            try:
                return self._upload_export(urllib.parse.parse_qs(u.query))
            except Exception as exc:                   # noqa: BLE001
                return self._error(f"{type(exc).__name__}: {exc}", 500)
        try:
            body = self._body()
            if u.path == "/api/config":
                cfg = load_config()
                for k in ("data_root", "out_root"):
                    if k in body:
                        cfg[k] = str(body[k])
                save_config(cfg)
                return self._json(config_payload())
            if u.path == "/api/scan":
                root = body.get("root") or load_config()["data_root"]
                return self._json({"root": root, "sequences": scan_sequences(root)})
            if u.path == "/api/run":
                env = check_environment()
                if not env["ok"]:
                    # 别跑到一半才炸：缺依赖就在开跑前拦下
                    return self._error("环境缺依赖：\n" + "\n".join(env["problems"]), 400)
                job = start_job(body)
                return self._json({k: v for k, v in job.items() if k != "proc"})
            if u.path == "/api/pack":
                try:
                    job = start_pack_job(body)
                except ValueError as exc:
                    return self._error(str(exc), 400)
                return self._json({k: v for k, v in job.items() if k != "proc"})
            if u.path == "/api/autofill":
                try:
                    job = start_autofill_job(body)
                except ValueError as exc:
                    return self._error(str(exc), 400)
                return self._json({k: v for k, v in job.items() if k != "proc"})
            return self._error("没有这个接口", 404)
        except Exception as exc:                       # noqa: BLE001
            self._error(f"{type(exc).__name__}: {exc}", 500)

    # -- CVAT 导出上传 ---------------------------------------------------- #
    def _upload_export(self, q):
        """接收浏览器选中的 CVAT 导出 zip / annotations.xml，落到 uploads/。

        用原始字节 + 查询串里的文件名，比 multipart / base64 简单，也不吃内存峰值。
        """
        name = os.path.basename(((q.get("name") or [""])[0] or "").replace("\\", "/"))
        if not name.lower().endswith(EXPORT_EXTS):
            return self._error("只接受 CVAT 导出的 .zip 或 .xml", 400)
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return self._error("空文件", 400)
        if n > MAX_UPLOAD:
            return self._error("文件超过 512 MB 上限", 400)
        os.makedirs(UPLOAD_DIR, exist_ok=True)
        path = os.path.join(UPLOAD_DIR, name)
        left = n
        with open(path, "wb") as f:
            while left > 0:
                chunk = self.rfile.read(min(1024 * 1024, left))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        if left:
            return self._error("上传不完整", 400)
        return self._json({"name": name, "path": path, "size": n})

    # -- 图片 ------------------------------------------------------------ #
    def _serve_image(self, d: str, seq: str, fid: str, kind: str):
        if not d or not seq:
            return self._error("缺少参数", 400)
        try:
            if kind == "rgb":
                p = safe_join(d, "rgb_frames", seq, f"{int(fid):06d}_rgb.jpg")
                with open(p, "rb") as f:
                    return self._send(200, f.read(), "image/jpeg")
            if kind == "ev_raw":
                p = safe_join(d, "ev_frames", seq, f"{int(fid):06d}_evframe.png")
                with open(p, "rb") as f:
                    return self._send(200, f.read(), "image/png")
            if kind == "ev_preview":
                p = safe_join(d, "ev_frames", seq, f"{int(fid):06d}_evframe.png")
                return self._send(200, event_frame_preview(p), "image/png")
            return self._error("未知图片类型", 400)
        except FileNotFoundError:
            return self._error("图片不存在", 404)

    # -- 视频流（Range / 206） ------------------------------------------- #
    def _video_roots(self) -> List[str]:
        cfg = load_config()
        return [os.path.realpath(cfg[k]) for k in ("data_root", "out_root")
                if cfg.get(k) and os.path.isdir(cfg[k])]

    def _serve_video(self, raw_path: str):
        """按字节范围流式返回 mp4，供浏览器 <video> 播放与拖动进度条。

        安全：只接受配置里 data_root / out_root 之下的 .mp4，避免变成任意文件读取。
        现场这批 mp4 的 moov 在文件尾部，浏览器会先发一个尾部 Range 请求取索引，
        再回过头请求开头 —— 没有 206 就基本播不了。
        """
        if not raw_path:
            return self._error("缺少 path", 400)
        try:
            p = os.path.realpath(raw_path)
        except OSError:
            return self._error("路径无效", 400)
        if not p.lower().endswith(".mp4") or not os.path.isfile(p):
            return self._error("mp4 不存在", 404)
        roots = self._video_roots()
        if not roots or not any(p == r or p.startswith(r + os.sep) for r in roots):
            return self._error("视频不在允许的数据目录内", 403)
        size = os.path.getsize(p)
        if size <= 0:
            return self._error("空视频文件", 404)

        start, end, status = 0, size - 1, 200
        rng = (self.headers.get("Range") or "").strip()
        if rng:
            m = re.match(r"^bytes=(\d*)-(\d*)$", rng)
            if not m:
                return self._range_not_satisfiable(size)
            a, b = m.group(1), m.group(2)
            if not a and not b:
                return self._range_not_satisfiable(size)
            try:
                if not a:                       # 后缀长度：bytes=-1024
                    start = max(0, size - int(b))
                else:
                    start = int(a)
                    if b:
                        end = min(int(b), size - 1)
            except ValueError:
                return self._range_not_satisfiable(size)
            if start >= size or start > end:
                return self._range_not_satisfiable(size)
            status = 206
        length = end - start + 1

        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with open(p, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            # 用户关掉弹窗/拖动进度条时浏览器会直接断开，正常现象
            self.close_connection = True

    def _range_not_satisfiable(self, size: int):
        self.send_response(416)
        self.send_header("Content-Range", f"bytes */{size}")
        self.send_header("Content-Length", "0")
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    # -- 静态文件 -------------------------------------------------------- #
    def _static(self, name: str, ctype: str):
        p = safe_join(STATIC, name)
        with open(p, "rb") as f:
            self._send(200, f.read(), ctype)


def main():
    ap = argparse.ArgumentParser(description="FuseLabel 拆帧可视化服务")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8091)
    args = ap.parse_args()

    cfg = load_config()
    print(f"数据根目录: {cfg['data_root']}")
    print(f"输出根目录: {cfg['out_root']}")
    print(f"打开浏览器访问 http://{args.host}:{args.port}/")
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
