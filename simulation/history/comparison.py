"""历史内容指纹与多维差异；状态相同不代表身份或未来行为相同。"""
from __future__ import annotations

import json
from dataclasses import dataclass

from simulation.execution.effective import EffectiveWorld
from simulation.runtime.identity import content_fingerprint
from simulation.runtime.serde import canonical_json

from .lineage import common_prefix


def objective_state_fingerprint(runtime) -> str:
    payload = {
        "source": runtime.source_fingerprint,
        "overrides": [[list(key), delta.value] for key, delta in sorted(runtime._overrides.items())],
    }
    return content_fingerprint(canonical_json(payload))


def cognition_fingerprint(cognition) -> str:
    views = {sid: json.loads(cognition.view_for(sid).to_json())
             for sid in cognition.created_subjects()}
    payload = {
        "views": views,
        "messages": [message.to_dict() for message in cognition.messages()],
        "deliveries": [delivery.to_dict() for delivery in cognition.deliveries()],
        "pending_order": [[key, value] for key, value in sorted(
            cognition._pending_queue.enqueue_seq_map().items())],
    }
    return content_fingerprint(canonical_json(payload))


def history_content_fingerprint(runtime, cognition) -> str:
    ledger = runtime._execution_ledger
    changes = runtime._changes
    payload = {
        "events": ledger.digest if hasattr(ledger, "digest") else canonical_json(
            [record.to_dict() for record in ledger]),
        "changes": changes.digest if hasattr(changes, "digest") else canonical_json(
            [change.to_dict() for change in changes]),
        "clock": runtime.clock().to_dict(), "state_version": runtime.state_version,
        "cognition": cognition_fingerprint(cognition),
        "consumed_event_ids": list(cognition.consumed_event_ids),
    }
    return content_fingerprint(canonical_json(payload))


def _normalized_event(record):
    document = record.to_dict()
    document.pop("runtime_id", None)
    return document


def event_chain_fingerprint(records) -> str:
    return content_fingerprint(canonical_json([_normalized_event(record) for record in records]))


def _effective_values(runtime):
    world = EffectiveWorld(runtime)
    keys = set(runtime.state().attributes) | set(runtime._overrides)
    return {key: world.effective(*key).value for key in keys}


@dataclass(frozen=True)
class HistoryDiff:
    time: dict
    objective: tuple
    events: dict
    beliefs: tuple
    observations: tuple
    messages: dict
    rules_and_origin: dict
    identities_equal: bool
    objective_state_equal: bool
    cognition_equal: bool
    event_history_equal: bool
    causal_origin_equal: bool
    future_behavior_equivalence: str = "not-proven"


def compare_histories(manager, left, right) -> HistoryDiff:
    a = manager.get(left)
    b = manager.get(right)
    values_a = _effective_values(a.runtime)
    values_b = _effective_values(b.runtime)
    objective = tuple(
        {"axis": key[0], "subject": key[1], "left": values_a.get(key), "right": values_b.get(key)}
        for key in sorted(set(values_a) | set(values_b)) if values_a.get(key) != values_b.get(key))
    prefix = common_prefix(manager, left, right)
    prefix_ids = tuple(str(record.event_id) for record in prefix)
    ids_a = tuple(str(record.event_id) for record in a.runtime.execution_records())
    ids_b = tuple(str(record.event_id) for record in b.runtime.execution_records())
    subjects = sorted(set(a.cognition.created_subjects()) | set(b.cognition.created_subjects()))
    beliefs = []
    observations = []
    for sid in subjects:
        view_a = json.loads(a.cognition.view_for(sid).to_json())
        view_b = json.loads(b.cognition.view_for(sid).to_json())
        if view_a["beliefs"] != view_b["beliefs"]:
            beliefs.append((sid, view_a["beliefs"], view_b["beliefs"]))
        if view_a["observations"] != view_b["observations"]:
            observations.append((sid, view_a["observations"], view_b["observations"]))
    return HistoryDiff(
        time={"left": a.runtime.clock().to_dict(), "right": b.runtime.clock().to_dict()},
        objective=objective,
        events={"common_prefix": prefix_ids, "left_only": ids_a[len(prefix):],
                "right_only": ids_b[len(prefix):]},
        beliefs=tuple(beliefs), observations=tuple(observations),
        messages={"left": [d.to_dict() for d in a.cognition.deliveries()],
                  "right": [d.to_dict() for d in b.cognition.deliveries()]},
        rules_and_origin={"left": {"rules": a.rule_versions, "origin": a.origin,
                                   "parent": a.parent_history_id},
                          "right": {"rules": b.rule_versions, "origin": b.origin,
                                    "parent": b.parent_history_id}},
        identities_equal=a.history_id == b.history_id,
        objective_state_equal=objective_state_fingerprint(a.runtime) == objective_state_fingerprint(b.runtime),
        cognition_equal=cognition_fingerprint(a.cognition) == cognition_fingerprint(b.cognition),
        event_history_equal=(event_chain_fingerprint(a.runtime.execution_records()) ==
                             event_chain_fingerprint(b.runtime.execution_records())),
        causal_origin_equal=(a.origin, a.parent_history_id, a.fork_checkpoint_id) ==
                            (b.origin, b.parent_history_id, b.fork_checkpoint_id))
