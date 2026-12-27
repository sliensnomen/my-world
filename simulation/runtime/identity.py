"""三种身份：运行身份、快照身份、逻辑内容指纹。

运行身份与快照身份是各自的类型，不能互相赋值；逻辑内容指纹是 sha256 十六进制，
**不含**身份与创建时间——所以「相同逻辑状态、不同运行身份」的指纹相同。
两种身份都拒绝空值与错误类型（`IdentityError`）。
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass


class IdentityError(ValueError):
    """身份类型混用或非法。"""


@dataclass(frozen=True)
class RuntimeId:
    """一次运行实例的身份。"""

    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not self.value:
            raise IdentityError(f"运行身份必须是非空字符串，得到 {self.value!r}")

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class SnapshotId:
    """一个快照的身份。"""

    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not self.value:
            raise IdentityError(f"快照身份必须是非空字符串，得到 {self.value!r}")

    def __str__(self) -> str:
        return self.value


def new_runtime_id() -> RuntimeId:
    return RuntimeId(uuid.uuid4().hex)


def new_snapshot_id() -> SnapshotId:
    return SnapshotId(uuid.uuid4().hex)


def as_runtime_id(value) -> RuntimeId:
    """运行身份：接受 `RuntimeId` 或非空字符串；**拒绝快照身份**。"""
    if isinstance(value, RuntimeId):
        return value
    if isinstance(value, SnapshotId):
        raise IdentityError(f"这是快照身份，不能当运行身份用：{value!r}")
    if isinstance(value, str) and value:
        return RuntimeId(value)
    raise IdentityError(f"运行身份必须是 RuntimeId 或非空字符串，得到 {value!r}")


def as_snapshot_id(value) -> SnapshotId:
    """快照身份：接受 `SnapshotId` 或非空字符串；**拒绝运行身份**。"""
    if isinstance(value, SnapshotId):
        return value
    if isinstance(value, RuntimeId):
        raise IdentityError(f"这是运行身份，不能当快照身份用：{value!r}")
    if isinstance(value, str) and value:
        return SnapshotId(value)
    raise IdentityError(f"快照身份必须是 SnapshotId 或非空字符串，得到 {value!r}")


def content_fingerprint(canonical_text: str) -> str:
    """对规范化文本取 sha256。逻辑内容指纹只由内容决定。"""
    return hashlib.sha256(canonical_text.encode("utf-8")).hexdigest()
