"""可能历史管理器：根创建、精确分叉、冻结恢复、指定身份与作者保护。"""
from __future__ import annotations

from dataclasses import replace
import json

from simulation.cognition import CognitionEngine
from simulation.runtime.runtime import Runtime

from .audit import AuditLog
from .branch import Branch
from .checkpoint import Checkpoint, cognition_prefix_matches, deliveries_descend
from .comparison import (cognition_fingerprint, compare_histories, history_content_fingerprint,
                         objective_state_fingerprint)
from .errors import (BranchStateError, CheckpointMismatchError, DuplicateHistoryError,
                     HistoryNotFoundError, HistorySnapshotError, MissingCheckpointError, RuleVersionError)
from .identity import as_checkpoint_id, as_history_id, new_history_id
from .lineage import (ancestors, children_of, common_ancestor, common_prefix,
                      divergence_checkpoint)
from .runtime_adapter import ChainSequence, ManagedCognitionEngine, ManagedRuntime, clone_cognition, _overlay_from

MODES = ("single", "multi", "research")
ASSESSMENT_STATES = ("unassessed", "marked_possible", "excluded_by_external_proof")
DESIGNATIONS = ("candidate", "committed")


class HistoryManager:
    """单进程、单线程历史注册表；所有运行写操作由分支独占实例承担。"""

    def __init__(self, *, mode="single"):
        if mode not in MODES:
            raise BranchStateError(f"未知历史模式：{mode!r}")
        self._mode = mode
        self._branches: dict[str, Branch] = {}
        self._checkpoints: dict[str, Checkpoint] = {}
        self._lineage_connected: dict[str, bool] = {}
        self._checkpoint_positions: dict[str, int] = {}
        self._audit = AuditLog()

    @property
    def mode(self):
        return self._mode

    def _ensure_designation_allowed(self, designation, switch=False) -> None:
        if designation not in DESIGNATIONS:
            raise BranchStateError(f"未知历史指定身份：{designation!r}")
        if designation == "committed" and self.mode == "single" and self.committed() and not switch:
            raise BranchStateError("单历史模式已有正式历史；请用 designate_committed 或显式 switch=True")

    def _apply_initial_designation(self, designation, switch=False) -> None:
        self._ensure_designation_allowed(designation, switch)
        if designation == "committed" and self.mode == "single" and switch:
            for branch in self._branches.values():
                if branch._designation == "committed":
                    branch._designation = "candidate"
                    self._audit.record("designate_candidate", branch.history_id,
                                       reason="显式创建/恢复切换，原历史保留")

    def create_root(self, source, *, history_id=None, execution_rules=(), visibility_rules=(),
                    policy=None, feedback_rules=(), origin="author", reason="",
                    designation="candidate", author_locked=False, switch=False) -> Branch:
        src_rt = source.runtime if isinstance(source, CognitionEngine) else source
        if isinstance(src_rt, Runtime):
            unbacked = []
            for delta in src_rt.overrides():
                if getattr(delta, "origin", None) != "executor":
                    continue
                ref = getattr(delta, "ref", None)
                record = src_rt.execution_lookup(ref) if (ref and hasattr(src_rt, "execution_lookup")) else None
                backed = record is not None and any(
                    d.axis == delta.axis and d.subject == delta.subject and d.value == delta.value
                    for d in record.deltas)
                if not backed:
                    unbacked.append((delta.axis, delta.subject, ref))
            if unbacked:
                raise BranchStateError(
                    f"拒绝收编缺少执行账本支撑或值与账本不符的 executor 孤儿覆盖层 {unbacked}："
                    "请改用含账本的 ExecutionSnapshot / HistorySnapshot 恢复，裸快照不得直接建可运行根历史")

        identity = new_history_id() if history_id is None else as_history_id(history_id)
        self._ensure_new(identity)
        self._ensure_designation_allowed(designation, switch)
        if isinstance(source, (CognitionEngine, Runtime)) and getattr(source, "_read_only_for_history", False):
            raise BranchStateError("只读或部分验证来源不能直接创建可运行根历史")
        if isinstance(source, CognitionEngine):
            runtime = ManagedRuntime.from_runtime(source.runtime)
            cognition = clone_cognition(source, runtime)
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
        self._apply_initial_designation(designation, switch)
        self._branches[str(identity)] = branch
        self._lineage_connected[str(identity)] = True
        self._checkpoint_positions[str(identity)] = 0
        self._relink_all()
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
            if self._checkpoints[key].fork_point.checkpoint_content_digest == \
                    checkpoint.fork_point.checkpoint_content_digest:
                return self._checkpoints[key]
            raise CheckpointMismatchError(f"检查点身份重复且内容不同：{key}")
        self._checkpoints[key] = checkpoint
        return checkpoint

    def save_checkpoint(self, history_id, *, reason="") -> Checkpoint:
        branch = self.get(history_id)
        key = str(branch.history_id)
        position = branch.checkpoint_position_ceiling + 1
        checkpoint = Checkpoint.capture(branch.history_id, branch.runtime, branch.cognition,
                                        execution_rules=branch.execution_rules,
                                        checkpoint_position=position,
                                        required_rule_versions=branch._required_rule_versions)
        origins = branch._checkpoint_origins
        previous = origins[-1] if origins else None
        branch._checkpoint_origins = [*origins, {
            "history_id": key, "position": position,
            "previous_position": 0 if previous is None else previous["position"],
            "previous_digest": "" if previous is None else previous["content_digest"],
            "content_digest": checkpoint.fork_point.checkpoint_content_digest,
        }]
        branch._checkpoint_position_ceiling = position
        self._checkpoint_positions[key] = position
        self._register_checkpoint(checkpoint)
        if reason:
            self._audit.record("save_checkpoint", branch.history_id, reason=reason,
                               details={"checkpoint_id": str(checkpoint.checkpoint_id)})
        return checkpoint

    def fork(self, parent_history_id, *, at_checkpoint_id=None, history_id=None,
             designation="candidate", author_locked=False, origin="fork", reason="",
             switch=False, execution_rules=None, visibility_rules=None,
             feedback_rules=None, policy=None) -> Branch:
        parent = self.get(parent_history_id)
        if parent.read_only or parent.validation_scope != "full-rules":
            raise BranchStateError("只读或部分规则验证历史不能直接产生可运行子历史")
        identity = new_history_id() if history_id is None else as_history_id(history_id)
        self._ensure_new(identity)
        self._ensure_designation_allowed(designation, switch)
        mapping = {str(branch.history_id): branch.parent_history_id for branch in self._branches.values()}
        mapping[str(identity)] = str(parent.history_id)
        self._validate_no_lineage_cycle(mapping)
        if at_checkpoint_id is None:
            checkpoint = (self.checkpoint(parent.recovery_checkpoint_id)
                          if parent.lifecycle != "active" else self.save_checkpoint(parent.history_id))
        else:
            checkpoint = self.checkpoint(at_checkpoint_id)
        if checkpoint.fork_point.source_history_id != str(parent.history_id) or \
                not self._checkpoint_matches_parent(checkpoint, parent):
            raise CheckpointMismatchError("分叉检查点不属于声明的父历史或其前缀内容")
        checkpoint.validate()
        required = checkpoint.required_rule_versions
        effective_execution = checkpoint.execution_rules if execution_rules is None else tuple(execution_rules)
        effective_visibility = checkpoint.visibility_rules if visibility_rules is None else tuple(visibility_rules)
        effective_feedback = checkpoint.feedback_rules if feedback_rules is None else tuple(feedback_rules)
        effective_policy = checkpoint.policy if policy is None else policy
        if (sorted([[rule.rule_id, rule.version] for rule in effective_execution]) != sorted(required["execution"]) or
                sorted([[rule.rule_id, rule.version] for rule in effective_visibility]) != sorted(required["visibility"]) or
                sorted([[rule.rule_id, rule.version] for rule in effective_feedback]) != sorted(required["feedback"]) or
                effective_policy.to_dict() != required["policy"]):
            raise RuleVersionError("检查点原始规则需求未满足；请补齐原规则后重新验证")
        runtime, cognition = checkpoint.restore(
            execution_rules=effective_execution, visibility_rules=effective_visibility,
            feedback_rules=effective_feedback, policy=effective_policy)
        resolved_checkpoint = replace(
            checkpoint, execution_rules=tuple(effective_execution),
            visibility_rules=tuple(effective_visibility), feedback_rules=tuple(effective_feedback),
            policy=effective_policy, required_rule_versions=required)
        child = Branch(history_id=identity, parent_history_id=str(parent.history_id),
                       runtime=runtime, cognition=cognition,
                       execution_rules=effective_execution, fork_checkpoint=resolved_checkpoint,
                       designation=designation, author_locked=author_locked,
                       origin=origin, reason=reason,
                       required_rule_versions=required)
        self._checkpoints[str(resolved_checkpoint.checkpoint_id)] = resolved_checkpoint
        self._apply_initial_designation(designation, switch)
        self._branches[str(identity)] = child
        self._lineage_connected[str(identity)] = True
        self._checkpoint_positions[str(identity)] = 0
        if parent.lifecycle == "active":
            self._relink_after_fork(child)
        else:
            self._relink_all()
        self._audit.record("fork", parent.history_id, reason=reason,
                           details={"child": str(identity), "checkpoint_id": str(checkpoint.checkpoint_id)})
        return child

    def freeze(self, history_id, *, reason="") -> Branch:
        branch = self.get(history_id)
        if branch.lifecycle == "active":
            checkpoint = self.save_checkpoint(branch.history_id)
            branch._recovery_checkpoint_id = str(checkpoint.checkpoint_id)
            branch._recovery_checkpoint_digest = checkpoint.fork_point.checkpoint_content_digest
        elif branch.recovery_checkpoint_id is None:
            raise BranchStateError("非活跃历史缺少恢复检查点")
        branch._lifecycle = "frozen"
        branch.runtime.lock_frozen()
        branch.cognition.lock_frozen()
        self._audit.record("freeze", branch.history_id, reason=reason,
                           details={"checkpoint_id": branch.recovery_checkpoint_id})
        return branch

    def archive(self, history_id, *, reason="") -> Branch:
        branch = self.get(history_id)
        if branch.lifecycle == "active":
            self.freeze(history_id, reason=reason)
        branch._lifecycle = "archived"
        self._audit.record("archive", branch.history_id, reason=reason)
        return branch

    def resume(self, history_id, *, reason="") -> Branch:
        branch = self.get(history_id)
        if branch.read_only:
            raise BranchStateError("只读研究恢复的历史不能转为可运行状态")
        if branch.lifecycle == "active":
            return branch
        if branch.recovery_checkpoint_id is None:
            raise MissingCheckpointError("历史没有恢复检查点")
        checkpoint = self.checkpoint(branch.recovery_checkpoint_id)
        if checkpoint.fork_point.source_history_id != str(branch.history_id) or \
                checkpoint.fork_point.checkpoint_content_digest != branch.recovery_checkpoint_digest:
            raise CheckpointMismatchError("恢复检查点与冻结历史的来源或内容绑定不符")
        checkpoint.validate()
        runtime, cognition = checkpoint.restore()
        branch.runtime = runtime
        branch.cognition = cognition
        branch.execution_rules = checkpoint.execution_rules
        branch._execution_engine = None
        branch._lifecycle = "active"
        self._audit.record("resume", branch.history_id, reason=reason,
                           details={"checkpoint_id": str(checkpoint.checkpoint_id)})
        return branch

    def designate_committed(self, history_ids) -> None:
        if isinstance(history_ids, str):
            ids = (str(as_history_id(history_ids)),)
        else:
            ids = tuple(str(as_history_id(value)) for value in history_ids)
        if self.mode == "single" and len(ids) != 1:
            raise BranchStateError("单历史模式必须且只能指定一条正式历史")
        for identity in ids:
            self.get(identity)
        if self.mode == "single":
            for branch in self._branches.values():
                if branch._designation == "committed" and str(branch.history_id) not in ids:
                    branch._designation = "candidate"
                    self._audit.record("designate_candidate", branch.history_id,
                                       reason="正式历史切换，原历史保留")
        for identity in ids:
            branch = self.get(identity)
            branch._designation = "committed"
            self._audit.record("designate_committed", identity, reason="指定正式运行轨迹")

    def designate_candidate(self, history_id, *, reason="") -> None:
        branch = self.get(history_id)
        branch._designation = "candidate"
        self._audit.record("designate_candidate", branch.history_id, reason=reason)

    def committed(self) -> tuple[str, ...]:
        return tuple(key for key, branch in self._branches.items()
                     if branch._designation == "committed")

    def set_author_lock(self, history_id, locked=True, *, reason="") -> None:
        branch = self.get(history_id)
        branch._author_locked = bool(locked)
        self._audit.record("author_lock" if locked else "author_unlock",
                           branch.history_id, reason=reason)

    def record_external_assessment(self, history_id, state, *, reason="", proof_ref=None) -> None:
        if state not in ASSESSMENT_STATES:
            raise BranchStateError(f"未知或未获证明能力支持的评估状态：{state!r}")
        if state == "excluded_by_external_proof" and (not proof_ref or not reason):
            raise BranchStateError("外部逻辑排除必须同时提供证明引用与排除理由")
        branch = self.get(history_id)
        branch._assessment_state = state
        branch._assessment_record = None if state == "unassessed" else {
            "state": state, "reason": reason, "proof_ref": proof_ref, "origin": "external-proof",
        }
        self._audit.record("external_assessment", branch.history_id, reason=reason,
                           details={"state": state, "proof_ref": proof_ref})

    @classmethod
    def from_snapshot(cls, document, *, mode="research", purpose="run", execution_rules=(),
                      visibility_rules=None, feedback_rules=None, policy=None, switch=False):
        manager = cls(mode=mode)
        manager.restore_snapshot_dict(document, purpose=purpose, execution_rules=execution_rules,
                                      visibility_rules=visibility_rules,
                                      feedback_rules=feedback_rules, policy=policy, switch=switch)
        return manager

    @staticmethod
    def _validate_no_lineage_cycle(parent_map) -> None:
        for start in parent_map:
            seen = set()
            current = start
            while current is not None and current in parent_map:
                if current in seen:
                    raise HistorySnapshotError(f"历史谱系出现循环，涉及 {current}")
                seen.add(current)
                current = parent_map[current]

    @staticmethod
    def _cognition_prefix_matches(cognition, material) -> bool:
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
            if tuple(mind.observations[:len(expected.observations)]) != expected.observations:
                return False
            if tuple(mind.revisions[:len(expected.revisions)]) != expected.revisions:
                return False
            if tuple(mind.receipts[:len(expected.receipts)]) != expected.receipts:
                return False
            for item in expected.evidence_items:
                if mind.evidence.get(item.seq) != item:
                    return False
        return True

    def _checkpoint_matches_parent(self, checkpoint: Checkpoint, parent: Branch) -> bool:
        point = checkpoint.fork_point
        if point.checkpoint_position > parent.checkpoint_position_ceiling:
            return False
        origin = next((item for item in parent.checkpoint_origins if item["position"] == point.checkpoint_position), None)
        if origin is None or origin["content_digest"] != point.checkpoint_content_digest:
            return False
        if checkpoint.required_rule_versions != parent._required_rule_versions:
            return False
        if (sorted([[rule.rule_id, rule.version] for rule in parent.cognition._rules.values()]) !=
                sorted(checkpoint.required_rule_versions["visibility"]) or
                list(parent.rule_versions) != sorted([tuple(item) for item in checkpoint.required_rule_versions["execution"]])):
            return False
        if point.source_history_id != str(parent.history_id):
            return False
        if parent.runtime._base.source_fingerprint != checkpoint.base.source_fingerprint:
            return False
        records = parent.runtime.execution_records()
        n = point.event_prefix_length
        if n > len(records) or point.change_prefix_length > len(parent.runtime.changes()):
            return False
        if ChainSequence(records[:n]).digest != point.event_prefix_digest:
            return False
        if ChainSequence(parent.runtime.changes()[:point.change_prefix_length]).digest != point.change_prefix_digest:
            return False
        if point.clock_now is not None and (parent.runtime.clock().now is None or point.clock_now > parent.runtime.clock().now):
            return False
        return (cognition_prefix_matches(parent.cognition, checkpoint.cognition) and
                deliveries_descend(parent.cognition, checkpoint.cognition))

    def _parent_link_valid(self, branch: Branch) -> bool:
        parent_id = branch.parent_history_id
        if parent_id is None or parent_id not in self._branches or branch.fork_checkpoint is None:
            return False
        return self._checkpoint_matches_parent(branch.fork_checkpoint, self.get(parent_id))

    def _relink_all(self) -> None:
        for branch in self._branches.values():
            self._lineage_connected[str(branch.history_id)] = (
                branch.parent_history_id is not None and self._parent_link_valid(branch))

    def _relink_after_fork(self, child: Branch) -> None:
        """活跃父历史普通分叉的增量重连；复用分叉前段对新关系的完整核验，仅轻量扫描父名。

        新增兄弟不改变既有父内容、检查点前缀或兄弟自身材料，因此仍处连接状态且父名
        不是本次新身份的既有关系保持有效；未连接关系或父名恰好等于本次新身份的关系
        重新经 `_parent_link_valid` 核验。`parent_present` 查询时仍实时复核内容。
        """
        child_key = str(child.history_id)
        self._lineage_connected[child_key] = True
        present = set(self._branches)
        for key, branch in self._branches.items():
            if key == child_key:
                continue
            parent_id = branch.parent_history_id
            if parent_id is None or parent_id not in present:
                self._lineage_connected[key] = False
            elif parent_id == child_key or not self._lineage_connected.get(key, False):
                self._lineage_connected[key] = self._parent_link_valid(branch)

    def restore_snapshot_dict(self, document, *, purpose="run", execution_rules=(),
                              visibility_rules=None, feedback_rules=None, policy=None,
                              switch=False):
        from .snapshot import HistorySnapshot

        raw_document = document.document() if isinstance(document, HistorySnapshot) else document
        snapshot = HistorySnapshot.from_document(raw_document)
        body = snapshot.body
        identity = as_history_id(body["history_id"])
        self._ensure_new(identity)
        self._ensure_designation_allowed(body["designation"], switch)
        mapping = {str(branch.history_id): branch.parent_history_id for branch in self._branches.values()}
        mapping[str(identity)] = body["parent_history_id"]
        self._validate_no_lineage_cycle(mapping)
        branch, checkpoint, audit = snapshot.restore_verified(
            purpose=purpose, execution_rules=execution_rules,
            visibility_rules=visibility_rules, feedback_rules=feedback_rules, policy=policy)
        self._ensure_designation_allowed(body["designation"], switch)

        new_checkpoints = dict(self._checkpoints)
        candidates = ([branch.fork_checkpoint] if branch.fork_checkpoint is not None else []) + [checkpoint]
        for candidate in candidates:
            candidate.validate()
            key = str(candidate.checkpoint_id)
            if key in new_checkpoints and new_checkpoints[key].fork_point.checkpoint_content_digest != \
                    candidate.fork_point.checkpoint_content_digest:
                raise CheckpointMismatchError(f"检查点身份与已有内容冲突：{key}")
            new_checkpoints[key] = candidate

        new_audit = AuditLog(self._audit.records())
        existing_ids = {record.audit_id for record in new_audit.records()}
        for record in audit.records():
            if record.audit_id not in existing_ids:
                new_audit._records.append(replace(record, sequence=len(new_audit.records()) + 1))
                existing_ids.add(record.audit_id)
        new_audit.record("restore_snapshot", branch.history_id,
                         details={"checkpoint_id": str(checkpoint.checkpoint_id), "purpose": purpose})
        demotions = []
        if body["designation"] == "committed" and self.mode == "single" and switch:
            for existing in self._branches.values():
                if existing._designation == "committed":
                    demotions.append(existing)
                    new_audit.record("designate_candidate", existing.history_id,
                                     reason="显式恢复切换，原历史保留")

        new_branches = dict(self._branches)
        new_branches[str(identity)] = branch
        new_positions = dict(self._checkpoint_positions)
        new_positions[str(identity)] = max(new_positions.get(str(identity), 0), branch.checkpoint_position_ceiling)
        new_lineage = dict(self._lineage_connected)
        new_lineage[str(identity)] = False

        self._branches = new_branches
        self._checkpoints = new_checkpoints
        self._checkpoint_positions = new_positions
        self._lineage_connected = new_lineage
        self._audit = new_audit
        for existing in demotions:
            existing._designation = "candidate"
        branch._designation = body["designation"]
        self._relink_all()
        return branch

    def parent_present(self, history_id) -> bool:
        branch = history_id if isinstance(history_id, Branch) else self.get(history_id)
        return (branch.parent_history_id is not None and
                self._lineage_connected.get(str(branch.history_id), False) and
                self._parent_link_valid(branch))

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
