"""执行快照：把「运行状态 + 正式事件账本」一起保存与恢复。

格式与 PR 02 快照**分开**（`kind = "canonlint.execution-snapshot"`）：PR 02 的裸快照不含
事件历史，直接交给这里的恢复入口会被**拒绝**——不伪造旧快照里不存在的事件历史。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timezone

from simulation.runtime.identity import content_fingerprint
from simulation.runtime.serde import SnapshotError, canonical_json
from simulation.runtime.snapshot import (Snapshot, SnapshotFormatError,
                                         SnapshotIntegrityError)
from simulation.runtime.runtime import create_runtime_from_snapshot

from .records import ExecutionRecord

EXECUTION_FORMAT_VERSION = 1
EXECUTION_KIND = "canonlint.execution-snapshot"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class ExecutionSnapshot:
    """执行快照：内嵌一份完整的 PR 02 快照，加上正式执行账本与状态版本。"""

    kind: str
    format_version: int
    created_at: str
    pr02_text: str
    ledger_text: str
    state_version: int
    integrity: str

    @classmethod
    def capture(cls, runtime, records, *, created_at: str | None = None) -> "ExecutionSnapshot":
        pr02 = runtime.snapshot()
        pr02_doc = pr02.document()
        # 内嵌快照身份用新身份避免与原实例的其它快照混淆也没关系：完整性覆盖整份内容
        pr02_text = canonical_json(pr02_doc)
        ledger_text = canonical_json([r.to_dict() for r in records])
        body = {
            "kind": EXECUTION_KIND,
            "format_version": EXECUTION_FORMAT_VERSION,
            "created_at": created_at or _now(),
            "pr02_document": json.loads(pr02_text),
            "ledger": json.loads(ledger_text),
            "state_version": runtime.state_version,
        }
        return cls(kind=EXECUTION_KIND, format_version=EXECUTION_FORMAT_VERSION,
                   created_at=body["created_at"], pr02_text=pr02_text,
                   ledger_text=ledger_text, state_version=runtime.state_version,
                   integrity=content_fingerprint(canonical_json(body)))

    def to_document(self) -> dict:
        return {
            "kind": self.kind, "format_version": self.format_version,
            "created_at": self.created_at, "pr02_document": json.loads(self.pr02_text),
            "ledger": json.loads(self.ledger_text), "state_version": self.state_version,
            "integrity": self.integrity,
        }

    def document(self) -> dict:
        return self.to_document()

    @classmethod
    def from_document(cls, document) -> "ExecutionSnapshot":
        if not isinstance(document, dict):
            raise SnapshotFormatError("执行快照必须是 JSON 对象（拒绝非执行快照格式）")
        if document.get("kind") != EXECUTION_KIND:
            raise SnapshotFormatError(
                "不是执行快照（缺执行快照标识）——PR 02 的普通快照不含事件历史，执行器拒绝加载，"
                "也不伪造空历史")
        version = document.get("format_version")
        if isinstance(version, bool) or not isinstance(version, int) \
                or version != EXECUTION_FORMAT_VERSION:
            raise SnapshotFormatError(f"不支持的执行快照版本：{version!r}")
        for key in ("created_at", "pr02_document", "ledger", "state_version", "integrity"):
            if key not in document:
                raise SnapshotFormatError(f"执行快照缺字段 `{key}`")
        if not isinstance(document["ledger"], list) or not isinstance(document["pr02_document"], dict):
            raise SnapshotFormatError("执行快照的 pr02_document 必须是对象，ledger 必须是列表")
        sv = document["state_version"]
        if isinstance(sv, bool) or not isinstance(sv, int) or sv < 0:
            raise SnapshotFormatError(f"state_version 必须是非负整数：{sv!r}")
        body = {key: value for key, value in document.items() if key != "integrity"}
        if content_fingerprint(canonical_json(body)) != document["integrity"]:
            raise SnapshotIntegrityError("执行快照完整性校验失败：文档被改动或已损坏")
        # 内嵌 PR 02 快照自带校验（含完整性）
        Snapshot.from_document(document["pr02_document"])
        return cls(kind=EXECUTION_KIND, format_version=version, created_at=document["created_at"],
                   pr02_text=canonical_json(document["pr02_document"]),
                   ledger_text=canonical_json(document["ledger"]),
                   state_version=sv, integrity=document["integrity"])

    def records(self) -> tuple[ExecutionRecord, ...]:
        data = json.loads(self.ledger_text)
        return tuple(ExecutionRecord.from_dict(item) for item in data)

    def pr02_snapshot(self) -> Snapshot:
        return Snapshot.from_document(json.loads(self.pr02_text))

    def restore(self, *, engine=None):
        """恢复运行实例：有效状态、账本顺序、世界时间、防重复身份一并恢复并核对历史一致性。"""
        from .executor import ExecutionEngine
        from simulation.runtime.runtime import create_runtime_from_snapshot as _restore_pr02

        pr02 = self.pr02_snapshot()
        records = self.records()
        runtime = _restore_pr02(pr02, state_version=self.state_version)
        verifier = engine if engine is not None else ExecutionEngine()
        verifier.verify_ledger(runtime, records=records)
        if engine is not None:
            engine.load_records(records)
        if self.state_version < len(records):
            raise SnapshotError("执行快照的 state_version 小于已提交事件数，历史不一致")
        return runtime


def save_execution_snapshot(snap: ExecutionSnapshot, path):
    """保存执行快照：复用 PR 02 的拒绝规则与排他创建（不覆盖、不写世界目录与 .git）。"""
    from simulation.runtime.store import save_snapshot
    return save_snapshot(snap, path)


def load_execution_snapshot(path, *, engine=None) -> ExecutionSnapshot:
    """加载执行快照：严格拒绝 PR 02 裸快照、损坏或不一致的历史。"""
    from simulation.runtime.store import SnapshotIOError
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as e:
        raise SnapshotIOError(f"读执行快照失败：{e}") from e
    try:
        document = json.loads(text)
    except json.JSONDecodeError as e:
        raise SnapshotFormatError(f"执行快照文件不是合法 JSON：{e}") from e
    snap = ExecutionSnapshot.from_document(document)
    snap.restore(engine=engine)  # 加载即核对历史与覆盖层一致，坏历史在加载时被拒绝
    return snap
