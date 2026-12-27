"""世界快照：自包含的规范化 JSON 文本 + 完整性哈希 + 格式版本。

**深层不可变靠「内容是字符串」保证**：`payload` 是文本，`state()` / `overrides()` /
`clock()` 每次调用都重新解析出**新对象**，调用方改不到快照内部——不靠外层不可赋值。

逻辑内容（`payload`）只含：基础状态载荷文本、覆盖层、变更历史、世界时钟、世界来源指纹。
运行身份、快照身份与创建时间**不进**内容指纹，所以「相同逻辑状态、不同身份」的指纹相同；
它们进完整性哈希，所以两份文档的完整性不同。

加载顺序：解析 → 格式版本 → 必填字段与类型 → 完整性 → 内容指纹 → 语义一致性（含基础状态
能否重建）。任何一步不过都明确拒绝，不静默降级、不重读世界目录。
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from simulation.world import WorldState

from .clock import ClockError, WorldClock
from .deltas import DeltaError, StateDelta
from .horizon import known_horizon
from .identity import (RuntimeId, SnapshotId, as_runtime_id, as_snapshot_id,
                       content_fingerprint)
from .serde import SnapshotError, canonical_json, state_from_text

SNAPSHOT_FORMAT_VERSION = 1
ORIGIN_KINDS = ("initial", "runtime", "snapshot")
PAYLOAD_KEYS = ("base_state", "changes", "clock", "overrides", "source_fingerprint")


def _replay(changes) -> dict:
    """按提交顺序重放变更历史，得到应有的覆盖层。"""
    out: dict = {}
    for delta in changes:
        key = (delta.axis, delta.subject)
        if delta.value is None:
            out.pop(key, None)
        else:
            out[key] = delta
    return out


def _check_overrides_match_history(overrides, changes) -> None:
    """当前覆盖层必须是变更历史的重放结果——正常运行路径产生不了别的组合。"""
    current: dict = {}
    for delta in overrides:
        key = (delta.axis, delta.subject)
        if key in current:
            raise SnapshotFormatError(f"覆盖层里同一属性出现两次：{key}")
        current[key] = delta
    if current != _replay(changes):
        raise SnapshotFormatError("覆盖层与变更历史不一致：当前覆盖层不是变更历史的重放结果")


def check_horizon_binding(declared, state):
    """声明的已知上界必须等于基础时间线的实际上界；返回实际上界。

    有序历史不得声明上界未知，无序历史不得凭空声明具体上界。文件加载与公开的内存恢复
    入口都走这一条。
    """
    actual = known_horizon(state)
    if canonical_json(declared) != canonical_json(actual):
        raise SnapshotFormatError(
            f"声明的已知上界 {declared!r} 与基础时间线的实际上界 {actual!r} 不符")
    return actual


class SnapshotFormatError(SnapshotError):
    """快照格式不兼容、字段缺失或类型错。"""


class SnapshotIntegrityError(SnapshotError):
    """快照完整性或内容指纹不符（被改动或已损坏）。"""


@dataclass(frozen=True)
class SnapshotOrigin:
    """来源关系：哪个运行实例、哪个父快照产生了它（内部是类型化身份）。"""

    kind: str
    runtime_id: RuntimeId | None = None
    parent_snapshot_id: SnapshotId | None = None

    def to_dict(self) -> dict:
        return {"kind": self.kind,
                "runtime_id": None if self.runtime_id is None else self.runtime_id.value,
                "parent_snapshot_id": (None if self.parent_snapshot_id is None
                                       else self.parent_snapshot_id.value)}

    @classmethod
    def from_dict(cls, data) -> "SnapshotOrigin":
        if not isinstance(data, dict):
            raise SnapshotFormatError("origin 必须是对象")
        for key in ("kind", "runtime_id", "parent_snapshot_id"):
            if key not in data:
                raise SnapshotFormatError(f"origin 缺字段 `{key}`")
        kind = data["kind"]
        if kind not in ORIGIN_KINDS:
            raise SnapshotFormatError(f"origin.kind 的取值非法：{kind!r}")
        for name in ("runtime_id", "parent_snapshot_id"):
            value = data[name]
            if value is not None and not isinstance(value, str):
                raise SnapshotFormatError(f"origin.{name} 必须是字符串或 null")
        runtime_id = None if data["runtime_id"] is None else as_runtime_id(data["runtime_id"])
        parent = (None if data["parent_snapshot_id"] is None
                  else as_snapshot_id(data["parent_snapshot_id"]))
        return cls(kind, runtime_id, parent)


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: SnapshotId
    format_version: int
    created_at: str
    origin: SnapshotOrigin
    source_fingerprint: str
    content_fingerprint: str
    integrity: str
    payload: str

    @classmethod
    def build(cls, *, snapshot_id, created_at: str, origin: SnapshotOrigin,
              source_fingerprint: str, base_state_text: str, clock: WorldClock,
              overrides, changes) -> "Snapshot":
        identity = as_snapshot_id(snapshot_id)
        overrides = tuple(overrides)
        changes = tuple(changes)
        # 直接构造的内存快照不能绕过文件加载时的语义校验
        for label, items in (("overrides", overrides), ("changes", changes)):
            for i, delta in enumerate(items):
                try:
                    delta.validate()
                except DeltaError as e:
                    raise SnapshotFormatError(f"{label}[{i}] 不合法：{e}") from e
        if content_fingerprint(base_state_text) != source_fingerprint:
            raise SnapshotFormatError("来源指纹与基础状态内容不符："
                                      "source_fingerprint 不是这份基础状态的指纹")
        _check_overrides_match_history(overrides, changes)
        payload_obj = {
            "base_state": base_state_text,
            "changes": [delta.to_dict() for delta in changes],
            "clock": clock.to_dict(),
            "overrides": [delta.to_dict() for delta in overrides],
            "source_fingerprint": source_fingerprint,
        }
        payload = canonical_json(payload_obj)
        body = {
            "snapshot_id": identity.value,
            "format_version": SNAPSHOT_FORMAT_VERSION,
            "created_at": created_at,
            "origin": origin.to_dict(),
            "source_fingerprint": source_fingerprint,
            "content_fingerprint": content_fingerprint(payload),
            "payload": payload_obj,
        }
        return cls(
            snapshot_id=identity,
            format_version=SNAPSHOT_FORMAT_VERSION,
            created_at=created_at,
            origin=origin,
            source_fingerprint=source_fingerprint,
            content_fingerprint=body["content_fingerprint"],
            integrity=content_fingerprint(canonical_json(body)),
            payload=payload,
        )

    # ---- 物化（每次都是新对象） ------------------------------------------

    def payload_dict(self) -> dict:
        return json.loads(self.payload)

    def base_state_text(self) -> str:
        return self.payload_dict()["base_state"]

    def state(self) -> WorldState:
        return state_from_text(self.base_state_text())

    def clock(self) -> WorldClock:
        try:
            return WorldClock.from_dict(self.payload_dict()["clock"])
        except (ClockError, KeyError, TypeError) as e:
            raise SnapshotFormatError(f"快照里的世界时钟不合法：{e}") from e

    def overrides(self) -> tuple[StateDelta, ...]:
        return self._deltas("overrides")

    def changes(self) -> tuple[StateDelta, ...]:
        return self._deltas("changes")

    def _deltas(self, key: str) -> tuple[StateDelta, ...]:
        items = self.payload_dict()[key]
        if not isinstance(items, list):
            raise SnapshotFormatError(f"payload.{key} 必须是列表")
        out = []
        for i, item in enumerate(items):
            try:
                out.append(StateDelta.from_dict(item))
            except DeltaError as e:
                raise SnapshotFormatError(f"payload.{key}[{i}] 不合法：{e}") from e
        return tuple(out)

    # ---- 文档 ------------------------------------------------------------

    def document(self) -> dict:
        return {
            "snapshot_id": self.snapshot_id.value,
            "format_version": self.format_version,
            "created_at": self.created_at,
            "origin": self.origin.to_dict(),
            "source_fingerprint": self.source_fingerprint,
            "content_fingerprint": self.content_fingerprint,
            "payload": self.payload_dict(),
            "integrity": self.integrity,
        }

    @classmethod
    def from_document(cls, document) -> "Snapshot":
        if not isinstance(document, dict):
            raise SnapshotFormatError(f"快照文档必须是对象，得到 {type(document).__name__}")
        version = document.get("format_version")
        if isinstance(version, bool) or not isinstance(version, int):
            raise SnapshotFormatError(f"快照缺 format_version 或类型错：{version!r}")
        if version != SNAPSHOT_FORMAT_VERSION:
            raise SnapshotFormatError(
                f"不支持的快照格式版本 {version}（本实现只认 {SNAPSHOT_FORMAT_VERSION}）")
        for key in ("snapshot_id", "created_at", "origin", "source_fingerprint",
                    "content_fingerprint", "payload", "integrity"):
            if key not in document:
                raise SnapshotFormatError(f"快照缺字段 `{key}`")
        for key in ("snapshot_id", "created_at", "source_fingerprint",
                    "content_fingerprint", "integrity"):
            if not isinstance(document[key], str):
                raise SnapshotFormatError(f"快照字段 `{key}` 必须是字符串")
        payload_obj = document["payload"]
        if not isinstance(payload_obj, dict):
            raise SnapshotFormatError("快照的 payload 必须是对象")
        for key in PAYLOAD_KEYS:
            if key not in payload_obj:
                raise SnapshotFormatError(f"payload 缺字段 `{key}`")
        if not isinstance(payload_obj["base_state"], str):
            raise SnapshotFormatError("payload.base_state 必须是字符串")
        origin = SnapshotOrigin.from_dict(document["origin"])

        # 完整性：先确认文档没被改动，再谈语义
        body = {key: value for key, value in document.items() if key != "integrity"}
        if content_fingerprint(canonical_json(body)) != document["integrity"]:
            raise SnapshotIntegrityError("快照完整性校验失败：文档被改动或已损坏")
        payload = canonical_json(payload_obj)
        if content_fingerprint(payload) != document["content_fingerprint"]:
            raise SnapshotIntegrityError("快照内容指纹与 payload 不符")

        snapshot = cls(
            snapshot_id=as_snapshot_id(document["snapshot_id"]),
            format_version=version,
            created_at=document["created_at"],
            origin=origin,
            source_fingerprint=document["source_fingerprint"],
            content_fingerprint=document["content_fingerprint"],
            integrity=document["integrity"],
            payload=payload,
        )
        # 语义一致性：坏数据在加载时就被拒绝，而不是等到取状态时
        if payload_obj["source_fingerprint"] != document["source_fingerprint"]:
            raise SnapshotFormatError("payload.source_fingerprint 与文档的 source_fingerprint 不一致")
        if content_fingerprint(payload_obj["base_state"]) != document["source_fingerprint"]:
            raise SnapshotFormatError("来源指纹与基础状态内容不符："
                                      "source_fingerprint 不是这份基础状态的指纹")
        snapshot.clock()
        overrides = snapshot.overrides()
        changes = snapshot.changes()
        _check_overrides_match_history(overrides, changes)
        try:
            state = state_from_text(payload_obj["base_state"])
        except SnapshotError as e:
            raise SnapshotFormatError(f"payload.base_state 不是合法的世界状态：{e}") from e
        check_horizon_binding(snapshot.clock().known_horizon, state)
        return snapshot
