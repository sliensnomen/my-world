"""可能历史管理器：根创建、精确分叉、冻结恢复、指定身份与作者保护。"""
from __future__ import annotations

from dataclasses import replace

from simulation.cognition import CognitionEngine
from simulation.runtime.runtime import Runtime

from .audit import AuditLog
from .branch import Branch
from .checkpoint import Checkpoint
from .comparison import (cognition_fingerprint, compare_histories, history_content_fingerprint,
                         objective_state_fingerprint)
from .errors import (BranchStateError, CheckpointMismatchError, DuplicateHistoryError,
                     HistoryNotFoundError, MissingCheckpointError)
from .identity import as_checkpoint_id, as_history_id, new_history_id
from .lineage import (ancestors, children_of, common_ancestor, common_prefix,
                      divergence_checkpoint)
from .runtime_adapter import ManagedCognitionEngine, ManagedRuntime, clone_cognition, _overlay_from

MODES = ("single", "multi", "research")
ASSESSMENT_STATES = ("unassessed", "marked_possible", "excluded_by_external_proof")


class HistoryManager:
    """单进程、单线程历史注册表；所有运行写操作由分支独占实例承担。"""

    def __init__(self, *, mode="single"):
        if mode not in MODES:
            raise BranchStateError(f"未知历史模式：{mode!r}")
        self.mode = mode
        self._branches: dict[str, Branch] = {}
        self._checkpoints: dict[str, Checkpoint] = {}
        self._audit = AuditLog()

    def create_root(self, source, *, history_id=None, execution_rules=(), visibility_rules=(),
                    policy=None, feedback_rules=(), origin="author", reason="",
                    designation="candidate", author_locked=False) -> Branch:
        identity = new_history_id() if history_id is None else as_history_id(history_id)
        self._ensure_new(identity)
        if isinstance(source, CognitionEngine):
            runtime = ManagedRuntime.from_runtime(source.runtime)
            cognition = clone_cognition(source, runtime)
            if execution_rules == ():
                execution_rules = ()
        elif isinstance(source, Runtime):
            runtime = ManagedRuntime.from_runtime(source)
            cognition = ManagedCognitionEngine(
                runtime, visibility_rules=visibility_rules, policy=policy,
                feedback_rules=feedback_rules)
        else:
            raise BranchStateError("根历史必须从既有 Runtime 或 CognitionEngine 创建")
        cognition._hist_state = _overlay_from(cognition._hist_state)
        branch = Branch(history_id=identity, parent_history_id=None, runtime=runtime,
                        cognition=cognition, execution_rules=execution_rules,
                        designation=designation, author_locked=author_locked,
                        origin=origin, reason=reason)
        self._branches[str(identity)] = branch
        self._audit.record("create_root", identity, reason=reason, details={"origin": origin})
        return branch

    def _ensure_new(self, history_id) -> None:
        if str(history_id) in self._branches:
            raise DuplicateHistoryError(f"历史身份已存在：{history_id}")

    def get(self, history_id) -> Branch:
        key = str(as_history_id(history_id))
        try:
            return self._branches[key]
        except KeyError as e:
            raise HistoryNotFoundError(f"历史不存在：{key}") from e

    def branches(self) -> tuple[Branch, ...]:
        return tuple(self._branches.values())

    def checkpoint(self, checkpoint_id) -> Checkpoint:
        identity = checkpoint_id.checkpoint_id if isinstance(checkpoint_id, Checkpoint) \
            else as_checkpoint_id(checkpoint_id)
        key = str(identity)
        try:
            return self._checkpoints[key]
        except KeyError as e:
            raise MissingCheckpointError(f"检查点不存在：{key}") from e

    def _register_checkpoint(self, checkpoint: Checkpoint) -> Checkpoint:
        key = str(checkpoint.checkpoint_id)
        if key in self._checkpoints:
            raise CheckpointMismatchError(f"检查点身份重复：{key}")
        self._checkpoints[key] = checkpoint
        return checkpoint

    def save_checkpoint(self, history_id, *, reason="") -> Checkpoint:
        branch = self.get(history_id)
        checkpoint = Checkpoint.capture(branch.history_id, branch.runtime, branch.cognition,
                                        execution_rules=branch.execution_rules)
        self._register_checkpoint(checkpoint)
        if reason:
            self._audit.record("save_checkpoint", branch.history_id, reason=reason,
                               details={"checkpoint_id": str(checkpoint.checkpoint_id)})
        return checkpoint

    def fork(self, parent_history_id, *, at_checkpoint_id=None, history_id=None,
             designation="candidate", author_locked=False, origin="fork", reason="") -> Branch:
        parent = self.get(parent_history_id)
        identity = new_history_id() if history_id is None else as_history_id(history_id)
        self._ensure_new(identity)
        if at_checkpoint_id is None:
            checkpoint = (self.checkpoint(parent.recovery_checkpoint_id)
                          if parent.lifecycle != "active" else self.save_checkpoint(parent.history_id))
        else:
            checkpoint = self.checkpoint(at_checkpoint_id)
        if checkpoint.fork_point.source_history_id != str(parent.history_id):
            raise CheckpointMismatchError("分叉检查点不属于声明的父历史")
        checkpoint.validate()
        runtime, cognition = checkpoint.restore()
        child = Branch(history_id=identity, parent_history_id=str(parent.history_id),
                       runtime=runtime, cognition=cognition,
                       execution_rules=checkpoint.execution_rules, fork_checkpoint=checkpoint,
                       designation=designation, author_locked=author_locked,
                       origin=origin, reason=reason)
        self._branches[str(identity)] = child
        self._audit.record("fork", parent.history_id, reason=reason,
                           details={"child": str(identity), "checkpoint_id": str(checkpoint.checkpoint_id)})
        return child

    def freeze(self, history_id, *, reason="") -> Branch:
        branch = self.get(history_id)
        if branch.lifecycle == "active":
            checkpoint = self.save_checkpoint(branch.history_id)
            branch.recovery_checkpoint_id = str(checkpoint.checkpoint_id)
        elif branch.recovery_checkpoint_id is None:
            raise BranchStateError("非活跃历史缺少恢复检查点")
        branch.lifecycle = "frozen"
        branch.runtime.lock_frozen()
        branch.cognition.lock_frozen()
        self._audit.record("freeze", branch.history_id, reason=reason,
                           details={"checkpoint_id": branch.recovery_checkpoint_id})
        return branch

    def archive(self, history_id, *, reason="") -> Branch:
        branch = self.get(history_id)
        if branch.lifecycle == "active":
            self.freeze(history_id, reason=reason)
        branch.lifecycle = "archived"
        self._audit.record("archive", branch.history_id, reason=reason)
        return branch

    def resume(self, history_id, *, reason="") -> Branch:
        branch = self.get(history_id)
        if branch.lifecycle == "active":
            return branch
        if branch.recovery_checkpoint_id is None:
            raise MissingCheckpointError("历史没有恢复检查点")
        checkpoint = self.checkpoint(branch.recovery_checkpoint_id)
        runtime, cognition = checkpoint.restore()
        branch.runtime = runtime
        branch.cognition = cognition
        branch.execution_rules = checkpoint.execution_rules
        branch._execution_engine = None
        branch.lifecycle = "active"
        self._audit.record("resume", branch.history_id, reason=reason,
                           details={"checkpoint_id": str(checkpoint.checkpoint_id)})
        return branch

    def designate_committed(self, history_ids) -> None:
        if isinstance(history_ids, (str,)):
            ids = (str(as_history_id(history_ids)),)
        else:
            ids = tuple(str(as_history_id(value)) for value in history_ids)
        if self.mode == "single" and len(ids) != 1:
            raise BranchStateError("单历史模式必须且只能指定一条正式历史")
        for identity in ids:
            self.get(identity)
        if self.mode == "single":
            for branch in self._branches.values():
                if branch.designation == "committed" and str(branch.history_id) not in ids:
                    branch.designation = "candidate"
                    self._audit.record("designate_candidate", branch.history_id,
                                       reason="正式历史切换，原历史保留")
        for identity in ids:
            branch = self.get(identity)
            branch.designation = "committed"
            self._audit.record("designate_committed", identity, reason="指定正式运行轨迹")

    def designate_candidate(self, history_id, *, reason="") -> None:
        branch = self.get(history_id)
        branch.designation = "candidate"
        self._audit.record("designate_candidate", branch.history_id, reason=reason)

    def committed(self) -> tuple[str, ...]:
        return tuple(key for key, branch in self._branches.items()
                     if branch.designation == "committed")

    def set_author_lock(self, history_id, locked=True, *, reason="") -> None:
        branch = self.get(history_id)
        branch.author_locked = bool(locked)
        self._audit.record("author_lock" if locked else "author_unlock",
                           branch.history_id, reason=reason)

    def record_external_assessment(self, history_id, state, *, reason="", proof_ref=None) -> None:
        if state not in ASSESSMENT_STATES:
            raise BranchStateError(f"未知或未获证明能力支持的评估状态：{state!r}")
        if state == "excluded_by_external_proof" and not proof_ref:
            raise BranchStateError("外部逻辑排除必须提供证明引用")
        branch = self.get(history_id)
        branch.assessment_state = state
        self._audit.record("external_assessment", branch.history_id, reason=reason,
                           details={"state": state, "proof_ref": proof_ref})

    @classmethod
    def from_snapshot(cls, document, *, mode="research", execution_rules=(),
                      visibility_rules=None, feedback_rules=None, policy=None):
        manager = cls(mode=mode)
        manager.restore_snapshot_dict(document, execution_rules=execution_rules,
                                      visibility_rules=visibility_rules,
                                      feedback_rules=feedback_rules, policy=policy)
        return manager

    def restore_snapshot_dict(self, document, *, execution_rules=(), visibility_rules=None,
                              feedback_rules=None, policy=None):
        from .snapshot import HistorySnapshot

        snapshot = document if isinstance(document, HistorySnapshot) \
            else HistorySnapshot.from_document(document)
        branch, checkpoint, audit = snapshot.restore_verified(
            execution_rules=execution_rules, visibility_rules=visibility_rules,
            feedback_rules=feedback_rules, policy=policy)
        self._ensure_new(branch.history_id)
        self._branches[str(branch.history_id)] = branch
        self._register_checkpoint(checkpoint)
        existing_ids = {record.audit_id for record in self._audit.records()}
        for record in audit.records():
            if record.audit_id not in existing_ids:
                self._audit._records.append(replace(record, sequence=len(self._audit.records()) + 1))
                existing_ids.add(record.audit_id)
        self._audit.record("restore_snapshot", branch.history_id,
                           details={"checkpoint_id": str(checkpoint.checkpoint_id)})
        return branch

    def parent_present(self, history_id) -> bool:
        parent = self.get(history_id).parent_history_id
        return parent is not None and parent in self._branches

    def audit_records(self):
        return self._audit.records()

    def ancestors(self, history_id):
        return ancestors(self, history_id)

    def children_of(self, history_id):
        return children_of(self, history_id)

    def common_ancestor(self, left, right):
        return common_ancestor(self, left, right)

    def divergence_checkpoint(self, left, right):
        return divergence_checkpoint(self, left, right)

    def common_prefix(self, left, right):
        return common_prefix(self, left, right)

    def compare(self, left, right):
        return compare_histories(self, left, right)

    def objective_state_fingerprint(self, history_id):
        return objective_state_fingerprint(self.get(history_id).runtime)

    def cognition_fingerprint(self, history_id):
        return cognition_fingerprint(self.get(history_id).cognition)

    def history_content_fingerprint(self, history_id):
        branch = self.get(history_id)
        return history_content_fingerprint(branch.runtime, branch.cognition)
