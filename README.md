# FuseLabel

> 基于 [CVAT](https://github.com/cvat-ai/cvat) v2.83 二次开发的**通用 DVS+RGB 融合标注平台**。
> Fuse = DVS 事件流与 RGB 双模态融合，Label = 标注。不绑定任何特定项目或数据集，
> 适用于任意 DVS（事件相机）+ RGB 融合采集数据的目标标注。

FuseLabel 解决的核心问题是：**DVS 事件图上难以判读目标类别，且 RGB 与 DVS 原生分辨率不同**。
打包时用标定仿射把 RGB 投影到 DVS 像素网格，两路并排等大显示、像素一一对应；
标注者看 RGB 定位置与类别、用 DVS 确认目标是否在运动，画出的框坐标即算法掩膜坐标。

## 1. 功能特性

| 特性 | 说明 |
|---|---|
| 中英双语界面 | 顶栏一键切换（中 / EN），运行时词典注入 |
| 极简注册登录 | 只需用户名 + 密码，允许弱密码（可关闭并恢复官方策略） |
| RGB / DVS 并排对齐 | 左 RGB、右 DVS，均为 1280×720，像素一一对应 |
| 默认矩形 2 points | 进入标注页自动激活矩形工具；画完一框自动续接，连续标注 |
| 顶栏工具入口 | 「拆帧 / 打包工具」按钮位于语言切换左侧，一键跳转配套 WebUI（`:8010`） |
| 序列级打包 | 一条视频序列 = 一个 CVAT 任务，zip 名与原序列名一致 |
| 全量真值回填 | Track 关键帧插值 + 事件窗扩散，导出每个 33 ms 窗口的真值 |

全部定制均为**文件级 bind mount + nginx `sub_filter` 运行时注入**，不改动官方镜像、
不重编译前端。升级 CVAT 时保留 `cvat_i18n/`、`backend_overrides/` 与
`docker-compose.override.yml` 即可。

## 2. 上游与许可证

- 上游：[cvat-ai/cvat](https://github.com/cvat-ai/cvat)，**MIT License**
  （Copyright 2018-2022 Intel Corporation；2022-2025 CVAT.ai Corporation）
- 本仓库基于上游 **v2.83.0**（上游当前最新 v2.84.0）。二次开发部分沿用 MIT 许可证，
  未引入不同许可证的第三方代码；`cvat_i18n/i18n-zh.js` 词典为本项目自译。
- 完整条款见 [LICENSE](LICENSE)。MIT 允许修改与再分发，须保留原版权与许可声明。

## 3. 目录结构

```
FuseLabel/
├── README.md
├── LICENSE
├── .gitignore
├── .env.example                    # 环境变量示例（不含任何真实凭据）
├── docker-compose.yml              # CVAT v2.83 官方 compose
├── docker-compose.override.yml     # ★ 定制：注入脚本挂载、局域网访问、ARM64 适配
├── nginx-arm64.conf                # 64KB 大页内核下的 nginx 配置
├── start_cvat.py                   # 本机一键启动（拉 daemon → compose → 打印地址）
├── cvat_i18n/                      # ★ 前端运行时注入
│   ├── i18n-zh.js                  # 中英词典 + 顶栏语言切换按钮
│   ├── auth-simple.js              # 极简登录 / 注册页覆盖
│   ├── skysieve-links.js           # 顶栏「拆帧 / 打包工具」入口按钮
│   ├── auto-rectangle.js           # 默认矩形 2 points + 连续绘制
│   ├── default.conf                # cvat_ui 的 nginx conf（sub_filter 注入四个脚本）
│   ├── check_dict.py               # 词典键一致性核对
│   └── extract_candidates.py       # 从构建产物抽未翻译文案
├── backend_overrides/              # ★ 后端认证覆盖
│   ├── production.py               # 清空 AUTH_PASSWORD_VALIDATORS
│   └── password_validation.py      # 最小长度改 1
└── components/analytics/
    └── grafana_conf.yml            # override 引用的官方 traefik 规则
```

> `skysieve-links.js`、`skysieveAutoRectangle` 等为历史内部标识符，仅为保持与既有
> 部署兼容而保留，不代表平台与任何特定项目绑定。

## 4. 快速开始

前置条件：Docker 24+、Docker Compose v2。

```bash
git clone https://github.com/Colapls/FuseLabel.git
cd FuseLabel
cp .env.example .env          # 按实际环境修改
docker compose up -d
```

访问 `http://localhost:8080`；局域网访问用服务器 IP。首次使用需创建超级用户：

```bash
docker exec -it cvat_server python3 manage.py createsuperuser
```

> **重要**：`docker-compose.override.yml` 内含鲲鹏 920 / 麒麟 V10（64KB 大页）现场适配项。
> 普通 x86 / 4KB 页环境请按 §6「平台适配说明」调整后再启动，否则 traefik 会因
> 找不到隔离 daemon socket 而挂载失败。

> 配套的拆帧 / 打包 / 回填工具（`cvat_sync.py` 与 WebUI，默认 `:8010`）是独立组件，
> 不在本仓库内。若未部署，顶栏工具按钮会显示为不可用状态，可按需移除该注入脚本。

## 5. 标注工作流

1. **拆帧**：按 33 ms 事件窗切分 DVS 事件流，因果配对 RGB 帧
2. **打包**：一条序列 → 一个 CVAT 任务 zip（zip 名 = 原序列名）
3. **标注**：Task mode 设为 Interpolation，切 Track 模式，在**左侧 RGB** 上画框
4. **导出**：Actions → Export annotations → CVAT for images 1.1
5. **回填**：标注坐标归一化到 DVS 网格，并反算 RGB 原生坐标，得到两份全量真值

### 标注口径（重要）

- **只在左侧 RGB 上标注**：左侧 RGB 已用标定仿射投到 DVS 网格，标注坐标即算法掩膜坐标；
  右侧 DVS 仅供对照「是否真的有东西在动」，不要在上面画框（两边都画会产生重复真值，
  评测时被当成两个物体）。
- **原生尺寸不同不是问题**：典型采集数据 RGB 为 3840×2160、DVS 为 1280×720，
  但标注画布里两幅都已对齐成 1280×720、像素一一对应。
- **真正的错位风险来自标定**：部分厂商标定在 x 方向存在镜像，需按实际装配方向核对；
  本项目在配套回填脚本中以 `mirror_affine_x()` 做改正。

## 6. 定制怎么生效（关键坑）

| 改动类型 | 是否需要重建容器 |
|---|---|
| 改 `cvat_i18n/*.js` 内容（文件名不变） | 否。`cp` 原地覆盖保持 inode，刷新页面即可 |
| 改 `cvat_i18n/default.conf` | reload nginx（不重建容器） |
| **新增** js 文件 | 必须在 `docker-compose.override.yml` 加 bind mount 并 `--force-recreate cvat_ui`，否则请求会被 nginx `try_files` fallback 成首页 |
| 改 `backend_overrides/*.py` | `docker compose up -d cvat_server` 重建 backend |

**文件级 bind mount inode 陷阱**：用 `cp` 覆盖（保持 inode）立即生效；若用 `mv`
或编辑器另存（换 inode），容器仍挂载旧文件，必须
`docker compose up -d --force-recreate cvat_ui`。

### 平台适配说明（ARM64 特定项）

`docker-compose.override.yml` 中以下条目是为鲲鹏 920 / 麒麟 V10 现场适配而加，
普通 x86 环境应相应调整：

| 条目 | 作用 | 通用环境建议 |
|---|---|---|
| `traefik` 挂 `/var/run/docker-cvat.sock` | 绕开系统 Docker 18.09（API 1.39）与 traefik v3.6 的版本不兼容 | 改回 `/var/run/docker.sock` |
| `CVAT_ANALYTICS: 0`，clickhouse / vector `restart: no` | 规避 64KB 大页下 jemalloc 崩溃 | 可恢复官方 analytics 配置 |
| `cvat_redis_ondisk` 用 `redis:7.2.11-alpine` 替代 kvrocks | 同上，Redis 协议兼容、端口不变 | 可恢复官方 kvrocks |
| `nginx-arm64.conf` 挂载 | 64KB 大页下官方 nginx.conf 的 proxy_buffers 会让容器内 nginx 起不来 | 可移除该挂载 |

## 7. 定制开关

- 关闭「默认矩形 + 连续绘制」：浏览器控制台
  `localStorage.setItem('skysieveAutoRectangle', '0')`（`'1'` 开启，默认开）。
  CVAT 的连续绘制复用「上一次绘制参数」，因此首次进入标注页仍需手动选一次 label 并提交。
- 恢复官方密码策略：删除 `docker-compose.override.yml` 中 `backend_overrides/*.py`
  的两条挂载，再 `docker compose up -d cvat_server`。
- 界面语言：顶栏「中 | EN」按钮，或 URL 参数 `?lang=zh` / `?lang=en`。

## 8. 说明与边界

- `.env`、真实凭据、采集数据、标注数据与所有二进制数据产物均**不纳入版本控制**（见 `.gitignore`）。
- 本仓库只包含标注端的二次开发配置；上游 CVAT 完整源码请见官方仓库。
- 已在鲲鹏 920 / 麒麟 V10 + Docker 24.0.9 + CVAT v2.83 环境实测通过；
  其它平台请按 §6 调整后自行验证。
