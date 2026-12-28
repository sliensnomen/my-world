"""可独立持久化的完整历史快照；内嵌 PR04 组合快照并保留历史身份与谱系元数据。"""
from __future__ import annotations

import json
from dataclasses import dataclass

from simulation.cognition import CognitionSnapshot
from simulation.runtime.identity import content_fingerprint
from simulation.runtime.serde import canonical_json
from simulation.runtime.store import save_snapshot

from .audit import AuditLog
from .branch import Branch
from .checkpoint import Checkpoint, ForkPoint
from .errors import HistorySnapshotError, RuleVersionError
from .identity import HistoryId, as_history_id
from .runtime_adapter import ChainSequence, ManagedRuntime, clone_cognition

HISTORY_KIND = "canonlint.history-snapshot"
HISTORY_FORMAT_VERSION = 1


def _body(document):
    return {key: value for key, value in document.items() if key != "integrity"}


def _rules_signature(rules):
    return sorted([rule.rule_id, rule.version] for rule in rules)


def _validate_current_point(point: ForkPoint, runtime, cognition) -> None:
    pending = tuple(sorted(cognition._pending_queue.enqueue_seq_map().items()))
    actual = {
        "source_history_id": point.source_history_id,
        "event_prefix_length": len(runtime.execution_records()),
        "change_prefix_length": len(runtime.changes()),
        "state_version": runtime.state_version,
        "clock_now": runtime.clock().now, "clock_anchor": runtime.clock().anchor,
        "cognition_consumed_count": cognition.consumed_count,
        "pending_delivery_count": len(pending),
        "pending_order_digest": content_fingerprint(canonical_json([list(item) for item in pending])),
        "event_prefix_digest": runtime._execution_ledger.digest,
        "change_prefix_digest": runtime._changes.digest,
    }
    expected = point.content()
    if actual != expected:
        mismatched = sorted(key for key in actual if actual[key] != expected[key])
        raise HistorySnapshotError(f"当前检查点与恢复内容不一致：{mismatched}")


def _validate_fork_point(point: ForkPoint | None, parent_id, runtime, cognition) -> None:
    if point is None:
        if parent_id is not None:
            raise HistorySnapshotError("子历史缺少分叉点")
        return
    if parent_id is None or point.source_history_id != parent_id:
        raise HistorySnapshotError("分叉点来源与父历史身份不一致")
    records = runtime.execution_records()
    if point.event_prefix_length > len(records) or point.change_prefix_length > len(runtime.changes()):
        raise HistorySnapshotError("分叉点前缀超过当前历史")
    if point.cognition_consumed_count > cognition.consumed_count:
        raise HistorySnapshotError("分叉点认知进度超过当前认知进度")
    prefix = ChainSequence(records[:point.event_prefix_length])
    if prefix.digest != point.event_prefix_digest:
        raise HistorySnapshotError("分叉点事件前缀摘要不属于当前历史")
    changes = ChainSequence(runtime.changes()[:point.change_prefix_length])
    if changes.digest != point.change_prefix_digest:
        raise HistorySnapshotError("分叉点运行变化前缀摘要不属于当前历史")
    now = runtime.clock().now
    if point.clock_now is not None and (now is None or point.clock_now > now):
        raise HistorySnapshotError("分叉点时钟晚于当前历史时钟")


@dataclass(frozen=True)
class HistorySnapshot:
    body_text: str
    integrity: str

    @classmethod
    def capture(cls, branch: Branch, *, audit_records=()) -> "HistorySnapshot":
        current = Checkpoint.capture(branch.history_id, branch.runtime, branch.cognition,
                                     execution_rules=branch.execution_rules)
        cognition = CognitionSnapshot.capture(branch.cognition).to_document()
        fork_document = branch.fork_checkpoint_document
        if branch.fork_checkpoint is not None:
            fork_runtime, fork_cognition = branch.fork_checkpoint.restore()
            fork_document = CognitionSnapshot.capture(fork_cognition).to_document()
        body = {
            "kind": HISTORY_KIND, "format_version": HISTORY_FORMAT_VERSION,
            "history_id": str(branch.history_id), "parent_history_id": branch.parent_history_id,
            "fork_point": None if branch.fork_point is None else branch.fork_point.to_dict(),
            "fork_checkpoint_id": branch.fork_checkpoint_id,
            "fork_checkpoint_document": fork_document,
            "recovery_checkpoint_id": branch.recovery_checkpoint_id,
            "lifecycle": branch.lifecycle, "designation": branch.designation,
            "author_locked": branch.author_locked, "origin": branch.origin,
            "reason": branch.reason, "assessment_state": branch.assessment_state,
            "execution_rule_versions": list(branch.rule_versions),
            "visibility_rule_versions": _rules_signature(branch.cognition._rules.values()),
            "feedback_rule_versions": _rules_signature(branch.cognition._feedback_rules.values()),
            "cognition_document": cognition,
            "current_point": current.fork_point.to_dict(),
            "audit": [record.to_dict() for record in audit_records],
        }
        text = canonical_json(body)
        return cls(text, content_fingerprint(text))

    def document(self) -> dict:
        return {**json.loads(self.body_text), "integrity": self.integrity}

    @classmethod
    def from_document(cls, document) -> "HistorySnapshot":
        if not isinstance(document, dict):
            raise HistorySnapshotError("历史快照必须是 JSON 对象")
        if document.get("kind") != HISTORY_KIND or document.get("format_version") != HISTORY_FORMAT_VERSION:
            raise HistorySnapshotError("历史快照 kind 或格式版本不支持")
        try:
            body = _body(document)
            text = canonical_json(body)
        except Exception as e:
            raise HistorySnapshotError(f"历史快照无法规范化：{e}") from e
        if content_fingerprint(text) != document.get("integrity"):
            raise HistorySnapshotError("历史快照外层完整性校验失败")
        required = {"kind", "format_version", "history_id", "parent_history_id", "fork_point", "fork_checkpoint_id",
                    "fork_checkpoint_document", "recovery_checkpoint_id", "lifecycle", "designation", "author_locked",
                    "origin", "reason", "assessment_state", "execution_rule_versions",
                    "visibility_rule_versions", "feedback_rule_versions", "cognition_document",
                    "current_point", "audit"}
        if set(body) != required:
            raise HistorySnapshotError(f"历史快照字段不符：缺 {sorted(required - set(body))}，"
                                       f"多 {sorted(set(body) - required)}")
        try:
            HistoryId(body["history_id"])
            if body["parent_history_id"] is not None:
                HistoryId(body["parent_history_id"])
            ForkPoint.from_dict(body["current_point"])
            if body["fork_point"] is not None:
                ForkPoint.from_dict(body["fork_point"])
                if not isinstance(body["fork_checkpoint_document"], dict):
                    raise HistorySnapshotError("子历史缺少分叉检查点状态文档")
                CognitionSnapshot.from_document(body["fork_checkpoint_document"])
            elif body["fork_checkpoint_document"] is not None:
                raise HistorySnapshotError("根历史不得携带分叉检查点状态文档")
            CognitionSnapshot.from_document(body["cognition_document"])
            AuditLog.from_list(body["audit"])
        except Exception as e:
            raise HistorySnapshotError(f"历史快照结构校验失败：{e}") from e
        return cls(text, document["integrity"])

    def restore_verified(self, *, execution_rules=(), visibility_rules=None,
                         feedback_rules=None, policy=None):
        body = json.loads(self.body_text)
        try:
            history_id = as_history_id(body["history_id"])
            parent_id = body["parent_history_id"]
            if parent_id == str(history_id):
                raise HistorySnapshotError("历史不能作为自身的父历史")
            if body["lifecycle"] not in ("active", "frozen", "archived"):
                raise HistorySnapshotError("生命周期状态非法")
            if body["designation"] not in ("candidate", "committed"):
                raise HistorySnapshotError("历史指定身份非法")
            if not isinstance(body["author_locked"], bool):
                raise HistorySnapshotError("author_locked 必须是 bool")
            expected_rules = sorted(tuple(item) for item in body["execution_rule_versions"])
            actual_rules = _rules_signature(execution_rules)
            if [list(item) for item in expected_rules] != actual_rules:
                raise RuleVersionError(
                    f"执行规则身份或版本不兼容：快照 {expected_rules}，提供 {actual_rules}")
            restored = CognitionSnapshot.from_document(body["cognition_document"]).restore(
                visibility_rules=visibility_rules, feedback_rules=feedback_rules, policy=policy)
            runtime = ManagedRuntime.from_runtime(restored.runtime)
            cognition = clone_cognition(restored, runtime)
            current_point = ForkPoint.from_dict(body["current_point"])
            if current_point.source_history_id != str(history_id):
                raise HistorySnapshotError("当前检查点来源不是该历史")
            _validate_current_point(current_point, runtime, cognition)
            fork_point = None if body["fork_point"] is None else ForkPoint.from_dict(body["fork_point"])
            _validate_fork_point(fork_point, parent_id, runtime, cognition)
            if fork_point is not None:
                fork_restored = CognitionSnapshot.from_document(
                    body["fork_checkpoint_document"]).restore(
                        visibility_rules=visibility_rules, feedback_rules=feedback_rules, policy=policy)
                fork_runtime = ManagedRuntime.from_runtime(fork_restored.runtime)
                fork_cognition = clone_cognition(fork_restored, fork_runtime)
                _validate_current_point(fork_point, fork_runtime, fork_cognition)
                if _rules_signature(cognition._rules.values()) == body["visibility_rule_versions"]:
                    rebound = Checkpoint.capture(fork_point.source_history_id,
                        fork_runtime, fork_cognition, execution_rules=execution_rules)
                    if rebound.fork_point.checkpoint_content_digest != fork_point.checkpoint_content_digest:
                        raise HistorySnapshotError("分叉检查点内容摘要与分叉时状态不一致")
            current = Checkpoint.capture(history_id, runtime, cognition,
                                         execution_rules=execution_rules)
            branch = Branch(
                history_id=history_id, parent_history_id=parent_id, runtime=runtime,
                cognition=cognition, execution_rules=execution_rules,
                lifecycle=body["lifecycle"], designation=body["designation"],
                author_locked=body["author_locked"], origin=body["origin"],
                reason=body["reason"], assessment_state=body["assessment_state"],
                fork_point_record=fork_point, fork_checkpoint_id=body["fork_checkpoint_id"],
                fork_checkpoint_document=body["fork_checkpoint_document"])
            branch.recovery_checkpoint_id = str(current.checkpoint_id)
            if branch.lifecycle != "active":
                runtime.lock_frozen()
                cognition.lock_frozen()
            return branch, current, AuditLog.from_list(body["audit"])
        except (HistorySnapshotError, RuleVersionError):
            raise
        except Exception as e:
            raise HistorySnapshotError(f"历史快照恢复失败：{e}") from e


def save_history_snapshot(snapshot: HistorySnapshot, path):
    return save_snapshot(snapshot, path)


def load_history_snapshot(path) -> HistorySnapshot:
    from simulation.runtime.store import SnapshotIOError

    try:
        document = json.loads(__import__("pathlib").Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise SnapshotIOError(f"读历史快照失败：{e}") from e
    return HistorySnapshot.from_document(document)
