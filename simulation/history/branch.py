"""单条可能历史及其运行操作；管理元数据与世界内事件分离。"""
from __future__ import annotations

from simulation.execution import ExecutionEngine

from .errors import BranchFrozenError
from .identity import HistoryId


class Branch:
    def __init__(self, *, history_id: HistoryId, parent_history_id: str | None,
                 runtime, cognition, execution_rules=(), fork_checkpoint=None,
                 lifecycle="active", designation="candidate", author_locked=False,
                 origin="root", reason="", assessment_state="unassessed",
                 fork_point_record=None, fork_checkpoint_id=None,
                 fork_checkpoint_document=None):
        self.history_id = history_id
        self.parent_history_id = parent_history_id
        self.runtime = runtime
        self.cognition = cognition
        self.execution_rules = tuple(execution_rules)
        self.fork_checkpoint = fork_checkpoint
        self._fork_point_record = fork_point_record
        self._fork_checkpoint_id = fork_checkpoint_id
        self.fork_checkpoint_document = fork_checkpoint_document
        self.lifecycle = lifecycle
        self.designation = designation
        self.author_locked = bool(author_locked)
        self.origin = origin
        self.reason = reason
        self.assessment_state = assessment_state
        self.recovery_checkpoint_id = None if fork_checkpoint is None else str(fork_checkpoint.checkpoint_id)
        self._execution_engine = None

    @property
    def fork_point(self):
        return self._fork_point_record if self.fork_checkpoint is None else self.fork_checkpoint.fork_point

    @property
    def fork_checkpoint_id(self):
        return self._fork_checkpoint_id if self.fork_checkpoint is None else str(self.fork_checkpoint.checkpoint_id)

    @property
    def rule_versions(self):
        return tuple(sorted((rule.rule_id, rule.version) for rule in self.execution_rules))

    def _ensure_active(self):
        if self.lifecycle != "active":
            raise BranchFrozenError(f"历史 {self.history_id} 当前为 {self.lifecycle}，拒绝修改")

    def _engine(self):
        if self._execution_engine is None or self._execution_engine.runtime is not self.runtime:
            self._execution_engine = ExecutionEngine(self.runtime, rules=self.execution_rules)
        return self._execution_engine

    def execute_event(self, proposal, *, sync_cognition=True):
        self._ensure_active()
        result = self._engine().execute(proposal, self.runtime)
        if sync_cognition:
            self.cognition.sync()
        return result

    def advance_clock(self, to):
        self._ensure_active()
        return self.runtime.advance_clock(to)

    def sync_cognition(self):
        self._ensure_active()
        return self.cognition.sync()

    def grant_initial(self, *args, **kwargs):
        self._ensure_active()
        return self.cognition.grant_initial(*args, **kwargs)

    def send_message(self, **kwargs):
        self._ensure_active()
        return self.cognition.send_message(**kwargs)

    def deliver_due(self, *args, **kwargs):
        self._ensure_active()
        return self.cognition.deliver_due(*args, **kwargs)
