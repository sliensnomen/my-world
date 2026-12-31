"""PR10 调度测试夹具（仅测试使用）：环境映射、S04 投递 ID 纯预计算、独立业务取数与非库房微世界。"""
from __future__ import annotations

import tempfile
from pathlib import Path

from simulation import load_world_state
from simulation.cognition import BeliefClaim
from simulation.cognition.message import make_delivery_id
from simulation.execution import EffectiveWorld
from simulation.history import HistoryManager
from simulation.motivation import GoalTemplate, MethodInfo, MotivationStrategy, SubjectProfile
from simulation.motivation.binding import branch_instance_key
from simulation.motivation.model import GoalSpec
from simulation.opportunity import KnownMethod, Window
from simulation.planning import EffectBinding, Guard, Node, PlanTemplate
from simulation.planning.model import compute_plan_id, digest
from simulation.planning.templates import TemplateRegistry
from simulation.runtime import create_runtime

import planning_fixture as fx
from simulation.scheduling import ExternalInput, RunnerConfig

LABEL_TO_ID = {"A": "a", "B": "b", "C": "c"}
ID_TO_LABEL = {"a": "A", "b": "B", "c": "C"}
MSG_LABEL = {"request_transfer": "request", "decline_transfer": "refusal"}


def sid(label: str) -> str:
    return LABEL_TO_ID.get(label, label)


def lbl(subject_id: str) -> str:
    return ID_TO_LABEL.get(subject_id, subject_id)


def precompute_first_request_delivery_id(branch) -> str:
    """按 PR09/PR04 已有公开消息 ID 规则在测试准备时纯计算首次请求的投递 ID（零回调）。"""
    goal_id = GoalSpec(subject_id="a", goal_type="achieve", object_id="lamp", axis="custodian",
                       expected_value="c", deadline=4, window_start=None, window_end=None).goal_id
    plan_id = compute_plan_id("a", goal_id, "pt-relay-custody", 1, 1)
    cmd_id = f"pcmd-{digest(['pr09-cmd', branch_instance_key(branch), plan_id, 'n_send_request', 1])[:32]}"
    mid = f"pm-{digest(['pr09-message-id', cmd_id])[:32]}"
    return make_delivery_id(mid, "b")


def external_input_from_spec(spec: dict, *, branch, index: int):
    kind = spec["kind"]
    at = spec["at"]
    seq = spec.get("source_seq", index)
    if kind == "reschedule_before_delivery" or kind == "reschedule":
        target = spec["target"]
        if target == "first_request_delivery":
            target = precompute_first_request_delivery_id(branch)
        return ExternalInput.reschedule(spec.get("input_id", f"ext-rs-{index}"), at, target,
                                        spec["new_due"], source="fixture-external", source_seq=seq)
    if kind in ("wrong_receipt", "conflict_evidence", "message"):
        if "claims" in spec:
            claims = [BeliefClaim(c[0], c[1], c[2], c[3] if len(c) > 3 else False,
                                  c[4] if len(c) > 4 else at) for c in spec["claims"]]
        else:
            claims = [BeliefClaim("custodian", "lamp", sid(v), False, at)
                      for v in spec["custodian_claims"]]
        return ExternalInput.message(
            spec.get("input_id", f"ext-msg-{index}"), at, sid(spec["to"]), sid(spec["sender"]),
            claims, source="fixture-external", source_seq=seq,
            deliver_at=spec.get("deliver_at", at), update_mode=spec.get("mode", "accept"),
            text=spec.get("text"),
        )
    raise AssertionError(f"测试夹具未知外部输入 kind：{kind!r}")


def build_lamp_setup(env: dict, *, history_id="hist-pr10-lamp"):
    """只根据环境/输入字段构造真实世界、PR09 SessionConfig、RunnerConfig 与初始 schedule（不读 expected）。"""

    mgr, br, _ = fx.make_lamp_world(
        c_place=env["c_place"], visibility_mode=env["visibility"], history_id=history_id)
    scfg = fx.build_session_config(env["b_policy"])
    seats = tuple(sid(s) for s in env.get("seats", ("A", "B")))
    schedule = []
    for i, sig in enumerate(env.get("public_time_signals", ())):
        schedule.append(ExternalInput.time_signal(
            f"sig-{i}-{sig['at']}-{'-'.join(sid(s) for s in sig['to'])}",
            sig["at"], tuple(sid(s) for s in sig["to"]),
            source="public-time-signal", source_seq=i))
    for i, item in enumerate(env.get("external_inputs", ())):
        schedule.append(external_input_from_spec(item, branch=br, index=i))
    rcfg = RunnerConfig(
        session_config=scfg, seats=seats,
        decision_subjects=tuple(sid(s) for s in env["decision_subjects"]) if "decision_subjects" in env else None,
        max_same_time_rounds=env.get("max_same_time_rounds", 32),
        signal_sender=sid(env["signal_sender"]) if "signal_sender" in env else None,
    )
    return mgr, br, rcfg, tuple(schedule)


def business_actual(branch, session) -> dict:
    """从真实 PR09 回执、PR04 信封、PR03 正式执行账本与 EffectiveWorld 交叉取数（不读 runner 自报值）。"""
    receipts = list(session.plan_book.receipts)
    msg_receipts = [r for r in receipts if r.effect_kind == "message"]
    envelopes = {m.message_id: m for m in branch.cognition.messages()}
    msg_ids = [r.message_id for r in msg_receipts]
    assert len(set(msg_ids)) == len(msg_ids), "计划消息回执出现重复 message_id"
    for mid in msg_ids:
        assert mid in envelopes, f"计划消息回执指向不存在的 PR04 信封：{mid}"
    messages = [MSG_LABEL.get(r.action["action_type"], r.action["action_type"]) for r in msg_receipts]

    attempts = []
    committed_from_receipts = []
    for r in receipts:
        if r.effect_kind != "event":
            continue
        params = dict(r.action["params"])
        attempts.append(f"{lbl(r.action['actor'])}>{lbl(params['receiver'])}:{r.result}")
        if r.result == "Committed":
            committed_from_receipts.append(r.event_id)

    exec_records = list(branch.runtime.execution_records())
    for rec in exec_records:
        assert rec.proposal.event_type == "custody_transfer", f"意外非交接正式事件：{rec.proposal.event_type}"
    commits = [f"{lbl(rec.proposal.actor)}>{lbl(rec.proposal.participant('receiver'))}" for rec in exec_records]
    assert set(committed_from_receipts) == {rec.event_id.value for rec in exec_records}, \
        "Committed 回执与 PR03 正式事件账本不一致"

    final_c = EffectiveWorld(branch.runtime).effective("custodian", "lamp").value
    return {
        "messages": messages,
        "attempts": attempts,
        "commits": commits,
        "final_custodian": lbl(final_c),
    }


def build_archive_inquiry_env(*, subject_p="ren", subject_q="yun", topic_id="jade-seal",
                              template_prefix="arc2", t_start=1, t_q_due=3, t_p_due=5,
                              deadline=8, timeout_at=7,
                              answer_value="denied-copy", refusal_value="refused",
                              end_reason_p="archive_refusal_answer_received",
                              end_reason_q="archive_reply_sent"):
    """参数化复用 PR09 非库房微世界结构：可更换主体、物件、模板 ID 与各时间点；不驱动手动时序。"""
    from simulation.planning import SessionConfig

    tmp = Path(tempfile.mkdtemp(prefix="pr10-archive-env-"))
    fx._TEMP_DIRS.append(str(tmp))
    (tmp / "entries").mkdir(parents=True)
    (tmp / "entries" / f"{subject_p}.md").write_text(fx._card(subject_p, "character"), encoding="utf-8")
    (tmp / "entries" / f"{subject_q}.md").write_text(fx._card(subject_q, "character"), encoding="utf-8")
    (tmp / "entries" / f"{topic_id}.md").write_text(fx._card(topic_id, "concept"), encoding="utf-8")
    rt = create_runtime(load_world_state(tmp))
    rt.advance_clock(t_start)
    mgr = HistoryManager()
    br = mgr.create_root(rt, history_id=f"hist-arc-{subject_p}-{template_prefix}",
                         execution_rules=(), visibility_rules=())
    br.grant_initial(subject_p, [BeliefClaim("inquiry_need", topic_id, "need_copy", fact_time=t_start)], at_time=t_start)
    br.grant_initial(subject_q, [BeliefClaim("archive_ready", topic_id, "yes", fact_time=t_start)], at_time=t_start)

    gt_p = GoalTemplate(f"{template_prefix}-gt-ask", 1, "inquire", "archive_answer", "any-answer",
                        f"{template_prefix}-prio-ask", "relation_commitment",
                        trigger_beliefs=(("inquiry_need", topic_id, "need_copy"),),
                        deadline_from="explicit", explicit_deadline=deadline, method_ids=(f"{template_prefix}-m-ask",))
    gt_q = GoalTemplate(f"{template_prefix}-gt-reply", 1, "achieve", "reply_goal_state", "done",
                        f"{template_prefix}-prio-reply", "role_institution",
                        trigger_beliefs=(("inquiry_request", topic_id, "asked"),),
                        deadline_from="explicit", explicit_deadline=deadline,
                        method_ids=(f"{template_prefix}-m-reply",))

    m_ask_id = f"{template_prefix}-m-ask"
    m_reply_id = f"{template_prefix}-m-reply"
    mi_ask = MethodInfo(m_ask_id, f"{template_prefix}-inquiry-message",
                        Window(t_start, t_start, duration=0), duration=1, required_role="inquirer",
                        params=(("receiver", subject_q), ("topic", topic_id),
                                ("request_code", "$param:request_code"), ("deliver_at", t_q_due)))
    mi_reply = MethodInfo(m_reply_id, f"{template_prefix}-inquiry-reply",
                          Window(t_q_due, t_q_due, duration=0), duration=1, required_role="archivist",
                          params=(("receiver", subject_p), ("topic", topic_id),
                                  ("request_code", "$param:request_code"), ("deliver_at", t_p_due)))
    kms = tuple(
        KnownMethod(m.action_type, m.method_id, m.window,
                    params_template=tuple((k, "literal", (v,)) for k, v in m.params))
        for m in (mi_ask, mi_reply)
    )
    ask_type = mi_ask.action_type
    reply_type = mi_reply.action_type
    b_ask = EffectBinding(
        action_type=ask_type, kind="message",
        param_keys=("receiver", "topic", "request_code", "deliver_at"), receiver_param="receiver",
        claims=(("inquiry_request", "$param:topic", "asked", False),
                ("request_code", "$param:topic", "$param:request_code", False)),
        update_mode="accept")
    b_reply = EffectBinding(
        action_type=reply_type, kind="message",
        param_keys=("receiver", "topic", "request_code", "deliver_at"), receiver_param="receiver",
        claims=(("archive_answer", "$param:topic", answer_value, False),
                ("archive_refusal", "$param:request_code", refusal_value, False)),
        update_mode="accept")

    g_ref_ans = Guard(f"{template_prefix}-g-refusal", "message_match",
                      (("axis", "archive_refusal"), ("value", refusal_value), ("subject", "$param:request_code")))
    tpl_p_id = f"{template_prefix}-pt-ask"
    tpl_q_id = f"{template_prefix}-pt-reply"
    pt_p = PlanTemplate(
        template_id=tpl_p_id, version=1, owner_role="inquirer",
        goal_template_id=gt_p.template_id, entry="n_ask",
        param_keys=("request_code",), param_sources=(("request_code", ("public_request_code",)),),
        nodes=(
            Node("n_ask", "send", next="n_await_answer", method_id=m_ask_id, action_type=ask_type),
            Node("n_await_answer", "await", next="n_choose_answer", wake_guards=(g_ref_ans,), timeout_at=timeout_at),
            Node("n_choose_answer", "choose", cases=((g_ref_ans, "n_end_answered"),), else_target="n_end_timeout"),
            Node("n_end_answered", "end", end_reason=end_reason_p),
            Node("n_end_timeout", "end", end_reason=f"{template_prefix}-timeout"),
        ),
    )
    pt_q = PlanTemplate(
        template_id=tpl_q_id, version=1, owner_role="archivist",
        goal_template_id=gt_q.template_id, entry="n_reply",
        param_keys=("request_code",),
        param_sources=(("request_code", ("message_claim_value", "inquiry_request", "asked", "request_code")),),
        nodes=(
            Node("n_reply", "send", next="n_end_q", method_id=m_reply_id, action_type=reply_type),
            Node("n_end_q", "end", end_reason=end_reason_q),
        ),
    )
    registry = TemplateRegistry(methods=(mi_ask, mi_reply), bindings=(b_ask, b_reply))
    registry.register(pt_p)
    registry.register(pt_q)
    prof_p = SubjectProfile(subject_p, roles=("inquirer",), known_object_ids=(topic_id, subject_q),
                            sources=(("relation_commitment", f"{template_prefix}-p"),))
    prof_q = SubjectProfile(subject_q, roles=("archivist",), known_object_ids=(topic_id, subject_p),
                            sources=(("role_institution", f"{template_prefix}-q"),))
    scfg = SessionConfig(
        profiles=(prof_p, prof_q),
        goal_templates_by_subject=((subject_p, (gt_p,)), (subject_q, (gt_q,))),
        methods=(mi_ask, mi_reply), known_methods=kms,
        strategy=MotivationStrategy(), plan_registry=registry, bindings=(b_ask, b_reply),
        repertoire=((subject_p, tpl_p_id, 1, "initial-repertoire", f"{template_prefix}-lib"),
                    (subject_q, tpl_q_id, 1, "initial-repertoire", f"{template_prefix}-lib")),
        time_capacity=1,
    )
    rcfg = RunnerConfig(session_config=scfg, seats=(subject_p, subject_q))
    meta = {
        "subject_p": subject_p, "subject_q": subject_q, "topic_id": topic_id,
        "answer_value": answer_value, "end_reason_p": end_reason_p, "end_reason_q": end_reason_q,
        "t_q_due": t_q_due, "t_p_due": t_p_due, "t_start": t_start, "template_prefix": template_prefix,
    }
    return mgr, br, rcfg, meta


def build_rotation_env(*, subjects=("s1", "s2", "s3"), seats=None, shuffle_cfg=False,
                       times=(1, 2, 3), deliver_later=999):
    """多主体在多个时点同批被外部新信号唤醒，各执行一个计划消息发送；模板发送后回到等待门（不自激）。"""
    from simulation.motivation import GoalTemplate, MethodInfo, MotivationStrategy, SubjectProfile
    from simulation.planning import SessionConfig

    subjects = tuple(subjects)
    seats = tuple(seats) if seats is not None else subjects
    mgr, br, _ = fx.make_lamp_world(history_id=f"hist-rot-{digest([list(subjects), list(seats)])[:12]}")
    # 移除 lamp 世界自带的 a/b 目标影响：使用独立 profiles/goal_templates 仅含 subjects（lamp 世界卡片仍含 a/b 实体作发送者）
    w = Window(times[0], max(times) + 5, duration=0, deadline_basis="departure")
    n_stages = len(times)
    gt_list = []
    # 为简洁统一让所有 send 方法共享同一个 action_type 与 binding（模板图与 method_id 各不相同）
    methods = []
    kms = []
    for idx, sid in enumerate(subjects):
        mid = f"{sid}_m1"
        m_obj = MethodInfo(mid, "rotation_ping", w, duration=1, required_role="r", label=mid,
                           permission_authority="self",
                           params=(("receiver", subjects[(idx + 1) % len(subjects)]), ("item", "lamp"),
                                   ("request_code", "$param:request_code"), ("deliver_at", deliver_later)))
        methods.append(m_obj)
        kms.append(KnownMethod("rotation_ping", mid, w,
                               params_template=tuple((pn, "literal", (pv,)) for pn, pv in m_obj.params)))
    binding = EffectBinding(
        action_type="rotation_ping", kind="message",
        param_keys=("receiver", "item", "request_code", "deliver_at"), receiver_param="receiver",
        claims=(("notify_ping", "$param:item", "$param:request_code", False),),
        update_mode="accept", deliver_offset=1)

    reg = TemplateRegistry(methods=tuple(methods), bindings=(binding,))
    for idx, sid in enumerate(subjects):
        gt = GoalTemplate(f"gt-{sid}", 1, "achieve", "notify_state", "done", f"prio-{idx}", "role_institution",
                          trigger_beliefs=(("duty_ping", "job", "go"),), deadline_from="explicit",
                          explicit_deadline=max(times) + 10, method_ids=(f"{sid}_m1",))
        gt_list.append((sid, gt))
        nodes = []
        for k in range(n_stages):
            send_id = f"n_send_{k + 1}"
            next_id = f"n_await_{k + 2}" if k + 1 < n_stages else "n_end"
            nodes.append(Node(send_id, "send", next=next_id, method_id=f"{sid}_m1", action_type="rotation_ping"))
            if k + 1 < n_stages:
                g_wake = Guard(f"g-wake-{sid}-{k + 2}", "belief_is",
                               (("axis", "tick_stage"), ("subject", str(times[k + 1])), ("value", "yes")))
                nodes.append(Node(next_id, "await", next=f"n_send_{k + 2}", wake_guards=(g_wake,), timeout_at=None))
        nodes.append(Node("n_end", "end", end_reason="rotation_chain_done"))
        tpl = PlanTemplate(template_id=f"pt-{sid}", version=1, owner_role="r", goal_template_id=gt.template_id,
                           entry="n_send_1", nodes=tuple(nodes))
        reg.register(tpl)

    profs = tuple(SubjectProfile(sid, roles=("r",), known_object_ids=("lamp",), sources=(("role_institution", sid),))
                  for sid in subjects)
    profiles_t = profs
    gts_t = tuple((sid, (gt,)) for sid, gt in gt_list)
    rep_t = tuple((sid, f"pt-{sid}", 1, "init", "rot-lib") for sid in subjects)
    if shuffle_cfg:
        profiles_t = tuple(reversed(profiles_t))
        gts_t = tuple(reversed(gts_t))
        rep_t = tuple(reversed(rep_t))
        methods = list(reversed(methods))
        kms = list(reversed(kms))
    scfg = SessionConfig(
        profiles=profiles_t, goal_templates_by_subject=gts_t, methods=tuple(methods), known_methods=tuple(kms),
        strategy=MotivationStrategy(failure_policy="keep_goal", inertia_on_tie=True),
        plan_registry=reg, bindings=(binding,), repertoire=rep_t, time_capacity=1)
    # 初始任务信念注入每个主体本人视图，T1 初次接管即可采纳目标
    for sid in subjects:
        br.grant_initial(sid, [BeliefClaim("duty_ping", "job", "go", False, times[0])], at_time=times[0])
    from simulation.scheduling import ExternalInput, RunnerConfig
    schedule = []
    for t_idx in range(1, len(times)):
        tt = times[t_idx]
        for s_idx, sid in enumerate(subjects):
            schedule.append(ExternalInput.message(
                f"tick-{tt}-{sid}", tt, sid, "env-clock",
                (("tick_stage", str(tt), "yes", False, tt),), source="tick", source_seq=s_idx, deliver_at=tt))
    rcfg = RunnerConfig(session_config=scfg, seats=seats, decision_subjects=seats)
    return mgr, br, rcfg, tuple(schedule)


def build_same_time_letter_env():
    """u1 在 T1 发送 deliver_at=1（同刻到期）的信给 u2；u2 也在 T1 有初次接管回合。用于验证同刻新发信下一轮③才投递。"""
    from simulation.motivation import GoalTemplate, MethodInfo, MotivationStrategy, SubjectProfile
    from simulation.planning import SessionConfig

    m, b, _ = fx.make_lamp_world(history_id="hist-same-time-letter")
    w = Window(1, 1, duration=0, deadline_basis="departure")
    # u2 使用 lamp 世界已有角色之外的独立配置：为 u1/u2 构造轻量主体卡片? 直接用已有 b 作为接收者（重命名语义清晰）
    # 为避免不存在实体卡片疑虑，直接用 lamp 世界的 a 作发送者、b 作接收者，但 b 不采用 lamp 原目标模板（空模板组）
    prof_u1 = SubjectProfile("a", roles=("r",), known_object_ids=("lamp", "b"), sources=(("role_institution", "s"),))
    prof_u2 = SubjectProfile("b", roles=("r",), known_object_ids=("lamp", "a"), sources=(("role_institution", "s"),))
    m1_b = MethodInfo("a_ping", "same_tick_ping", w, duration=1, required_role="r", label="a_ping",
                      permission_authority="self",
                      params=(("receiver", "b"), ("item", "lamp"),
                              ("request_code", "$param:request_code"), ("deliver_at", 1)))
    gt1_b = GoalTemplate("gt-a-ping", 1, "achieve", "notify_state", "done", "prio-a-ping", "role_institution",
                         trigger_beliefs=(("duty_ping", "job", "go"),), deadline_from="explicit", explicit_deadline=4,
                         method_ids=("a_ping",))
    b1_b = EffectBinding(action_type="same_tick_ping", kind="message",
                         param_keys=("receiver", "item", "request_code", "deliver_at"), receiver_param="receiver",
                         claims=(("notify_ping", "$param:item", "$param:request_code", False),), update_mode="accept")
    tpl1_b = PlanTemplate(template_id="pt-a-ping", version=1, owner_role="r", goal_template_id=gt1_b.template_id,
                          entry="n_send", nodes=(Node("n_send", "send", next="n_end", method_id="a_ping", action_type="same_tick_ping"),
                                                 Node("n_end", "end", end_reason="ping_sent")))
    reg2 = TemplateRegistry(methods=(m1_b,), bindings=(b1_b,))
    reg2.register(tpl1_b)
    b.grant_initial("a", [BeliefClaim("duty_ping", "job", "go", False, 1)], at_time=1)
    scfg = SessionConfig(
        profiles=(prof_u1, prof_u2), goal_templates_by_subject=(("a", (gt1_b,)), ("b", ())),
        methods=(m1_b,), known_methods=(KnownMethod("same_tick_ping", "a_ping", w,
                     params_template=tuple((k, "literal", (v,)) for k, v in m1_b.params)),),
        strategy=MotivationStrategy(failure_policy="keep_goal", inertia_on_tie=True),
        plan_registry=reg2, bindings=(b1_b,), repertoire=(("a", "pt-a-ping", 1, "init", "lib"),),
        time_capacity=1)
    from simulation.scheduling import RunnerConfig
    rcfg = RunnerConfig(session_config=scfg, seats=("a", "b"), decision_subjects=("a", "b"))
    return m, b, rcfg


def build_contention_env():
    """同一保管人 b 先后两个独立目标争用同一物品 lamp：T2 转给 a，T3 另一目标再尝试转给 c。"""
    w = Window(2, 4, duration=0, deadline_basis="departure")
    m, b, _ = fx.make_lamp_world(history_id="hist-contention-b")
    m_ba = MethodInfo("b_hand_a", "custody_transfer", w, duration=1, required_role="holder", label="b_hand_a",
                      permission_authority="self", params=(("receiver", "a"), ("item", "lamp"), ("location", "office")))
    m_bc = MethodInfo("b_hand_c", "custody_transfer", w, duration=1, required_role="holder", label="b_hand_c",
                      permission_authority="self", params=(("receiver", "c"), ("item", "lamp"), ("location", "office")))
    gt_ba = GoalTemplate("gt-b-a", 1, "achieve", "custodian", "a", "prio-b-a", "role_institution",
                         trigger_beliefs=(("go_signal_a", "lamp", "go"),), deadline_from="explicit",
                         explicit_deadline=4, method_ids=("b_hand_a",))
    gt_bc = GoalTemplate("gt-b-c", 1, "achieve", "custodian", "c", "prio-b-c", "role_institution",
                         trigger_beliefs=(("go_signal_c", "lamp", "go"),), deadline_from="explicit",
                         explicit_deadline=4, method_ids=("b_hand_c",))
    b_cust = EffectBinding(action_type="custody_transfer", kind="event",
                           param_keys=("receiver", "item", "location"), receiver_param="receiver",
                           item_param="item", location_param="location")
    tpl_ba = PlanTemplate(template_id="pt-ba", version=1, owner_role="holder", goal_template_id="gt-b-a", entry="n1",
                          nodes=(Node("n1", "attempt", next="n_end1", method_id="b_hand_a", action_type="custody_transfer"),
                                 Node("n_end1", "end", end_reason="done_ba")))
    tpl_bc = PlanTemplate(template_id="pt-bc", version=1, owner_role="holder", goal_template_id="gt-b-c", entry="n2",
                          nodes=(Node("n2", "attempt", next="n_end2", method_id="b_hand_c", action_type="custody_transfer"),
                                 Node("n_end2", "end", end_reason="done_bc")))
    reg = TemplateRegistry(methods=(m_ba, m_bc), bindings=(b_cust,))
    reg.register(tpl_ba)
    reg.register(tpl_bc)
    from simulation.motivation import Responsibility
    from simulation.planning import SessionConfig
    prof_b = SubjectProfile("b", roles=("holder",), known_object_ids=("lamp", "a", "c", "office"),
                            responsibilities=(Responsibility("resp-l", "灯职责", "lamp", 4),),
                            sources=(("role_institution", "b"),))
    scfg = SessionConfig(
        profiles=(prof_b,), goal_templates_by_subject=(("b", (gt_ba, gt_bc)),), methods=(m_ba, m_bc),
        known_methods=tuple(KnownMethod("custody_transfer", mm.method_id, w,
                                        params_template=tuple((k, "literal", (v,)) for k, v in mm.params))
                            for mm in (m_ba, m_bc)),
        strategy=MotivationStrategy(failure_policy="keep_goal", inertia_on_tie=True),
        plan_registry=reg, bindings=(b_cust,), repertoire=(("b", "pt-ba", 1, "init", "lib"),
                                                           ("b", "pt-bc", 1, "init", "lib")), time_capacity=1)
    from simulation.scheduling import ExternalInput, RunnerConfig
    rcfg = RunnerConfig(session_config=scfg, seats=("b",))
    sched = (
        ExternalInput.message("go-a", 2, "b", "a", (("go_signal_a", "lamp", "go", False, 2),),
                              deliver_at=2, source="test"),
        ExternalInput.message("go-c", 3, "b", "a", (("go_signal_c", "lamp", "go", False, 3),),
                              deliver_at=3, source="test"),
    )
    return m, b, rcfg, sched


def build_local_wake_env(n: int, *, prefix="u"):
    """N 个已初始化决策者主体：初始均无触发信念，单封定向信只让目标者出现新观察与稳态回合。"""
    from simulation.motivation import GoalTemplate, MethodInfo, MotivationStrategy, SubjectProfile
    from simulation.planning import SessionConfig
    from simulation.scheduling import RunnerConfig

    sids = tuple(f"{prefix}{i}" for i in range(n))
    tmp = Path(tempfile.mkdtemp(prefix=f"pr10-local-wake-{n}-"))
    fx._TEMP_DIRS.append(str(tmp))
    (tmp / "entries").mkdir(parents=True)
    for s in sids:
        (tmp / "entries" / f"{s}.md").write_text(fx._card(s, "character"), encoding="utf-8")
    (tmp / "entries" / "sink.md").write_text(fx._card("sink", "character"), encoding="utf-8")
    (tmp / "entries" / "obj.md").write_text(fx._card("obj", "concept"), encoding="utf-8")
    rt = create_runtime(load_world_state(tmp))
    rt.advance_clock(1)
    mgr = HistoryManager()
    br = mgr.create_root(rt, history_id=f"hist-local-{n}-{digest(list(sids))[:10]}",
                         execution_rules=(), visibility_rules=())

    w = Window(1, 8, duration=0, deadline_basis="departure")
    methods, kms = [], []
    for sid in sids:
        mid = f"{sid}_m"
        mo = MethodInfo(mid, "local_notify", w, duration=1, required_role="r", label=mid,
                        permission_authority="self",
                        params=(("receiver", "sink"), ("item", "obj"), ("request_code", "$param:request_code"),
                                ("deliver_at", 999)))
        methods.append(mo)
        kms.append(KnownMethod("local_notify", mid, w,
                               params_template=tuple((pn, "literal", (pv,)) for pn, pv in mo.params)))
    b_obj = EffectBinding(
        action_type="local_notify", kind="message",
        param_keys=("receiver", "item", "request_code", "deliver_at"), receiver_param="receiver",
        claims=(("echo_local", "$param:item", "$param:request_code", False),), update_mode="accept")
    # 每个主体自己的目标模板与各自唯一方法，互不串用
    gts = []
    reg = TemplateRegistry(methods=tuple(methods), bindings=(b_obj,))
    for sid in sids:
        mid = f"{sid}_m"
        g_i = GoalTemplate(f"gt-{sid}", 1, "achieve", "local_done", "yes", "prio-local", "role_institution",
                           trigger_beliefs=(("need_signal", "obj", "go"),), deadline_from="explicit",
                           explicit_deadline=10, method_ids=(mid,))
        gts.append((sid, (g_i,)))
        tpl = PlanTemplate(template_id=f"pt-{sid}", version=1, owner_role="r", goal_template_id=g_i.template_id,
                           entry="n_send",
                           nodes=(Node("n_send", "send", next="n_end", method_id=mid, action_type="local_notify"),
                                  Node("n_end", "end", end_reason="local_sent")))
        reg.register(tpl)
    profs = tuple(SubjectProfile(sid, roles=("r",), known_object_ids=("obj", "sink"),
                                 sources=(("role_institution", sid),)) for sid in sids)
    scfg = SessionConfig(
        profiles=profs, goal_templates_by_subject=tuple(gts), methods=tuple(methods), known_methods=tuple(kms),
        strategy=MotivationStrategy(failure_policy="keep_goal", inertia_on_tie=True),
        plan_registry=reg, bindings=(b_obj,),
        repertoire=tuple((sid, f"pt-{sid}", 1, "init", "local-lib") for sid in sids), time_capacity=1)
    rcfg = RunnerConfig(session_config=scfg, seats=sids, decision_subjects=sids)
    return mgr, br, rcfg
