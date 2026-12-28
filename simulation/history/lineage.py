"""历史谱系查询；共同过去由两侧分叉位置和实际前缀内容共同决定。"""
from __future__ import annotations

from dataclasses import dataclass, replace


def ancestors(manager, history_id) -> tuple[str, ...]:
    result = []
    seen = {str(history_id)}
    current = manager.get(history_id)
    while current.parent_history_id is not None and manager.parent_present(current.history_id):
        parent = current.parent_history_id
        if parent in seen:
            raise ValueError("历史谱系出现循环")
        result.append(parent)
        seen.add(parent)
        if parent not in manager._branches:
            break
        current = manager.get(parent)
    return tuple(result)


def children_of(manager, history_id) -> tuple[str, ...]:
    target = str(history_id)
    return tuple(key for key, branch in manager._branches.items()
                 if branch.parent_history_id == target and manager.parent_present(key))


def common_ancestor(manager, left, right):
    left_chain = (str(left), *ancestors(manager, left))
    right_set = {str(right), *ancestors(manager, right)}
    return next((item for item in left_chain if item in right_set), None)


def _first_fork_below(manager, ancestor, descendant):
    node = manager.get(descendant)
    seen = set()
    while str(node.history_id) != str(ancestor):
        if str(node.history_id) in seen or node.parent_history_id is None:
            return None
        seen.add(str(node.history_id))
        if node.parent_history_id == str(ancestor):
            return node.fork_checkpoint
        node = manager.get(node.parent_history_id)
    return None


def _record_doc(record):
    document = record.to_dict()
    document.pop("runtime_id", None)
    return document


def _lcp(left, right) -> int:
    limit = min(len(left), len(right))
    index = 0
    while index < limit and left[index] == right[index]:
        index += 1
    return index


def _prefix_bounds(manager, left, right):
    if str(left) == str(right):
        return None, ()
    ancestor = common_ancestor(manager, left, right)
    if ancestor is None:
        return None, ()
    left_branch = manager.get(left)
    right_branch = manager.get(right)
    left_checkpoint = None if str(left) == ancestor else _first_fork_below(manager, ancestor, left)
    right_checkpoint = None if str(right) == ancestor else _first_fork_below(manager, ancestor, right)
    records_a = left_branch.runtime.execution_records()
    records_b = right_branch.runtime.execution_records()
    bounds = [min(len(records_a), len(records_b))]
    if left_checkpoint is not None:
        bounds.append(left_checkpoint.fork_point.event_prefix_length)
    if right_checkpoint is not None:
        bounds.append(right_checkpoint.fork_point.event_prefix_length)
    limit = min(bounds)
    event_lcp = _lcp([_record_doc(r) for r in records_a[:limit]],
                     [_record_doc(r) for r in records_b[:limit]])
    changes_a = left_branch.runtime.changes()[:limit]
    changes_b = right_branch.runtime.changes()[:limit]
    change_lcp = _lcp([c.to_dict() for c in changes_a], [c.to_dict() for c in changes_b])
    length = min(event_lcp, change_lcp)
    candidates = [cp for cp in (left_checkpoint, right_checkpoint) if cp is not None]
    if not candidates:
        return None, ()
    chosen = min(candidates, key=lambda cp: (cp.fork_point.event_prefix_length,
                 cp.fork_point.event_prefix_digest, str(cp.checkpoint_id)))
    return chosen, length


@dataclass(frozen=True)
class CommonBoundary:
    checkpoint_id: str
    fork_point: object
    _source: object

    def validate(self) -> None:
        self._source.validate()


def divergence_checkpoint(manager, left, right):
    checkpoint, length = _prefix_bounds(manager, left, right)
    if checkpoint is None:
        return None
    return CommonBoundary(str(checkpoint.checkpoint_id),
                          replace(checkpoint.fork_point, event_prefix_length=length), checkpoint)


def common_prefix(manager, left, right) -> tuple:
    if str(left) == str(right):
        return manager.get(left).runtime.execution_records()
    checkpoint, length = _prefix_bounds(manager, left, right)
    if checkpoint is None:
        return ()
    checkpoint.validate()
    return manager.get(left).runtime.execution_records()[:length]
