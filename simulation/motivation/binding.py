"""世界前缀与分支实例绑定摘要（只读后台辅助）：供账本盖章与配套检查点核验使用，不修改 PR05 状态。"""
from __future__ import annotations

from simulation.history.checkpoint import CognitionMaterial

from .util import digest

_VOLATILE_COGNITION_KEYS = frozenset({"history_ref", "runtime_id", "runtime_key"})


def _strip_volatile(value):
    if isinstance(value, dict):
        return {k: _strip_volatile(v) for k, v in value.items() if k not in _VOLATILE_COGNITION_KEYS}
    if isinstance(value, (list, tuple)):
        return [_strip_volatile(v) for v in value]
    return value


def _cognition_content_digest(material: CognitionMaterial) -> str:
    return digest(_strip_volatile(material.content()))


def _world_core_from_fields(*, event_prefix_length, event_prefix_digest, change_prefix_length,
                           change_prefix_digest, clock_now, clock_anchor, state_version, cognition_digest) -> dict:
    return {
        "event_prefix_length": event_prefix_length, "event_prefix_digest": event_prefix_digest,
        "change_prefix_length": change_prefix_length, "change_prefix_digest": change_prefix_digest,
        "clock_now": clock_now, "clock_anchor": clock_anchor,
        "state_version": state_version, "cognition_digest": cognition_digest,
    }


def branch_world_state_digest(branch) -> str:
    """分支当前世界+认知前缀的纯内容摘要；事件前缀、时钟、覆盖层或信念/消息内容变化都会改变它。"""
    rt = branch.runtime
    led = rt._execution_ledger
    ch = rt._changes
    return digest(_world_core_from_fields(
        event_prefix_length=len(led), event_prefix_digest=led.digest,
        change_prefix_length=len(ch), change_prefix_digest=ch.digest,
        clock_now=rt.clock().now, clock_anchor=rt.clock().anchor,
        state_version=rt.state_version,
        cognition_digest=_cognition_content_digest(CognitionMaterial.capture(branch.cognition))))


def checkpoint_world_state_digest(cp) -> str:
    """PR05 检查点保存时刻的世界+认知内容摘要，与同时刻 `branch_world_state_digest` 同口径相等且跨实例可复现。"""
    fp = cp.fork_point
    return digest(_world_core_from_fields(
        event_prefix_length=fp.event_prefix_length, event_prefix_digest=fp.event_prefix_digest,
        change_prefix_length=fp.change_prefix_length, change_prefix_digest=fp.change_prefix_digest,
        clock_now=fp.clock_now, clock_anchor=fp.clock_anchor,
        state_version=fp.state_version, cognition_digest=_cognition_content_digest(cp.cognition)))


def branch_instance_key(branch) -> str:
    """标识具体分支实例身份（用于关联凭据核对同一分支对象；不进入账本内容摘要）。"""
    return digest([
        str(branch.history_id), str(branch.runtime.runtime_id), branch.origin,
        str(branch.parent_history_id or ""), str(branch.fork_checkpoint_id or ""),
    ])
