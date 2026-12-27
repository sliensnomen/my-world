"""simulation.execution —— 受控事件执行与世界状态转移系统（PR 03）。

验证与执行分离；四值逻辑贯穿前置条件；只有经执行器重新验证并原子提交的事件才能写入
正式运行状态。语义与边界见 `simulation/execution/README.md`。
"""
from __future__ import annotations

from .conditions import ConditionResult
from .errors import ExecutionError, ProposalError, RuleError
from .identity import EventId, as_event_id
from simulation.runtime.identity import IdentityError

from .proposal import EventProposal
from .validation import ValidationResult
from .effective import EffectiveValue, EffectiveWorld
from .rules import EffectSpec, EventRule, RuleRegistry
from .records import ExecutionRecord, ExecutionResult
from .executor import ExecutionEngine

__all__ = [
    "ConditionResult", "EffectiveValue", "EffectiveWorld", "EventId", "EventProposal",
    "ExecutionError", "IdentityError", "ProposalError", "RuleError", "ValidationResult",
    "as_event_id", "EffectSpec", "EventRule", "RuleRegistry",
    "ExecutionRecord", "ExecutionResult", "ExecutionEngine",
]

