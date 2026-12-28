"""历史谱系查询；共同过去始终取分叉时绑定的不可变检查点。"""
from __future__ import annotations

from .runtime_adapter import ChainSequence


def ancestors(manager, history_id) -> tuple[str, ...]:
    result = []
    seen = {str(history_id)}
    current = manager.get(history_id)
    while current.parent_history_id is not None:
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
                 if branch.parent_history_id == target)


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


def divergence_checkpoint(manager, left, right):
    if str(left) == str(right):
        return None
    ancestor = common_ancestor(manager, left, right)
    if ancestor is None:
        return None
    return _first_fork_below(manager, ancestor, left if str(left) != ancestor else right)


def common_prefix(manager, left, right) -> tuple:
    if str(left) == str(right):
        return manager.get(left).runtime.execution_records()
    checkpoint = divergence_checkpoint(manager, left, right)
    if checkpoint is None:
        return ()
    checkpoint.validate()
    return tuple(ChainSequence.from_tail(checkpoint.ledger_tail))
