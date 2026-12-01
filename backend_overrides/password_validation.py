# FuseLabel 极简认证 —— 后端放宽补丁
# 挂载覆盖 /opt/cvat/cvat/apps/iam/password_validation.py
#
# 只改一处：DEFAULT_MIN_PASSWORD_LENGTH 8 -> 1。
# RegisterSerializerEx / PasswordReset / PasswordChange 三个 serializer 都从这个模块
# 导入该常量作为 CharField(min_length=...)，改这里即可让后端也不再要求 8 位。
# 类保留原实现（AUTH_PASSWORD_VALIDATORS 已在 production.py 里清空，实际不会被调用，
# 但保留可避免其他 import 出错）。

# Copyright (C) CVAT.ai Corporation
#
# SPDX-License-Identifier: MIT

from django.core.exceptions import ValidationError

# 官方值：DEFAULT_MIN_PASSWORD_LENGTH = 8
DEFAULT_MIN_PASSWORD_LENGTH = 1
DEFAULT_MAX_PASSWORD_LENGTH = 256


class MaximumLengthPasswordValidator:
    def __init__(self, max_length: int = DEFAULT_MAX_PASSWORD_LENGTH) -> None:
        self.max_length = max_length

    def get_error_message(self) -> str:
        return f"Password must be {self.max_length} characters or fewer."

    def validate(self, password: str, user=None) -> None:
        if len(password) > self.max_length:
            raise ValidationError(
                self.get_error_message(),
                code="password_too_long",
                params={"max_length": self.max_length},
            )

    def get_help_text(self) -> str:
        return f"Your password must be {self.max_length} characters or fewer."
