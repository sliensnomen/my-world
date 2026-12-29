"""历史与检查点身份；身份和逻辑内容指纹严格分离。"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from .errors import IdentityError


def _checked(value, kind: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 128 \
            or any(ch.isspace() or ord(ch) < 32 for ch in value):
        raise IdentityError(f"{kind}必须是 1–128 个非空白、非控制字符，得到 {value!r}")
    return value


@dataclass(frozen=True)
class HistoryId:
    value: str

    def __post_init__(self) -> None:
        _checked(self.value, "HistoryId ")

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class CheckpointId:
    value: str

    def __post_init__(self) -> None:
        _checked(self.value, "CheckpointId ")

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class AuditId:
    value: str

    def __post_init__(self) -> None:
        _checked(self.value, "AuditId ")

    def __str__(self) -> str:
        return self.value


def new_history_id() -> HistoryId:
    return HistoryId(uuid.uuid4().hex)


def new_checkpoint_id() -> CheckpointId:
    return CheckpointId(uuid.uuid4().hex)


def new_audit_id() -> AuditId:
    return AuditId(uuid.uuid4().hex)


def as_history_id(value) -> HistoryId:
    if isinstance(value, HistoryId):
        return value
    if isinstance(value, str):
        return HistoryId(value)
    raise IdentityError(f"HistoryId 不接受其他身份类型：{value!r}")


def as_checkpoint_id(value) -> CheckpointId:
    if isinstance(value, CheckpointId):
        return value
    if isinstance(value, str):
        return CheckpointId(value)
    raise IdentityError(f"CheckpointId 不接受其他身份类型：{value!r}")
