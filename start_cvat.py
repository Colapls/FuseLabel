#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""CVAT 一键启动（双击 `start_cvat.bat` 即可）。

做四件事：
  1. Docker Desktop 没跑就把它拉起来，等 daemon 就绪；
  2. `docker compose up -d`（18 个容器）；
  3. 等 http://localhost:8080 有响应；
  4. 打印**局域网地址**——别的电脑用这个地址就能连上来，各人上传**自己本地**
     的数据去标注（CVAT 的「本地存储」上传）。

用法：
  python start_cvat.py            # 启动（并打开浏览器）
  python start_cvat.py --stop     # 停止（标注数据在 docker volume 里，不会丢）
  python start_cvat.py --status   # 只看状态
  python start_cvat.py --no-browser
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))

# 输出被重定向到管道/文件时强制 UTF-8（控制台直接跑时保持原样，输出才好看）
for _s in (sys.stdout, sys.stderr):
    try:
        if not _s.isatty():
            _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

PORT = 8080
DOCKER_DESKTOP = os.path.join(
    os.environ.get("LOCALAPPDATA", ""), "Programs", "DockerDesktop",
    "Docker Desktop.exe")

DOCKER_HINTS = [
    r"C:\Program Files\Docker\Docker\Docker Desktop.exe",
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs",
                 "DockerDesktop", "Docker Desktop.exe"),
    "/Applications/Docker.app/Contents/MacOS/Docker",
]


def say(msg: str) -> None:
    print(msg, flush=True)


def docker_ok() -> bool:
    try:
        r = subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"],
                           capture_output=True, text=True, timeout=20)
        return r.returncode == 0 and bool(r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return False


def start_docker_desktop() -> bool:
    """拉起 Docker Desktop 并等 daemon 就绪（最多 5 分钟）。"""
    exe = None
    for p in [DOCKER_DESKTOP] + DOCKER_HINTS:
        if p and os.path.exists(p):
            exe = p
            break
    if not exe:
        say("[!] 找不到 Docker Desktop，请先手动安装/启动它")
        return False
    say("[*] 启动 Docker Desktop ...")
    if sys.platform.startswith("win"):
        subprocess.Popen(["cmd", "/c", "start", "", exe])
    else:
        subprocess.Popen([exe])
    for i in range(60):
        time.sleep(5)
        if docker_ok():
            say("[+] Docker daemon 就绪")
            return True
        if i % 6 == 5:
            say("    还在等 Docker（最多等 5 分钟）...")
    return False


def lan_ips():
    """本机的局域网 IPv4（第一个是出口网卡那个；滤掉虚拟网卡/回环）。"""
    ips = []

    def usable(ip):
        if not ip or ip.startswith("127."):
            return False
        a = ip.split(".")
        if a[0] == "172" and 16 <= int(a[1]) <= 31:      # 虚拟网卡（WSL/Docker/Hyper-V）
            return False
        if ip.startswith("169.254."):                    # 链路本地
            return False
        return True

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:                      # 连一个不可达地址只为问内核出口网卡（不发包）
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
    return [ip for ip in ips if usable(ip)] or ips


def firewall_rule() -> None:
    """放行入站 8080（**需要管理员权限**；只在 --firewall 时才做）。"""
    if not sys.platform.startswith("win"):
        return
    cmd = ["netsh", "advfirewall", "firewall", "add", "rule",
           "name=CVAT %d (FuseLabel)" % PORT, "dir=in", "action=allow",
           "protocol=TCP", "localport=%d" % PORT]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            say("[+] 防火墙已放行入站 TCP %d" % PORT)
        elif "已存在" in (r.stdout + r.stderr):
            say("[+] 防火墙规则已存在（TCP %d）" % PORT)
        else:
            say("[!] 没能加防火墙规则（需要**管理员权限**）："
                "用管理员身份打开 cmd 再跑一次，或手动执行：\n"
                "    netsh advfirewall firewall add rule name=\"CVAT 8080\" "
                "dir=in action=allow protocol=TCP localport=8080")
    except (OSError, subprocess.SubprocessError):
        say("[!] 加防火墙规则失败（需要管理员权限）")


def wait_ready(timeout: float = 240.0) -> bool:
    url = "http://127.0.0.1:%d/" % PORT
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception:         # noqa: BLE001
            pass
        time.sleep(3)
    return False


def compose(*args) -> int:
    r = subprocess.run(["docker", "compose"] + list(args), cwd=HERE,
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if r.returncode != 0:
        say(r.stdout[-1500:])
        say(r.stderr[-1500:], file=sys.stderr)
    return r.returncode


def main() -> int:
    ap = argparse.ArgumentParser(description="CVAT 一键启动")
    ap.add_argument("--stop", action="store_true", help="停止所有容器")
    ap.add_argument("--status", action="store_true", help="只看状态")
    ap.add_argument("--no-browser", action="store_true", help="不自动开浏览器")
    ap.add_argument("--firewall", action="store_true",
                    help="顺手加一条入站 8080 的防火墙规则（需要管理员权限）")
    args = ap.parse_args()

    if args.status:
        r = subprocess.run(["docker", "compose", "ps"], cwd=HERE,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        print(r.stdout)
        return 0

    if args.stop:
        say("[*] 停止 CVAT ...")
        compose("down")
        say("[+] 已停止（标注数据在 docker volume 里，不会丢）")
        return 0

    if not docker_ok():
        if not start_docker_desktop():
            say("[!] Docker 没起来，先把 Docker Desktop 启起来再跑一次")
            return 1

    say("[*] 启动 CVAT 容器 ...")
    if compose("up", "-d") != 0:
        say("[!] docker compose 启动失败")
        return 1

    if not wait_ready():
        say("[!] 等了 4 分钟还没就绪，看看日志：docker compose logs -f cvat_server")
        return 1

    if args.firewall:
        firewall_rule()

    ips = lan_ips()
    say("")
    say("[+] CVAT 已就绪")
    say("    本机：      http://localhost:%d/" % PORT)
    lan_ok = False
    for ip in ips:
        try:
            with urllib.request.urlopen("http://%s:%d/" % (ip, PORT), timeout=8) as r:
                lan_ok = (r.status == 200)
        except Exception:         # noqa: BLE001
            lan_ok = False
        say("    局域网：    http://%s:%d/   ← 别的电脑用这个%s"
            % (ip, PORT, "" if lan_ok else "（本机自测不通，可能是防火墙挡了）"))
    say("")
    say("    别的电脑怎么标自己的本地数据：")
    say("      1) 浏览器打开上面的局域网地址 → 右上角「创建账号」注册")
    say("      2) Tasks → Create a new task → 「Upload data / 上传数据」→ 选 **本地存储 / Local storage**")
    say("      3) 选自己电脑上的图片/视频/帧序列上传 → 开始标注")
    say("      4) 标完在任务里 Actions → Export annotations → 发回 CVAT_XML 包")
    say("      （上传的文件会存在**这台服务器**的 docker volume 里，C 盘只剩 ~22 GB，别传太大）")
    if not lan_ok:
        say("")
        say("    别的电脑连不上时的处理（管理员身份 cmd）：")
        say('      netsh advfirewall firewall add rule name="CVAT 8080" dir=in '
            'action=allow protocol=TCP localport=8080')
    say("")

    if not args.no_browser:
        try:
            import webbrowser
            webbrowser.open("http://localhost:%d/" % PORT)
        except Exception:         # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
