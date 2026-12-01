# FuseLabel

> 基于 [CVAT](https://github.com/cvat-ai/cvat) v2.83 二次开发的**通用 DVS+RGB 融合标注平台**。
> Fuse = DVS 事件流与 RGB 双模态融合，Label = 标注。不绑定任何特定项目或数据集，
> 适用于任意 DVS（事件相机）+ RGB 融合采集数据的目标标注。

**实际标注页面**（左 RGB / 右 DVS 并排等大，标注者看 RGB 定位置、看 DVS 确认运动）：

![CVAT 实际标注页面](docs/images/annotation-page.png)

**拆帧 / 打包页面**（选序列 → 调参数 → 拆帧 → 打包成 CVAT 任务）：

![DVS+RGB 拆帧可视化页面](docs/images/frame-extraction-page.png)

> 截图来自真实部署；登录账号等个人信息已打码。

---

## 0. 先回答三个最常见的问题

**Q1：CVAT 官方原本的代码上传了吗？**

**没有上传官方源码，也不需要上传。** CVAT 在本项目里以**官方预构建 Docker 镜像**运行
（`cvat/server:v2.83.0`、`cvat/ui:v2.83.0` 等），不是从源码编译。本仓库包含的是：

| 内容 | 来源 | 说明 |
|---|---|---|
| `docker-compose.yml` | CVAT 官方 v2.83.0 | 编排文件（保留 Intel / CVAT.ai 版权头） |
| `components/analytics/*` | CVAT 官方 v2.83.0 | compose 引用到的 vector / grafana 配置，已补齐，**否则容器起不来** |
| `cvat_i18n/`、`backend_overrides/` | 本项目 | 中英双语、极简注册、工具入口、默认矩形等定制 |
| `Video_Frame_Extraction/` | 本项目 | 拆帧、CVAT 任务打包、标注回填、WebUI（**已完整包含**） |

上游完整源码见 [cvat-ai/cvat](https://github.com/cvat-ai/cvat)（MIT）。本仓库刻意不搬运
上游源码：几百 MB、与定制代码混杂，且升级时只需保留本仓库的 compose 与定制目录即可。

**Q2：完全没接触过 Docker / CVAT，能装起来吗？**

能。只需要一台装了 Docker 的机器，**一条命令**（Windows 是双击一个文件）。
见 §1「五分钟快速开始」。不需要手动建数据库、不需要编译前端、不需要创建超级用户。

**Q3：装完得到什么？**

| 地址 | 是什么 |
|---|---|
| `http://<服务器IP>:8080` | 标注平台（中英双语、用户名+密码注册、默认矩形连续标注） |
| `http://<服务器IP>:8010` | 拆帧 / 打包工具（把 `.raw` + `.mp4` + 标定 json 变成 CVAT 任务） |

只想标注已有图片/视频：只用 8080 即可，拆帧工具可以不装、Python 都可以不装。

---

## 1. 五分钟快速开始

### 前置条件

| 项 | 要求 |
|---|---|
| 系统 | Linux（Ubuntu 22.04+、麒麟 V10 等）、Windows 10/11、macOS |
| Docker | Docker 24+，且带 **Compose v2** 插件（`docker compose version` 有输出） |
| 内存 | ≥ 4 GB 可用（CVAT 约 18 个容器） |
| 磁盘 | ≥ 20 GB（首次拉镜像约 6~10 GB） |
| Python | 3.9+，**仅拆帧工具需要**；只标已有图片可完全不装 |

### 1.1 Linux / macOS：一条命令

```bash
git clone https://github.com/Colapls/FuseLabel.git
cd FuseLabel
./quickstart.sh
```

脚本自动完成：检查 Docker → 生成 `.env` → 拉镜像起容器 → 等待就绪 → 打印访问地址。

### 1.2 Windows：双击

1. 安装并启动 Docker Desktop
2. 安装 Python 3.9+（勾选 *Add Python to PATH*）
3. 双击 `quickstart.bat`（或命令行 `python quickstart.py`）

### 1.3 同时启用拆帧 / 打包工具

```bash
./quickstart.sh --with-webui      # 首次自动建 .venv 并安装依赖
```

或手动启动（**WebUI 服务与拆帧子进程必须用同一个解释器**）：

```bash
python -m venv .venv
.venv/bin/python -m pip install -r Video_Frame_Extraction/requirements.txt   # Windows: .venv\Scripts\python.exe
.venv/bin/python Video_Frame_Extraction/webui/server.py --host 0.0.0.0 --port 8010
```

服务器上长期运行，建议配 systemd（把路径换成实际目录）：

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

### 1.4 鲲鹏 920 / 麒麟 V10（ARM64 + 64KB 大页）

```bash
./quickstart.sh --arm64
```

会额外合并 `docker-compose.arm64.yml`，详见 §6。

### 1.5 验证与常用命令

浏览器打开 `http://localhost:8080`（同事用 `http://<服务器IP>:8080`），
看到**中英双语登录页**即成功。右上角「注册」→ 只需用户名和密码。
极简注册已覆盖日常使用，**不需要** `createsuperuser`；确实需要管理后台时：

```bash
docker exec -it cvat_server python3 manage.py createsuperuser
```

```bash
python quickstart.py --status         # 查看容器
python quickstart.py --stop           # 停止（标注数据在 docker volume 里，不会丢）
docker compose logs -f cvat_server    # 排错看日志
```

---

## 2. 第一次标注（照着做即可）

1. **注册 / 登录**：右上角「注册」，只需用户名 + 密码。
2. **建任务**：`Tasks → Create a new task` → 填名字 → 上传图片 / 视频 / 帧序列。
   - 已有图片直接上传即可；
   - DVS+RGB 原始数据请先走 §3 的拆帧打包，得到与序列同名的 zip。
3. **进标注页**：打开 Task → Job。矩形工具会**自动激活**，画完一框自动续接，可连续标注。
4. **标注口径**：**只在左侧 RGB 画框**。左侧 RGB 已用标定仿射投到 DVS 网格，
   标注坐标即算法掩膜坐标；右侧 DVS 只作对照，两边都画会产生重复真值。
5. **导出**：`Actions → Export annotations → CVAT for images 1.1`。

> 原生分辨率不同（典型 RGB 3840×2160、DVS 1280×720）**不会**导致错位：
> 标注画布里两幅都已对齐成 1280×720、像素一一对应。真正的错位风险来自标定
> 在 x 方向的镜像，需按实际装配方向核对（回填脚本中以 `mirror_affine_x()` 改正）。

---

## 3. 从 DVS+RGB 原始数据开始

完整闭环：

1. **拆帧**：按 **33 ms** 事件窗切分 DVS 事件流，因果配对 RGB 帧
2. **打包**：一条序列 → 一个 CVAT 任务 zip（**zip 名 = 原序列名**，列表单选）
3. **标注**：Task mode 设为 Interpolation，切 Track 模式，在左侧 RGB 画框
4. **导出**：Actions → Export annotations → CVAT for images 1.1
5. **回填**：Track 关键帧插值 + 事件窗扩散，导出每个 33 ms 窗口的全量真值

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

## 4. 目录结构

```
FuseLabel/
├── quickstart.py / .sh / .bat        # ★ 一键部署（跨平台）
├── docker-compose.yml                # CVAT 官方 v2.83 编排（含版权头）
├── docker-compose.override.yml       # ★ 通用定制：注入脚本、极简认证、局域网访问
├── docker-compose.arm64.yml          # ★ 鲲鹏/麒麟现场适配（普通环境不加载）
├── .env.example                      # 环境变量示例（不含真实凭据）
├── nginx-arm64.conf                  # 64KB 大页内核下的 nginx 配置
├── start_cvat.py                     # Windows 本机一键启动（老入口，可用）
├── cvat_i18n/                        # ★ 前端运行时注入
│   ├── i18n-zh.js                    # 中英词典 + 顶栏语言切换
│   ├── auth-simple.js                # 极简登录 / 注册页覆盖
│   ├── skysieve-links.js             # 顶栏「拆帧 / 打包工具」入口
│   ├── auto-rectangle.js             # 默认矩形 2 points + 连续绘制
│   ├── default.conf                  # cvat_ui 的 nginx conf（sub_filter 注入四个脚本）
│   ├── check_dict.py / extract_candidates.py   # 词典维护工具
├── backend_overrides/                # ★ 后端认证覆盖
│   ├── production.py                 # 清空 AUTH_PASSWORD_VALIDATORS
│   └── password_validation.py        # 最小长度改 1
├── components/analytics/             # 官方 compose 引用的配置文件（已补齐）
├── Video_Frame_Extraction/           # ★ 拆帧 / 打包 / 回填 / WebUI（完整代码）
│   ├── dvs_rgb_pipeline.py           # 拆帧主管线（EVT3 / mp4 时间轴 / 事件窗）
│   ├── evtio.py / rawio.py / detect.py / verify_dataset.py
│   ├── cvat_sync.py                  # CVAT 任务打包 + 标注回填 + 全量真值
│   ├── requirements.txt
│   └── webui/                        # 拆帧可视化站点（server.py + static/index.html）
├── docs/images/                      # README 界面截图
├── LICENSE                           # MIT（保留 Intel / CVAT.ai 版权声明）
└── README.md
```

> `skysieve-links.js`、`skysieveAutoRectangle` 等为历史内部标识符，仅为兼容既有
> 部署而保留，不代表平台与任何特定项目绑定。

---

## 5. 平台适配（鲲鹏 920 / 麒麟 V10）

`docker-compose.arm64.yml` 中的条目是为 ARM64 + 64KB 大页 + 系统 Docker 18.09
现场加的，普通 x86 / 4KB 页环境**不要加载**：

| 条目 | 作用 | 通用环境 |
|---|---|---|
| traefik 挂 `/var/run/docker-cvat.sock` | 绕开系统 Docker 18.09（API 1.39）与 traefik v3.6 不兼容 | 用官方 `/var/run/docker.sock` |
| `CVAT_ANALYTICS: 0` | 64KB 大页下 jemalloc 崩溃，后端不再等 clickhouse | 保持官方 analytics |
| `cvat_redis_ondisk` 换成 redis:7.2.11-alpine | 替代 kvrocks，端口 6666 不变 | 保持官方 kvrocks |
| `nginx-arm64.conf` 挂载 | 官方 nginx.conf 的 proxy_buffers 会让容器内 nginx 起不来 | 移除该挂载 |

ARM64 手动启动方式：

```bash
docker compose -f docker-compose.yml -f docker-compose.override.yml \
               -f docker-compose.arm64.yml up -d
```

---

## 6. 定制怎么生效（关键坑）

| 改动类型 | 是否需要重建容器 |
|---|---|
| 改 `cvat_i18n/*.js` 内容（文件名不变） | 否。`cp` 原地覆盖保持 inode，刷新页面即可 |
| 改 `cvat_i18n/default.conf` | reload nginx（不重建容器） |
| **新增** js 文件 | 必须在 `docker-compose.override.yml` 加 bind mount 并 `--force-recreate cvat_ui`，否则请求会被 nginx `try_files` fallback 成首页 |
| 改 `backend_overrides/*.py` | `docker compose up -d cvat_server` 重建 backend |

**文件级 bind mount inode 陷阱**：用 `cp` 覆盖（保持 inode）立即生效；用 `mv`
或编辑器另存（换 inode）后容器仍挂载旧文件，必须
`docker compose up -d --force-recreate cvat_ui`。

### 定制开关

- 关闭「默认矩形 + 连续绘制」：浏览器控制台
  `localStorage.setItem('skysieveAutoRectangle', '0')`（`'1'` 开启，默认开）。
- 恢复官方密码策略：删除 `docker-compose.override.yml` 中 `backend_overrides/*.py`
  的两条挂载，再 `docker compose up -d cvat_server`。
- 界面语言：顶栏「中 | EN」按钮，或 URL 参数 `?lang=zh` / `?lang=en`。

---

## 7. 常见问题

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

## 8. 说明与边界

- `.env`、真实凭据、采集数据、标注数据与所有二进制产物均**不纳入版本控制**（见 `.gitignore`）。
- 本仓库只包含标注端与拆帧端的定制/编排代码；**上游 CVAT 完整源码请见官方仓库**。
- 拆帧 WebUI 默认监听 `127.0.0.1`、无鉴权，服务器部署时 `--host 0.0.0.0` 仅限内网，
  **不要直接暴露到公网**。
- 已在鲲鹏 920 / 麒麟 V10 + Docker 24.0.9 + CVAT v2.83 环境实测通过；
  其它平台请按 §5 调整后自行验证。

## 9. 许可证

- 上游 [cvat-ai/cvat](https://github.com/cvat-ai/cvat)：**MIT License**
  （Copyright 2018-2022 Intel Corporation；2022-2025 CVAT.ai Corporation）
- 本仓库基于上游 **v2.83.0**（上游当前最新 v2.84.0）。二次开发部分沿用 MIT，
  未引入不同许可证的第三方代码；`cvat_i18n/i18n-zh.js` 词典为本项目自译。
- 完整条款见 [LICENSE](LICENSE)。MIT 允许修改与再分发，须保留原版权与许可声明。
