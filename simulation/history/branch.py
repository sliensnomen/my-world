"""单条可能历史及其运行操作；管理元数据与世界内事件分离。"""
from __future__ import annotations

import copy

from simulation.execution import ExecutionEngine

from .errors import BranchFrozenError, BranchStateError
from .identity import HistoryId


class Branch:
    def __init__(self, *, history_id: HistoryId, parent_history_id: str | None,
                 runtime, cognition, execution_rules=(), fork_checkpoint=None,
                 lifecycle="active", designation="candidate", author_locked=False,
                 origin="root", reason="", assessment_state="unassessed",
                 fork_point_record=None, fork_checkpoint_id=None,
                 fork_checkpoint_document=None, read_only=False, validation_scope="full-rules",
                 assessment_record=None, required_rule_versions=None, recovery_checkpoint_digest=None,
                 checkpoint_position_ceiling=0, checkpoint_origins=()):
        self._history_id = history_id
        self._parent_history_id = parent_history_id
        self.runtime = runtime
        self.cognition = cognition
        self.execution_rules = tuple(execution_rules)
        self._fork_checkpoint = fork_checkpoint
        self._fork_point_record = fork_point_record
        self._fork_checkpoint_id = fork_checkpoint_id
        self.fork_checkpoint_document = fork_checkpoint_document
        self._lifecycle = lifecycle
        self._designation = designation
        self._author_locked = bool(author_locked)
        self.origin = origin
        self.reason = reason
        self._assessment_state = assessment_state
        self._assessment_record = copy.deepcopy(assessment_record)
        self._read_only = bool(read_only)
        self.validation_scope = validation_scope
        self._recovery_checkpoint_id = None if fork_checkpoint is None else str(fork_checkpoint.checkpoint_id)
        self._recovery_checkpoint_digest = recovery_checkpoint_digest
        self._checkpoint_position_ceiling = checkpoint_position_ceiling
        self._checkpoint_origins = copy.deepcopy(list(checkpoint_origins))
        self._required_rule_versions = copy.deepcopy(required_rule_versions) if required_rule_versions is not None else {
            "execution": [list(item) for item in self.rule_versions],
            "visibility": [[rule.rule_id, rule.version] for rule in sorted(
                cognition._rules.values(), key=lambda r: r.rule_id)],
            "feedback": [[rule.rule_id, rule.version] for rule in sorted(
                cognition._feedback_rules.values(), key=lambda r: r.rule_id)],
            "policy": cognition.policy.to_dict(),
        }
        self._execution_engine = None

    @property
    def history_id(self):
        return self._history_id

    @property
    def parent_history_id(self):
        return self._parent_history_id

    @property
    def fork_checkpoint(self):
        return self._fork_checkpoint

    @property
    def recovery_checkpoint_id(self):
        return self._recovery_checkpoint_id

    @property
    def recovery_checkpoint_digest(self):
        return self._recovery_checkpoint_digest

    @property
    def checkpoint_position_ceiling(self):
        return self._checkpoint_position_ceiling

    @property
    def checkpoint_origins(self):
        return copy.deepcopy(self._checkpoint_origins)

    @property
    def lifecycle(self):
        return self._lifecycle

    @property
    def designation(self):
        return self._designation

    @property
    def author_locked(self):
        return self._author_locked

    @property
    def assessment_state(self):
        return self._assessment_state

    @property
    def assessment_record(self):
        return copy.deepcopy(self._assessment_record)

    @property
    def read_only(self):
        return self._read_only

    @property
    def fork_point(self):
        return self._fork_point_record if self._fork_checkpoint is None else self._fork_checkpoint.fork_point

    @property
    def fork_checkpoint_id(self):
        return self._fork_checkpoint_id if self._fork_checkpoint is None else str(self._fork_checkpoint.checkpoint_id)

    @property
    def rule_versions(self):
        return tuple(sorted((rule.rule_id, rule.version) for rule in self.execution_rules))

    def _ensure_active(self):
        if self._read_only:
            raise BranchStateError(f"历史 {self.history_id} 以只读研究用途恢复")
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
