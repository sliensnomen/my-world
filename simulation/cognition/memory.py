"""单主体认知历史与记忆容器（`Mind`）：只存该主体的数据，绝不持有 Runtime 引用。

并发与原子性约定：`apply_batch` 先校验全部写入引用合法再一次性落盘；引擎在一批观察对多个
主体提交前，先对全部涉及主体做 `validate_batch`，全部通过才调用 `apply_batch`。
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .belief import BeliefClaim, EvidenceItem, check_time
from .observation import ObservationRecord


@dataclass(frozen=True)
class ReceiptRecord:
    """该主体已收到的一条消息回执（只含主体可见字段；delivery_id 仅供后台对账）。"""

    seq: int
    message_id: str
    delivery_id: str
    claimed_sender: str | None
    sent_time: float | int
    received_time: float | int | None
    claims: tuple[BeliefClaim, ...]
    text: str | None
    visible_origin: str

    def __post_init__(self) -> None:
        if isinstance(self.seq, bool) or not isinstance(self.seq, int) or self.seq < 1:
            raise ValueError("ReceiptRecord.seq 必须是正整数")
        for name in ("message_id", "delivery_id", "visible_origin"):
            v = getattr(self, name)
            if not isinstance(v, str) or not v:
                raise ValueError(f"ReceiptRecord.{name} 必须是非空字符串")
        if self.claimed_sender is not None and not self.claimed_sender:
            raise ValueError("ReceiptRecord.claimed_sender 必须非空或 None")
        check_time(self.sent_time, "ReceiptRecord.sent_time")
        check_time(self.received_time, "ReceiptRecord.received_time")
        if self.sent_time is None or self.received_time is None:
            raise ValueError("ReceiptRecord 的收发时间不能为空")
        object.__setattr__(self, "claims", tuple(self.claims))

    def to_dict(self) -> dict:
        return {
            "seq": self.seq, "message_id": self.message_id, "delivery_id": self.delivery_id,
            "claimed_sender": self.claimed_sender, "sent_time": self.sent_time,
            "received_time": self.received_time, "claims": [c.to_dict() for c in self.claims],
            "text": self.text, "visible_origin": self.visible_origin,
        }

    @classmethod
    def from_dict(cls, data) -> "ReceiptRecord":
        if not isinstance(data, dict):
            raise ValueError("ReceiptRecord 必须是对象")
        keys = ("seq", "message_id", "delivery_id", "claimed_sender", "sent_time",
                "received_time", "claims", "text", "visible_origin")
        for key in keys:
            if key not in data:
                raise ValueError(f"ReceiptRecord 缺字段 {key}")
        return cls(
            seq=data["seq"], message_id=data["message_id"], delivery_id=data["delivery_id"],
            claimed_sender=data["claimed_sender"], sent_time=data["sent_time"],
            received_time=data["received_time"],
            claims=tuple(BeliefClaim.from_dict(c) for c in data["claims"]),
            text=data["text"], visible_origin=data["visible_origin"],
        )


@dataclass(frozen=True)
class RevisionRecord:
    """一次明确信念修正（撤了哪些旧证据、立了哪些新证据、何时、为什么）。"""

    seq: int
    learned_time: float | int | None
    reason: str
    source_obs_seq: int
    retracted_ev_seqs: tuple[int, ...]
    added_ev_seqs: tuple[int, ...]
    rule_id: str
    rule_version: int

    def __post_init__(self) -> None:
        if isinstance(self.seq, bool) or not isinstance(self.seq, int) or self.seq < 1:
            raise ValueError("RevisionRecord.seq 必须是正整数")
        if not isinstance(self.reason, str):
            raise ValueError("RevisionRecord.reason 必须是字符串")
        if isinstance(self.source_obs_seq, bool) or not isinstance(self.source_obs_seq, int) \
                or self.source_obs_seq < 1:
            raise ValueError("RevisionRecord.source_obs_seq 必须是正整数")
        check_time(self.learned_time, "RevisionRecord.learned_time")
        if not isinstance(self.rule_id, str) or not self.rule_id:
            raise ValueError("RevisionRecord.rule_id 必须是非空字符串")
        if isinstance(self.rule_version, bool) or not isinstance(self.rule_version, int) \
                or self.rule_version < 1:
            raise ValueError("RevisionRecord.rule_version 必须是正整数")
        object.__setattr__(self, "retracted_ev_seqs", tuple(self.retracted_ev_seqs))
        object.__setattr__(self, "added_ev_seqs", tuple(self.added_ev_seqs))

    def to_dict(self) -> dict:
        return {
            "seq": self.seq, "learned_time": self.learned_time, "reason": self.reason,
            "source_obs_seq": self.source_obs_seq,
            "retracted_ev_seqs": list(self.retracted_ev_seqs),
            "added_ev_seqs": list(self.added_ev_seqs),
            "rule_id": self.rule_id, "rule_version": self.rule_version,
        }

    @classmethod
    def from_dict(cls, data) -> "RevisionRecord":
        if not isinstance(data, dict):
            raise ValueError("RevisionRecord 必须是对象")
        keys = ("seq", "learned_time", "reason", "source_obs_seq", "retracted_ev_seqs",
                "added_ev_seqs", "rule_id", "rule_version")
        for key in keys:
            if key not in data:
                raise ValueError(f"RevisionRecord 缺字段 {key}")
        return cls(
            seq=data["seq"], learned_time=data["learned_time"], reason=data["reason"],
            source_obs_seq=data["source_obs_seq"],
            retracted_ev_seqs=tuple(data["retracted_ev_seqs"]),
            added_ev_seqs=tuple(data["added_ev_seqs"]),
            rule_id=data["rule_id"], rule_version=data["rule_version"],
        )


class Mind:
    """一个主体的私有认知状态：观察、证据、修正、已收消息回执。"""

    def __init__(self, subject_id: str, runtime_key: str):
        if not isinstance(subject_id, str) or not subject_id:
            raise ValueError("subject_id 必须是非空字符串")
        self.subject_id = subject_id
        self.runtime_key = runtime_key
        self.observations: list[ObservationRecord] = []
        self.evidence: dict[int, EvidenceItem] = {}
        self.revisions: list[RevisionRecord] = []
        self.receipts: list[ReceiptRecord] = []
        self.referents: dict[str, tuple[str, ...]] = {}
        self._by_key: dict[tuple[str, str], list[int]] = {}
        self._obs_delivery_refs: set[str] = set()

    @property
    def local_version(self) -> int:
        """主体本地认知版本：只随本人观察与修正变化，与全局状态版本无关。"""
        return len(self.observations) + len(self.revisions)

    @property
    def perceived_time(self):
        times = [o.learned_time for o in self.observations if o.learned_time is not None]
        return max(times) if times else None

    def evidence_for(self, axis: str, subject: str) -> tuple[EvidenceItem, ...]:
        ids = self._by_key.get((axis, subject), ())
        return tuple(self.evidence[i] for i in ids)

    def validate_batch(self, *, observations, new_evidence, retractions, revisions,
                       receipts, referents) -> None:
        """提交前全量预校验（不修改任何状态）。"""
        obs_len = len(self.observations)
        for i, obs in enumerate(observations):
            if not isinstance(obs, ObservationRecord):
                raise ValueError("批次 observations 含非 ObservationRecord")
            if obs.seq != obs_len + i + 1 or obs.subject_id != self.subject_id:
                raise ValueError("观察序号不连续或主体不符")

        ev_next = len(self.evidence) + 1
        rev_next = len(self.revisions) + 1
        rcpt_next = len(self.receipts) + 1
        rev_ids = {r.seq for r in self.revisions}
        for ev in new_evidence:
            if not isinstance(ev, EvidenceItem) or ev.seq != ev_next:
                raise ValueError("新证据序号不连续")
            ev_next += 1
            if ev.source_obs_seq < 1 or ev.source_obs_seq > obs_len + len(observations):
                raise ValueError("新证据引用了不存在的观察")
        for rev in revisions:
            if not isinstance(rev, RevisionRecord) or rev.seq != rev_next:
                raise ValueError("修正记录序号不连续")
            rev_next += 1
            if rev.source_obs_seq < 1 or rev.source_obs_seq > obs_len + len(observations):
                raise ValueError("修正记录引用了不存在的观察")
            if set(rev.retracted_ev_seqs) & set(rev.added_ev_seqs):
                raise ValueError("同一修正里不能既撤又立同一证据")
            rev_ids.add(rev.seq)
        for ev_seq, rev_seq in retractions.items():
            if ev_seq not in self.evidence:
                raise ValueError(f"撤旧证据不存在：{ev_seq}")
            if self.evidence[ev_seq].retracted_by is not None:
                raise ValueError(f"证据已被撤旧：{ev_seq}")
            if rev_seq not in rev_ids:
                raise ValueError("撤旧指向不存在的修正记录")
        new_obs_refs = {o.propagation_ref for o in observations if o.propagation_ref is not None}
        for rcpt in receipts:
            if not isinstance(rcpt, ReceiptRecord) or rcpt.seq != rcpt_next:
                raise ValueError("回执序号不连续")
            rcpt_next += 1
            if rcpt.delivery_id not in self._obs_delivery_refs and rcpt.delivery_id not in new_obs_refs:
                raise ValueError("回执必须对应同批次或已有的本主体消息观察")
        for ref_id, axes in referents.items():
            if not isinstance(ref_id, str) or not ref_id:
                raise ValueError("局部指称 ID 必须非空")
            if not isinstance(axes, tuple):
                raise ValueError("局部指称属性声明必须是元组")

    def apply_batch(self, *, observations, new_evidence, retractions, revisions,
                    receipts, referents) -> None:
        self.validate_batch(
            observations=observations, new_evidence=new_evidence, retractions=retractions,
            revisions=revisions, receipts=receipts, referents=referents)
        self._write_batch(observations=observations, new_evidence=new_evidence,
                          retractions=retractions, revisions=revisions,
                          receipts=receipts, referents=referents)

    def _write_batch(self, *, observations, new_evidence, retractions, revisions,
                     receipts, referents) -> None:
        self.observations.extend(observations)
        for o in observations:
            if o.propagation_ref is not None:
                self._obs_delivery_refs.add(o.propagation_ref)
        for ev_seq, rev_seq in retractions.items():
            self.evidence[ev_seq] = replace(self.evidence[ev_seq], retracted_by=rev_seq)
        for ev in new_evidence:
            self.evidence[ev.seq] = ev
            key = (ev.axis, ev.subject)
            self._by_key.setdefault(key, []).append(ev.seq)
        self.revisions.extend(revisions)
        self.receipts.extend(receipts)
        for ref_id, axes in referents.items():
            merged = sorted(set(self.referents.get(ref_id, ())) | set(axes))
            self.referents[ref_id] = tuple(merged)

    def active_referents(self) -> dict[str, tuple[str, ...]]:
        return dict(self.referents)

    @classmethod
    def populate_verified(cls, subject_id: str, runtime_key: str, *, observations,
                          evidence_items, revisions, receipts) -> "Mind":
        """快照恢复用：重建一个全新 Mind 并核对其内部序号与引用闭合。"""
        mind = cls(subject_id, runtime_key)
        obs_list = list(observations)
        if [o.seq for o in obs_list] != list(range(1, len(obs_list) + 1)):
            raise ValueError(f"主体 {subject_id} 的观察序号不是连续 1..N")
        for o in obs_list:
            if o.subject_id != subject_id:
                raise ValueError("观察主体与 Mind 主体不一致")

        ev_list = sorted(evidence_items, key=lambda e: e.seq)
        if [e.seq for e in ev_list] != list(range(1, len(ev_list) + 1)):
            raise ValueError(f"主体 {subject_id} 的证据序号不是连续 1..N")
        ev_map = {e.seq: e for e in ev_list}
        obs_seqs = {o.seq for o in obs_list}
        for e in ev_list:
            if e.source_obs_seq not in obs_seqs:
                raise ValueError("证据引用了不存在的观察序号")

        rev_list = list(revisions)
        if [r.seq for r in rev_list] != list(range(1, len(rev_list) + 1)):
            raise ValueError("修正记录序号不是连续 1..N")
        rev_map = {r.seq: r for r in rev_list}
        for r in rev_list:
            if r.source_obs_seq not in obs_seqs:
                raise ValueError("修正记录引用了不存在的观察")
            for es in (*r.retracted_ev_seqs, *r.added_ev_seqs):
                if es not in ev_map:
                    raise ValueError("修正记录引用了不存在的证据")
            if len(set(r.retracted_ev_seqs)) != len(r.retracted_ev_seqs):
                raise ValueError("修正记录的撤旧证据列表含重复序号")
        for e in ev_list:
            if e.retracted_by is not None:
                if e.retracted_by not in rev_map:
                    raise ValueError("证据 retracted_by 指向不存在的修正记录")
                if e.seq not in rev_map[e.retracted_by].retracted_ev_seqs:
                    raise ValueError("证据撤旧标记与修正记录列表不一致")
            else:
                for r in rev_list:
                    if e.seq in r.retracted_ev_seqs:
                        raise ValueError("修正记录声明撤旧了某证据但证据未被标记")

        rcpt_list = list(receipts)
        if [r.seq for r in rcpt_list] != list(range(1, len(rcpt_list) + 1)):
            raise ValueError("回执序号不是连续 1..N")

        mind.observations = obs_list
        mind.evidence = ev_map
        mind.revisions = rev_list
        mind.receipts = rcpt_list
        mind._by_key = {}
        mind._obs_delivery_refs = {o.propagation_ref for o in obs_list if o.propagation_ref is not None}
        for e in ev_list:
            mind._by_key.setdefault((e.axis, e.subject), []).append(e.seq)
        refs: dict[str, set[str]] = {}
        for o in obs_list:
            for c in o.claims:
                refs.setdefault(c.subject, set()).add(c.axis)
        mind.referents = {k: tuple(sorted(v)) for k, v in refs.items()}
        return mind


__all__ = ["Mind", "RevisionRecord", "ReceiptRecord"]
