"""PR02–PR04 的分支运行适配：不可变前缀共享、写时复制与冻结旧引用。"""
from __future__ import annotations

from collections.abc import MutableMapping, MutableSequence
from dataclasses import dataclass
from types import MappingProxyType

from simulation.cognition.engine import CognitionEngine
from simulation.cognition.message import PendingQueue
from simulation.cognition.identity import new_session_id
from simulation.runtime.identity import content_fingerprint, new_runtime_id
from simulation.runtime.runtime import Runtime
from simulation.runtime.serde import canonical_json

from .errors import BranchFrozenError


def _value_digest(value) -> str:
    payload = value.to_dict() if hasattr(value, "to_dict") else value
    try:
        text = canonical_json(payload)
    except (TypeError, ValueError):
        text = repr(value)
    return content_fingerprint(text)


@dataclass(frozen=True)
class LNode:
    value: object
    prev: "LNode | None"
    length: int
    digest: str

    @classmethod
    def append(cls, prev: "LNode | None", value) -> "LNode":
        length = 0 if prev is None else prev.length
        previous = "" if prev is None else prev.digest
        return cls(value, prev, length + 1, content_fingerprint(previous + _value_digest(value)))


class ChainSequence(MutableSequence):
    """只替换尾引用的持久序列；旧节点及其前缀永不修改。"""

    def __init__(self, values=()):
        self._tail = None
        for value in values:
            self.append(value)

    @classmethod
    def from_tail(cls, tail: LNode | None) -> "ChainSequence":
        result = cls()
        result._tail = tail
        return result

    @property
    def tail_node(self) -> LNode | None:
        return self._tail

    @property
    def digest(self) -> str:
        return "" if self._tail is None else self._tail.digest

    def __len__(self):
        return 0 if self._tail is None else self._tail.length

    def __iter__(self):
        values = []
        node = self._tail
        while node is not None:
            values.append(node.value)
            node = node.prev
        yield from reversed(values)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return tuple(self)[index]
        values = tuple(self)
        return values[index]

    def _replace(self, values) -> None:
        self._tail = None
        for value in values:
            self.append(value)

    def __setitem__(self, index, value) -> None:
        values = list(self)
        values[index] = value
        self._replace(values)

    def __delitem__(self, index) -> None:
        values = list(self)
        del values[index]
        self._replace(values)

    def insert(self, index, value) -> None:
        values = list(self)
        values.insert(index, value)
        self._replace(values)

    def append(self, value) -> None:
        self._tail = LNode.append(self._tail, value)

    def __eq__(self, other):
        if isinstance(other, ChainSequence):
            return self.digest == other.digest and tuple(self) == tuple(other)
        return tuple(self) == other


@dataclass(frozen=True)
class MapNode:
    key: object
    value: object
    prev: "MapNode | None"
    deleted: bool = False


class OverlayMap(MutableMapping):
    """不可变底表加持久更新链；每个分支只持有自己的链头。"""

    def __init__(self, values=()):
        self._base = MappingProxyType(dict(values))
        self._head = None

    @classmethod
    def from_parts(cls, base, head) -> "OverlayMap":
        result = cls()
        result._base = base
        result._head = head
        return result

    @property
    def base(self):
        return self._base

    @property
    def head(self):
        return self._head

    def clone(self) -> "OverlayMap":
        return self.from_parts(self._base, self._head)

    def _find(self, key):
        node = self._head
        while node is not None:
            if node.key == key:
                return node
            node = node.prev
        return None

    def __getitem__(self, key):
        node = self._find(key)
        if node is not None:
            if node.deleted:
                raise KeyError(key)
            return node.value
        return self._base[key]

    def __setitem__(self, key, value) -> None:
        self._head = MapNode(key, value, self._head)

    def __delitem__(self, key) -> None:
        self[key]
        self._head = MapNode(key, None, self._head, True)

    def __iter__(self):
        result = dict(self._base)
        nodes = []
        node = self._head
        while node is not None:
            nodes.append(node)
            node = node.prev
        for node in reversed(nodes):
            if node.deleted:
                result.pop(node.key, None)
            else:
                result[node.key] = node.value
        return iter(result)

    def __len__(self):
        return sum(1 for _ in self)


def _overlay_from(source) -> OverlayMap:
    if isinstance(source, OverlayMap):
        return source.clone()
    return OverlayMap(source)


def _chain_from(source) -> ChainSequence:
    if isinstance(source, ChainSequence):
        return ChainSequence.from_tail(source.tail_node)
    return ChainSequence(source)


class ManagedRuntime(Runtime):
    """由历史管理器独占的 Runtime；冻结后所有公开写入口都拒绝。"""

    def __init__(self, *args, frozen=False, **kwargs):
        super().__init__(*args, **kwargs)
        self._history_frozen = bool(frozen)

    @classmethod
    def from_runtime(cls, source: Runtime, *, runtime_id=None, frozen=False) -> "ManagedRuntime":
        result = cls(
            runtime_id=new_runtime_id() if runtime_id is None else runtime_id,
            base=source._base, clock=source._clock,
            overrides={}, changes=(), origin=source._origin,
            state_version=source._state_version, frozen=frozen)
        result._overrides = _overlay_from(source._overrides)
        result._changes = _chain_from(source._changes)
        result._execution_ledger = _chain_from(source._execution_ledger)
        result._execution_index = _overlay_from(source._execution_index)
        return result

    def clone_for_branch(self, *, frozen=False) -> "ManagedRuntime":
        return self.from_runtime(self, frozen=frozen)

    def _ensure_mutable(self) -> None:
        if self._history_frozen:
            raise BranchFrozenError(f"历史运行实例 {self.runtime_id} 已冻结或归档")

    def lock_frozen(self) -> None:
        self._history_frozen = True

    def commit(self, delta) -> None:
        self._ensure_mutable()
        return super().commit(delta)

    def commit_all(self, deltas) -> None:
        self._ensure_mutable()
        return super().commit_all(deltas)

    def commit_execution(self, deltas, record, *, token) -> None:
        self._ensure_mutable()
        return super().commit_execution(deltas, record, token=token)

    def replay_executor_deltas(self, deltas, *, token) -> None:
        self._ensure_mutable()
        return super().replay_executor_deltas(deltas, token=token)

    def attach_execution_records(self, records, *, token=None) -> None:
        self._ensure_mutable()
        super().attach_execution_records(records, token=token)
        self._execution_ledger = _chain_from(self._execution_ledger)
        self._execution_index = _overlay_from(self._execution_index)

    def advance_clock(self, to):
        self._ensure_mutable()
        return super().advance_clock(to)


class ManagedCognitionEngine(CognitionEngine):
    """PR04 引擎的冻结守卫；具体认知语义完全沿用原实现。"""

    def __init__(self, *args, frozen=False, **kwargs):
        self._history_frozen = bool(frozen)
        self._checkpoint_digest_cache = None
        super().__init__(*args, **kwargs)

    def _ensure_mutable(self) -> None:
        if self._history_frozen:
            raise BranchFrozenError("历史认知实例已冻结或归档")

    def lock_frozen(self) -> None:
        self._history_frozen = True
        self._view_cache.clear()

    def _run_mutation(self, name, *args, **kwargs):
        self._ensure_mutable()
        try:
            return getattr(super(), name)(*args, **kwargs)
        finally:
            self._checkpoint_digest_cache = None

    def sync(self, *args, **kwargs):
        return self._run_mutation("sync", *args, **kwargs)

    def grant_initial(self, *args, **kwargs):
        return self._run_mutation("grant_initial", *args, **kwargs)

    def send_message(self, *args, **kwargs):
        return self._run_mutation("send_message", *args, **kwargs)

    def deliver_due(self, *args, **kwargs):
        return self._run_mutation("deliver_due", *args, **kwargs)

    def deliver_delivery(self, *args, **kwargs):
        return self._run_mutation("deliver_delivery", *args, **kwargs)

    def reschedule_delivery(self, *args, **kwargs):
        return self._run_mutation("reschedule_delivery", *args, **kwargs)

    def fail_delivery(self, *args, **kwargs):
        return self._run_mutation("fail_delivery", *args, **kwargs)

    def record_action_feedback(self, *args, **kwargs):
        return self._run_mutation("record_action_feedback", *args, **kwargs)

    def instantiate_subject(self, *args, **kwargs):
        return self._run_mutation("instantiate_subject", *args, **kwargs)


def clone_cognition(source: CognitionEngine, runtime: ManagedRuntime, *, frozen=False):
    """复制全部可变容器；冻结观察、证据和消息记录对象可安全共享。"""
    result = ManagedCognitionEngine(
        runtime, visibility_rules=tuple(source._rules.values()), policy=source._policy,
        feedback_rules=tuple(source._feedback_rules.values()), frozen=frozen,
        _known_hist_state={})
    from simulation.cognition.memory import Mind

    for subject_id, old in source._minds.items():
        mind = Mind(subject_id, old.runtime_key)
        mind.observations = list(old.observations)
        mind.evidence = dict(old.evidence)
        mind.revisions = list(old.revisions)
        mind.receipts = list(old.receipts)
        mind.referents = dict(old.referents)
        mind._by_key = {key: list(seqs) for key, seqs in old._by_key.items()}
        mind._obs_delivery_refs = set(old._obs_delivery_refs)
        result._minds[subject_id] = mind
    result._consumed_count = source._consumed_count
    result._consumed_event_ids = list(source._consumed_event_ids)
    result._consumed_event_set = set(source._consumed_event_set)
    result._hist_state = _overlay_from(source._hist_state)
    result._messages = dict(source._messages)
    result._deliveries = dict(source._deliveries)
    for delivery_id, seq in source._pending_queue.enqueue_seq_map().items():
        result._pending_queue.push(source._deliveries[delivery_id], enqueue_seq=seq)
    result._delivery_errors = list(source._delivery_errors)
    result._rule_changes = list(source._rule_changes)
    result._session_id = new_session_id()
    result._restoration_info = dict(source._restoration_info)
    return result
