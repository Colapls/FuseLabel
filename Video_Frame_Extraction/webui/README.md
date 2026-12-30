# 拆帧可视化站点（webui）

把 `dvs_rgb_pipeline.py` 的拆帧过程做成一个本地网页：选序列 → 调参数 → 跑 → 看图看事件流。

**不重写拆帧逻辑**：网站起一个本地 HTTP 服务，拆帧时**子进程调用既有的 CLI**
（`dvs_rgb_pipeline.py extract`），展示时读既有的数据集产物。所以站点看到的
永远和命令行跑出来的一致。

## 启动

```bash
cd Video_Frame_Extraction
python webui/server.py --port 8091
# 打开 http://127.0.0.1:8091/
```

> 建议用独立虚拟环境：`python -m venv .venv`，再用 `.venv` 里的解释器启动
> （Windows 为 `.venv\Scripts\python.exe`）。
> 用错解释器（缺 `cv2`）会跑到一半抛「没有可用的视频解码器」——见下面的说明。

零新依赖：`http.server` + numpy（管线本来就要）。自检：

```bash
python webui/selftest.py
```

> **务必用同一个解释器开服务和跑管线。** 服务是子进程调用管线的，所以
> 「启服务那个 Python」必须装了 `opencv-python-headless`（写 RGB jpg 要它）。
> 机器上同时存在多个 Python 解释器时最容易踩这个坑——典型症状是跑到一半抛
> `RuntimeError: 没有可用的视频解码器`。
> 网站现在会在开跑前检查，缺依赖会**直接拦下并告诉你用哪个解释器装**：
>
> ```
> python -m pip install opencv-python-headless
> ```
>
> 页面左下角会显示当前用的是哪个解释器、cv2 是否可用。

## 用法

1. **数据源**：填数据根目录（一个序列 = 同名 `.raw` + `.mp4` + `.json` 三件套），点「扫描」。
2. **勾选序列**：可多选，也可以「全选」一把拆 27 条。
3. **拆帧参数**：窗口 (ms)、最小事件数、验证集序列占比、保护带、输出根目录。
   后三个直接对应 CLI 的 `--window-ms / --min-events / --val-ratio / --guard`。
4. **开始拆帧**：后台子进程跑，日志实时回显，**进度条 + 状态行**显示
   「正在拆帧 · 2/10 · DSP…_144938 · 120/117」。
   **一段视频一个数据集目录，目录名 = 视频文件名**（`./output/<序列名>/`），
   不用在 `run-<时间戳>` 里翻；重跑同一段直接复用已有结果。
5. **看结果**：选数据集 → 选序列 → 选窗口。
6. **打包 CVAT 任务**（可选）：左栏「CVAT 任务打包」→ 选数据集 → 选一条序列 →
   设「每组帧数」（默认 100，长序列按连续时间切段）与「打包单位」→ 打包 →
   下载 `<序列名>.zip`（分段时是 `<序列名>_p01/_p02...`）→
   传到 CVAT 建图片任务（**左 DVS / 右 RGB** 并排图，**在左侧 DVS 上标注**）。
   - **打包单位 `rgb`**（默认）：候选 = 去重 RGB 画面，左面板以 RGB 曝光时刻为中心
     重新积分。窗口切细不增加可标注画面，真值精度受 RGB 帧率限制。
   - **打包单位 `window`**：候选 = 每个 DVS 事件窗，左面板直接读该窗落盘的
     `ev_frames/<seq>/<id>_evframe.png`，右侧 RGB 只作对照；标注与窗一一对应，
     真值精度 = 窗长。配合「抽窗间隔（每 N 窗）」可每 N 窗抽一张，锚点广播
     覆盖到下一个锚点前，仍覆盖全部窗，精度 = N × 窗长。
   - 帧数计算面板实时给出候选数、打包帧数、每帧覆盖窗数、真值精度(ms)与分段数。

## 自动补全页（`/autofill.html`）

标注完成后，把 CVAT 导出变成全量真值，不用敲命令。CVAT 顶栏「拆帧 / 打包工具」
**左侧**的「自动补全」按钮直达本页，工具页右上角也有入口。

页面四步：**选数据集 → 选打包任务目录（含 `mapping.csv`）→ 选 CVAT 导出 → 选输出目录**，
点「开始自动补全」后实时日志、进度、覆盖率与汇总文件下载都在页面上。

- **导出怎么给**：CVAT 导出一般下载在使用者本机，而服务在服务器上，所以提供两条路——
  直接 `<input type=file>` **上传**（落到 `webui/uploads/`，多个分段导出自动切到
  「用全部上传导出」目录模式），或用「浏览…」挑服务器上已有的 zip / xml / 目录。
- **目录浏览**：`GET /api/browse` 只列目录项和文件大小/时间，不读文件内容，
  且严格限制在 `data_root` / `out_root` / `uploads` 三个根之内。
- **标注源密度诊断**：先由 `GET /api/tasks-info` 扫任务目录的 `mapping.csv` /
  `plan.json` 识别实际打包单位与抽窗间隔，再用对应口径的 `/api/pack-plan`
  显示事件窗数、去重 RGB 画面数、每帧覆盖窗数与真值精度(ms)。
  每帧覆盖窗数越大于 1，说明补全越是把同一组框复制给多个窗；
  按 `window` 单位且间隔 1 打包时为 1.00 窗/帧，精度 = 窗长。
- 后端就是子进程调用 `cvat_sync.py convert`，与命令行完全同一份代码、同一份口径；
  复用 `/api/job` 的任务/日志机制，完成后读 `dvs.json` 的 `coverage` 展示结果。

## 结果页能看什么

| 区域 | 内容 |
|------|------|
| 序列信息 | 传感器分辨率、RGB 分辨率与真实 fps、有效窗 / 跳过空窗、事件总数、offset、残差 |
| RGB 图 | 因果配对的 RGB 帧（窗末之后最近的一帧） |
| 事件帧 | 彩色预览（对数归一化，OFF 红 / ON 蓝）或原始 16 位 PNG |
| 每窗事件数 | 堆叠柱状图，OFF/ON 分色，hover 看每窗明细 |
| 事件流 | 选中窗的 x–t 散点，每个点是一个事件，hover 看时间/坐标/极性 |
| 数据表 | 上面两张图的等价文本视图（可复制、可读屏） |

## 几个实现上的选择

- **事件帧预览读的是落盘的 16 位 PNG**，不是重算一遍——这样预览同时证明了
  落盘格式正确。归一化用 **99.5 分位**而非最大值，否则个别热像素（README 提到
  单像素 50 ms 内 3 万事件）会把整幅图压成全黑。
- **极性分通道写色**：OFF 只写红/绿通道、ON 只写绿/蓝通道。不用逐通道 `max`——
  那样任何一个 OFF 像素都会盖掉同位置的 ON。
- **配色**取自 dataviz 参考调色板的 dark 分类色（蓝 `#3987e5` / 红 `#e66767`），
  已用 `validate_palette.js --pairs all --mode dark` 校验通过（全对 CVD ΔE 19.2，
  正常视觉 ΔE 29.0，对比度均 ≥3:1）。
- **路径安全**：所有读文件的接口都过 `safe_join()`，不能跳出数据集根目录。

## 接口

| 方法 | 路径 | 用途 |
|------|------|------|
| GET  | `/api/config` | 读工作区配置（数据根目录 / 输出根目录）+ 环境预检结果 |
| POST | `/api/config` | 保存配置（落在 `webui/workspace.json`） |
| POST | `/api/scan` | 扫描目录，列出序列 |
| POST | `/api/run` | 发起拆帧，返回 job id（每段一个数据集目录） |
| GET  | `/api/job?id=` | 任务状态 + 实时日志 + 进度 |
| POST | `/api/pack` | 打包 CVAT 任务素材（可给多个数据集） |
| GET  | `/api/download?id=` | 下载打包产物（按 job id 取 zip，不接受任意路径） |
| GET  | `/api/datasets?root=` | 列出输出根目录下的数据集 |
| GET  | `/api/dataset?dir=` | 读 `manifest.json` |
| GET  | `/api/seq?dir=&seq=` | 读 `manifests/<seq>.json` |
| GET  | `/api/img?dir=&seq=&id=&kind=` | 图片：`rgb` / `ev_raw` / `ev_preview` |
| GET  | `/api/events?dir=&seq=&id=` | 某窗的事件流（npz） |
| GET  | `/api/pack-plan?dir=&unit=&stride=&...` | 打包帧数计算（`rgb` / `window` 两种单位），补全页用来算标注源密度 |
| GET  | `/api/browse?path=&only=` | 浏览允许根目录下的目录与文件（选输出目录 / 导出文件） |
| GET  | `/api/tasks-info?dir=` | 扫任务目录的 `mapping.csv` / `plan.json`，回报实际打包单位、抽窗间隔、画布数与覆盖窗数 |
| GET  | `/api/exports` | 列出浏览器上传到 `uploads/` 的 CVAT 导出 |
| POST | `/api/upload-export?name=` | 上传 CVAT 导出 zip / xml（**原始字节，不是 JSON**） |
| POST | `/api/autofill` | 发起自动补全（`cvat_sync.py convert`），返回 job id |
| GET  | `/api/autofill-file?id=&name=` | 下载补全作业的汇总 `dvs.json` / `rgb.json` |

## 已知边界

- 一次只能跑一个拆帧任务（串行）；跑的时候页面可以照常浏览已有数据集。
- 拆帧是**串行子进程**，用的是启服务那个解释器。想换解释器就换掉启动命令。
- 事件流散点最多画 20000 个点（窗内事件通常几十万，超了就等距降采样）；
  完整数据在 `events/<seq>/<id>.npz` 里。
- 服务默认只监听 `127.0.0.1`，没有鉴权——**别改成 `0.0.0.0` 暴露到公网**。
