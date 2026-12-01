# FuseLabel 极简认证 —— 后端放宽补丁（挂载覆盖 /opt/cvat/cvat/settings/production.py）
#
# 仅当 docker-compose.override.yml 里给 cvat_server 加了这两条 volume 时才生效：
#   - ./backend_overrides/production.py:/opt/cvat/cvat/settings/production.py:ro
#   - ./backend_overrides/password_validation.py:/opt/cvat/cvat/apps/iam/password_validation.py:ro
#
# 安全提示：本补丁把密码强度校验全部关闭，仅适用于可信内网。
# 恢复官方策略：删掉 override 里这两条 volume，重启 cvat_server 即可。

# ---- 以下为 CVAT v2.83.0 官方 production.py 原文，未改动 ----
# Copyright (C) 2018-2022 Intel Corporation
#
# SPDX-License-Identifier: MIT

# Inherit parent config
from .base import *  # pylint: disable=wildcard-import

DEBUG = False

NUCLIO["HOST"] = os.getenv("CVAT_NUCLIO_HOST", "nuclio")

# Django-sendfile:
# https://github.com/moggers87/django-sendfile2
SENDFILE_BACKEND = "django_sendfile.backends.nginx"
SENDFILE_URL = "/"

LOGGING["formatters"]["verbose_uvicorn_access"] = {
    "()": "uvicorn.logging.AccessFormatter",
    "format": '[{asctime}] {levelprefix} {client_addr} - "{request_line}" {status_code}',
    "style": "{",
}
LOGGING["handlers"]["verbose_uvicorn_access"] = {
    "formatter": "verbose_uvicorn_access",
    "class": "logging.StreamHandler",
    "stream": "ext://sys.stdout",
}
LOGGING["loggers"]["uvicorn.access"] = {
    "handlers": ["verbose_uvicorn_access"],
    "level": "INFO",
    "propagate": False,
}

# ---- 以下为 FuseLabel 覆盖项 ----
# 关闭全部 Django 密码校验器（长度 / 纯数字 / 弱口令 / 与用户名相似 / 最大长度）。
AUTH_PASSWORD_VALIDATORS = []

# django-allauth 65.18.0 有自己独立的一层密码最小长度校验，
# app_settings.PASSWORD_MIN_LENGTH 默认硬编码为 6（account/app_settings.py:264），
# 与 AUTH_PASSWORD_VALIDATORS 无关。不显式覆盖会出现
# "This password is too short. It must contain at least 6 characters."。
ACCOUNT_PASSWORD_MIN_LENGTH = 1

# 用户名最短长度由 5 放宽到 1（前端已不校验，这里保持后端一致）。
ACCOUNT_USERNAME_MIN_LENGTH = 1

# 邮箱保持「必填但自动派生」：前端会用 <用户名>@fuselabel.local 填好，
# 后端 ACCOUNT_EMAIL_VERIFICATION=none，不需要真实收信。这里不动 email 设置。
