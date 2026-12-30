# FuseLabel

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![CVAT](https://img.shields.io/badge/CVAT-v2.83.0-orange.svg)](https://github.com/cvat-ai/cvat)
[![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB.svg)](https://www.python.org/)
[![Docker](https://img.shields.io/badge/Docker-24%2B-2496ED.svg)](https://docs.docker.com/)

> 基于 [CVAT](https://github.com/cvat-ai/cvat) v2.83 二次开发的**通用 DVS+RGB 融合标注平台**。
> Fuse = 事件流与 RGB 双模态融合，Label = 标注；不绑定任何特定项目或数据集，
> 适用于任意 DVS（事件相机）+ RGB 融合采集数据的目标标注。

![CVAT 实际标注页面](docs/images/annotation-page.png)

*标注页面：左 DVS / 右 RGB 并排等大，在 DVS 上标注、RGB 作对照。*

![DVS+RGB 拆帧可视化页面](docs/images/frame-extraction-page.png)

*拆帧 / 打包页面：选序列 → 调参数 → 拆帧 → 打包成 CVAT 任务。*

> 截图来自真实部署，登录账号等个人信息已打码。

## 目录

- [功能特性](#功能特性)
- [快速开始](#快速开始)
- [使用指南](#使用指南)
- [项目结构](#项目结构)
- [常见问题](#常见问题)
- [说明与边界](#说明与边界)
- [许可证](#许可证)

---

## 功能特性

- **双模态并排标注** — 按 33 ms 事件窗切片，左 DVS / 右 RGB 等大对齐（各 1280×720），坐标与算法掩膜一一对应
- **开箱即用的标注体验** — 中英双语、用户名 + 密码极简注册、默认矩形 2 points 连续绘制
- **完整数据闭环** — `.raw` + `.mp4` + 标定参数 → 拆帧 → CVAT 任务 zip（文件名 = 原序列名）→ 标注 → 回填
- **全量真值** — Track 关键帧插值 + 事件窗扩散，导出每个事件窗的标注；可选「按 DVS 事件窗」打包，让真值时间精度 = 窗长（5 ms 时 200 等效 fps）
- **跨平台一键部署** — Linux / Windows / 麒麟 V10 共用同一套脚本，无需手动建库或编译前端
- **基于官方镜像** — 运行 CVAT v2.83.0 官方预构建镜像，不从源码编译，MIT 许可

---

## 快速开始

### 前置条件

| 项 | 要求 | 备注 |
|---|---|---|
| Docker | 24+ 且带 **Compose v2** 插件 | `docker compose version` 有输出即可 |
| 内存 / 磁盘 | ≥ 4 GB / ≥ 20 GB | 约 18 个容器，首次拉镜像 6~10 GB |
| Python | 3.9+ | **仅拆帧工具需要**；只标注已有图片可完全不装 |
| 浏览器 | Chrome / Edge 等现代浏览器 | 同事通过 `http://<服务器IP>:8090` 访问 |

### 各平台安装

三个平台共用同一个 `quickstart.py`，差别只在入口文件和是否加 `--arm64`。先克隆仓库：

```bash
git clone https://github.com/Colapls/FuseLabel.git
cd FuseLabel
```

| 平台 | 启动方式 | 说明 |
|---|---|---|
| **Linux**（Ubuntu 22.04+ / Debian / CentOS，x86_64） | `./quickstart.sh` | 通用配置 |
| **Windows** 10 / 11 | 双击 `quickstart.bat` | 需 Docker Desktop + Python 3.9+ |
| **麒麟 V10 / 鲲鹏 920**（ARM64 + 64KB 大页） | `./quickstart.sh --arm64` | 额外合并 `docker-compose.arm64.yml` |
| macOS | `./quickstart.sh` | 与 Linux 相同 |

脚本自动完成：检查 Docker → 从 `.env.example` 生成 `.env` → 拉镜像起容器 → 等待就绪 → 打印本机与局域网访问地址。

三个平台都支持以下可选参数：

| 参数 | 作用 |
|---|---|
| `--with-webui` | 同时创建 `.venv`、安装依赖并启动拆帧 / 打包 WebUI |
| `--host <IP或域名>` | 写入 `.env` 的对外地址，局域网部署时填服务器 IP |
| `--status` / `--stop` | 查看容器状态 / 停止服务（标注数据保留在 docker volume 中） |
| `--skip-deps` | 跳过 `pip install`（依赖已装好时） |

传参方式：Linux 用 `./quickstart.sh --arm64`，Windows 用 `python quickstart.py --arm64`。

#### Linux / macOS

```bash
chmod +x quickstart.sh        # 仅在提示 Permission denied 时需要
./quickstart.sh
```

若 `docker` 报权限错误：`sudo usermod -aG docker $USER` 后重新登录；Docker 服务未启动：
`sudo systemctl enable --now docker`。缺少 Compose v2 时安装 `docker-compose-plugin`。

#### Windows 10 / 11

1. 安装并启动 [Docker Desktop](https://www.docker.com/products/docker-desktop/)（WSL 2 后端）
2. 安装 Python 3.9+，勾选 **Add Python to PATH**（启动器用 `py -3` 调用）
3. 双击 `quickstart.bat`，或在仓库目录执行 `python quickstart.py`

首次拉镜像较慢属正常；建议把仓库放在不含中文和空格的路径下。

#### 麒麟 V10 / 鲲鹏 920（ARM64）

```bash
./quickstart.sh --arm64
```

与通用 Linux 的差别只是额外合并了 `docker-compose.arm64.yml`，用来绕开现场系统的
三处不兼容（隔离 Docker socket、关闭 analytics 并替换 redis、替换 nginx 配置），
逐项原因见下方「常见问题」。手动等价命令：

```bash
docker compose -f docker-compose.yml -f docker-compose.override.yml \
               -f docker-compose.arm64.yml up -d
```

> **必须带上 `-f docker-compose.arm64.yml`**。该文件里的 `CVAT_ANALYTICS: 0`
> 让后端不再等待 ClickHouse，而 `deploy.replicas: 0` 让 Compose 完全不创建
> clickhouse / vector 容器——官方镜像是 x86 的，在 ARM64 上会 SIGILL(132) 崩溃。
> 若漏掉这个文件，`cvat_server` 会卡在 `wait-for-it: waiting for clickhouse:8123`
> 永远起不来，前端表现为 **Bad Gateway（502）**。

> 组合已在鲲鹏 920 / 麒麟 V10 + Docker 24.0.9 + CVAT v2.83 实测通过。
> 普通 x86 / 4KB 页环境**不要**加 `--arm64`。

### 启用拆帧 / 打包工具（可选）

只需标注已有图片或视频可以跳过本节，只装 8090 的标注平台即可。

一键启用（三平台通用，Windows 把第一行换成 `python quickstart.py --with-webui`）：

```bash
./quickstart.sh --with-webui
```

会自动创建 `.venv`、安装 `numpy / opencv-python-headless / PyYAML`，并在前台启动
WebUI（按 `Ctrl+C` 结束，CVAT 不受影响）。手动启动时，**WebUI 服务与拆帧子进程
必须是同一个解释器**：

```bash
python -m venv .venv
.venv/bin/python -m pip install -r Video_Frame_Extraction/requirements.txt   # Windows: .venv\Scripts\python.exe
.venv/bin/python Video_Frame_Extraction/webui/server.py --host 0.0.0.0 --port 8091
```

Linux 服务器长期运行可配 systemd（路径换成实际目录）：

```ini
[Unit]
Description=FuseLabel WebUI
After=network.target

[Service]
WorkingDirectory=/opt/FuseLabel/Video_Frame_Extraction
ExecStart=/opt/FuseLabel/.venv/bin/python /opt/FuseLabel/Video_Frame_Extraction/webui/server.py --host 0.0.0.0 --port 8091
Restart=always
Environment=PYTHONIOENCODING=utf-8

[Install]
WantedBy=multi-user.target
```

### 验证与访问

| 地址 | 是什么 |
|---|---|
| `http://localhost:8090`（局域网 `http://<服务器IP>:8090`） | 标注平台 |
| `http://localhost:8091`（局域网 `http://<服务器IP>:8091`） | 拆帧 / 打包工具（仅启用后） |
| `http://<服务器IP>:8091/autofill.html` | 自动补全：CVAT 导出 → 全量真值（CVAT 顶栏「自动补全」按钮直达） |

看到**中英双语登录页**即部署成功。右上角「注册」只需用户名和密码；极简注册已覆盖
日常使用，不需要 `createsuperuser`。确实需要管理后台时：

```bash
docker exec -it cvat_server python3 manage.py createsuperuser
```

常用命令：

```bash
python quickstart.py --status         # 查看容器状态
python quickstart.py --stop           # 停止（数据不丢）
docker compose logs -f cvat_server    # 排错看日志
```

---

## 使用指南

整条链路分两段：**拆帧 / 打包工具（:8091）把原始数据变成能标的数据**，**CVAT（:8090）
负责建任务、标注、导出**。

```mermaid
flowchart LR
    A["注册 / 登录<br/>CVAT :8090"] --> B["创建项目<br/>定义标签"]
    B --> C["准备数据<br/>放入数据目录"]
    C --> D["拆帧 / 打包工具<br/>:8091"]
    D --> E["扫描 → 选序列<br/>拆帧"]
    E --> F["打包 CVAT 任务<br/>按 ~100 帧切段"]
    F --> G["每段建一个任务<br/>上传 zip"]
    G --> H["打开作业<br/>左侧 DVS 上标注"]
    H --> I["导出<br/>CVAT for images 1.1"]
    I --> J["回填全量真值<br/>可选"]
```

下面按实际操作顺序走一遍，第一次用建议从头照做。

> 只想标注**已有图片 / 视频**、不涉及 DVS 原始数据：跳过第三～七步，
> 直接在 CVAT 建任务上传图片即可（标签同样建议建在项目里）。

### 第一步：注册并登录

1. 浏览器打开 `http://<服务器IP>:8090`，看到中英双语登录页即服务正常。
2. 点右上角「注册」，只需填**用户名 + 密码**——没有邮箱验证，也不限制密码强度。
3. 注册成功即自动登录。

> 极简注册已覆盖日常使用，**不需要** `createsuperuser`。仅当要进 Django 管理后台时：
> `docker exec -it cvat_server python3 manage.py createsuperuser`

### 第二步：创建项目并定义标签

**为什么要先建项目**：标签（label）定义在项目里，项目下的所有任务自动继承，
同一批数据的标注口径才一致；最后也能按项目整体导出。

1. 顶栏「**Projects**」→ 右上角「**+**」（Create a new project）。
2. **Name** 填数据批次名，例如 `2026-11 无人机采集`。
3. 在 **Constructor** 区点「**Add label**」添加目标类别：
   - **Name**：`drone`（按实际类别填）
   - **Type**：`Rectangle`（本项目默认矩形标注）
   - **Color**：任选，界面上好区分即可
4. 点 **Submit / Save** 保存。

> 只临时标一次也可以跳过项目，在第四步建任务时直接加标签。但数据不止一批时
> 强烈建议建项目——否则每个任务都要重定义一遍，类别名很容易写岔。

### 第三步：准备要标注的数据

拆帧工具**不提供网页上传**，它直接读服务器本地目录，所以先把数据放到机器上。

一个序列 = **同名三件套**，放在同一目录：

| 文件 | 内容 | 说明 |
|---|---|---|
| `xxx.raw` | DVS 事件流（EVT3） | 必需，扫描靠它识别序列 |
| `xxx.mp4` | RGB 视频 | 必需，RGB 帧从这里取；缺了会标红「缺 mp4」 |
| `xxx.json` | 相机标定参数（内外参） | 必需，用来把 RGB 投到 DVS 网格 |

```text
<数据根目录>/
├── seq_0001.raw
├── seq_0001.mp4
├── seq_0001.json
└── 2026-11-24/            # 支持多级子目录，递归扫描
    ├── seq_0002.raw
    ├── seq_0002.mp4
    └── seq_0002.json
```

- 默认数据根目录为 `./data`（相对 `Video_Frame_Extraction/`），可在工具左栏改。
- 工具会自动跳过输出目录，不会把拆帧产物当输入再扫一遍。

**片段目录布局**（按「录取 → 片段」两级组织的采集，如 `20261223`）：

```text
<数据根目录>/
├── rec_b046_s53/
│   ├── seg_26/  { dvs.raw, rgb.mp4, dvs.json, ... }
│   └── seg_27/  { dvs.raw, rgb.mp4, dvs.json, ... }
└── rec_b048_s55/
    ├── seg_09/  { dvs.raw, rgb.mp4, dvs.json, ... }
    └── ...
```

三件套是**通用文件名**（`dvs.raw` / `rgb.mp4` / `dvs.json`），所以：

- **每个片段算一条数据**，扫描会递归识别，不要求文件名唯一；
- 序列 ID 由目录派生为 `<录取>_<片段>`（如 `rec_b048_s55_seg_09`），
  避免所有片段都叫 `dvs` 而互相覆盖。该 ID 贯穿数据集目录名、
  `manifests/<ID>.json`、CVAT 任务 zip 名；
- 由 `seq_layout.resolve_sequence()` 统一给出序列 ID 与 mp4/json 路径，
  扫描、`dvs_rgb_pipeline.py` 拆帧、预览共用同一口径；同名三件套行为不变。

### 第四步：打开拆帧 / 打包工具

两种方式：

- **从 CVAT 进去**：标注平台顶栏「**拆帧 / 打包工具**」按钮（在中英切换左侧），
  自动跳转到**同一台机器的 8091 端口**；它左边还有「**自动补全**」，直达
  `http://<服务器IP>:8091/autofill.html`。
- **直接访问**：`http://<服务器IP>:8091`

> 前提是启动时带了 `--with-webui`（见「快速开始 → 启用拆帧 / 打包工具」）；
> 没启动的话这两个按钮会连不上（按钮会变灰提示）。

界面分三块：**左栏**（数据源 / 拆帧参数 / 数据集 / CVAT 任务打包）、
**中间**（所选序列的窗口预览）、**右侧**（窗口列表与事件细节）。

### 第五步：扫描数据并选择序列

1. 左栏「数据源」→ 确认「**数据根目录**」指向第三步放的目录。
2. 点「**扫描**」，列表列出该目录下所有 `.raw` 序列，每条显示名字、源视频时长、RAW 大小。
3. 想先确认内容，点该行「**预览**」——弹窗直接播放对应 mp4，可拖进度条。
4. **点选一条**（单选）。一次只拆一条，避免误操作把整批数据一起跑。

### 第六步：拆帧

左栏「拆帧参数」，第一次用默认值即可：

| 参数 | 默认 | 含义 |
|---|---|---|
| 窗口 (ms) | `33` | 一个事件窗的时长，约 30 帧/秒，与事件累积节奏对齐 |
| 最小事件数 | `10` | 窗内事件少于该值视为噪声窗，直接丢弃 |
| 验证集序列占比 | `0.2` | 划分 train / val 时按**整条序列**留出 20% |
| 保护带 (序列) | `1` | val 与 train 之间空出的序列数，避免相邻序列太像造成数据泄漏 |
| 输出根目录 | `./output` | 每段视频生成一个 `<输出根>/<序列名>/` |

1. 确认「**输出根目录**」。
2. 点「**开始拆帧**」，进度条和日志实时滚动（大文件要等几分钟）。
3. 完成后自动加载数据集并打开。中间预览区可核对结果：
   选序列 → 选窗口 → 左「因果配对 RGB 帧」/ 右「事件帧」对照，
   下方还有「每窗事件数」时间线、「事件流散点」和帧表 / 事件表。

产物结构：

```text
<输出根>/<序列名>/
├── manifest.json      # 序列元信息与窗口划分
├── rgb_frames/        # 配对到的 RGB 帧
└── ev_frames/         # 16 位事件帧 PNG
```

### 第七步：打包成 CVAT 任务

CVAT 一个任务只能吃一种媒体，`mp4 + raw` 混着传不了，所以这一步把数据集打成
**左 DVS / 右 RGB 并排**的图片 zip。

1. 左栏「**CVAT 任务打包**」→「要打包的数据集」选刚拆出来的那个。
2. 「要打包的序列」选一条（**一次一条**）。
3. 帧数：
   - 默认勾选「**自动计算帧数**」——按候选画面数 × 打包比例，上限 10000；
     面板会显示计算过程（候选数 × 比例，再按上限截断）。
   - 想固定条数就取消勾选，在「每序列帧数」里填。
4. **每组帧数**（默认 100）：长序列会按**连续时间**切成若干组，每组一个 CVAT 任务。
   这是为了控制浏览器内存——CVAT 的 `chunk_size` 按单帧面积自动计算
   （2560×720 → 每块 40 帧），浏览器会累积已加载的 chunk，内存随**任务总帧数**增长。
   面板会显示「切成 N 个 CVAT 任务」及各段实际帧数。填 `0` 表示不切分。
5. **尾包最小帧数**（默认 10）：柔性分段阈值。尾段小于该帧数就并入上一段，
   避免出现「101 帧 → 100 帧包 + 1 帧包」这种孤立任务包。默认规则：
   `≤110 帧` 只打一个包；`>110 帧` 按 100 帧一段切，例如 210 帧 → 100+100+10、
   205 帧 → 100+105、111 帧 → 100+11。单段最多 `每组帧数 + 尾包最小帧数` 帧。
   填 `0` 关闭柔性合并（退回严格按每组帧数切分）。
6. **打包单位**：
   - `DVS 事件窗`（默认）：**一张画布 = 一个事件窗**，左侧直接取该窗落盘的
     `ev_frames/<seq>/<id>_evframe.png`，右侧配对 RGB **仅作对照**。左侧不再以
     RGB 曝光时刻为中心积分，拖影严格限制在一个窗长内；标注与窗一一对应，
     真值时间精度 = 窗长（5 ms 时 200 等效 fps）。适合高速 FPV 目标，
     也是「拆多少个窗就标多少个、最后只合并」的口径。
   - `去重 RGB 画面`（旧口径，仅手动选择时使用）：一张画布 = 一张去重 RGB 画面，
     左侧 DVS 面板以 RGB 曝光时刻为中心积分。窗口切细**不会**增加可标注画面，
     真值时间精度受 RGB 帧率限制（这批数据约 100 ms 级），不推荐。
   - **抽窗间隔（每 N 窗）**：仅「DVS 事件窗」单位有效，默认 1（每窗都打包）。
     **建议保持 1**：拆多少个窗就标多少个，最后只做合并，真值最扎实。
     设 N > 1 后每 N 个窗抽一张画布，中间窗由锚点框**复制**填充（不会插值造框），
     精度 = N × 窗长，人工量降为 1/N，但会损失真值质量，不推荐用于高速目标。
     面板会实时显示「候选数 / 打包帧数 / 每帧覆盖窗数 / 真值精度 / 分段数」。
7. 确认「**任务输出目录**」（zip 落盘位置）。
8. 点「**打包 CVAT 任务**」，完成后面板列出**全部产物 zip** 的下载链接。

产物 zip 里是 `2560×720` 的并排图（**左 DVS、右 RGB** 各 1280×720），文件名即帧序号。

> **分段不丢数据**：所有画面仍被打包，只是分到不同任务。回填时按
> `window_group` 扩散，**仍覆盖全部事件窗**，全量真值不打折。

### 第八步：创建任务并上传压缩包

回到 CVAT（**每段 zip 各建一个任务**）：

1. 进第二步建的项目 → 点「**Create a new task**」（或在 Tasks 页右上「+」，Project 选该项目）。
2. **Name**：建议直接填 zip 名（无后缀），与 zip 对应。
3. **Project**：选中刚建的项目，标签自动继承，不用再加。
4. **Select files** →「**Upload files**」→ 选下载好的 zip，确认按压缩包解包
   （Use zip archives）。CVAT 会把里面的图片帧铺成一条序列。
5. **Advanced configuration**：
   - **Task mode** 设为 **`Interpolation`**（有序序列）——这样才能用 Track 跨帧插值
   - **Frame step** 保持 `1`，保证每帧都有帧位
   - 若要求填帧数，用打包完成时面板给出的数字
6. 点 **Submit**，等任务状态变成 **finished**（处理图片需要一会儿）。

### 第九步：在作业里标注

1. 任务详情页 → **Jobs** 列表 → 点开那条 job，进入标注界面。
2. 画面是**左 DVS / 右 RGB 并排**（各 1280×720）。
3. 矩形工具**默认已激活 2 points**：在左图点两下就成一框，画完自动续接，可连续标。
4. **只在左侧 DVS 画框**：DVS 才是算法掩膜所在的坐标系，框坐标直接就是掩膜坐标；
   右侧 RGB 仅用于对照确认目标类别。**两边都画会产生重复真值。**
5. 需要跨帧跟随时切到 **Track（轨迹）** 模式：首帧画一次，后续帧拖动微调，
   中间帧由 CVAT 自动插值，不必逐帧画。
6. 常用快捷键：`N` 切换绘制模式（连续标注依赖它）、`Ctrl+S` 保存、`D` / `A` 下一帧 / 上一帧。
7. **自动保存已默认开启（每 60 秒一次）**，正常情况下不需要手动点 Save；
   收工前仍建议按一次 `Ctrl+S` 确认落盘。

> **自动保存的机制与调整**
>
> CVAT v2.83 内置了自动保存，但**默认关闭**、默认间隔 15 分钟
> （`settings.workspace.autoSave=false`、`autoSaveInterval=900000`）。
> 本项目通过 `cvat_i18n/auto-save.js` 在前端启动前改写 `localStorage.clientSettings`，
> 使其默认变为 **开启 + 60 秒**。
>
> - 想改间隔：在浏览器控制台执行
>   `localStorage.setItem('fuselabelAutoSaveInterval','30000')` 后刷新（单位毫秒）。
> - 想彻底关掉：`localStorage.setItem('fuselabelAutoSave','0')` 后刷新。
> - 也可以直接用 CVAT 原生的设置面板（勾选 Auto save / 改间隔），
>   脚本会尊重你在面板里的选择，不会覆盖。
>
> 定时器本身无条件启动，只在回调里检查开关，所以开启后即生效。
> 离开页面时 CVAT 仍会提示「有未保存的修改」，自动保存只是缩短了这个窗口期。

> **为什么在 DVS 上标注、RGB 放右边对照**：
> DVS 是事件流，原始数据就是它，算法掩膜也是落在 DVS 网格上的，所以在 DVS 上画框
> 得到的坐标**不需要任何换算**就是掩膜坐标。右侧 RGB 用于肉眼确认「这是不是无人机」
> 这类语义判断（DVS 事件图本身不好辨认类别）。
>
> **原生分辨率不同不会导致错位**：标注画布里两幅都已对齐成 1280×720、像素一一对应
> （RGB 已按标定仿射投到 DVS 网格）。实测偏差中位数约 7 px，远小于目标尺寸。
> 真正的错位风险来自标定在 x 方向的镜像，需按实际装配方向核对
> （回填脚本中以 `mirror_affine_x()` 改正）。
>
> **RGB 视场比 DVS 小**：RGB 拍不到的区域在右侧显示为黑色，但左侧 DVS 完整覆盖。
> 所以黑边区域一律以**左侧 DVS** 为准，不要因为右侧没看到就不标。

### 第十步：导出标注

1. 任务详情页 → 顶部「**Actions**」→「**Export annotations**」。
2. 格式选 **`CVAT for images 1.1`** → 点 **Export**，得到含 `annotations.xml` 的 zip。
3. 想一次导出整个项目：在项目页用同样的 Actions → Export annotations。

### 第十一步：回填全量真值 / 自动补全（可选）

上一步导出的只包含**画过的帧**。要让**每个事件窗**都有真值，做一次补全。

**推荐：网页操作。** CVAT 顶栏「拆帧 / 打包工具」左侧的「**自动补全**」按钮，
或 `http://<服务器IP>:8091/autofill.html`：

1. 选数据集（默认最近一次拆帧）、打包任务目录（含 `mapping.csv`）、汇总输出目录；
2. 把各段导出的 zip 直接**上传**到页面（多个会自动切成「全部上传导出」目录模式），
   也可以用「浏览…」挑服务器上已有的 zip / xml / 目录；
3. 点「开始自动补全」，看实时日志、覆盖率与汇总文件下载。

页面会显示「标注源密度」诊断：先扫任务目录的 `mapping.csv` / `plan.json`
识别**当前这批任务实际用的打包单位与抽窗间隔**，再给出事件窗数、去重 RGB
画面数、每帧覆盖窗数和真值时间精度（ms）。每帧覆盖窗数越大于 1，
时间精度越差；按「DVS 事件窗」单位且间隔 1 打包时为 1.00 窗/帧、精度 = 窗长。

**等价命令行**（不想开网页时）：

```bash
cd Video_Frame_Extraction
python cvat_sync.py convert \
  --dataset <输出根>/<序列名> \
  --tasks   <任务输出目录> \
  --export  <装着各段导出zip的目录>
```

> **分段打包时，把各段导出的 zip 放同一个目录**，`--export` 传目录即可一次回填全部。

网页版本质是**合并，不生成伪标注**：坐标归一（右半边框减 1280 回 DVS 网格）、
**`window_group` 复制**（按 `mapping.csv` 记的复用关系把该画面的标注扩散到全部事件窗，
是复制不是插值）、显式全量覆盖。关键帧兜底插值（CVAT 误用 shape 模式只导关键帧时
才有意义）在网页里**默认关闭**（对应命令行 `--no-interpolate`），不提供任何锚点间插值补全。
CVAT 的 Track 模式在标注界面里把关键帧插成逐帧 shape，那是你在 CVAT 里确认过的结果。
按「DVS 事件窗」单位打包时，`window_group` 退化为单窗（间隔 > 1 时是锚点到
下一个锚点之间的连续窗），并用 `window_group_times` 保证每个窗写回的是
**它自己的** RGB 曝光时刻，不会被锚点覆盖。最终每个窗口一条记录，
分段之间**不会互相插值**，也不会互相覆盖标注。

### 命令行等价（不想开网页时）

```bash
cd Video_Frame_Extraction
python dvs_rgb_pipeline.py selftest                 # 自检，不依赖数据
python dvs_rgb_pipeline.py extract --seq <序列目录> --out ./output
python cvat_sync.py selftest
# 打包：--group-size 控制每个 CVAT 任务的帧数（默认 100），长序列按连续时间切段
python cvat_sync.py pack --dataset ./output/<序列名> --out ./cvat_tasks --seqs <序列名> --task-name <序列名> --group-size 100
# 打包默认就是 DVS 事件窗（每窗一张，真值精度 = 窗长）
python cvat_sync.py pack --dataset ./output/<序列名> --out ./cvat_tasks --seqs <序列名> --task-name <序列名> --group-size 100
# 显式写 --pack-unit window 等价；--pack-unit rgb 才回到旧口径
python cvat_sync.py pack --dataset ./output/<序列名> --out ./cvat_tasks --seqs <序列名> \
    --task-name <序列名> --pack-unit window --group-size 100
# 折中（不推荐）：每 5 个窗抽一张，锚点复制后仍覆盖全部窗，精度 = 5 × 窗长
python cvat_sync.py pack --dataset ./output/<序列名> --out ./cvat_tasks --seqs <序列名> \
    --task-name <序列名> --pack-unit window --window-stride 5
# 回填：--export 传目录，把各段导出的 zip 放一起即可一次回填
python cvat_sync.py convert --dataset ./output/<序列名> --tasks ./cvat_tasks --export ./cvat_exports
```

细节（EVT3 解码、时间轴对齐、16 位事件帧 PNG、全量真值公式）见
[Video_Frame_Extraction/README.md](Video_Frame_Extraction/README.md) 与
[webui/README.md](Video_Frame_Extraction/webui/README.md)。

---

## 项目结构

```
FuseLabel/
├── quickstart.py / .sh / .bat        # ★ 一键部署（跨平台）
├── docker-compose.yml                # CVAT 官方 v2.83 编排（含版权头）
├── docker-compose.override.yml       # ★ 通用定制：注入脚本、极简认证、局域网访问
├── docker-compose.arm64.yml          # ★ 鲲鹏 / 麒麟现场适配（普通环境不加载）
├── .env.example                      # 环境变量示例（不含真实凭据）
├── nginx-arm64.conf                  # 64KB 大页内核下的 nginx 配置
├── start_cvat.py / start_cvat.bat    # Windows 本机启动（老入口，仍可用）
├── cvat_i18n/                        # ★ 前端运行时注入
│   ├── i18n-zh.js                    # 中英词典 + 顶栏语言切换
│   ├── auth-simple.js                # 极简登录 / 注册页覆盖
│   ├── skysieve-links.js             # 顶栏「自动补全」+「拆帧 / 打包工具」入口
│   ├── auto-rectangle.js             # 默认矩形 2 points + 连续绘制
│   ├── auto-save.js                  # 自动保存（默认开启，间隔 60 秒）
│   ├── default.conf                  # cvat_ui 的 nginx conf（sub_filter 注入五个脚本）
│   └── check_dict.py / extract_candidates.py    # 词典维护工具
├── backend_overrides/                # ★ 后端认证覆盖
│   ├── production.py                 # 清空 AUTH_PASSWORD_VALIDATORS
│   └── password_validation.py        # 最小长度改 1
├── components/analytics/             # 官方 compose 引用的配置（已补齐，缺则容器起不来）
├── Video_Frame_Extraction/           # ★ 拆帧 / 打包 / 回填 / WebUI（完整代码）
│   ├── dvs_rgb_pipeline.py           # 拆帧主管线（EVT3 / mp4 时间轴 / 事件窗）
│   ├── evtio.py / rawio.py / detect.py / verify_dataset.py
│   ├── cvat_sync.py                  # CVAT 任务打包 + 标注回填 + 全量真值
│   ├── requirements.txt
│   └── webui/                        # 拆帧可视化站点（server.py + static/index.html）
├── docs/images/                      # 本 README 的界面截图
├── LICENSE                           # MIT（保留 Intel / CVAT.ai 版权声明）
└── README.md
```

> `skysieve-links.js`、`skysieveAutoRectangle` 等为历史内部标识符，仅为兼容既有
> 部署而保留，不代表平台与任何特定项目绑定。

---

## 常见问题

### CVAT 官方源码包含在这个仓库吗？

**不包含，也不需要。** CVAT 在本项目里以**官方预构建 Docker 镜像**运行
（`cvat/server:v2.83.0`、`cvat/ui:v2.83.0` 等），不是从源码编译。本仓库包含：

| 内容 | 来源 | 说明 |
|---|---|---|
| `docker-compose.yml` | CVAT 官方 v2.83.0 | 编排文件（保留 Intel / CVAT.ai 版权头） |
| `components/analytics/*` | CVAT 官方 v2.83.0 | compose 引用到的 vector / grafana 配置，已补齐，**否则容器起不来** |
| `cvat_i18n/`、`backend_overrides/` | 本项目 | 中英双语、极简注册、工具入口、默认矩形、自动保存等定制 |
| `Video_Frame_Extraction/` | 本项目 | 拆帧、CVAT 任务打包、标注回填、WebUI（**已完整包含**） |

上游完整源码见 [cvat-ai/cvat](https://github.com/cvat-ai/cvat)（MIT）。刻意不搬运上游源码：
体积数百 MB、与定制代码混杂，升级时只需保留本仓库的 compose 与定制目录即可。

### 麒麟 V10 / 鲲鹏 920 到底适配了什么？

`docker-compose.arm64.yml` 中的条目是为 ARM64 + 64KB 大页 + 系统 Docker 18.09
现场加的，普通 x86 / 4KB 页环境**不要加载**：

| 条目 | 作用 | 通用环境 |
|---|---|---|
| traefik 挂 `/var/run/docker-cvat.sock` | 绕开系统 Docker 18.09（API 1.39）与 traefik v3.6 不兼容 | 用官方 `/var/run/docker.sock` |
| `CVAT_ANALYTICS: 0` | 64KB 大页下 jemalloc 崩溃，后端不再等 clickhouse | 保持官方 analytics |
| `cvat_redis_ondisk` 换成 redis:7.2.11-alpine | 替代 kvrocks，端口 6666 不变 | 保持官方 kvrocks |
| `nginx-arm64.conf` 挂载 | 官方 nginx.conf 的 proxy_buffers 会让容器内 nginx 起不来 | 移除该挂载 |

### 改了定制代码为什么不生效？

| 改动类型 | 是否需要重建容器 |
|---|---|
| 改 `cvat_i18n/*.js` 内容（文件名不变） | 否。`cp` 原地覆盖保持 inode，刷新页面即可 |
| 改 `cvat_i18n/default.conf` | reload nginx（不重建容器） |
| **新增** js 文件 | 必须在 `docker-compose.override.yml` 加 bind mount 并 `--force-recreate cvat_ui`，否则请求会被 nginx `try_files` fallback 成首页 |
| 改 `backend_overrides/*.py` | `docker compose up -d cvat_server` 重建 backend |

**文件级 bind mount inode 陷阱**：用 `cp` 覆盖（保持 inode）立即生效；用 `mv`
或编辑器另存（换 inode）后容器仍挂载旧文件，必须
`docker compose up -d --force-recreate cvat_ui`。

定制开关：

- 关闭「默认矩形 + 连续绘制」：浏览器控制台
  `localStorage.setItem('skysieveAutoRectangle', '0')`（`'1'` 开启，默认开）。
- 恢复官方密码策略：删除 `docker-compose.override.yml` 中 `backend_overrides/*.py`
  的两条挂载，再 `docker compose up -d cvat_server`。
- 界面语言：顶栏「中 | EN」按钮，或 URL 参数 `?lang=zh` / `?lang=en`。

### 标注时浏览器提示「内存不足，无法打开此网页」

这是**浏览器渲染进程**内存耗尽（Chrome / Edge 的 `ERR_OUT_OF_MEMORY`），
不是服务器内存不足——服务器吃紧时浏览器会报 502 / 504 / 超时，文案不同。

**原因**：CVAT 的 `chunk_size` 按**单帧面积**自动计算（2560×720 → 每块 40 帧），
浏览器会累积已加载的 chunk，所以内存随**任务总帧数**增长。

**解决**：打包时把「**每组帧数**」调小（默认 100），长序列会自动按连续时间切成多个
CVAT 任务，每个任务单独打开标注即可。已建好的任务无法改分段数，需重新打包建任务。

> 减帧**不会**降低最终真值覆盖率：回填时所有画面仍按 `window_group` 扩散到全部事件窗，
> 全量真值不打折。唯一代价是跟踪插值的精度——快速运动目标的插值误差随帧间隔增大。
> 若目标运动很快，可把「每组帧数」调大到 200～300。

### 标注完成后，真值怎么覆盖到全部事件窗？

**不需要手动插值。** 覆盖率由三层机制自动保证，其中两层在 CVAT 里完成：

| 层 | 在哪 | 做什么 | 要不要动手 |
|---|---|---|---|
| ① Track 自动插值 | CVAT | Task mode = Interpolation + 用 **Track** 模式画，CVAT 自己把关键帧之间的形状插值到每一帧；导出时 `<track>` 里已带逐帧 shape | 不用，只需用 Track 模式 |
| ② 兜底线性插值 | 回填脚本 | 若导出只有关键帧（例如误用了 shape 模式），`convert` 在**段内**线性补齐 | 不用，自动 |
| ③ **window_group 扩散** | 回填脚本 | 一个 RGB 帧被约 2 个事件窗复用（实测 509 窗 / 251 画面）；打包时记下复用关系，回填时把该画面的标注扩散到这批窗上 | 不用，自动 |

也就是说：**标注员只需在每段的关键帧上画几个框，回填后每个 33 ms 窗口都会有一条记录。**

**前提条件（务必满足，否则覆盖不全）**

1. **打包比例必须保持 1.0**（默认值）。比例 < 1 会抽样掉部分 RGB 画面，
   而这些画面对应的事件窗在 CVAT 里没有图片，既无法标注、兜底插值也补不了，
   最终这些窗的标注为空。实测：ratio=0.4 时覆盖率仅 205/509。
2. **帧数上限不能截断**。默认 `max_frames=10000`（浏览器内存由分段控制，这个
   上限只是总预算）。触顶后同样会有窗口无标注；超长序列请把「帧数上限」再调大。
   特别注意 5 ms 窗的一条 240 s 序列有 2006 个窗，若上限仍是旧的 2000，
   「DVS 事件窗」单位全量打包会被静默截掉 6 个窗。
3. **必须做一次补全回填**。CVAT 导出的 XML 只含被打包的画面，
   `annotations/<seq>.json` 的全量真值由「自动补全」页 / `cvat_sync.py convert` 生成。
   注意补全只会把已有标注按复用关系铺开，**不会凭空提高标注的时间密度**：
   若按旧的 RGB 口径，101 个画面对应 2006 个 5 ms 窗（复用比 19.86），
   则约 20 个窗共用一组框、精度约 100 ms；因此打包单位默认就是
   「DVS 事件窗」+ 间隔 1（间隔 1 → 2006 张画布 / 20 个 CVAT 任务 / 精度 5 ms；
   间隔 5 → 402 张画布 / 4 个任务 / 精度 25 ms，但会复制标注、不推荐）。

> 校验办法：回填后看输出的 `dvs.json` 里的 `coverage` 字段，
> `{"labeled": 509, "total": 509}` 即完整；有缺口说明上面某条前提没满足。

### 常见报错速查

| 症状 | 处理 |
|---|---|
| `docker compose up` 报找不到 `vector.toml` / `all_events.json` | 确认仓库完整（这两个文件在 `components/analytics/`）；旧版本仓库缺它们，重新 `git pull` |
| 用 IP 打开 404 | 确认 `docker-compose.override.yml` 被加载（`docker compose config` 能看到 `HostRegexp`） |
| 注册返回 406 | `auth-simple.js` 的 Accept 头必须含 `application/vnd.cvat+json` |
| 新增的 js 请求返回首页 HTML | 必须在 override 里加 bind mount 并 `--force-recreate cvat_ui` |
| 打包报 `No module named 'yaml'` | WebUI 与 `cvat_sync.py` 必须用同一个解释器，装 `PyYAML` |
| `No module named 'cv2'` / 「没有可用的视频解码器」 | 拆帧子进程用的是启服务那个 Python，给它装 `opencv-python-headless` |
| 局域网连不上 | 放行 TCP 8090（8091）；Windows 用管理员执行 `netsh advfirewall firewall add rule name="FuseLabel 8090" dir=in action=allow protocol=TCP localport=8090` |
| 标注回填数量少于窗口数 | 形状需先归一到 DVS 网格再插值；`cvat_sync.py selftest` 可自检 |
| 回填后 `coverage` 的 labeled < total | 打包比例被改成 < 1，或帧数上限截断了画面；比例改回 1.0，长视频调大「帧数上限」 |
| 页面报 **Bad Gateway（502）**，但容器都显示 Up | ARM64 环境漏合并 `docker-compose.arm64.yml`：`cvat_server` 卡在 `wait-for-it: waiting for clickhouse:8123`（官方 clickhouse 镜像是 x86 的，SIGILL 崩溃）。按「各平台安装 → 麒麟 V10」用三份 compose 重建 |
| `cvat_clickhouse` / `cvat_vector` 反复重启 | 同上，ARM64 上本就不该起这两个容器；`docker-compose.arm64.yml` 已用 `deploy.replicas: 0` 停用 |
| 打包只下了第一个 zip | 分段打包会产出多个 zip（`<序列名>_p01/_p02...`），面板会列出全部，逐个下载 |
| 回填时某段的标注被清空 | `--export` 要传**装着各段 zip 的目录**；只传单段时该段之外的帧会保留旧标注 |

---

## 说明与边界

- `.env`、真实凭据、采集数据、标注数据与所有二进制产物均**不纳入版本控制**（见 `.gitignore`）。
- 本仓库只包含标注端与拆帧端的定制 / 编排代码；**上游 CVAT 完整源码请见官方仓库**。
- 拆帧 WebUI 默认监听 `127.0.0.1`、无鉴权，服务器部署时 `--host 0.0.0.0` 仅限内网，
  **不要直接暴露到公网**。
- 已在鲲鹏 920 / 麒麟 V10 + Docker 24.0.9 + CVAT v2.83 环境实测通过；其它平台
  按「快速开始」对应章节调整后自行验证。

---

## 许可证

- 上游 [cvat-ai/cvat](https://github.com/cvat-ai/cvat)：**MIT License**
  （Copyright 2018-2022 Intel Corporation；2022-2025 CVAT.ai Corporation）
- 本仓库基于上游 **v2.83.0**（上游当前最新 v2.84.0）。二次开发部分沿用 MIT，
  未引入不同许可证的第三方代码；`cvat_i18n/i18n-zh.js` 词典为本项目自译。
- 完整条款见 [LICENSE](LICENSE)。MIT 允许修改与再分发，须保留原版权与许可声明。
