"""主体认知编排器（后台模块）：绑定一个 `Runtime`，负责可见性判定、消息投递与信念更新。

认知引擎读取客观世界（正式执行账本、事件时刻的历史状态、时钟），但**从不写入** Runtime、
不修改 PR03 账本或快照。面向主体的输出只有不可变 `SubjectView`；后台审计通过 `audit.py`。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from simulation.execution.snapshot import ExecutionSnapshot
from simulation.runtime.identity import content_fingerprint
from simulation.runtime.runtime import Runtime
from simulation.runtime.serde import canonical_json

from .belief import (BeliefClaim, BeliefPolicy, EvidenceItem, check_time)
from .errors import CognitionBindingError, CognitionError
from .identity import new_session_id
from .memory import Mind, ReceiptRecord, RevisionRecord
from .message import Delivery, Message, PendingQueue
from .observation import ObservationRecord
from .view import (BeliefGroup, EvidenceView, MessageView, ObservationView,
                   ReferentView, RevisionView, SubjectView)
from .visibility import FeedbackRule, VisibilityRule, extract_event_fields


def record_binding_digest(record) -> str:
    """正式事件记录与认知观察绑定的摘要（快照恢复逐条核对）。"""
    payload = {
        "event_id": record.event_id.value,
        "proposal_digest": record.proposal_digest,
        "world_time": record.world_time,
        "after": [list(row) for row in record.after],
        "deltas": [d.to_dict() for d in record.deltas],
    }
    return content_fingerprint(canonical_json(payload))


def _check_id(value, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise CognitionError(f"{what} 必须是非空字符串，得到 {value!r}")
    return value


def _claims_content(claims: tuple[BeliefClaim, ...], text=None) -> tuple[tuple[str, object], ...]:
    rows = tuple((c.axis, c.subject, c.value, c.negate, c.fact_time) for c in claims)
    items: list[tuple[str, object]] = [("claims", rows)]
    if text is not None:
        items.append(("text", text))
    items.sort(key=lambda kv: kv[0])
    return tuple(items)


def _plan_evidence(ev_seq: int, rev_seq: int, mind: Mind, staged_retracted: set[int],
                   obs: ObservationRecord, update_mode: str, policy: BeliefPolicy,
                   reason: str):
    """纯函数：为一条观察计算要新增的证据、要撤旧的映射与修正记录（不改 Mind）。"""
    if update_mode == "record_only":
        return (), {}, (), ev_seq, rev_seq
    if not obs.claims and update_mode == "correct":
        raise CognitionError("correct 模式必须带有非空信念主张")

    new_ev: list[EvidenceItem] = []
    for claim in obs.claims:
        ft = claim.fact_time if claim.fact_time is not None else obs.fact_time
        new_ev.append(EvidenceItem(
            seq=ev_seq, axis=claim.axis, subject=claim.subject, value=claim.value,
            support=not claim.negate, fact_time=ft, learned_time=obs.learned_time,
            source_obs_seq=obs.seq, visible_origin=obs.visible_origin,
            update_mode=update_mode, rule_id=obs.rule_id, rule_version=obs.rule_version))
        ev_seq += 1

    if update_mode in ("accept", "keep_conflict"):
        return tuple(new_ev), {}, (), ev_seq, rev_seq

    # update_mode == "correct"：只撤旧不删历史，带事实时间防倒退保护
    target_keys = {(c.axis, c.subject) for c in obs.claims if not c.negate}
    neg_keys = {(c.axis, c.subject, c.value) for c in obs.claims if c.negate}
    retracted: set[int] = set()
    for key in sorted(target_keys):
        for old in mind.evidence_for(*key):
            if not old.support or old.retracted_by is not None or old.seq in staged_retracted:
                continue
            new_ft = max((c.fact_time if c.fact_time is not None else obs.fact_time)
                         for c in obs.claims if (c.axis, c.subject) == key)
            if policy.retract_not_newer_fact_time and new_ft is not None \
                    and old.fact_time is not None and old.fact_time > new_ft:
                continue
            retracted.add(old.seq)
    for axis, subject, value in sorted(neg_keys):
        for old in mind.evidence_for(axis, subject):
            if old.value != value or not old.support:
                continue
            if old.retracted_by is not None or old.seq in staged_retracted:
                continue
            if policy.retract_not_newer_fact_time and old.fact_time is not None:
                new_fts = [c.fact_time if c.fact_time is not None else obs.fact_time
                           for c in obs.claims if (c.axis, c.subject, c.value) == (axis, subject, value)]
                if new_fts and max(new_fts) is not None and old.fact_time > max(new_fts):
                    continue
            retracted.add(old.seq)

    retracted_tuple = tuple(sorted(retracted))
    new_ev_tuple = tuple(new_ev)
    revisions = ()
    retractions: dict[int, int] = {}
    if retracted_tuple or new_ev_tuple:
        rev = RevisionRecord(
            seq=rev_seq, learned_time=obs.learned_time, reason=reason or "明确信念修正",
            source_obs_seq=obs.seq, retracted_ev_seqs=retracted_tuple,
            added_ev_seqs=tuple(ev.seq for ev in new_ev_tuple),
            rule_id=obs.rule_id, rule_version=obs.rule_version)
        revisions = (rev,)
        rev_seq += 1
        for es in retracted_tuple:
            retractions[es] = rev.seq
    return new_ev_tuple, retractions, revisions, ev_seq, rev_seq


class _BatchBuilder:
    """把一个逻辑批次内多个主体的变更先纯计算暂存，全部校验通过后一次性写入。"""

    def __init__(self, engine: "CognitionEngine"):
        self.engine = engine
        self._staged: dict[str, dict] = {}
        self._obs_seq: dict[str, int] = {}
        self._ev_seq: dict[str, int] = {}
        self._rev_seq: dict[str, int] = {}
        self._rcpt_seq: dict[str, int] = {}
        self._retracted_staged: dict[str, set[int]] = {}

    def _ensure(self, sid: str) -> dict:
        if sid not in self._staged:
            mind = self.engine._minds.get(sid)
            if mind is not None:
                self._obs_seq[sid] = len(mind.observations) + 1
                self._ev_seq[sid] = max(mind.evidence.keys(), default=0) + 1
                self._rev_seq[sid] = len(mind.revisions) + 1
                self._rcpt_seq[sid] = len(mind.receipts) + 1
                mind_for_plan = mind
            else:
                self._obs_seq[sid] = 1
                self._ev_seq[sid] = 1
                self._rev_seq[sid] = 1
                self._rcpt_seq[sid] = 1
                mind_for_plan = Mind(sid, self.engine._history_ref)
            self._staged[sid] = {
                "mind_for_plan": mind_for_plan,
                "observations": [], "new_evidence": [], "retractions": {},
                "revisions": [], "receipts": [], "referents": {},
            }
            self._retracted_staged[sid] = set()
        return self._staged[sid]

    def plan_observation(self, *, subject_id: str, learned_time, fact_time,
                         observation_type: str, content, claims,
                         source_kind: str, visible_origin: str, actual_origin: str,
                         rule_id: str, rule_version: int, update_mode: str,
                         source_event_id=None, source_event_digest=None,
                         propagation_ref=None, receipt: tuple | None = None,
                         reason: str = "") -> ObservationRecord:
        _check_id(subject_id, "主体 ID")
        box = self._ensure(subject_id)
        obs_seq = self._obs_seq[subject_id]
        self._obs_seq[subject_id] += 1
        obs = ObservationRecord(
            seq=obs_seq, observation_id=f"{subject_id}:obs:{obs_seq}",
            subject_id=subject_id, history_ref=self.engine._history_ref,
            learned_time=learned_time, fact_time=fact_time,
            observation_type=observation_type, content=tuple(content), claims=tuple(claims),
            source_kind=source_kind, visible_origin=visible_origin, actual_origin=actual_origin,
            rule_id=rule_id, rule_version=rule_version, update_mode=update_mode,
            source_event_id=source_event_id, source_event_digest=source_event_digest,
            propagation_ref=propagation_ref)
        mind_plan = box["mind_for_plan"]
        new_ev, retractions, revisions, self._ev_seq[subject_id], self._rev_seq[subject_id] = \
            _plan_evidence(self._ev_seq[subject_id], self._rev_seq[subject_id], box["mind_for_plan"],
                           self._retracted_staged[subject_id], obs, update_mode,
                           self.engine._policy, reason)
        box["observations"].append(obs)
        box["new_evidence"].extend(new_ev)
        box["retractions"].update(retractions)
        self._retracted_staged[subject_id].update(retractions.keys())
        box["revisions"].extend(revisions)
        for c in obs.claims:
            cur = box["referents"].get(c.subject, ())
            box["referents"][c.subject] = tuple(sorted(set(cur) | {c.axis}))
        if receipt is not None:
            rseq = self._rcpt_seq[subject_id]
            self._rcpt_seq[subject_id] += 1
            (r_mid, r_sender, r_sent, r_recv, r_claims, r_text, r_origin) = receipt
            box["receipts"].append(ReceiptRecord(
                seq=rseq, message_id=r_mid, delivery_id=propagation_ref,
                claimed_sender=r_sender, sent_time=r_sent, received_time=r_recv,
                claims=r_claims, text=r_text, visible_origin=r_origin))
        return obs

    def apply(self) -> int:
        # 第一阶段：所有涉及主体全部预校验；任何一家不通过都不写入任何主体
        temp_minds: dict[str, Mind] = {}
        for sid, box in self._staged.items():
            if not box["observations"] and not box["new_evidence"]:
                continue
            target = self.engine._minds.get(sid)
            if target is None:
                target = temp_minds[sid] = Mind(sid, self.engine._history_ref)
            try:
                target.validate_batch(
                    observations=tuple(box["observations"]),
                    new_evidence=tuple(box["new_evidence"]),
                    retractions=dict(box["retractions"]),
                    revisions=tuple(box["revisions"]),
                    receipts=tuple(box["receipts"]),
                    referents=dict(box["referents"]))
            except Exception as e:
                raise CognitionError(f"认知批次预校验失败（未写入任何主体）：{e}") from e

        # 第二阶段：预校验已全部通过，直接无校验落盘
        touched: list[str] = []
        for sid, box in self._staged.items():
            if not box["observations"] and not box["new_evidence"]:
                continue
            target = self.engine._minds.get(sid)
            if target is None:
                target = temp_minds[sid]
                self.engine._minds[sid] = target
            target._write_batch(
                observations=tuple(box["observations"]),
                new_evidence=tuple(box["new_evidence"]),
                retractions=dict(box["retractions"]),
                revisions=tuple(box["revisions"]),
                receipts=tuple(box["receipts"]),
                referents=dict(box["referents"]))
            self.engine._view_cache.pop(sid, None)
            touched.append(sid)
        return len(touched)


class CognitionEngine:
    """绑定一个运行历史实例的主体认知引擎。客观世界的修改仍只能由 PR03 执行器完成。"""

    def __init__(self, runtime: Runtime, *, visibility_rules=(), policy: BeliefPolicy | None = None):
        if not isinstance(runtime, Runtime):
            raise CognitionBindingError(f"认知引擎必须绑定 Runtime，得到 {type(runtime).__name__}")
        self._runtime = runtime
        self._session_id = new_session_id()
        self._policy = policy or BeliefPolicy()
        if not isinstance(self._policy, BeliefPolicy):
            raise CognitionError("policy 必须是 BeliefPolicy")

        self._rules: dict[str, VisibilityRule] = {}
        self._rules_by_event: dict[str, list[VisibilityRule]] = {}
        for rule in visibility_rules:
            if not isinstance(rule, VisibilityRule):
                raise CognitionError("visibility_rules 元素必须是 VisibilityRule")
            if rule.rule_id in self._rules:
                raise CognitionError(f"可见性规则 ID 重复：{rule.rule_id}")
            self._rules[rule.rule_id] = rule
            self._rules_by_event.setdefault(rule.event_type, []).append(rule)
        for rules in self._rules_by_event.values():
            rules.sort(key=lambda r: (-r.priority, r.rule_id))

        self._feedback_rules: dict[str, FeedbackRule] = {}
        self._minds: dict[str, Mind] = {}
        self._view_cache: dict[str, tuple[int, SubjectView]] = {}
        self._consumed_count = 0
        self._consumed_event_ids: list[str] = []
        self._hist_state = self._base_hist_state()

        self._messages: dict[str, Message] = {}
        self._deliveries: dict[str, Delivery] = {}
        self._pending_queue = PendingQueue()

    # ---- 基础属性与后台只读信息 ------------------------------------------

    @property
    def history_ref(self) -> str:
        return str(self._runtime.runtime_id)

    @property
    def _history_ref(self) -> str:
        return str(self._runtime.runtime_id)

    @property
    def policy(self) -> BeliefPolicy:
        return self._policy

    @property
    def consumed_count(self) -> int:
        return self._consumed_count

    @property
    def consumed_event_ids(self) -> tuple[str, ...]:
        return tuple(self._consumed_event_ids)

    def _base_hist_state(self) -> dict:
        out: dict[tuple[str, str], object] = {}
        for (axis, subject), attr in self._runtime.state().attributes.items():
            if attr.resolution in ("determined", "assertion-only") and attr.value is not None:
                out[(axis, subject)] = attr.value
        return out

    def _fold_hist_state(self, rec) -> None:
        for axis, subject, value in rec.after:
            if value is None:
                self._hist_state.pop((axis, subject), None)
            else:
                self._hist_state[(axis, subject)] = value

    def _hist_lookup(self, hist_state: dict, key: tuple[str, str]):
        return hist_state.get(key)

    def created_subjects(self) -> tuple[str, ...]:
        return tuple(sorted(self._minds))

    def created_subject_count(self) -> int:
        return len(self._minds)

    def observations_of(self, subject_id: str) -> tuple[ObservationRecord, ...]:
        mind = self._minds.get(subject_id)
        return tuple(mind.observations) if mind is not None else ()

    def evidence_history(self, subject_id: str) -> tuple[EvidenceItem, ...]:
        """全部信念证据（含已被撤旧的条目，供后台审计追溯）。"""
        mind = self._minds.get(subject_id)
        if mind is None:
            return ()
        return tuple(mind.evidence[k] for k in sorted(mind.evidence))

    def revisions_of(self, subject_id: str) -> tuple[RevisionRecord, ...]:
        mind = self._minds.get(subject_id)
        return tuple(mind.revisions) if mind is not None else ()

    def messages(self) -> tuple[Message, ...]:
        return tuple(self._messages[k] for k in sorted(self._messages))

    def deliveries(self, status: str | None = None) -> tuple[Delivery, ...]:
        items = [self._deliveries[k] for k in sorted(self._deliveries)]
        if status is not None:
            items = [d for d in items if d.status == status]
        return tuple(items)

    def pending_delivery_count(self) -> int:
        """后台审计指标；该值从不出现在 SubjectView 中。"""
        return len(self._pending_queue)

    # ---- 主体实例与初始认知 -----------------------------------------------

    def instantiate_subject(self, subject_id: str) -> None:
        _check_id(subject_id, "主体 ID")
        if subject_id not in self._minds:
            self._minds[subject_id] = Mind(subject_id, self._history_ref)
            self._view_cache.pop(subject_id, None)

    def grant_initial(self, subject_id: str, claims, *, at_time=None,
                      visible_origin: str = "初始背景知识",
                      rule_id: str = "initial-knowledge", rule_version: int = 1,
                      update_mode: str = "accept") -> None:
        claims = tuple(claims)
        if not claims:
            raise CognitionError("初始认知必须提供非空主张")
        learned = at_time if at_time is not None else self._runtime.clock().now
        if learned is not None:
            check_time(learned, "at_time")
        fts = {c.fact_time for c in claims if c.fact_time is not None}
        ftime = next(iter(fts)) if len(fts) == 1 else learned
        builder = _BatchBuilder(self)
        builder.plan_observation(
            subject_id=subject_id, learned_time=learned, fact_time=ftime,
            observation_type="initial", content=_claims_content(claims), claims=claims,
            source_kind="initial", visible_origin=visible_origin,
            actual_origin="initial-grant", rule_id=rule_id, rule_version=rule_version,
            update_mode=update_mode, reason="初始认知修正")
        builder.apply()

    # ---- 正式事件消费（只读客观世界，两阶段原子写入认知） ------------------

    def sync(self) -> int:
        """消费绑定 Runtime 正式执行账本中尚未消费的事件，返回本次消费条数。

        只认 `runtime.execution_records()`（Committed 正式历史）。每条事件单独作为一个
        原子批次：先为所有可见主体算好观察与信念变更并预校验，任一失败则本事件整体不写、
        游标不推进（此前已消费事件不回退、重试不会重复给它们发观察）。
        """
        ledger = self._runtime.execution_records()
        consumed_now = 0
        while self._consumed_count < len(ledger):
            idx = self._consumed_count
            rec = ledger[idx]
            event_id = rec.event_id.value
            if event_id in self._consumed_event_ids:
                self._consumed_count = idx + 1
                continue

            builder = _BatchBuilder(self)
            try:
                available = extract_event_fields(rec)
                best_rule: dict[str, VisibilityRule] = {}
                rules = self._rules_by_event.get(rec.proposal.event_type, ())
                for rule in rules:
                    for recv in rule.candidate_receivers(rec.proposal):
                        if recv in best_rule:
                            continue
                        obs_loc = self._hist_lookup(self._hist_state, ("location", recv))
                        if rule.allows_receiver(rec.proposal, obs_loc):
                            best_rule[recv] = rule
                for subject_id in sorted(best_rule):
                    rule = best_rule[subject_id]
                    content = rule.project_content(available)
                    claims = rule.claims_from_content(content, rec.world_time)
                    builder.plan_observation(
                        subject_id=subject_id, learned_time=rec.world_time,
                        fact_time=rec.world_time, observation_type=rule.observation_type,
                        content=content, claims=claims, source_kind="event",
                        visible_origin=rule.label or rule.observation_type,
                        actual_origin=f"formal-event:{rule.observation_type}",
                        rule_id=rule.rule_id, rule_version=rule.version,
                        update_mode=rule.update_mode, source_event_id=event_id,
                        source_event_digest=record_binding_digest(rec))
            except Exception as e:
                if isinstance(e, CognitionError):
                    raise
                raise CognitionError(
                    f"事件 `{event_id}` 的观察投影失败（该事件未写入认知、游标未推进）：{e}") from e

            try:
                builder.apply()
            except CognitionError as e:
                raise CognitionError(f"事件 `{event_id}` 认知批次提交失败：{e}") from e

            self._fold_hist_state(rec)
            self._consumed_count = idx + 1
            self._consumed_event_ids.append(event_id)
            consumed_now += 1
        return consumed_now

    # ---- 消息传播与延迟投递 ------------------------------------------------

    def send_message(self, *, message_id: str, sender: str, receiver, claims=(),
                     deliver_at, sent_time=None, claimed_sender=None,
                     visible_origin=None, actual_origin=None, text=None,
                     update_mode=None, observation_type: str = "directed_message",
                     rule_id: str = "directed-message", rule_version: int = 1,
                     fact_time=None) -> str:
        """发送消息（创建信封与待投递记录），**绝不**立即更新接收者认知。"""
        _check_id(message_id, "message_id")
        _check_id(sender, "sender")
        if isinstance(receiver, str):
            receivers = (receiver,)
        else:
            receivers = tuple(dict.fromkeys(receiver))
        if not receivers:
            raise CognitionError("消息至少需要一个接收者")
        for r in receivers:
            _check_id(r, "接收者 ID")

        st = self._runtime.clock().now if sent_time is None else sent_time
        check_time(st, "sent_time")
        if st is None:
            raise CognitionError("消息 sent_time 未指定且世界时钟未锚定")
        claims_t = tuple(claims)
        if text is not None and not isinstance(text, str):
            raise CognitionError("消息 text 必须是字符串或 None")

        msg = Message(
            message_id=message_id, sender=sender, claimed_sender=claimed_sender,
            visible_origin=visible_origin or claimed_sender or "来信",
            actual_origin=actual_origin or f"sender:{sender}", sent_time=st,
            fact_time=fact_time,
            claims=claims_t, text=text, observation_type=observation_type,
            rule_id=rule_id, rule_version=rule_version, update_mode=update_mode)

        expected_dids: list[str] = []
        resolved_times: dict[str, float] = {}
        for r in receivers:
            d_at = deliver_at[r] if isinstance(deliver_at, Mapping) else deliver_at
            if d_at is None:
                d_at = st
            check_time(d_at, "deliver_at")
            if d_at < st:
                raise CognitionError(f"消息送达时间 {d_at} 早于发送时间 {st}")
            did = f"{message_id}::{r}"
            expected_dids.append(did)
            resolved_times[did] = d_at

        if message_id in self._messages:
            if self._messages[message_id] != msg:
                raise CognitionError(f"message_id `{message_id}` 已用于不同内容的消息")
            existing_for_msg = {d.message_id for d in self._deliveries.values()}
            if message_id in existing_for_msg:
                missing = [did for did in expected_dids if did not in self._deliveries]
                if missing or set(expected_dids) != {
                        d.delivery_id for d in self._deliveries.values() if d.message_id == message_id}:
                    raise CognitionError(f"message_id `{message_id}` 重复发送时的接收者集合不一致")
                return message_id

        self._messages[message_id] = msg
        for did, r in zip(expected_dids, receivers):
            d = Delivery(delivery_id=did, message_id=message_id, receiver=r,
                         deliver_at=resolved_times[did])
            self._deliveries[did] = d
            self._pending_queue.push(d)
        return message_id

    def _deliver_one(self, delivery_id: str, now) -> bool:
        d = self._deliveries.get(delivery_id)
        if d is None:
            raise CognitionError(f"投递记录不存在：{delivery_id}")
        if d.status != "pending":
            return False  # 去重闸门：已投递或失败投递绝不二次产生认知变化
        if d.deliver_at > now:
            return False
        msg = self._messages[d.message_id]
        update_mode = msg.update_mode or self._policy.default_message_mode
        builder = _BatchBuilder(self)
        obs_content = _claims_content(msg.claims, msg.text)
        rcp_fields = (msg.message_id, msg.claimed_sender, msg.sent_time, now,
                      msg.claims, msg.text, msg.visible_origin)
        obs = builder.plan_observation(
            subject_id=d.receiver,
            learned_time=now,
            fact_time=msg.fact_time if msg.fact_time is not None else msg.sent_time,
            observation_type=msg.observation_type, content=obs_content, claims=msg.claims,
            source_kind="message", visible_origin=msg.visible_origin,
            actual_origin=msg.actual_origin, rule_id=msg.rule_id, rule_version=msg.rule_version,
            update_mode=update_mode, propagation_ref=d.delivery_id, receipt=rcp_fields,
            reason="消息修正认知")
        builder.apply()
        self._deliveries[delivery_id] = replace(d, status="delivered", delivered_at=now,
                                               obs_seq=obs.seq)
        self._pending_queue.discard(delivery_id)
        return True

    def deliver_due(self, to_time=None) -> int:
        """把当前时间 `to_time`（默认运行时世界时钟）之前到期的消息投递出去，返回本次投递条数。"""
        now = to_time if to_time is not None else self._runtime.clock().now
        check_time(now, "to_time")
        if now is None:
            raise CognitionError("当前时间未锚定，无法投递消息")
        due_ids = self._pending_queue.pop_due(now)
        delivered = 0
        for did in due_ids:
            if self._deliver_one(did, now):
                delivered += 1
        return delivered

    def deliver_delivery(self, delivery_id: str, to_time=None) -> bool:
        """按投递 ID 显式触发一次投递（未到时间或已投递返回 False，不重复生效）。"""
        d = self._deliveries.get(delivery_id)
        if d is None:
            raise CognitionError(f"投递记录不存在：{delivery_id}")
        now = to_time if to_time is not None else self._runtime.clock().now
        check_time(now, "to_time")
        if now is None:
            raise CognitionError("当前时间未锚定，无法投递消息")
        return self._deliver_one(delivery_id, now)

    def fail_delivery(self, delivery_id: str) -> None:
        d = self._deliveries.get(delivery_id)
        if d is None:
            raise CognitionError(f"投递记录不存在：{delivery_id}")
        if d.status != "pending":
            return
        self._pending_queue.discard(delivery_id)
        self._deliveries[delivery_id] = replace(d, status="failed")

    # ---- 行动结果反馈（只放行授权可见文本，绝不回传后台原因） ----------------

    def record_action_feedback(self, subject_id: str, result, *,
                               visible_feedback: str, rule: FeedbackRule) -> bool:
        if not isinstance(rule, FeedbackRule):
            raise CognitionError("rule 必须是 FeedbackRule")
        if result.status not in rule.allowed_statuses:
            return False
        _check_id(subject_id, "主体 ID")
        _check_id(visible_feedback, "visible_feedback")
        now = self._runtime.clock().now
        builder = _BatchBuilder(self)
        builder.plan_observation(
            subject_id=subject_id, learned_time=now, fact_time=None,
            observation_type="action_feedback",
            content=(("feedback", visible_feedback),), claims=(),
            source_kind="feedback", visible_origin="行动反馈",
            actual_origin=f"execution-status:{result.status}", rule_id=rule.rule_id,
            rule_version=rule.version, update_mode=rule.update_mode)
        builder.apply()
        return True

    # ---- 主体专用视图 -------------------------------------------------------

    def _active_groups_for(self, mind: Mind) -> list:
        groups = []
        for (axis, subject) in sorted(mind._by_key):
            active = [mind.evidence[es] for es in mind._by_key[(axis, subject)]
                      if mind.evidence[es].retracted_by is None]
            if active:
                groups.append(BeliefGroup(axis, subject, tuple(
                    EvidenceView(f"ev-{ev.seq}", ev.value, ev.support, ev.fact_time,
                                 f"obs-{ev.source_obs_seq}", ev.visible_origin)
                    for ev in active)))
        return groups

    @property
    def runtime(self) -> Runtime:
        """后台访问入口：绑定的运行实例（绝不进入 SubjectView）。"""
        return self._runtime

    def view_for(self, subject_id: str) -> SubjectView:
        """生成（或返回缓存的）该主体不可变视图。纯只读：不为未知主体预建 Mind。"""
        _check_id(subject_id, "主体 ID")
        mind = self._minds.get(subject_id)
        if mind is None:
            return SubjectView(
                subject_id=subject_id, local_version=0, perceived_time=None,
                non_exclusive_axes=self._policy.non_exclusive_axes,
                known_referents=(), beliefs=(), observations=(), messages=(), revisions=())

        ver = mind.local_version
        cached = self._view_cache.get(subject_id)
        if cached is not None and cached[0] == ver:
            return cached[1]

        groups = self._active_groups_for(mind)
        refs = tuple(ReferentView(ref_id, fields)
                     for ref_id, fields in sorted(mind.referents.items()))
        obs_views = tuple(
            ObservationView(f"obs-{o.seq}", o.observation_type, o.learned_time,
                            o.fact_time, o.visible_origin, o.content)
            for o in mind.observations)
        msg_views = tuple(
            MessageView(f"msg-{r.seq}", r.message_id, r.claimed_sender, r.sent_time,
                        r.received_time, r.visible_origin,
                        _claims_content(r.claims, r.text))
            for r in mind.receipts)
        rev_views = tuple(
            RevisionView(f"rev-{r.seq}", r.learned_time, r.reason,
                         tuple(f"ev-{es}" for es in r.retracted_ev_seqs),
                         tuple(f"ev-{es}" for es in r.added_ev_seqs))
            for r in mind.revisions)
        view = SubjectView(
            subject_id=subject_id, local_version=ver, perceived_time=mind.perceived_time,
            non_exclusive_axes=self._policy.non_exclusive_axes,
            known_referents=refs, beliefs=tuple(groups), observations=obs_views,
            messages=msg_views, revisions=rev_views)
        self._view_cache[subject_id] = (ver, view)
        return view

    # ---- 从仅有 PR03 快照起步的显式语义 -------------------------------------

    @classmethod
    def from_pr03_snapshot(cls, pr03_snapshot: ExecutionSnapshot, *,
                           visibility_rules=(), policy: BeliefPolicy | None = None,
                           replay_past: bool = False) -> "CognitionEngine":
        """仅有 PR03 快照、缺失认知记录时的显式入口。

        默认 `replay_past=False`：游标置于已有正式账本末尾，**不向任何主体补投影过去的历史**
        （绝不推定所有主体知道此前全部历史），`_hist_state` 推进到当前历史状态以正确判断未来事件。
        显式 `replay_past=True` 时才按事件发生时的历史可见性重放投影既有正式事件。
        """
        rt = pr03_snapshot.restore()
        eng = cls(rt, visibility_rules=visibility_rules, policy=policy)
        if replay_past:
            eng.sync()
            return eng
        ledger = rt.execution_records()
        for rec in ledger:
            eng._fold_hist_state(rec)
            eng._consumed_event_ids.append(rec.event_id.value)
        eng._consumed_count = len(ledger)
        return eng


__all__ = ["CognitionEngine", "record_binding_digest"]
