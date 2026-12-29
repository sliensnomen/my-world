"""延迟展开依据与来源记录；只记录分析上下文，不写正式世界。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ExpansionRecord:
    addresses: tuple
    trigger: str
    source: str
    history_ref: str
    rule_id: str
    rule_version: int
    domain_complete: bool
    reason: str

    def to_dict(self):
        return {"addresses": [a.to_dict() for a in self.addresses], "trigger": self.trigger,
                "source": self.source, "history_ref": self.history_ref, "rule_id": self.rule_id,
                "rule_version": self.rule_version, "domain_complete": self.domain_complete,
                "reason": self.reason}


class AuditTrail:
    def __init__(self, records=()):
        self._records = list(records)

    def add(self, record: ExpansionRecord):
        self._records.append(record)

    def records(self):
        return tuple(self._records)

    def copy(self):
        return AuditTrail(self._records)
