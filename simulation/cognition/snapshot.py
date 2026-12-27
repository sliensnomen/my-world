"""认知状态组合快照与恢复：内嵌 PR03 执行快照 + 认知载荷 + 外层完整性。

`restore()` 返回全新的 `CognitionEngine`（绑定新恢复的 `Runtime`），全程先在临时数据上完成
所有一致性与客观历史绑定校验，任何一步失败都不触碰调用方已有实例或账本。
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from simulation.execution.snapshot import ExecutionSnapshot
from simulation.runtime.identity import content_fingerprint
from simulation.runtime.serde import canonical_json
from simulation.runtime.store import save_snapshot

from .belief import BeliefPolicy, EvidenceItem, check_time
from .engine import (CognitionEngine, base_hist_state_for,
                     expected_evidence_signatures, is_valid_retraction_target,
                     record_binding_digest, select_event_rules_for_subjects,
                     sort_rules_for_event, _claims_content)
from .errors import CognitionSnapshotError
from .memory import Mind, ReceiptRecord, RevisionRecord
from .message import Delivery, Message, PendingQueue, make_delivery_id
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
            "delivery_errors": [list(x) for x in engine._delivery_errors],
            "pending_enqueue_seqs": engine._pending_queue.enqueue_seq_map(),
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

    def restore(self, *, visibility_rules=None, feedback_rules=None, policy: BeliefPolicy | None = None,
                allow_rule_change: bool = False) -> CognitionEngine:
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
                                      feedback_rules=feedback_rules, policy=policy,
                                      allow_rule_change=allow_rule_change)
        except CognitionSnapshotError:
            raise
        except Exception as e:
            raise CognitionSnapshotError(f"认知快照内容不合法：{e}") from e
        return eng

    def _build_verified(self, rt, cog_doc, *, visibility_rules, feedback_rules, policy,
                        allow_rule_change) -> CognitionEngine:
        try:
            policy_obj = policy or BeliefPolicy.from_dict(cog_doc["policy"])
            raw_minds = cog_doc["minds"]
            raw_messages = cog_doc["messages"]
            raw_deliveries = cog_doc["deliveries"]
            consumed_count = cog_doc["consumed_count"]
            consumed_ids = tuple(cog_doc["consumed_event_ids"])
            registered_rules = cog_doc["registered_rules"]
            registered_fb_rules = cog_doc["registered_feedback_rules"]
            raw_delivery_errors = cog_doc.get("delivery_errors", [])
            raw_pend_seqs = cog_doc.get("pending_enqueue_seqs")
        except Exception as e:
            raise CognitionSnapshotError(f"认知快照缺字段或结构错误：{e}") from e

        if not isinstance(allow_rule_change, bool):
            raise CognitionSnapshotError("allow_rule_change 必须是 bool")

        # 规则身份与版本核对：版本不同默认拒绝；显式 allow_rule_change 才放行并记录变更
        rule_changes: list[tuple[str, int, int]] = []
        reg_map = {item[0]: item[1] for item in registered_rules}
        fb_reg_map = {item[0]: item[1] for item in registered_fb_rules}
        vr_tuple = tuple(visibility_rules or ())
        fb_tuple = tuple(feedback_rules or ())
        for r in vr_tuple:
            if r.rule_id in reg_map and r.version != reg_map[r.rule_id]:
                if not allow_rule_change:
                    raise CognitionSnapshotError(
                        f"恢复规则 `{r.rule_id}` 版本 {r.version} 与快照记录版本 {reg_map[r.rule_id]} 不兼容；"
                        "如确需换规则请显式传 allow_rule_change=True（将记录版本变更标记）")
                rule_changes.append((r.rule_id, reg_map[r.rule_id], r.version))
        for r in fb_tuple:
            if r.rule_id in fb_reg_map and r.version != fb_reg_map[r.rule_id]:
                if not allow_rule_change:
                    raise CognitionSnapshotError(f"恢复反馈规则 `{r.rule_id}` 版本与快照记录不兼容")
                rule_changes.append((r.rule_id, fb_reg_map[r.rule_id], r.version))
        rule_by_id = {r.rule_id: r for r in vr_tuple}

        if isinstance(consumed_count, bool) or not isinstance(consumed_count, int) or consumed_count < 0:
            raise CognitionSnapshotError("consumed_count 必须是非负整数")

        if self.world_time != rt.clock().now:
            raise CognitionSnapshotError("快照 world_time 与内嵌 PR03 快照时钟不一致")
        ledger = rt.execution_records()
        if consumed_count > len(ledger):
            raise CognitionSnapshotError("认知快照消费进度超过了客观正式账本长度")
        ledger_prefix_ids = [r.event_id.value for r in ledger[:consumed_count]]
        if list(consumed_ids) != ledger_prefix_ids:
            raise CognitionSnapshotError("认知消费进度的事件 ID 序列与客观账本前缀不一致")

        messages: dict[str, Message] = {}
        deliveries: dict[str, Delivery] = {}
        try:
            for m_data in raw_messages:
                m = Message.from_dict(m_data)
                if m.message_id in messages:
                    raise ValueError(f"message_id 重复：{m.message_id}")
                messages[m.message_id] = m
            for d_data in raw_deliveries:
                d = Delivery.from_dict(d_data)
                if d.delivery_id in deliveries:
                    raise ValueError(f"delivery_id 重复：{d.delivery_id}")
                if d.message_id not in messages:
                    raise ValueError(f"投递引用了不存在的消息：{d.message_id}")
                if d.delivery_id != make_delivery_id(d.message_id, d.receiver):
                    raise ValueError("delivery_id 与 message_id/receiver 的结构化编码不一致")
                deliveries[d.delivery_id] = d
        except ValueError as e:
            raise CognitionSnapshotError(f"消息或投递记录不合法：{e}") from e

        # 投递错误审计记录核对
        delivery_errors: list[tuple[str, str]] = []
        for item in raw_delivery_errors:
            if (not isinstance(item, (list, tuple)) or len(item) != 2
                    or not all(isinstance(x, str) and x for x in item)
                    or item[0] not in deliveries):
                raise CognitionSnapshotError(f"delivery_errors 记录非法：{item!r}")
            delivery_errors.append((item[0], item[1]))

        pend_ids_expected = {did for did, d in deliveries.items() if d.status == "pending"}
        if not isinstance(raw_pend_seqs, dict) or set(raw_pend_seqs) != pend_ids_expected:
            raise CognitionSnapshotError("pending_enqueue_seqs 与待投递记录集合不一致")
        pend_seq_vals = []
        for did, seq in raw_pend_seqs.items():
            if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
                raise CognitionSnapshotError("pending_enqueue_seqs 的序号必须是正整数")
            pend_seq_vals.append(seq)
        if len(set(pend_seq_vals)) != len(pend_seq_vals):
            raise CognitionSnapshotError("pending_enqueue_seqs 序号出现重复")

        minds: dict[str, Mind] = {}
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
                if not isinstance(m_data.get("runtime_key"), str) or not m_data["runtime_key"]:
                    raise ValueError("runtime_key 必须是非空字符串")
                minds[sid] = mind
        except Exception as e:
            raise CognitionSnapshotError(f"主体认知记录不合法：{e}") from e

        # 预建一次性索引（O(N) 建索引，避免投递/回执嵌套扫描）
        ledger_by_id = {r.event_id.value: (i, r) for i, r in enumerate(ledger)}
        obs_by_prop_ref: dict[str, list[ObservationRecord]] = {}
        event_obs_by_eid: dict[str, list[tuple[str, ObservationRecord]]] = {}
        receipt_by_did: dict[str, ReceiptRecord] = {}
        receipt_owner: dict[str, str] = {}
        for sid, mind in minds.items():
            for o in mind.observations:
                if o.propagation_ref is not None:
                    obs_by_prop_ref.setdefault(o.propagation_ref, []).append(o)
                if o.source_kind == "event" and o.source_event_id is not None:
                    event_obs_by_eid.setdefault(o.source_event_id, []).append((sid, o))
            for r in mind.receipts:
                if r.delivery_id in receipt_by_did:
                    raise CognitionSnapshotError("同一投递出现多条回执（跨主体或同主体重复）")
                receipt_by_did[r.delivery_id] = r
                receipt_owner[r.delivery_id] = sid

        # P9：有同版本原规则时，复用正常运行的历史状态与规则选择逻辑核验「谁能看见、适用哪条规则」
        rules_by_event_sorted: dict[str, tuple] = {}
        for r in vr_tuple:
            rules_by_event_sorted.setdefault(r.event_type, []).append(r)
        rules_by_event_sorted = {k: sort_rules_for_event(v) for k, v in rules_by_event_sorted.items()}

        verified_keys: set[tuple[str, int]] = set()
        hist_now = base_hist_state_for(rt.state())
        for rec in ledger[:consumed_count]:
            entries = event_obs_by_eid.get(rec.event_id.value, [])
            rules_for_ev = rules_by_event_sorted.get(rec.proposal.event_type, ())
            if entries:
                best_for_ev = select_event_rules_for_subjects(
                    rules_for_ev, rec.proposal,
                    lambda recv: hist_now.get(("location", recv)))
                from .visibility import extract_event_fields
                avail = extract_event_fields(rec)
                for sid, o in entries:
                    rule = rule_by_id.get(o.rule_id)
                    if rule is None or rule.version != o.rule_version:
                        continue  # 无同版本原规则：留给下面的部分验证标记（不计入完整重投影）
                    if o.subject_id not in best_for_ev or best_for_ev[o.subject_id].rule_id != rule.rule_id:
                        raise CognitionSnapshotError(
                            f"观察 {o.observation_id} 的主体 {o.subject_id} 不具备该事件的观察资格或不是胜出规则")
                    if o.rule_version != rule.version or o.observation_type != rule.observation_type:
                        raise CognitionSnapshotError(f"事件观察的规则版本或观察类型与胜出规则不一致：{o.observation_id}")
                    if o.update_mode != rule.update_mode or o.correction_scope is not None:
                        raise CognitionSnapshotError(f"事件观察的更新模式或修正范围与胜出规则不一致：{o.observation_id}")
                    content_fields = [k for k, _ in o.content]
                    if len(set(content_fields)) != len(content_fields) or not set(content_fields) <= set(rule.visible_fields):
                        raise CognitionSnapshotError(f"事件观察含有未授权或重复的可见字段：{o.observation_id}")
                    if tuple(rule.project_content(avail)) != o.content:
                        raise CognitionSnapshotError(f"事件观察内容与声明规则的投影结果不一致：{o.observation_id}")
                    if tuple(rule.claims_from_content(o.content, rec.world_time)) != o.claims:
                        raise CognitionSnapshotError(f"事件观察 claims 不由可见内容生成：{o.observation_id}")
                    verified_keys.add((sid, o.seq))
            for axis, subject, value in rec.after:
                if value is None:
                    hist_now.pop((axis, subject), None)
                else:
                    hist_now[(axis, subject)] = value

        # 跨主体观察校验与 P4 语义关系核对
        verified_proj = 0
        unverified_proj = 0
        for sid, mind in minds.items():
            ev_by_obs: dict[int, list[EvidenceItem]] = {}
            for e in mind.evidence.values():
                ev_by_obs.setdefault(e.source_obs_seq, []).append(e)
            revs_by_obs: dict[int, list[RevisionRecord]] = {}
            for rv in mind.revisions:
                revs_by_obs.setdefault(rv.source_obs_seq, []).append(rv)
            obs_by_seq_local = {o.seq: o for o in mind.observations}

            for o in mind.observations:
                # 时间上限：非初始观察必须有获知时间且不晚于快照世界时间；初始 None 是合法背景知识
                if o.source_kind == "initial":
                    if o.learned_time is not None and (self.world_time is None or o.learned_time > self.world_time):
                        raise CognitionSnapshotError(f"初始观察获知时间 {o.learned_time} 晚于快照世界时间 {self.world_time}")
                else:
                    if o.learned_time is None or (self.world_time is not None and o.learned_time > self.world_time):
                        raise CognitionSnapshotError(
                            f"观察 {o.observation_id} 的获知时间 {o.learned_time} 缺失或晚于快照世界时间 {self.world_time}（拒绝未来信息）")

                if o.source_kind == "event":
                    self._verify_objective_binding(o, ledger, consumed_count, ledger_by_id)
                elif o.source_kind == "message":
                    if o.propagation_ref not in deliveries:
                        raise CognitionSnapshotError("消息观察找不到对应投递记录")
                    d = deliveries[o.propagation_ref]
                    if d.receiver != sid or d.status != "delivered" or d.obs_seq != o.seq:
                        raise CognitionSnapshotError("消息观察与投递的接收者/状态/序号不对应")
                    if o.learned_time != d.delivered_at:
                        raise CognitionSnapshotError("消息观察学习时间与投递时间不一致")
                    m_for_o = messages[d.message_id]
                    eff_m_mode = m_for_o.update_mode if m_for_o.update_mode is not None else policy_obj.default_message_mode
                    if o.update_mode != eff_m_mode or o.correction_scope != m_for_o.correction_scope:
                        raise CognitionSnapshotError(f"消息观察的 update_mode 或 correction_scope 与来源消息不一致：{o.observation_id}")
                elif o.source_kind in ("initial", "feedback"):
                    if o.source_event_id is not None or o.propagation_ref is not None:
                        raise CognitionSnapshotError("初始/反馈观察不得携带事件或投递外部引用")
                    if o.source_kind == "initial" and o.content != _claims_content(o.claims):
                        raise CognitionSnapshotError(f"初始观察内容与其主张 claims 不一致：{o.observation_id}")
                    if o.correction_scope is not None and o.source_kind == "initial":
                        raise CognitionSnapshotError("初始观察不应携带 correction_scope")
                else:
                    raise CognitionSnapshotError(f"未知观察来源类别：{o.source_kind}")

                # P4：观察 claims → 信念证据内容集合严格对应（record_only 必须零证据）
                o_evs = ev_by_obs.get(o.seq, [])
                if o.update_mode == "record_only":
                    if o_evs:
                        raise CognitionSnapshotError(f"record_only 观察被附加了信念证据：{o.observation_id}")
                else:
                    exp_counter = Counter(expected_evidence_signatures(o))
                    act_counter = Counter(
                        (e.axis, e.subject, e.value, e.support, e.fact_time, e.learned_time,
                         e.visible_origin, e.update_mode, e.rule_id, e.rule_version)
                        for e in o_evs)
                    if exp_counter != act_counter:
                        raise CognitionSnapshotError(
                            f"观察 {o.observation_id} 产生的信念证据内容/时间与来源观察主张不对应")

                # P4 / P9：事件观察在完整规则核验块或下面的部分核对里计数
                if o.source_kind == "event":
                    if (sid, o.seq) in verified_keys:
                        verified_proj += 1
                    else:
                        for c in o.claims:
                            if c.negate:
                                continue
                            val = dict(o.content).get(c.axis)
                            if not isinstance(val, tuple) or (c.subject, c.value) not in val:
                                raise CognitionSnapshotError(f"观察主张超出观察可见内容范围：{c} vs {o.content}")
                        unverified_proj += 1

            # P4：修正记录与来源观察、新增证据归属严格对应
            for rev in mind.revisions:
                src_obs = obs_by_seq_local[rev.source_obs_seq]
                if src_obs.update_mode != "correct":
                    raise CognitionSnapshotError(f"非 correct 观察却产生了修正记录：{src_obs.observation_id}")
                if (rev.rule_id != src_obs.rule_id or rev.rule_version != src_obs.rule_version
                        or rev.learned_time != src_obs.learned_time):
                    raise CognitionSnapshotError("修正记录的规则版本或时间与来源观察不一致")
                obs_revs = revs_by_obs.get(src_obs.seq, [])
                if len(obs_revs) != 1:
                    raise CognitionSnapshotError("一条 correct 观察必须对应恰好一条修正记录")
                src_evs = ev_by_obs.get(src_obs.seq, [])
                if {e.seq for e in src_evs} != set(rev.added_ev_seqs) or len(rev.added_ev_seqs) != len(set(rev.added_ev_seqs)):
                    raise CognitionSnapshotError(
                        f"修正记录 added_ev_seqs 与来源观察 {src_obs.observation_id} 新增的证据集合不对应")
                for es in rev.retracted_ev_seqs:
                    old_ev = mind.evidence[es]
                    if not is_valid_retraction_target(policy_obj, src_obs, old_ev):
                        raise CognitionSnapshotError(f"修正记录撤旧了不属于本次修正声明范围的证据：{es}")
            for o in mind.observations:
                if o.update_mode == "correct" and ev_by_obs.get(o.seq) and not revs_by_obs.get(o.seq):
                    raise CognitionSnapshotError(f"correct 观察产生了新证据却缺少修正记录：{o.observation_id}")

            # 回执闭环（先检查回执引用与归属）
            for r in mind.receipts:
                if r.delivery_id not in deliveries:
                    raise CognitionSnapshotError("回执找不到投递记录")
                d = deliveries[r.delivery_id]
                if d.status != "delivered" or d.receiver != sid or r.message_id != d.message_id:
                    raise CognitionSnapshotError("回执与投递状态/主体/消息不匹配")
                if r.received_time != d.delivered_at:
                    raise CognitionSnapshotError("回执接收时间与投递时间不一致")

        # P4：消息原文 ↔ 投递 ↔ 回执 ↔ 消息观察 内容逐项一致；pending/failed 零痕迹
        for d in deliveries.values():
            m = messages[d.message_id]
            obs_list = obs_by_prop_ref.get(d.delivery_id, [])
            r = receipt_by_did.get(d.delivery_id)
            if d.status == "delivered":
                if d.deliver_at > d.delivered_at or m.sent_time > d.deliver_at:
                    raise CognitionSnapshotError("消息投递时间不满足发送/预计/实际送达顺序")
                if len(obs_list) != 1 or obs_list[0].seq != d.obs_seq:
                    raise CognitionSnapshotError(f"已投递记录缺少唯一对应消息观察：{d.delivery_id}")
                o = obs_list[0]
                if o.observation_type != m.observation_type:
                    raise CognitionSnapshotError("消息观察类型与消息通道类型不一致")
                if (r is None or receipt_owner[d.delivery_id] != d.receiver or o.seq not in {x.seq for x in minds[d.receiver].observations}):
                    raise CognitionSnapshotError(f"已投递记录缺少本主体正确回执/观察归属：{d.delivery_id}")
                if (r.claimed_sender != m.claimed_sender or r.sent_time != m.sent_time
                        or r.claims != m.claims or r.text != m.text or r.visible_origin != m.visible_origin):
                    raise CognitionSnapshotError(f"接收者回执内容与原始消息原文不一致：{d.delivery_id}")
                exp_obs_content = _claims_content(m.claims, m.text)
                if (o.claims != m.claims or o.content != exp_obs_content
                        or o.visible_origin != m.visible_origin
                        or o.fact_time != (m.fact_time if m.fact_time is not None else m.sent_time)
                        or o.rule_id != m.rule_id or o.rule_version != m.rule_version):
                    raise CognitionSnapshotError(f"消息观察内容/主张与原始消息不一致：{o.observation_id}")
            else:
                if d.obs_seq is not None or obs_list:
                    raise CognitionSnapshotError(f"未送达消息泄漏进主体观察：{d.delivery_id}")
                if r is not None:
                    raise CognitionSnapshotError("未送达消息产生了接收者回执")

        # 全部校验通过后才构造新引擎并挂载全新容器
        eng = CognitionEngine(rt, visibility_rules=vr_tuple, policy=policy_obj, feedback_rules=fb_tuple)
        eng._minds = minds
        eng._messages = messages
        eng._deliveries = deliveries
        eng._pending_queue = PendingQueue()
        for did in sorted(raw_pend_seqs):
            eng._pending_queue.push(deliveries[did], enqueue_seq=raw_pend_seqs[did])
        eng._consumed_count = consumed_count
        eng._consumed_event_ids = list(consumed_ids)
        eng._consumed_event_set = set(consumed_ids)
        eng._delivery_errors = delivery_errors
        eng._rule_changes = rule_changes
        eng._restoration_info = {
            "mode": "restored",
            "projection_reverified": verified_proj,
            "unverified_projection_count": unverified_proj,
            "level": ("full-rule-projection-checked" if unverified_proj == 0
                      else "partial-projection-not-rerun（部分观察未提供原规则重投影，但已通过字段/主张与来源关系核对）"),
            "rule_changes_applied": len(rule_changes),
        }
        eng._hist_state = eng._base_hist_state()
        for rec in ledger[:consumed_count]:
            eng._fold_hist_state(rec)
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
