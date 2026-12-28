"""模拟器管理审计；与世界内事件、主体观察和信念完全分离。"""
from __future__ import annotations

from dataclasses import dataclass

from simulation.runtime.serde import canonical_json

from .identity import new_audit_id


@dataclass(frozen=True)
class AuditRecord:
    audit_id: str
    sequence: int
    operation: str
    history_id: str | None
    origin: str
    reason: str
    details_text: str

    @property
    def details(self) -> dict:
        import json
        return json.loads(self.details_text)

    def to_dict(self) -> dict:
        return {
            "audit_id": self.audit_id, "sequence": self.sequence,
            "operation": self.operation, "history_id": self.history_id,
            "origin": self.origin, "reason": self.reason, "details": self.details,
        }

    @classmethod
    def from_dict(cls, data) -> "AuditRecord":
        return cls(
            audit_id=data["audit_id"], sequence=data["sequence"], operation=data["operation"],
            history_id=data["history_id"], origin=data["origin"], reason=data["reason"],
            details_text=canonical_json(data["details"]))


class AuditLog:
    def __init__(self, records=()):
        self._records = list(records)

    def record(self, operation: str, history_id=None, *, reason="", details=None) -> AuditRecord:
        record = AuditRecord(
            audit_id=str(new_audit_id()), sequence=len(self._records) + 1,
            operation=operation, history_id=None if history_id is None else str(history_id),
            origin="simulator-management", reason=reason,
            details_text=canonical_json(details or {}))
        self._records.append(record)
        return record

    def records(self) -> tuple[AuditRecord, ...]:
        return tuple(self._records)

    def to_list(self) -> list[dict]:
        return [record.to_dict() for record in self._records]

    @classmethod
    def from_list(cls, documents) -> "AuditLog":
        records = [AuditRecord.from_dict(document) for document in documents]
        if [record.sequence for record in records] != list(range(1, len(records) + 1)):
            raise ValueError("管理审计序号不连续")
        if len({record.audit_id for record in records}) != len(records):
            raise ValueError("管理审计 ID 重复")
        return cls(records)
