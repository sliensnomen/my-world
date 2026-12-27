"""认知状态组合快照与恢复：内嵌 PR03 执行快照 + 认知载荷 + 外层完整性。

`restore()` 返回全新的 `CognitionEngine`（绑定新恢复的 `Runtime`），全程先在临时数据上完成
所有一致性与客观历史绑定校验，任何一步失败都不触碰调用方已有实例或账本。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from simulation.execution.snapshot import ExecutionSnapshot
from simulation.runtime.identity import content_fingerprint
from simulation.runtime.serde import canonical_json
from simulation.runtime.store import save_snapshot

from .belief import BeliefPolicy, EvidenceItem, check_time
from .engine import CognitionEngine, record_binding_digest
from .errors import CognitionSnapshotError
from .memory import Mind, ReceiptRecord, RevisionRecord
from .message import Delivery, Message, PendingQueue
from .observation import ObservationRecord

COG_KIND = "canonlint.cognition-snapshot"
COG_FORMAT_VERSION = 1


def _integrity_body(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if k != "integrity"}


def _reseal(body: dict) -> str:
    return content_fingerprint(canonical_json(body))


@dataclass(frozen=True)
class CognitionSnapshot:
    kind: str
    format_version: int
    world_time: float | int | None
    pr03_text: str
    cog_text: str
    integrity: str

    @classmethod
    def capture(cls, engine: CognitionEngine) -> "CognitionSnapshot":
        if not isinstance(engine, CognitionEngine):
            raise CognitionSnapshotError("只能从 CognitionEngine 捕获认知快照")
        pr03 = ExecutionSnapshot.capture(engine._runtime, engine._runtime.execution_records())
        pr03_doc = pr03.to_document()
        pr03_text = canonical_json(pr03_doc)

        minds = []
        for sid in sorted(engine._minds):
            m = engine._minds[sid]
            minds.append({
                "subject_id": m.subject_id,
                "runtime_key": m.runtime_key,
                "observations": [o.to_dict() for o in m.observations],
                "evidence": [m.evidence[k].to_dict() for k in sorted(m.evidence)],
                "revisions": [r.to_dict() for r in m.revisions],
                "receipts": [r.to_dict() for r in m.receipts],
            })
        cog_doc = {
            "policy": engine._policy.to_dict(),
            "registered_rules": sorted(
                [[r.rule_id, r.version] for r in engine._rules.values()]),
            "registered_feedback_rules": sorted(
                [[r.rule_id, r.version] for r in engine._feedback_rules.values()]),
            "minds": minds,
            "messages": [engine._messages[k].to_dict() for k in sorted(engine._messages)],
            "deliveries": [engine._deliveries[k].to_dict() for k in sorted(engine._deliveries)],
            "consumed_count": engine._consumed_count,
            "consumed_event_ids": list(engine._consumed_event_ids),
        }
        cog_text = canonical_json(cog_doc)
        world_time = engine._runtime.clock().now
        check_time(world_time, "snapshot.world_time")
        body = {
            "kind": COG_KIND, "format_version": COG_FORMAT_VERSION,
            "world_time": world_time, "pr03_document": pr03_doc,
            "cognition": json.loads(cog_text),
        }
        return cls(kind=COG_KIND, format_version=COG_FORMAT_VERSION,
                   world_time=world_time, pr03_text=pr03_text, cog_text=cog_text,
                   integrity=_reseal(body))

    def to_document(self) -> dict:
        return {
            "kind": self.kind, "format_version": self.format_version,
            "world_time": self.world_time,
            "pr03_document": json.loads(self.pr03_text),
            "cognition": json.loads(self.cog_text),
            "integrity": self.integrity,
        }

    def document(self) -> dict:
        return self.to_document()

    @classmethod
    def from_document(cls, document) -> "CognitionSnapshot":
        if not isinstance(document, dict):
            raise CognitionSnapshotError("认知快照必须是 JSON 对象")
        if document.get("kind") != COG_KIND:
            raise CognitionSnapshotError(
                "不是认知快照（缺认知快照 kind）——拒绝 PR03 裸执行快照或 PR02 裸快照冒充认知快照")
        version = document.get("format_version")
        if isinstance(version, bool) or version != COG_FORMAT_VERSION:
            raise CognitionSnapshotError(f"不支持的认知快照格式版本：{version!r}")
        for key in ("world_time", "pr03_document", "cognition", "integrity"):
            if key not in document:
                raise CognitionSnapshotError(f"认知快照缺字段 `{key}`")
        if not isinstance(document["pr03_document"], dict) or not isinstance(document["cognition"], dict):
            raise CognitionSnapshotError("pr03_document 与 cognition 必须是对象")
        try:
            check_time(document["world_time"], "world_time")
        except ValueError as e:
            raise CognitionSnapshotError(str(e)) from e
        body = _integrity_body(document)
        try:
            actual = _reseal(body)
        except Exception as e:
            raise CognitionSnapshotError(f"认知快照内容无法规范化：{e}") from e
        if actual != document["integrity"]:
            raise CognitionSnapshotError("认知快照外层完整性校验失败：内容被改动或已损坏")
        try:
            ExecutionSnapshot.from_document(document["pr03_document"])
            pr03_text = canonical_json(document["pr03_document"])
            cog_text = canonical_json(document["cognition"])
        except Exception as e:
            raise CognitionSnapshotError(f"内嵌 PR03 快照或认知载荷损坏：{e}") from e
        return cls(kind=COG_KIND, format_version=COG_FORMAT_VERSION,
                   world_time=document["world_time"], pr03_text=pr03_text,
                   cog_text=cog_text, integrity=document["integrity"])

    # ---- 恢复 ---------------------------------------------------------------

    def restore(self, *, visibility_rules=None, policy: BeliefPolicy | None = None) -> CognitionEngine:
        """在临时数据上完成全部校验后返回全新的 `CognitionEngine`。

        不会自动投递任何 `pending` 消息（恢复后未送达消息仍未送达），也不会自动消费账本。
        `visibility_rules` 用于恢复后继续处理未来正式事件（不传则仅恢复已有认知与消息队列）。
        """
        try:
            pr03_doc = json.loads(self.pr03_text)
            pr03_snap = ExecutionSnapshot.from_document(pr03_doc)
            rt = pr03_snap.restore()
        except Exception as e:
            raise CognitionSnapshotError(f"内嵌 PR03 快照恢复失败：{e}") from e

        try:
            cog_doc = json.loads(self.cog_text)
            eng = self._build_verified(rt, cog_doc, visibility_rules=visibility_rules,
                                      policy=policy)
        except CognitionSnapshotError:
            raise
        except Exception as e:
            raise CognitionSnapshotError(f"认知快照内容不合法：{e}") from e
        return eng

    def _build_verified(self, rt, cog_doc, *, visibility_rules, policy) -> CognitionEngine:
        try:
            policy_obj = policy or BeliefPolicy.from_dict(cog_doc["policy"])
            raw_minds = cog_doc["minds"]
            raw_messages = cog_doc["messages"]
            raw_deliveries = cog_doc["deliveries"]
            consumed_count = cog_doc["consumed_count"]
            consumed_ids = tuple(cog_doc["consumed_event_ids"])
            registered_rules = cog_doc["registered_rules"]
            registered_fb_rules = cog_doc["registered_feedback_rules"]
        except Exception as e:
            raise CognitionSnapshotError(f"认知快照缺字段或结构错误：{e}") from e

        if isinstance(consumed_count, bool) or not isinstance(consumed_count, int) \
                or consumed_count < 0:
            raise CognitionSnapshotError("consumed_count 必须是非负整数")

        if self.world_time != rt.clock().now:
            raise CognitionSnapshotError("快照 world_time 与内嵌 PR03 快照时钟不一致")
        ledger = rt.execution_records()
        if consumed_count > len(ledger):
            raise CognitionSnapshotError("认知快照消费进度超过了客观正式账本长度")
        ledger_prefix_ids = [r.event_id.value for r in ledger[:consumed_count]]
        if list(consumed_ids) != ledger_prefix_ids:
            raise CognitionSnapshotError("认知消费进度的事件 ID 序列与客观账本前缀不一致")

        # 消息与投递先解析建索引
        messages: dict[str, Message] = {}
        try:
            for m_data in raw_messages:
                m = Message.from_dict(m_data)
                if m.message_id in messages:
                    raise ValueError(f"message_id 重复：{m.message_id}")
                messages[m.message_id] = m
            deliveries: dict[str, Delivery] = {}
            for d_data in raw_deliveries:
                d = Delivery.from_dict(d_data)
                if d.delivery_id in deliveries:
                    raise ValueError(f"delivery_id 重复：{d.delivery_id}")
                if d.message_id not in messages:
                    raise ValueError(f"投递引用了不存在的消息：{d.message_id}")
                if d.delivery_id != f"{d.message_id}::{d.receiver}":
                    raise ValueError("delivery_id 与 message_id/receiver 组合不一致")
                deliveries[d.delivery_id] = d
        except ValueError as e:
            raise CognitionSnapshotError(f"消息或投递记录不合法：{e}") from e

        # 逐主体恢复内部校验
        minds: dict[str, Mind] = {}
        obs_total = 0
        try:
            for m_data in raw_minds:
                sid = m_data["subject_id"]
                if sid in minds:
                    raise ValueError(f"主体重复：{sid}")
                obs = [ObservationRecord.from_dict(x) for x in m_data["observations"]]
                evs = [EvidenceItem.from_dict(x) for x in m_data["evidence"]]
                revs = [RevisionRecord.from_dict(x) for x in m_data["revisions"]]
                rcpts = [ReceiptRecord.from_dict(x) for x in m_data["receipts"]]
                mind = Mind.populate_verified(
                    sid, str(rt.runtime_id), observations=obs, evidence_items=evs,
                    revisions=revs, receipts=rcpts)
                # 检查快照原 runtime_key 只是非空字符串（恢复后实例有新 runtime_id）
                if not isinstance(m_data.get("runtime_key"), str) or not m_data["runtime_key"]:
                    raise ValueError("runtime_key 必须是非空字符串")
                minds[sid] = mind
                obs_total += len(obs)
        except Exception as e:
            raise CognitionSnapshotError(f"主体认知记录不合法：{e}") from e

        # 跨主体、投递与客观历史绑定检查
        ledger_by_id = {r.event_id.value: (i, r) for i, r in enumerate(ledger)}
        seen_delivery_obs: set[tuple[str, int]] = set()
        seen_receipt_dids: set[str] = set()

        for sid, mind in minds.items():
            for o in mind.observations:
                # 未来观察不得提前登记：事件观察须已消费且时间等于事件时间；消息观察须有已投递回执
                if o.learned_time is None and not (o.source_kind == "initial" and self.world_time is None):
                    raise CognitionSnapshotError(f"观察 {o.observation_id} 缺学习时间")

                if o.source_kind == "event":
                    self._verify_objective_binding(o, ledger, consumed_count, ledger_by_id)
                elif o.source_kind == "message":
                    if o.propagation_ref not in deliveries:
                        raise CognitionSnapshotError("消息观察找不到对应投递记录")
                    d = deliveries[o.propagation_ref]
                    if d.receiver != sid or d.status != "delivered" or d.obs_seq != o.seq:
                        raise CognitionSnapshotError("消息观察与投递的接收者/状态/序号不对应")
                    msg = messages[d.message_id]
                    if not (msg.sent_time <= d.deliver_at <= d.delivered_at):
                        raise CognitionSnapshotError("消息投递时间不满足发送/预计/实际送达顺序")
                    if o.learned_time != d.delivered_at:
                        raise CognitionSnapshotError("消息观察学习时间与投递时间不一致")
                    key = (d.delivery_id, o.seq)
                    if key in seen_delivery_obs:
                        raise CognitionSnapshotError("同一投递对应多条观察")
                    seen_delivery_obs.add(key)
                elif o.source_kind in ("initial", "feedback"):
                    if o.source_event_id is not None or o.propagation_ref is not None:
                        raise CognitionSnapshotError("初始/反馈观察不得携带事件或投递外部引用")
                else:
                    raise CognitionSnapshotError(f"未知观察来源类别：{o.source_kind}")

            # 回执与消息观察、投递一一闭环
            for r in mind.receipts:
                if r.delivery_id not in deliveries:
                    raise CognitionSnapshotError("回执找不到投递记录")
                if r.delivery_id in seen_receipt_dids:
                    raise CognitionSnapshotError("投递记录出现重复回执")
                seen_receipt_dids.add(r.delivery_id)
                d = deliveries[r.delivery_id]
                if d.status != "delivered" or d.receiver != sid or r.message_id != d.message_id:
                    raise CognitionSnapshotError("回执与投递状态/主体/消息不匹配")
                if r.received_time != d.delivered_at:
                    raise CognitionSnapshotError("回执接收时间与投递时间不一致")

        for d in deliveries.values():
            obs_refs = [o for o in minds[d.receiver].observations
                        if o.propagation_ref == d.delivery_id] if d.receiver in minds else []
            if d.status == "delivered":
                if d.obs_seq not in {o.seq for o in obs_refs}:
                    raise CognitionSnapshotError(f"已投递记录缺少对应消息观察：{d.delivery_id}")
                if d.delivery_id not in seen_receipt_dids:
                    raise CognitionSnapshotError(f"已投递记录缺少接收者回执：{d.delivery_id}")
            else:
                # 未送达或失败消息在主体观察/回执里必须零痕迹
                if d.obs_seq is not None or obs_refs:
                    raise CognitionSnapshotError(f"未送达消息泄漏进主体观察：{d.delivery_id}")
                if any(r.delivery_id == d.delivery_id for m in minds.values() for r in m.receipts):
                    raise CognitionSnapshotError("未送达消息产生了接收者回执")

        # 全部校验通过后才构造新引擎并挂载全新容器
        eng = CognitionEngine(rt, visibility_rules=tuple(visibility_rules or ()),
                              policy=policy_obj)
        eng._minds = minds
        eng._messages = messages
        eng._deliveries = deliveries
        eng._pending_queue = PendingQueue()
        for d in deliveries.values():
            if d.status == "pending":
                eng._pending_queue.push(d)
        eng._consumed_count = consumed_count
        eng._consumed_event_ids = list(consumed_ids)
        eng._hist_state = eng._base_hist_state()
        for rec in ledger[:consumed_count]:
            eng._fold_hist_state(rec)
        _ = (registered_rules, registered_fb_rules)  # 规则版本元数据随快照保存，规则代码由调用方注入
        return eng

    def _verify_objective_binding(self, o: ObservationRecord, ledger, consumed_count: int,
                                  ledger_by_id: dict) -> None:
        """认知快照与客观历史的绑定检查（事件 ID 落在已消费前缀内且内容摘要匹配）。"""
        if o.source_event_id is None or o.source_event_id not in ledger_by_id:
            raise CognitionSnapshotError(f"事件观察引用了账本外事件：{o.observation_id}")
        idx, rec = ledger_by_id[o.source_event_id]
        if idx >= consumed_count:
            raise CognitionSnapshotError(f"未来事件被提前登记为已观察：{o.source_event_id}")
        if o.source_event_digest != record_binding_digest(rec):
            raise CognitionSnapshotError(f"事件观察与客观正式记录摘要不符：{o.observation_id}")
        if o.learned_time != rec.world_time:
            raise CognitionSnapshotError(f"事件观察学习时间与世界时间不一致：{o.observation_id}")


def save_cognition_snapshot(snap: CognitionSnapshot, path) -> Path:
    if not isinstance(snap, CognitionSnapshot):
        raise CognitionSnapshotError("只能保存 CognitionSnapshot")
    return save_snapshot(snap, path)


def load_cognition_snapshot(path) -> CognitionSnapshot:
    from simulation.runtime.store import SnapshotIOError
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as e:
        raise SnapshotIOError(f"读认知快照失败：{e}") from e
    try:
        document = json.loads(text)
    except json.JSONDecodeError as e:
        raise CognitionSnapshotError(f"认知快照文件不是合法 JSON：{e}") from e
    snap = CognitionSnapshot.from_document(document)
    snap.restore()  # 加载时即在临时实例上完整验证历史与认知绑定
    return snap


__all__ = ["CognitionSnapshot", "save_cognition_snapshot", "load_cognition_snapshot",
           "COG_KIND", "COG_FORMAT_VERSION"]
