# 视频拆帧管线（技术方案 §3）

> 项目总览（整体架构、前后景分离算法、标注闭环）见 [根 README](../README.md)。

把 DVSync 相机的 `.raw`（事件流）+ `.mp4`（RGB）+ `.json`（标定）拆成
「50 ms 事件窗 + 因果配对的 RGB 帧」数据集，供后续标注与前后景分离使用。

## 环境

建议用独立虚拟环境（Python 3.9+），且 **WebUI 服务与拆帧子进程必须是同一个解释器**：

```bash
python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt   # Windows: .venv\Scripts\python.exe -m pip ...
.venv/bin/python dvs_rgb_pipeline.py selftest
```

机器上存在多个 Python 时，**用错解释器会缺 `cv2`**（典型症状：跑到一半抛
「没有可用的视频解码器」）。下面的 `python` 一律指该虚拟环境里的解释器。

## 用法

```bash
# 0) 自检（不依赖数据，验证解码 / 切窗 / 事件帧 / PNG 无损）
python dvs_rgb_pipeline.py selftest

# 1) 诊断（方案 §3.1）：锁格式 + 看 mp4 时间轴 + 解时间轴对齐
python dvs_rgb_pipeline.py diagnose --seq "./data/<序列目录>" --limit 3

# 2) 正式拆帧（--seq 可给目录，也可给多个 .raw 文件）
python dvs_rgb_pipeline.py extract --seq "./data/<序列目录>" --out ./fgbg_dataset

# 3) 数据集质检（逐窗重算事件帧与 PNG 比对）
python verify_dataset.py --dataset ./fgbg_dataset --deep

# 4) 网页版：选序列 / 调参数 / 跑 / 看图看事件流
python webui/server.py --port 8091     # 打开 http://127.0.0.1:8091/

# 5) 打包成 CVAT 任务（人工标注用），以及把标注回填成数据集真值
python cvat_sync.py selftest
python cvat_sync.py pack --dataset ../fgbg_dataset --out ../cvat_tasks \
                         --per-seq 10 --fred-seq 110 --fred-frames 240
# 默认就按 DVS 事件窗打包（一窗一张，真值时间精度 = 窗长）；--window-stride > 1 会复制标注，不推荐
python cvat_sync.py pack --dataset ./output/<序列名> --out ./cvat_tasks \
                         --seqs <序列名> --pack-unit window --window-stride 1
python cvat_sync.py convert --dataset ../fgbg_dataset --tasks ../cvat_tasks \
                             --export ~/Downloads/cvat_export.zip
```

CVAT 的部署、标注规范、导出回填见 [根 README](../README.md)。

详见 [webui/README.md](webui/README.md)。

## raw 格式：EVT 3.0（已确定，无需再猜）

Dvsense DVSync 的 `.raw` 是 **EVT 3.0**（Prophesee 向量化事件编码）：

- 文本头 `% key value`，以 `% end` 结束；
- 数据区是连续的**小端 16 位字**流（不是 32 位字流）；
- 类型码在 `bits15:12`，载荷在 `bits11:0`：

  | 类型 | 含义 |
  |------|------|
  | 0x0 | `EVT_ADDR_Y`　y = bits10:0 |
  | 0x2 | `EVT_ADDR_X`　x = bits10:0，bit11 = 极性 |
  | 0x3 | `VECT_BASE_X`　向量事件的基准 x 与极性 |
  | 0x4 / 0x5 | `VECT_12` / `VECT_8`　12/8 位有效掩码 |
  | 0x6 / 0x8 | `EVT_TIME_LOW` / `EVT_TIME_HIGH`　时间戳低/高 12 位 |
  | 0xA | `EXT_TRIGGER`　外部触发 |
  | 0x7 / 0xE / 0xF | `CONTINUED_4` / `OTHERS` / `CONTINUED_12`（参考解码器同样不产生 CD 事件） |

`evtio.py` 是**纯 numpy 的向量化实现**，不依赖官方 crate，且已与官方参考解码器
（`evt3` crate 0.4.1）在 55,206,092 个事件上**逐事件完全一致**（x / y / 极性 / 时间戳
四项 `array_equal` 全为 True）。

> 早期版本靠「现场位域猜测」反推布局，在真实数据上覆盖率只有 0.8%（切出 1 个窗而不是
> 125 个）。该模型已整体废弃，`detect.py` 改为**可证伪的格式校验**：头自述 EVT3 +
> 数据区能被 2 整除 + 类型码全在 EVT3 定义内 + 坐标恒在传感器分辨率内 + 时间字成对。

## 时间轴对齐（关键，方案 §3.3）

**EVT3 的时间戳是自由运行的 24 位 µs 计数器**（每 2²⁴ = 16.777216 s 回绕一次），
而 raw 头的 `dvs_start_timestamp` 是它的**绝对值**。因此解包：

```
L     = round((dvs_start_timestamp - t_first_event) / 2**24)
t_abs = t_evt3 + L * 2**24
```

在全部 26 条序列上验证：`(dvs_start - t0)/2**24` 的小数部分全部 < 0.0002，
解包后「首事件时刻 − dvs_start」落在 **[5 µs, 3146 µs]** 区间内（传感器启动延迟量级），
即对齐基准是硬件级的确定量，不是统计猜测。

RGB 一侧用 **mp4 的 stts 真实 PTS**（timescale = 1e6，即 µs），帧的**曝光中心** =
`PTS + 时长/2`。注意：**不能用 `n_frames / duration` 反推 fps** —— 编码器尾部会留一个
0 时长样本，本数据集真实帧间隔是 67003.6 µs（14.9245 fps），而 `n_frames/duration`
会算出 15.085 fps（偏差 1%），且 OpenCV 的 `CAP_PROP_FPS` 给的就是这个错值。

最后统一重定基：**事件时间戳序列内从 0 起算**（方案 §3.2），RGB 帧时刻换算到同一原点：

```
t_ev_rel = t_abs - origin                    # origin = 首个事件的绝对时刻
t_rgb_rel = aps_start + PTS + 时长/2 - origin
```

因果配对：对每个窗，取**窗末之后最近的一帧** RGB（`searchsorted(..., side="left")`），
保证推理时不偷看未来。

## 拆帧口径（方案 §3.2 / §3.3）

| 项 | 取值 |
|----|------|
| 事件四元组 | `(t, x, y, pol)`，`t` 单位 µs、序列内从 0 起算 |
| 坐标 | 原点左上，x 右 y 下，越界丢弃并计数 |
| 极性 | ON = +1，OFF = −1 |
| 窗口 | 50,000 µs，窗内事件按极性分通道计数 → `(2, H, W)`（**OFF 通道在上、ON 通道在下**） |
| 同步 | 因果：窗末之后最近的一帧 RGB |
| 空窗 | 窗内事件数 < 10 直接跳过 |
| 命名 | `{id:06d}_rgb.jpg` / `{id:06d}_evframe.png` / `{id:06d}.npz`，同一序号三元组 |

## 输出结构（方案 §3.4）

```
fgbg_dataset/
├── events/<seq>/<id:06d>.npz          # 窗内原始事件：t(序列内绝对µs) t_rel(相对窗起µs) x y p(±1)
├── rgb_frames/<seq>/<id:06d>_rgb.jpg   # 因果配对的 RGB 帧
├── rgb_frames/<seq>/timestamps.txt     # id / 帧号 / RGB曝光中心µs / 窗起止 / 事件数
├── ev_frames/<seq>/<id:06d>_evframe.png# 事件帧：16 位灰度 (2H, W)，上半 OFF、下半 ON
├── annotations/<seq>.json              # 标注骨架（方案 §4.4，annotations 留空待填）
├── manifests/<seq>.json                # 每窗时间戳/事件数/同步误差，供同步质量审计
├── calibration/
│   ├── <seq>/                          # 每序列一套完整标定（offset 每序列不同）
│   │   ├── intrinsics_dvs.yaml         # DVS 内参（厂商 json：fx=1603.78 + 5 项畸变）
│   │   ├── intrinsics_rgb.yaml         # RGB 内参（厂商 json 未提供，待标定板补齐）
│   │   ├── extrinsics_dvs_rgb.yaml     # 双目仿射（厂商 json，含 dvs→rgb / rgb→dvs）
│   │   └── time_offset.yaml            # offset = t_rgb_start - t_ev_start（§3.3）
│   ├── intrinsics_dvs.yaml             # 设备级标定（首序列，与 §3.4 目录树一致）
│   ├── intrinsics_rgb.yaml
│   ├── extrinsics_dvs_rgb.yaml
│   └── time_offset.yaml                # 设备级 + per_sequence 各序列 offset 汇总
├── splits/{train,val,excluded}.txt     # 按**序列**划分的防泄漏切分
├── tools/verify_dataset.py             # 数据集质检脚本
└── manifest.json                       # 数据集总览（含每序列摘要与切分归属）
```

### 关于事件帧 PNG 的格式

事件帧用 **16 位灰度 PNG**，尺寸 `(2H, W)`：上半是 OFF 通道、下半是 ON 通道。
原因是 PNG 虽允许 16 位真彩色，但 PIL / OpenCV 都读不回来（会被回落成 8 位，
计数 300 → 1、60000 → 234），**16 位灰度才真正无损**。
需要 `(2, H, W)` 张量时：

```python
import numpy as np
from verify_dataset import read_png_gray16
img = read_png_gray16("ev_frames/<seq>/000000_evframe.png")
ev = img.reshape(2, H, W)      # [0]=OFF, [1]=ON
```

原始事件也在同序号的 `.npz` 里，事件帧可完全由它重建（质检脚本会逐像素核对）。

### 防泄漏切分

train/val **按序列划分，不按帧随机切**（方案 §3.4）。本数据集相邻序列往往只隔
几十秒、多为同一场景的连续拍摄，因此切分还做了两层保护：

1. 序列按时间排序后切成**连续块**，整块划入 val，块内不拆开；
2. 与 val 块在时间上紧邻的序列进入 `excluded`（holdout），既不进 train 也不进 val。

`--val-ratio` 控制验证集占比，`--guard` 控制保护带宽度。

## 依赖

```bash
pip install numpy
pip install opencv-python-headless    # RGB 解码 + 写 jpg
```

- EVT3 解码、mp4 元数据解析、PNG 读写**全部是纯 numpy / 标准库实现**，不装 OpenCV 也能跑，
  只是写 jpg 需要 OpenCV；
- 若无 OpenCV，可装 `ffmpeg` 或 `imageio-ffmpeg` 作为解码后端。

## 已知边界

- **厂商标定 json 的仿射与实测对不上**：用 json 里的 `rgb→dvs` 仿射把 RGB 映射到
  DVS 网格后，事件图与 RGB 边缘的归一化互相关只有 ≈0.1（穷尽平移/尺度搜索也找不到
  合理峰值）。大尺度结构是同一场景（左侧枝干、右侧天空无事件），但精确配准不符。
  §3.4 本就标注「双目标定（拿到标定板后补）」，建议拿标定板重做外参；管线已把厂商
  给的矩阵原样写进 `calibration/extrinsics_dvs_rgb.yaml`，不擅自修改。
- RGB 内参（`intrinsics_rgb.yaml`）厂商 json 里没有，只写出了图像尺寸。
- mp4 若被裁剪过，`aps_start` 与视频起点会脱节；当前管线以 `aps_start` 为视频起点，
  偏差会体现在 manifest 的 `sync_gap_us` 上（正常应在 `[0, 一帧间隔)` 内）。
- 每个窗写一份 RGB 帧（相邻窗可能对应同一视频帧），这是方案 §3.3 的命名约定。
- 事件图存在个别热像素（单像素 50 ms 内 3 万事件），做可视化时建议对数归一化。
