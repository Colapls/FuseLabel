# FuseLabel

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![CVAT](https://img.shields.io/badge/CVAT-v2.83.0-orange.svg)](https://github.com/cvat-ai/cvat)
[![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB.svg)](https://www.python.org/)
[![Docker](https://img.shields.io/badge/Docker-24%2B-2496ED.svg)](https://docs.docker.com/)

> 基于 [CVAT](https://github.com/cvat-ai/cvat) v2.83 二次开发的**通用 DVS+RGB 融合标注平台**。
> Fuse = 事件流与 RGB 双模态融合，Label = 标注；不绑定任何特定项目或数据集，
> 适用于任意 DVS（事件相机）+ RGB 融合采集数据的目标标注。

![CVAT 实际标注页面](docs/images/annotation-page.png)

*标注页面：左 RGB / 右 DVS 并排等大，看 RGB 定位置、看 DVS 确认运动。*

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

- **双模态并排标注** — 按 33 ms 事件窗切片，左 RGB / 右 DVS 等大对齐（各 1280×720），坐标与算法掩膜一一对应
- **开箱即用的标注体验** — 中英双语、用户名 + 密码极简注册、默认矩形 2 points 连续绘制
- **完整数据闭环** — `.raw` + `.mp4` + 标定参数 → 拆帧 → CVAT 任务 zip（文件名 = 原序列名）→ 标注 → 回填
- **全量真值** — Track 关键帧插值 + 事件窗扩散，导出每个 33 ms 窗口的标注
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
| 浏览器 | Chrome / Edge 等现代浏览器 | 同事通过 `http://<服务器IP>:8080` 访问 |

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

> 组合已在鲲鹏 920 / 麒麟 V10 + Docker 24.0.9 + CVAT v2.83 实测通过。
> 普通 x86 / 4KB 页环境**不要**加 `--arm64`。

### 启用拆帧 / 打包工具（可选）

只需标注已有图片或视频可以跳过本节，只装 8080 的标注平台即可。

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
.venv/bin/python Video_Frame_Extraction/webui/server.py --host 0.0.0.0 --port 8010
```

Linux 服务器长期运行可配 systemd（路径换成实际目录）：

```ini
[Unit]
Description=FuseLabel WebUI
After=network.target

[Service]
WorkingDirectory=/opt/FuseLabel/Video_Frame_Extraction
ExecStart=/opt/FuseLabel/.venv/bin/python /opt/FuseLabel/Video_Frame_Extraction/webui/server.py --host 0.0.0.0 --port 8010
Restart=always
Environment=PYTHONIOENCODING=utf-8

[Install]
WantedBy=multi-user.target
```

### 验证与访问

| 地址 | 是什么 |
|---|---|
| `http://localhost:8080`（局域网 `http://<服务器IP>:8080`） | 标注平台 |
| `http://localhost:8010`（局域网 `http://<服务器IP>:8010`） | 拆帧 / 打包工具（仅启用后） |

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

### 第一次标注（照着做即可）

1. **注册 / 登录**：右上角「注册」，只需用户名 + 密码。
2. **建任务**：`Tasks → Create a new task` → 填名字 → 上传图片 / 视频 / 帧序列。
   已有图片直接上传；DVS+RGB 原始数据请先走下面的拆帧打包，得到与序列同名的 zip。
3. **进标注页**：打开 Task → Job，矩形工具会**自动激活**，画完一框自动续接，可连续标注。
4. **标注口径**：**只在左侧 RGB 画框**。左侧 RGB 已用标定仿射投到 DVS 网格，标注坐标
   即算法掩膜坐标；右侧 DVS 只作对照，两边都画会产生重复真值。
5. **导出**：`Actions → Export annotations → CVAT for images 1.1`。

> 原生分辨率不同（典型 RGB 3840×2160、DVS 1280×720）**不会**导致错位：标注画布里
> 两幅都已对齐成 1280×720、像素一一对应。真正的错位风险来自标定在 x 方向的镜像，
> 需按实际装配方向核对（回填脚本中以 `mirror_affine_x()` 改正）。

### 从 DVS+RGB 原始数据开始

完整闭环：

1. **拆帧** — 按 **33 ms** 事件窗切分 DVS 事件流，因果配对 RGB 帧
2. **打包** — 一条序列 → 一个 CVAT 任务 zip（**zip 名 = 原序列名**，序列列表单选）
3. **标注** — Task mode 设为 Interpolation，切 Track 模式，在左侧 RGB 画框
4. **导出** — `Actions → Export annotations → CVAT for images 1.1`
5. **回填** — Track 关键帧插值 + 事件窗扩散，导出每个 33 ms 窗口的全量真值

命令行等价用法：

```bash
cd Video_Frame_Extraction
python dvs_rgb_pipeline.py selftest                 # 自检，不依赖数据
python dvs_rgb_pipeline.py extract --seq <序列目录> --out ./fgbg_dataset
python cvat_sync.py selftest
python cvat_sync.py pack --dataset ./fgbg_dataset --out ./cvat_tasks --seqs <序列名> --task-name <序列名>
python cvat_sync.py convert --dataset ./fgbg_dataset --tasks ./cvat_tasks --export cvat_export.zip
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
│   ├── skysieve-links.js             # 顶栏「拆帧 / 打包工具」入口
│   ├── auto-rectangle.js             # 默认矩形 2 points + 连续绘制
│   ├── default.conf                  # cvat_ui 的 nginx conf（sub_filter 注入四个脚本）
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
| `cvat_i18n/`、`backend_overrides/` | 本项目 | 中英双语、极简注册、工具入口、默认矩形等定制 |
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

### 常见报错速查

| 症状 | 处理 |
|---|---|
| `docker compose up` 报找不到 `vector.toml` / `all_events.json` | 确认仓库完整（这两个文件在 `components/analytics/`）；旧版本仓库缺它们，重新 `git pull` |
| 用 IP 打开 404 | 确认 `docker-compose.override.yml` 被加载（`docker compose config` 能看到 `HostRegexp`） |
| 注册返回 406 | `auth-simple.js` 的 Accept 头必须含 `application/vnd.cvat+json` |
| 新增的 js 请求返回首页 HTML | 必须在 override 里加 bind mount 并 `--force-recreate cvat_ui` |
| 打包报 `No module named 'yaml'` | WebUI 与 `cvat_sync.py` 必须用同一个解释器，装 `PyYAML` |
| `No module named 'cv2'` / 「没有可用的视频解码器」 | 拆帧子进程用的是启服务那个 Python，给它装 `opencv-python-headless` |
| 局域网连不上 | 放行 TCP 8080（8010）；Windows 用管理员执行 `netsh advfirewall firewall add rule name="FuseLabel 8080" dir=in action=allow protocol=TCP localport=8080` |
| 标注回填数量少于窗口数 | 形状需先归一到 DVS 网格再插值；`cvat_sync.py selftest` 可自检 |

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
