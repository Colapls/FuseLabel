#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FuseLabel 一键部署 / 启动（跨平台，Python 3.9+）。

    python quickstart.py                 # 部署 CVAT（默认，x86 / 4KB 页）
    python quickstart.py --arm64         # 鲲鹏 920 / 麒麟 V10
    python quickstart.py --with-webui    # 同时前台启动拆帧 / 打包 WebUI
    python quickstart.py --host 10.0.0.5 # 指定对外 IP
    python quickstart.py --status        # 查看容器状态
    python quickstart.py --stop          # 停止 CVAT（数据保留在 volume 中）

Windows 双击 quickstart.bat，Linux 执行 ./quickstart.sh，最终都走这个脚本。
"""
from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ENV = os.path.join(HERE, ".env")
EXAMPLE = os.path.join(HERE, ".env.example")
VENV = os.path.join(HERE, ".venv")
TOOLS = os.path.join(HERE, "Video_Frame_Extraction")
PORT = 8080
WEBUI_PORT = 8010

for _s in (sys.stdout, sys.stderr):
    try:
        if not _s.isatty():
            _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def say(msg=""):
    print(msg, flush=True)


def run(cmd, cwd=HERE, capture=False):
    return subprocess.run(cmd, cwd=cwd, capture_output=capture,
                          text=True, encoding="utf-8", errors="replace")


def compose_base(arm64):
    """默认不指定 -f：compose 自动加载 docker-compose.yml + override.yml。"""
    if arm64:
        return ["docker", "compose", "-f", "docker-compose.yml",
                "-f", "docker-compose.override.yml",
                "-f", "docker-compose.arm64.yml"]
    return ["docker", "compose"]


def check_docker():
    r = run(["docker", "version", "--format", "{{.Server.Version}}"], capture=True)
    if r.returncode != 0 or not (r.stdout or "").strip():
        say("[!] Docker 没在运行。")
        say("    Windows：启动 Docker Desktop 后重试")
        say("    Linux  ：sudo systemctl enable --now docker")
        say("              若报权限错误：sudo usermod -aG docker $USER 后重新登录")
        return False
    r = run(["docker", "compose", "version"], capture=True)
    if r.returncode != 0:
        say("[!] 缺少 Docker Compose v2 插件，请先安装 docker-compose-plugin")
        return False
    say("[+] Docker 就绪：%s" % (r.stdout or "").strip())
    return True


def ensure_env(host):
    if not os.path.exists(ENV):
        if os.path.exists(EXAMPLE):
            shutil.copyfile(EXAMPLE, ENV)
            say("[+] 已从 .env.example 生成 .env")
        else:
            with open(ENV, "w", encoding="utf-8") as f:
                f.write("CVAT_VERSION=v2.83.0\nCVAT_HOST=localhost\n")
    if host:
        with open(ENV, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
        out, done = [], False
        for ln in lines:
            if ln.startswith("CVAT_HOST="):
                out.append("CVAT_HOST=" + host)
                done = True
            else:
                out.append(ln)
        if not done:
            out.append("CVAT_HOST=" + host)
        with open(ENV, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
        say("[+] CVAT_HOST = %s" % host)
    return True


def wait_ready(timeout=300):
    url = "http://127.0.0.1:%d/api/server/about" % PORT
    say("[*] 等待 CVAT 就绪（首次拉镜像可能要 5~15 分钟）...")
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(5)
    return False


def lan_ips():
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))
            ips.append(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return [ip for ip in ips if ip and not ip.startswith("127.")
            and not ip.startswith("169.254.")] or ips


def venv_python():
    if sys.platform.startswith("win"):
        return os.path.join(VENV, "Scripts", "python.exe")
    return os.path.join(VENV, "bin", "python")


def prepare_webui(skip_deps):
    py = venv_python()
    if not os.path.exists(py):
        say("[*] 创建 Python 虚拟环境 .venv ...")
        r = run([sys.executable, "-m", "venv", VENV])
        if r.returncode != 0:
            say("[!] 创建虚拟环境失败（Linux 可能需先装 python3-venv）")
            return None
    if not skip_deps:
        say("[*] 安装拆帧工具依赖（numpy / opencv / PyYAML）...")
        r = run([py, "-m", "pip", "install", "-q", "-r",
                 os.path.join(TOOLS, "requirements.txt")])
        if r.returncode != 0:
            say("[!] 依赖安装失败，可稍后手动执行：")
            say("    %s -m pip install -r Video_Frame_Extraction/requirements.txt" % py)
            return None
    return py


def print_next(with_webui):
    say("")
    say("=" * 62)
    say("  FuseLabel 已就绪")
    say("=" * 62)
    say("  本机访问：    http://localhost:%d/" % PORT)
    for ip in lan_ips():
        say("  局域网访问：  http://%s:%d/   ← 同事用这个" % (ip, PORT))
    if with_webui:
        say("  拆帧/打包：   http://localhost:%d/" % WEBUI_PORT)
    say("")
    say("  下一步（第一次用，照着做即可）：")
    say("   1. 浏览器打开上面的地址 → 右上角「注册」→ 只需用户名 + 密码")
    say("   2. 想标已有图片：Tasks → Create a new task → 上传图片 → 开始标注")
    say("   3. 想从 DVS+RGB 原始数据开始：打开拆帧/打包网页端")
    say("      → 填数据目录 → 扫描 → 选序列 → 开始拆帧 → 打包 CVAT 任务")
    say("   4. 标注时只在【左侧 RGB】画框，右侧 DVS 仅作对照")
    say("   5. 标完：Actions → Export annotations → 导出 CVAT for images 1.1")
    say("")
    say("  常用命令：")
    say("   python quickstart.py --status        查看容器")
    say("   python quickstart.py --stop          停止（数据不丢）")
    say("   docker compose logs -f cvat_server  看日志排错")
    say("=" * 62)


def main():
    ap = argparse.ArgumentParser(description="FuseLabel 一键部署")
    ap.add_argument("--arm64", action="store_true", help="鲲鹏 920 / 麒麟 V10 适配")
    ap.add_argument("--with-webui", action="store_true", help="同时启动拆帧/打包 WebUI")
    ap.add_argument("--host", default=None, help="写入 .env 的对外 IP / 域名")
    ap.add_argument("--stop", action="store_true", help="停止 CVAT")
    ap.add_argument("--status", action="store_true", help="查看状态")
    ap.add_argument("--skip-deps", action="store_true", help="跳过 pip install")
    args = ap.parse_args()

    base = compose_base(args.arm64)
    if args.status:
        r = run(base + ["ps"])
        say(r.stdout or "")
        return 0
    if args.stop:
        say("[*] 停止 CVAT（标注数据保留在 docker volume 中）...")
        run(base + ["down"])
        say("[+] 已停止")
        return 0

    say("=" * 62)
    say("  FuseLabel · DVS+RGB 融合标注平台  一键部署")
    say("=" * 62)
    if not check_docker():
        return 1
    ensure_env(args.host)

    say("[*] 启动 CVAT 容器 ...")
    r = run(base + ["up", "-d"], capture=True)
    if r.returncode != 0:
        say((r.stdout or "")[-2000:])
        say((r.stderr or "")[-2000:], file=sys.stderr)
        say("[!] 启动失败。若提示找不到 vector.toml 等文件，确认仓库完整；")
        say("    ARM64/麒麟环境请加 --arm64 参数。")
        return 1

    if not wait_ready():
        say("[!] 5 分钟内没就绪，执行下面命令看日志：")
        say("    docker compose logs -f cvat_server")
        return 1
    say("[+] CVAT 服务已响应")

    py = None
    if args.with_webui:
        py = prepare_webui(args.skip_deps)
    print_next(bool(py))

    if py:
        say("")
        say("[*] 启动拆帧 / 打包 WebUI（按 Ctrl+C 结束，CVAT 不受影响）...")
        server = os.path.join(TOOLS, "webui", "server.py")
        try:
            return subprocess.call([py, server, "--host", "0.0.0.0",
                                    "--port", str(WEBUI_PORT)], cwd=TOOLS)
        except KeyboardInterrupt:
            say("\n[+] WebUI 已停止")
            return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
