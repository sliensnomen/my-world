"""三种身份：运行身份、快照身份、逻辑内容指纹。

运行身份与快照身份是各自的类型，不能互相赋值；逻辑内容指纹是 sha256 十六进制，
**不含**身份与创建时间——所以「相同逻辑状态、不同运行身份」的指纹相同。
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass


@dataclass(frozen=True)
class RuntimeId:
    """一次运行实例的身份。"""

    value: str

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class SnapshotId:
    """一个快照的身份。"""

    value: str

    def __str__(self) -> str:
        return self.value


def new_runtime_id() -> RuntimeId:
    return RuntimeId(uuid.uuid4().hex)


def new_snapshot_id() -> SnapshotId:
    return SnapshotId(uuid.uuid4().hex)


def content_fingerprint(canonical_text: str) -> str:
    """对规范化文本取 sha256。逻辑内容指纹只由内容决定。"""
    return hashlib.sha256(canonical_text.encode("utf-8")).hexdigest()
