"""精确分叉点与内存自包含检查点；共享不可变前缀，不共享可变容器。"""
from __future__ import annotations

import copy
from dataclasses import dataclass, replace

from simulation.cognition.memory import Mind
from simulation.runtime.clock import WorldClock
from simulation.runtime.identity import content_fingerprint, new_runtime_id
from simulation.runtime.runtime import RuntimeOrigin
from simulation.runtime.serde import canonical_json

from .errors import CheckpointMismatchError, RuleVersionError
from .identity import CheckpointId, as_history_id, new_checkpoint_id
from .runtime_adapter import (ChainSequence, ManagedCognitionEngine, ManagedRuntime,
                              OverlayMap, _chain_from, _overlay_from)


def _record_docs(records):
    return [record.to_dict() for record in records]


@dataclass(frozen=True)
class MindMaterial:
    subject_id: str
    runtime_key: str
    observations: tuple
    evidence_items: tuple
    revisions: tuple
    receipts: tuple
    referents: tuple
    by_key: tuple
    obs_delivery_refs: tuple

    @classmethod
    def capture(cls, mind: Mind) -> "MindMaterial":
        return cls(
            mind.subject_id, mind.runtime_key, tuple(mind.observations),
            tuple(mind.evidence[key] for key in sorted(mind.evidence)),
            tuple(mind.revisions), tuple(mind.receipts),
            tuple(sorted(mind.referents.items())),
            tuple((key, tuple(seqs)) for key, seqs in sorted(mind._by_key.items())),
            tuple(sorted(mind._obs_delivery_refs)))

    def content(self) -> dict:
        return {
            "subject_id": self.subject_id,
            "observations": _record_docs(self.observations),
            "evidence": _record_docs(self.evidence_items),
            "revisions": _record_docs(self.revisions), "receipts": _record_docs(self.receipts),
            "referents": [[key, list(value)] for key, value in self.referents],
            "by_key": [[list(key), list(value)] for key, value in self.by_key],
            "obs_delivery_refs": list(self.obs_delivery_refs),
        }

    def restore(self, runtime_key: str) -> Mind:
        mind = Mind(self.subject_id, runtime_key)
        mind.observations = list(self.observations)
        mind.evidence = {item.seq: item for item in self.evidence_items}
        mind.revisions = list(self.revisions)
        mind.receipts = list(self.receipts)
        mind.referents = dict(self.referents)
        mind._by_key = {key: list(seqs) for key, seqs in self.by_key}
        mind._obs_delivery_refs = set(self.obs_delivery_refs)
        return mind


@dataclass(frozen=True)
class CognitionMaterial:
    minds: tuple[MindMaterial, ...]
    consumed_count: int
    consumed_event_ids: tuple[str, ...]
    hist_state_base: object
    hist_state_head: object
    messages: tuple
    deliveries: tuple
    pending_order: tuple[tuple[str, int], ...]
    delivery_errors: tuple
    rule_changes: tuple
    restoration_info_text: str
    cached_digest: str | None = None

    @classmethod
    def capture(cls, engine) -> "CognitionMaterial":
        hist_state = _overlay_from(engine._hist_state)
        return cls(
            minds=tuple(MindMaterial.capture(engine._minds[key]) for key in sorted(engine._minds)),
            consumed_count=engine._consumed_count,
            consumed_event_ids=tuple(engine._consumed_event_ids),
            hist_state_base=hist_state.base, hist_state_head=hist_state.head,
            messages=tuple(engine._messages[key] for key in sorted(engine._messages)),
            deliveries=tuple(engine._deliveries[key] for key in sorted(engine._deliveries)),
            pending_order=tuple(sorted(engine._pending_queue.enqueue_seq_map().items())),
            delivery_errors=tuple(engine._delivery_errors),
            rule_changes=tuple(engine._rule_changes),
            restoration_info_text=canonical_json(engine._restoration_info))

    def content(self) -> dict:
        return {
            "minds": [mind.content() for mind in self.minds],
            "consumed_count": self.consumed_count,
            "consumed_event_ids": list(self.consumed_event_ids),
            "hist_state": [[list(key), value] for key, value in sorted(
                OverlayMap.from_parts(self.hist_state_base, self.hist_state_head).items())],
            "messages": _record_docs(self.messages), "deliveries": _record_docs(self.deliveries),
            "pending_order": [list(item) for item in self.pending_order],
            "delivery_errors": [list(item) for item in self.delivery_errors],
            "rule_changes": [list(item) for item in self.rule_changes],
        }

    def digest(self) -> str:
        if self.cached_digest is None:
            return content_fingerprint(canonical_json(self.content()))
        return self.cached_digest

    def restore(self, engine: ManagedCognitionEngine) -> None:
        engine._minds = {material.subject_id: material.restore(str(engine.runtime.runtime_id))
                         for material in self.minds}
        engine._consumed_count = self.consumed_count
        engine._consumed_event_ids = list(self.consumed_event_ids)
        engine._consumed_event_set = set(self.consumed_event_ids)
        engine._hist_state = OverlayMap.from_parts(self.hist_state_base, self.hist_state_head)
        engine._messages = {message.message_id: message for message in self.messages}
        engine._deliveries = {delivery.delivery_id: delivery for delivery in self.deliveries}
        for delivery_id, seq in self.pending_order:
            engine._pending_queue.push(engine._deliveries[delivery_id], enqueue_seq=seq)
        engine._delivery_errors = list(self.delivery_errors)
        engine._rule_changes = list(self.rule_changes)
        engine._restoration_info = copy.deepcopy(__import__("json").loads(self.restoration_info_text))


@dataclass(frozen=True)
class ForkPoint:
    source_history_id: str
    event_prefix_length: int
    change_prefix_length: int
    state_version: int
    clock_now: float | int | None
    clock_anchor: str
    cognition_consumed_count: int
    pending_delivery_count: int
    pending_order_digest: str
    event_prefix_digest: str
    change_prefix_digest: str
    checkpoint_content_digest: str
    checkpoint_position: int = 0

    def content(self) -> dict:
        return {
            "source_history_id": self.source_history_id,
            "event_prefix_length": self.event_prefix_length,
            "change_prefix_length": self.change_prefix_length,
            "state_version": self.state_version, "clock_now": self.clock_now,
            "clock_anchor": self.clock_anchor,
            "cognition_consumed_count": self.cognition_consumed_count,
            "pending_delivery_count": self.pending_delivery_count,
            "pending_order_digest": self.pending_order_digest,
            "event_prefix_digest": self.event_prefix_digest,
            "change_prefix_digest": self.change_prefix_digest,
            "checkpoint_position": self.checkpoint_position,
        }

    def to_dict(self) -> dict:
        return {**self.content(), "checkpoint_content_digest": self.checkpoint_content_digest}

    @classmethod
    def from_dict(cls, data) -> "ForkPoint":
        if not isinstance(data, dict):
            raise CheckpointMismatchError("ForkPoint 必须是对象")
        try:
            point = cls(source_history_id=as_history_id(data["source_history_id"]).value,
                event_prefix_length=data["event_prefix_length"],
                change_prefix_length=data["change_prefix_length"],
                state_version=data["state_version"], clock_now=data["clock_now"],
                clock_anchor=data["clock_anchor"],
                cognition_consumed_count=data["cognition_consumed_count"],
                pending_delivery_count=data["pending_delivery_count"],
                pending_order_digest=data["pending_order_digest"],
                event_prefix_digest=data["event_prefix_digest"],
                change_prefix_digest=data["change_prefix_digest"],
                checkpoint_content_digest=data["checkpoint_content_digest"],
                checkpoint_position=data.get("checkpoint_position", 0))
        except Exception as e:
            raise CheckpointMismatchError(f"ForkPoint 字段缺失或非法：{e}") from e
        for field in ("event_prefix_length", "change_prefix_length", "state_version",
                      "cognition_consumed_count", "pending_delivery_count", "checkpoint_position"):
            value = getattr(point, field)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise CheckpointMismatchError(f"ForkPoint.{field} 必须是非负整数")
        return point


@dataclass(frozen=True)
class Checkpoint:
    checkpoint_id: CheckpointId
    fork_point: ForkPoint
    base: object
    clock: WorldClock
    ledger_tail: object
    changes_tail: object
    overrides_base: object
    overrides_head: object
    execution_index_base: object
    execution_index_head: object
    cognition: CognitionMaterial
    execution_rules: tuple
    visibility_rules: tuple
    feedback_rules: tuple
    policy: object
    required_rule_versions: dict

    @classmethod
    def capture(cls, history_id, runtime: ManagedRuntime, cognition: ManagedCognitionEngine,
                *, execution_rules=(), checkpoint_id=None, checkpoint_position=0,
                required_rule_versions=None) -> "Checkpoint":
        history_id = as_history_id(history_id).value
        ledger = _chain_from(runtime._execution_ledger)
        changes = _chain_from(runtime._changes)
        overrides = _overlay_from(runtime._overrides)
        execution_index = _overlay_from(runtime._execution_index)
        material = CognitionMaterial.capture(cognition)
        cached_digest = getattr(cognition, "_checkpoint_digest_cache", None)
        if cached_digest is None:
            cached_digest = material.digest()
        material = replace(material, cached_digest=cached_digest)
        if isinstance(cognition, ManagedCognitionEngine):
            cognition._checkpoint_digest_cache = cached_digest
        pending_digest = content_fingerprint(canonical_json(
            [list(item) for item in material.pending_order]))
        point = ForkPoint(
            source_history_id=history_id,
            event_prefix_length=len(ledger), change_prefix_length=len(changes),
            state_version=runtime.state_version, clock_now=runtime.clock().now,
            clock_anchor=runtime.clock().anchor,
            cognition_consumed_count=cognition.consumed_count,
            pending_delivery_count=len(material.pending_order),
            pending_order_digest=pending_digest, event_prefix_digest=ledger.digest,
            change_prefix_digest=changes.digest, checkpoint_content_digest="",
            checkpoint_position=checkpoint_position)
        result = cls(
            checkpoint_id=new_checkpoint_id() if checkpoint_id is None else checkpoint_id,
            fork_point=point, base=runtime._base, clock=runtime.clock(),
            ledger_tail=ledger.tail_node, changes_tail=changes.tail_node,
            overrides_base=overrides.base, overrides_head=overrides.head,
            execution_index_base=execution_index.base, execution_index_head=execution_index.head,
            cognition=material, execution_rules=tuple(execution_rules),
            visibility_rules=tuple(cognition._rules.values()),
            feedback_rules=tuple(cognition._feedback_rules.values()), policy=cognition.policy,
            required_rule_versions={})
        required = copy.deepcopy(required_rule_versions) if required_rule_versions is not None else {
            "execution": [[rule.rule_id, rule.version] for rule in sorted(execution_rules, key=lambda r: r.rule_id)],
            "visibility": [[rule.rule_id, rule.version] for rule in sorted(cognition._rules.values(), key=lambda r: r.rule_id)],
            "feedback": [[rule.rule_id, rule.version] for rule in sorted(cognition._feedback_rules.values(), key=lambda r: r.rule_id)],
            "policy": cognition.policy.to_dict(),
        }
        result = replace(result, required_rule_versions=required)
        digest = result._compute_digest()
        return replace(result, fork_point=replace(point, checkpoint_content_digest=digest))

    def _compute_digest(self) -> str:
        overlay_doc = [[list(key), value.to_dict()] for key, value in sorted(
            OverlayMap.from_parts(self.overrides_base, self.overrides_head).items())]
        index_doc = sorted(OverlayMap.from_parts(
            self.execution_index_base, self.execution_index_head).keys())
        payload = {
            "fork_point": self.fork_point.content(), "base_fingerprint": self.base.source_fingerprint,
            "overrides": overlay_doc, "execution_index": index_doc,
            "cognition_digest": self.cognition.digest(),
            "required_rule_versions": self.required_rule_versions,
        }
        return content_fingerprint(canonical_json(payload))

    def validate(self) -> None:
        if self._compute_digest() != self.fork_point.checkpoint_content_digest:
            raise CheckpointMismatchError(f"检查点 {self.checkpoint_id} 的内容与分叉点摘要不符")

    def restore(self, *, frozen=False, execution_rules=None, visibility_rules=None,
                feedback_rules=None, policy=None):
        self.validate()
        point = self.fork_point
        chosen_execution = self.execution_rules if execution_rules is None else tuple(execution_rules)
        chosen_visibility = self.visibility_rules if visibility_rules is None else tuple(visibility_rules)
        chosen_feedback = self.feedback_rules if feedback_rules is None else tuple(feedback_rules)
        chosen_policy = self.policy if policy is None else policy
        required = self.required_rule_versions
        if (sorted([[rule.rule_id, rule.version] for rule in chosen_execution]) != sorted(required["execution"]) or
                sorted([[rule.rule_id, rule.version] for rule in chosen_visibility]) != sorted(required["visibility"]) or
                sorted([[rule.rule_id, rule.version] for rule in chosen_feedback]) != sorted(required["feedback"]) or
                chosen_policy.to_dict() != required["policy"]):
            raise RuleVersionError("检查点直接恢复必须满足原始规则需求；请提供补齐后的规则")
        runtime = ManagedRuntime(
            runtime_id=new_runtime_id(), base=self.base, clock=self.clock,
            overrides={}, changes=(), origin=RuntimeOrigin("snapshot"),
            state_version=point.state_version, frozen=frozen)
        runtime._execution_ledger = ChainSequence.from_tail(self.ledger_tail)
        runtime._changes = ChainSequence.from_tail(self.changes_tail)
        runtime._overrides = OverlayMap.from_parts(self.overrides_base, self.overrides_head)
        runtime._execution_index = OverlayMap.from_parts(
            self.execution_index_base, self.execution_index_head)
        cognition = ManagedCognitionEngine(
            runtime, visibility_rules=chosen_visibility, policy=chosen_policy,
            feedback_rules=chosen_feedback, frozen=frozen,
            _known_hist_state={})
        self.cognition.restore(cognition)
        return runtime, cognition


def _retraction_valid(mind, item) -> bool:
    if item.retracted_by is None:
        return False
    for revision in mind.revisions:
        if revision.seq == item.retracted_by:
            return item.seq in revision.retracted_ev_seqs
    return False


def cognition_prefix_matches(cognition, material) -> bool:
    """目标认知是否包含材料时刻的完整认知前缀；允许其后的合法修正。"""
    from dataclasses import replace as _replace

    if cognition.consumed_count < material.consumed_count:
        return False
    if tuple(cognition.consumed_event_ids[:material.consumed_count]) != material.consumed_event_ids:
        return False
    for expected in material.minds:
        mind = cognition._minds.get(expected.subject_id)
        if mind is None:
            return False
        if (len(mind.observations) < len(expected.observations) or
                len(mind.revisions) < len(expected.revisions) or
                len(mind.receipts) < len(expected.receipts)):
            return False
        if (tuple(mind.observations[:len(expected.observations)]) != expected.observations or
                tuple(mind.revisions[:len(expected.revisions)]) != expected.revisions or
                tuple(mind.receipts[:len(expected.receipts)]) != expected.receipts):
            return False
        for item in expected.evidence_items:
            current = mind.evidence.get(item.seq)
            if current is None:
                return False
            if item.retracted_by is not None:
                if current != item:
                    return False
            elif _replace(current, retracted_by=None) != item:
                return False
            if current.retracted_by is not None and not _retraction_valid(mind, current):
                return False
    return True


def deliveries_descend(cognition, material) -> bool:
    """消息与投递是否从材料状态正常发展；新消息和后续投递/改期/失败允许。"""
    current_messages = {message.message_id: message for message in cognition.messages()}
    current_deliveries = {delivery.delivery_id: delivery for delivery in cognition.deliveries()}
    for message in material.messages:
        if current_messages.get(message.message_id) != message:
            return False
    pending_seqs = dict(material.pending_order)
    for expected in material.deliveries:
        current = current_deliveries.get(expected.delivery_id)
        if current is None or current.message_id != expected.message_id or current.receiver != expected.receiver:
            return False
        if expected.status != "pending":
            if current != expected:
                return False
            continue
        if current.status == "pending":
            if cognition._pending_queue.enqueue_seq_map().get(current.delivery_id) != pending_seqs.get(expected.delivery_id):
                return False
        elif current.status not in ("delivered", "failed"):
            return False
    return True
