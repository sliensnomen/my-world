"""可独立持久化的完整历史快照；内嵌 PR04 组合快照并保留历史身份与谱系元数据。"""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path

from simulation.cognition import CognitionSnapshot
from simulation.runtime.identity import content_fingerprint
from simulation.runtime.serde import canonical_json
from simulation.runtime.store import save_snapshot

from .audit import AuditLog
from .branch import Branch
from .checkpoint import Checkpoint, ForkPoint, cognition_prefix_matches, deliveries_descend
from .errors import HistorySnapshotError, RuleVersionError
from .identity import HistoryId, as_checkpoint_id, as_history_id
from .manager import ASSESSMENT_STATES
from .runtime_adapter import ChainSequence, ManagedRuntime, clone_cognition

HISTORY_KIND = "canonlint.history-snapshot"
HISTORY_FORMAT_VERSION = 1


def _body(document):
    return {key: value for key, value in document.items() if key != "integrity"}


def _rules_signature(rules):
    return sorted([rule.rule_id, rule.version] for rule in rules)


def _validate_current_point(point: ForkPoint, runtime, cognition, execution_rules,
                            required_rule_versions=None) -> None:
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
        "checkpoint_position": point.checkpoint_position,
    }
    expected = point.content()
    if actual != expected:
        mismatched = sorted(key for key in actual if actual[key] != expected[key])
        raise HistorySnapshotError(f"当前检查点与恢复内容不一致：{mismatched}")
    current = Checkpoint.capture(point.source_history_id, runtime, cognition,
                                 execution_rules=execution_rules,
                                 checkpoint_position=point.checkpoint_position,
                                 required_rule_versions=required_rule_versions)
    if current.fork_point.checkpoint_content_digest != point.checkpoint_content_digest:
        raise HistorySnapshotError("当前检查点完整内容摘要与实际恢复内容不一致")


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
    if ChainSequence(records[:point.event_prefix_length]).digest != point.event_prefix_digest:
        raise HistorySnapshotError("分叉点事件前缀摘要不属于当前历史")
    if ChainSequence(runtime.changes()[:point.change_prefix_length]).digest != point.change_prefix_digest:
        raise HistorySnapshotError("分叉点运行变化前缀摘要不属于当前历史")
    now = runtime.clock().now
    if point.clock_now is not None and (now is None or point.clock_now > now):
        raise HistorySnapshotError("分叉点时钟晚于当前历史时钟")


def _check_rule_compatibility(body, purpose, execution_rules, visibility_rules, feedback_rules, policy):
    if purpose not in ("run", "read_only"):
        raise HistorySnapshotError(f"未知恢复用途：{purpose!r}")
    expected_exec = sorted([list(item) for item in body["execution_rule_versions"]])
    expected_vis = sorted([list(item) for item in body["visibility_rule_versions"]])
    expected_fb = sorted([list(item) for item in body["feedback_rule_versions"]])
    actual_exec = _rules_signature(execution_rules)
    actual_vis = _rules_signature(visibility_rules or ())
    actual_fb = _rules_signature(feedback_rules or ())
    if purpose == "run":
        if actual_exec != expected_exec:
            raise RuleVersionError(f"执行规则身份或版本不兼容：快照 {expected_exec}，提供 {actual_exec}")
        if actual_vis != expected_vis:
            raise RuleVersionError(f"可见性规则身份或版本不兼容：快照 {expected_vis}，提供 {actual_vis}")
        if actual_fb != expected_fb:
            raise RuleVersionError(f"反馈规则身份或版本不兼容：快照 {expected_fb}，提供 {actual_fb}")
    else:
        for label, expected, actual in (("execution", expected_exec, actual_exec),
                                        ("visibility", expected_vis, actual_vis),
                                        ("feedback", expected_fb, actual_fb)):
            versions = {item[0]: item[1] for item in expected}
            for rule_id, version in actual:
                if rule_id in versions and versions[rule_id] != version:
                    raise RuleVersionError(f"{label} 规则 {rule_id} 版本不兼容")
    expected_policy = body["cognition_document"]["cognition"]["policy"]
    if policy is not None and policy.to_dict() != expected_policy:
        raise RuleVersionError("认知策略与快照记录不兼容")
    full_rules = (actual_exec == expected_exec and actual_vis == expected_vis and actual_fb == expected_fb)
    return full_rules


def _reseal_cognition_document(document):
    body = {key: value for key, value in document.items() if key != "integrity"}
    document["integrity"] = content_fingerprint(canonical_json(body))
    return document


def _rule_requirements_valid(body):
    required = body["required_rule_versions"]
    if not isinstance(required, dict) or set(required) != {"execution", "visibility", "feedback", "policy"}:
        raise HistorySnapshotError("required_rule_versions 字段不完整")
    for key in ("execution", "visibility", "feedback"):
        if (body[f"{key}_rule_versions"] != required[key] or
                not isinstance(required[key], list)):
            raise HistorySnapshotError("外层规则声明与原始规则需求不一致")
        if not all(isinstance(item, list) and len(item) == 2 for item in required[key]):
            raise HistorySnapshotError("规则版本声明格式非法")
    cognition = body["cognition_document"]["cognition"]
    if (sorted(cognition["registered_rules"]) != sorted(required["visibility"]) or
            sorted(cognition["registered_feedback_rules"]) != sorted(required["feedback"])):
        raise HistorySnapshotError("外层可见性/反馈规则声明与内嵌认知快照不一致")
    if cognition["policy"] != required["policy"]:
        raise HistorySnapshotError("外层认知策略与原始策略需求不一致")


def _validate_checkpoint_origins(body):
    origins = body["checkpoint_origins"]
    ceiling = body["checkpoint_position_ceiling"]
    if not isinstance(origins, list):
        raise HistorySnapshotError("checkpoint_origins 必须是列表")
    previous_position = 0
    previous_digest = ""
    for item in origins:
        if not isinstance(item, dict) or set(item) != {
                "history_id", "position", "previous_position", "previous_digest", "content_digest"}:
            raise HistorySnapshotError("检查点来源记录字段不完整")
        position = item["position"]
        if (isinstance(position, bool) or not isinstance(position, int) or
                position != previous_position + 1 or item["previous_position"] != previous_position or
                item["previous_digest"] != previous_digest or item["history_id"] != body["history_id"] or
                not isinstance(item["content_digest"], str)):
            raise HistorySnapshotError("检查点来源链不连续或与前序来源不一致")
        previous_position = position
        previous_digest = item["content_digest"]
    if previous_position != ceiling:
        raise HistorySnapshotError("检查点来源链末端与位置上限不一致")


def _validate_assessment(body):
    state = body["assessment_state"]
    record = body["assessment_record"]
    if state not in ASSESSMENT_STATES:
        raise HistorySnapshotError(f"未知外部评估状态：{state!r}")
    if record is not None and not isinstance(record, dict):
        raise HistorySnapshotError("assessment_record 必须是对象或 None")
    if state == "unassessed" and record is not None:
        raise HistorySnapshotError("未评估历史不得携带外部证明记录")
    if record is not None and record.get("state") != state:
        raise HistorySnapshotError("评估状态与证明记录不一致")
    if state == "excluded_by_external_proof":
        if record is None or not record.get("proof_ref") or not record.get("reason"):
            raise HistorySnapshotError("外部逻辑排除缺少证明引用或排除理由")


@dataclass(frozen=True)
class HistorySnapshot:
    body_text: str
    integrity: str

    @property
    def body(self) -> dict:
        return json.loads(self.body_text)

    @classmethod
    def capture(cls, branch: Branch, *, audit_records=()) -> "HistorySnapshot":
        current = Checkpoint.capture(branch.history_id, branch.runtime, branch.cognition,
                                     execution_rules=branch.execution_rules,
                                     checkpoint_position=branch.checkpoint_position_ceiling,
                                     required_rule_versions=branch._required_rule_versions)
        required = branch._required_rule_versions
        cognition = CognitionSnapshot.capture(branch.cognition).to_document()
        cognition["cognition"]["registered_rules"] = [list(item) for item in required["visibility"]]
        cognition["cognition"]["registered_feedback_rules"] = [list(item) for item in required["feedback"]]
        cognition["cognition"]["policy"] = required["policy"]
        _reseal_cognition_document(cognition)
        fork_document = branch.fork_checkpoint_document
        if fork_document is None and branch.fork_checkpoint is not None:
            fork_runtime, fork_cognition = branch.fork_checkpoint.restore()
            fork_document = CognitionSnapshot.capture(fork_cognition).to_document()
        body = {
            "kind": HISTORY_KIND, "format_version": HISTORY_FORMAT_VERSION,
            "history_id": str(branch.history_id), "parent_history_id": branch.parent_history_id,
            "fork_point": None if branch.fork_point is None else branch.fork_point.to_dict(),
            "fork_checkpoint_id": branch.fork_checkpoint_id,
            "fork_checkpoint_document": fork_document,
            "recovery_checkpoint_id": branch.recovery_checkpoint_id,
            "checkpoint_position_ceiling": branch.checkpoint_position_ceiling,
            "checkpoint_origins": branch.checkpoint_origins,
            "lifecycle": branch.lifecycle, "designation": branch.designation,
            "author_locked": branch.author_locked, "origin": branch.origin,
            "reason": branch.reason, "assessment_state": branch.assessment_state,
            "assessment_record": branch.assessment_record,
            "execution_rule_versions": [list(item) for item in required["execution"]],
            "visibility_rule_versions": [list(item) for item in required["visibility"]],
            "feedback_rule_versions": [list(item) for item in required["feedback"]],
            "required_rule_versions": required,
            "read_only": branch.read_only,
            "validation_scope": branch.validation_scope,
            "cognition_document": cognition,
            "current_point": current.fork_point.to_dict(),
            "audit": [record.to_dict() for record in audit_records],
        }
        text = canonical_json(body)
        return cls(text, content_fingerprint(text))

    def document(self) -> dict:
        return {**self.body, "integrity": self.integrity}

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
                    "fork_checkpoint_document", "recovery_checkpoint_id", "checkpoint_position_ceiling",
                    "checkpoint_origins",
                    "lifecycle", "designation", "author_locked",
                    "origin", "reason", "assessment_state", "assessment_record", "execution_rule_versions",
                    "visibility_rule_versions", "feedback_rule_versions", "required_rule_versions", "read_only",
                    "validation_scope", "cognition_document", "current_point", "audit"}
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
                if body["fork_checkpoint_id"] is None:
                    raise HistorySnapshotError("子历史缺少分叉检查点身份")
                CognitionSnapshot.from_document(body["fork_checkpoint_document"])
            elif body["fork_checkpoint_document"] is not None or body["fork_checkpoint_id"] is not None:
                raise HistorySnapshotError("根历史不得携带分叉检查点材料")
            CognitionSnapshot.from_document(body["cognition_document"])
            AuditLog.from_list(body["audit"])
            _validate_assessment(body)
            if not isinstance(body["read_only"], bool) or body["validation_scope"] not in ("full-rules", "partial-rules"):
                raise HistorySnapshotError("验证范围字段非法")
            _rule_requirements_valid(body)
            ceiling = body["checkpoint_position_ceiling"]
            if isinstance(ceiling, bool) or not isinstance(ceiling, int) or ceiling < 0:
                raise HistorySnapshotError("checkpoint_position_ceiling 必须是非负整数")
            _validate_checkpoint_origins(body)
            if body["current_point"]["checkpoint_position"] != ceiling:
                raise HistorySnapshotError("当前检查点位置与声明的位置上限不一致")
        except Exception as e:
            raise HistorySnapshotError(f"历史快照结构校验失败：{e}") from e
        return cls(text, document["integrity"])

    def restore_verified(self, *, purpose="run", execution_rules=(), visibility_rules=None,
                         feedback_rules=None, policy=None):
        body = HistorySnapshot.from_document(self.document()).body
        try:
            _validate_assessment(body)
            _rule_requirements_valid(body)
            full_rules = _check_rule_compatibility(body, purpose, execution_rules,
                                                   visibility_rules, feedback_rules, policy)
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
            restored = CognitionSnapshot.from_document(body["cognition_document"]).restore(
                visibility_rules=visibility_rules, feedback_rules=feedback_rules, policy=policy)
            runtime = ManagedRuntime.from_runtime(restored.runtime)
            cognition = clone_cognition(restored, runtime)
            current_point = ForkPoint.from_dict(body["current_point"])
            if current_point.source_history_id != str(history_id):
                raise HistorySnapshotError("当前检查点来源不是该历史")
            _validate_current_point(current_point, runtime, cognition, execution_rules,
                                    body["required_rule_versions"])
            fork_point = None if body["fork_point"] is None else ForkPoint.from_dict(body["fork_point"])
            _validate_fork_point(fork_point, parent_id, runtime, cognition)
            fork_checkpoint = None
            if fork_point is not None:
                fork_restored = CognitionSnapshot.from_document(
                    body["fork_checkpoint_document"]).restore(
                        visibility_rules=visibility_rules, feedback_rules=feedback_rules, policy=policy)
                fork_runtime = ManagedRuntime.from_runtime(fork_restored.runtime)
                fork_cognition = clone_cognition(fork_restored, fork_runtime)
                _validate_current_point(fork_point, fork_runtime, fork_cognition, execution_rules,
                                        body["required_rule_versions"])
                if fork_runtime._base.source_fingerprint != runtime._base.source_fingerprint:
                    raise HistorySnapshotError("分叉检查点基础世界与当前子历史不一致")
                fork_checkpoint = Checkpoint.capture(fork_point.source_history_id,
                    fork_runtime, fork_cognition, execution_rules=execution_rules,
                    checkpoint_position=fork_point.checkpoint_position,
                    required_rule_versions=body["required_rule_versions"])
                fork_checkpoint = replace(fork_checkpoint,
                    checkpoint_id=as_checkpoint_id(body["fork_checkpoint_id"]), fork_point=fork_point)
                if (not cognition_prefix_matches(cognition, fork_checkpoint.cognition) or
                        not deliveries_descend(cognition, fork_checkpoint.cognition)):
                    raise HistorySnapshotError("子历史当前认知与消息队列未继承分叉检查点")
            current = Checkpoint.capture(history_id, runtime, cognition,
                                         execution_rules=execution_rules,
                                         checkpoint_position=body["checkpoint_position_ceiling"],
                                         required_rule_versions=body["required_rule_versions"])
            branch = Branch(
                history_id=history_id, parent_history_id=parent_id, runtime=runtime,
                cognition=cognition, execution_rules=execution_rules,
                fork_checkpoint=fork_checkpoint,
                lifecycle=body["lifecycle"], designation=body["designation"],
                author_locked=body["author_locked"], origin=body["origin"],
                reason=body["reason"], assessment_state=body["assessment_state"],
                assessment_record=body["assessment_record"],
                fork_point_record=fork_point, fork_checkpoint_id=body["fork_checkpoint_id"],
                fork_checkpoint_document=body["fork_checkpoint_document"],
                read_only=(purpose == "read_only"),
                validation_scope=("full-rules" if full_rules else "partial-rules"),
                required_rule_versions=body["required_rule_versions"],
                recovery_checkpoint_digest=current.fork_point.checkpoint_content_digest,
                checkpoint_position_ceiling=body["checkpoint_position_ceiling"],
                checkpoint_origins=body["checkpoint_origins"])
            runtime._read_only_for_history = branch.read_only
            cognition._read_only_for_history = branch.read_only
            branch._recovery_checkpoint_id = str(current.checkpoint_id)
            branch._recovery_checkpoint_digest = current.fork_point.checkpoint_content_digest
            if branch.lifecycle != "active" or branch.read_only:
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
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise SnapshotIOError(f"读历史快照失败：{e}") from e
    return HistorySnapshot.from_document(document)
