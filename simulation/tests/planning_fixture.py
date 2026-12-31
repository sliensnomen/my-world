"""PR09 测试独立环境夹具（只声明世界与公开配置差异，不读取验收预期，不导入旧测试模块）。"""
from __future__ import annotations

import atexit
import shutil
import tempfile
from pathlib import Path

from simulation import load_world_state
from simulation.cognition import BeliefClaim, VisibilityRule
from simulation.execution import EffectiveWorld, EventProposal
from simulation.execution.custody import CustodyTransferRule
from simulation.history import HistoryManager
from simulation.motivation import (GoalTemplate, MethodInfo, MotivationStrategy, Responsibility,
                                  SubjectProfile)
from simulation.opportunity import KnownMethod, Window
from simulation.planning.bindings import EffectBinding
from simulation.planning.model import Guard, Node, PlanTemplate
from simulation.planning.templates import TemplateRegistry, compile_template
from simulation.runtime import create_runtime

ROLE_LABEL = {"a": "A", "b": "B", "c": "C"}
LABEL_ROLE = {"A": "a", "B": "b", "C": "c"}

REQ_AXIS = "lamp_request"
REQ_CODE_AXIS = "request_code"
REQ_TARGET_AXIS = "request_target"
REQ_OPEN_VAL = "open"
REPLY_AXIS = "plan_reply"
REFUSED_VAL = "refused"
TASK_AXIS = "plan_task"
TASK_VAL = "deliver_lamp_to_c"

_PLACES = ("office", "storehouse")
_TEMP_DIRS = []


def _cleanup_temps():
    for d in _TEMP_DIRS:
        shutil.rmtree(d, ignore_errors=True)


atexit.register(_cleanup_temps)


def role_label(entity_id):
    return ROLE_LABEL.get(entity_id, entity_id)


def _card(eid, type_, extra=""):
    lines = [
        f"id: {eid}", f"title: {eid}", f"type: {type_}", "author: pr09-fixture",
        "date: 2026-01-01", "status: canon", "load_bearing: false", "canon_refs: []",
        "conflicts_with: []", "depends_on: []", "superseded_by: null", "ai_assisted: false",
    ]
    if extra:
        lines.append(extra.rstrip("\n"))
    return "---\n" + "\n".join(lines) + "\n---\n\n独立测试夹具世界卡片。\n"


def _ev_card(eid, kind, ws, by=(), to=(), obj=()):
    lines = [
        f"id: {eid}", f"title: {eid}", "type: event", "author: pr09-fixture",
        "date: 2026-01-01", "status: canon", "load_bearing: false",
        f"when_sort: {ws}", "event_kind: " + kind,
    ]
    for name, ids in (("by", by), ("to", to), ("object", obj)):
        if ids:
            lines.append(f"{name}:")
            lines.extend(f"- {x}" for x in ids)
    return "---\n" + "\n".join(lines) + "\n---\n\n事件流水。\n"


def visibility_rules_for(mode="participants"):
    if mode == "participants":
        return (VisibilityRule(rule_id="vr-cust-part", event_type="custody_transfer",
                               observation_type="participant", receiver_mode="roles",
                               match_roles=("actor", "receiver"), visible_fields=("custodian",),
                               claim_axes=("custodian",), update_mode="accept", label="交接参与观察"),)
    if mode == "actor_only":
        return (VisibilityRule(rule_id="vr-cust-actor", event_type="custody_transfer",
                               observation_type="participant", receiver_mode="roles",
                               match_roles=("actor",), visible_fields=("custodian",),
                               claim_axes=("custodian",), update_mode="accept", label="交付者记录"),)
    if mode == "receiver_only":
        return (VisibilityRule(rule_id="vr-cust-rcv", event_type="custody_transfer",
                               observation_type="participant", receiver_mode="roles",
                               match_roles=("receiver",), visible_fields=("custodian",),
                               claim_axes=("custodian",), update_mode="accept", label="接收者观察"),)
    if mode == "none":
        return ()
    raise ValueError(f"未知可见性模式 {mode!r}")


def make_lamp_world(*, c_place="office", visibility_mode="participants", history_id="hist-lamp", extra_items=()):
    """构造独立世界：初始 custodian(lamp)=b，a/b/lamp 在 office，c 在 c_place。初始事实用 0.x 排序号，T1 起算时钟。"""
    tmp = Path(tempfile.mkdtemp(prefix="pr09-world-"))
    _TEMP_DIRS.append(str(tmp))
    entries = tmp / "entries"
    entries.mkdir(parents=True)
    files = {
        "a": _card("a", "character"), "b": _card("b", "character"), "c": _card("c", "character"),
        "office": _card("office", "location"), "storehouse": _card("storehouse", "location"),
        "lamp": _card("lamp", "item"),
        "ev-mv-a": _ev_card("ev-mv-a", "move", 0.1, obj=("a",), to=("office",)),
        "ev-mv-b": _ev_card("ev-mv-b", "move", 0.1, obj=("b",), to=("office",)),
        "ev-mv-c": _ev_card("ev-mv-c", "move", 0.1, obj=("c",), to=(c_place,)),
        "ev-mv-lamp": _ev_card("ev-mv-lamp", "move", 0.1, obj=("lamp",), to=("office",)),
        "ev-init-custody": _ev_card("ev-init-custody", "custody", 0.5, by=("b",), to=("b",), obj=("lamp",)),
    }
    for extra_item in extra_items:
        files[extra_item] = _card(extra_item, "item")
    for name, text in files.items():
        (entries / f"{name}.md").write_text(text, encoding="utf-8")
    ws = load_world_state(tmp)
    rt = create_runtime(ws)
    rt.advance_clock(1)
    ew = EffectiveWorld(rt)
    assert ew.effective("custodian", "lamp").value == "b", "夹具初始保管人必须为 b"
    assert ew.effective("location", "lamp").value == "office" and ew.effective("location", "a").value == "office"
    assert ew.effective("location", "b").value == "office" and ew.effective("location", "c").value == c_place

    mgr = HistoryManager()
    br = mgr.create_root(rt, history_id=history_id, execution_rules=[CustodyTransferRule()],
                         visibility_rules=visibility_rules_for(visibility_mode))
    for sid in ("a", "b"):
        br.grant_initial(sid, [BeliefClaim("custodian", "lamp", "b", fact_time=1)], at_time=1,
                         visible_origin="初始保管记录")
    br.grant_initial("a", [BeliefClaim(TASK_AXIS, "lamp", TASK_VAL, fact_time=1)], at_time=1,
                     visible_origin="公开任务说明")
    br.grant_initial("a", [BeliefClaim("location", "a", "office", fact_time=1)], at_time=1,
                     visible_origin="本人位置")
    return mgr, br, tmp


def send_external_time_signal(branch, *, to_subjects=("a",), at_time, tag="tick"):
    """外部公开报时（不走 PR09 计划书回执计数；经真实 send_message + deliver_due 可见通道投递）。"""
    msgs = []
    for idx, sid in enumerate(to_subjects):
        mid = f"ext-{tag}-{at_time}-{sid}-{idx}"
        branch.send_message(message_id=mid, sender="b" if sid != "b" else "a", receiver=sid,
                            claims=(BeliefClaim("public_time_signal", "public_clock", str(at_time), fact_time=at_time),),
                            deliver_at=at_time, sent_time=min(at_time, branch.runtime.clock().now),
                            update_mode="accept", fact_time=at_time)
        msgs.append(mid)
    return tuple(msgs)


def deliver_external_message(branch, *, sender, receiver, claims, deliver_at, sent_time=None,
                             update_mode="accept", tag="ext", claimed_sender="SENDER"):
    import hashlib
    cs = sender if claimed_sender == "SENDER" else claimed_sender
    payload = repr((sender, receiver, [(c.axis, c.subject, c.value, c.negate, c.fact_time) for c in claims],
                    deliver_at, sent_time, update_mode, tag, cs)).encode("utf-8")
    mid = "ext-m-" + hashlib.sha256(payload).hexdigest()[:20]
    branch.send_message(message_id=mid, sender=sender, receiver=receiver, claims=tuple(claims),
                        deliver_at=deliver_at, sent_time=sent_time, update_mode=update_mode,
                        claimed_sender=cs,
                        fact_time=claims[0].fact_time if claims and claims[0].fact_time is not None else None)
    return mid


def goal_templates():
    gt_a = GoalTemplate("gt-lamp-deliver-c", 1, "achieve", "custodian", "c", "prio-deliver-c", "role_institution",
                        trigger_beliefs=((TASK_AXIS, "lamp", TASK_VAL),), deadline_from="explicit",
                        explicit_deadline=4, method_ids=("request_lamp", "hand_to_C"))
    gt_b_help = GoalTemplate("gt-lamp-help-to-a", 1, "achieve", "custodian", "a", "prio-help-a", "role_institution",
                             trigger_beliefs=((REQ_AXIS, "lamp", REQ_OPEN_VAL),), deadline_from="explicit",
                             explicit_deadline=3, method_ids=("hand_to_A",))
    gt_b_decl = GoalTemplate("gt-lamp-decline", 1, "achieve", "plan_decline", "yes", "prio-decline", "role_institution",
                             trigger_beliefs=((REQ_AXIS, "lamp", REQ_OPEN_VAL),), deadline_from="explicit",
                             explicit_deadline=3, method_ids=("decline_request",))
    return (gt_a, gt_b_help, gt_b_decl)


def method_infos():
    w_req = Window(1, 1, duration=0, deadline_basis="departure")
    w_hc = Window(3, 3, duration=0, deadline_basis="departure")
    w_ba = Window(2, 2, duration=0, deadline_basis="departure")
    w_dec = Window(2, 2, duration=0, deadline_basis="departure")
    ms = [
        MethodInfo("request_lamp", "request_transfer", w_req, duration=1, permission_authority="self",
                   label="request_lamp", required_role="requester",
                   params=(("receiver", "b"), ("item", "lamp"), ("to", "a"),
                           ("request_code", "$param:request_code"), ("deliver_at", 2))),
        MethodInfo("hand_to_C", "custody_transfer", w_hc, duration=1, permission_authority="self",
                   label="hand_to_C", required_role="requester",
                   params=(("receiver", "c"), ("item", "lamp"), ("location", "office"))),
        MethodInfo("hand_to_A", "custody_transfer", w_ba, duration=1, permission_authority="self",
                   label="hand_to_A", required_role="helper",
                   params=(("receiver", "a"), ("item", "lamp"), ("location", "office"))),
        MethodInfo("decline_request", "decline_transfer", w_dec, duration=1, permission_authority="self",
                   label="decline_request", required_role="decliner",
                   params=(("receiver", "a"), ("item", "lamp"), ("request_code", "$param:request_code"),
                           ("deliver_at", 3))),
    ]
    return {m.method_id: m for m in ms}


def known_methods():
    mi = method_infos()
    out = []
    for mid, m in mi.items():
        pt = []
        for k, v in m.params:
            if isinstance(v, str) and v.startswith("$param:"):
                vals = (v,)
            else:
                vals = (v,)
            pt.append((k, "literal", vals))
        out.append(KnownMethod(m.action_type, mid, m.window, stage=m.stage, params_template=tuple(pt)))
    return tuple(out)


def effect_bindings():
    b_req = EffectBinding(
        action_type="request_transfer", kind="message",
        param_keys=("receiver", "item", "to", "request_code", "deliver_at"), receiver_param="receiver",
        claims=((REQ_AXIS, "$param:item", REQ_OPEN_VAL, False),
                (REQ_CODE_AXIS, "$param:item", "$param:request_code", False),
                (REQ_TARGET_AXIS, "$param:item", "$param:to", False)),
        update_mode="accept", deliver_offset=1,
    )
    b_dec = EffectBinding(
        action_type="decline_transfer", kind="message",
        param_keys=("receiver", "item", "request_code", "deliver_at"), receiver_param="receiver",
        claims=((REPLY_AXIS, "$param:request_code", REFUSED_VAL, False),
                ("plan_reply_item", "$param:item", REFUSED_VAL, False)),
        update_mode="accept", deliver_offset=1,
    )
    b_cust = EffectBinding(
        action_type="custody_transfer", kind="event",
        param_keys=("receiver", "item", "location"), receiver_param="receiver",
        item_param="item", location_param="location",
    )
    return (b_req, b_dec, b_cust)


def plan_templates():
    g_hold_self = Guard("g-holding-self", "belief_is", (("axis", "custodian"), ("subject", "lamp"), ("value", "a")))
    # R6 库房协议声明：唤醒与选路共用同一条守卫——在【同一封已投递消息回执】内同时满足：
    # 可见声称来源（$param:reply_counterparty）、当前公开请求号、物件附加命题、双方极性否定极性不匹配排除、有效事实时间窗
    g_refusal_joint = Guard(
        "g-refused-current-req", "message_match",
        (
            ("axis", REPLY_AXIS), ("value", REFUSED_VAL), ("subject", "$param:request_code"), ("negate", False),
            ("claimed_sender", "$param:reply_counterparty"),
            ("extra_claims", (("plan_reply_item", "$param:item_ref", REFUSED_VAL, False),)),
            ("min_claim_fact_time", "$param:request_sent_time"), ("max_claim_fact_time", "$perceived_time"),
        ),
    )
    pt_a = PlanTemplate(
        template_id="pt-relay-custody", version=1, owner_role="requester",
        goal_template_id="gt-lamp-deliver-c", entry="n_send_request",
        param_keys=("request_code", "reply_counterparty", "item_ref", "request_sent_time"),
        param_sources=(
            ("request_code", ("public_request_code",)),
            ("reply_counterparty", ("const", "b")),
            ("item_ref", ("const", "lamp")),
            ("request_sent_time", ("perceived_time",)),
        ),
        nodes=(
            Node("n_send_request", "send", next="n_await_reply", method_id="request_lamp",
                 action_type="request_transfer"),
            Node("n_await_reply", "await", next="n_choose_reply",
                 wake_guards=(
                     g_refusal_joint,
                     Guard("g-wake-holding", "belief_is",
                           (("axis", "custodian"), ("subject", "lamp"), ("value", "a"))),
                 ), timeout_at=3),
            Node("n_choose_reply", "choose",
                 cases=((g_refusal_joint, "n_end_refused"), (g_hold_self, "n_attempt_deliver")),
                 else_target="n_end_timeout"),
            Node("n_attempt_deliver", "attempt", next="n_await_after_attempt", method_id="hand_to_C",
                 action_type="custody_transfer"),
            Node("n_await_after_attempt", "await", next="n_end_after_attempt",
                 wake_guards=(Guard("g-wake-after-final", "belief_is",
                                    (("axis", "custodian"), ("subject", "lamp"), ("value", "c"))),),
                 timeout_at=4),
            Node("n_end_after_attempt", "end", end_reason="plan_relay_route_finished"),
            Node("n_end_refused", "end", end_reason="plan_route_counterpart_refused"),
            Node("n_end_timeout", "end", end_reason="plan_route_timeout_unconfirmed"),
        ),
    )

    pt_b_help = PlanTemplate(
        template_id="pt-help-handover", version=1, owner_role="holder",
        goal_template_id="gt-lamp-help-to-a", entry="n_b_attempt_help",
        nodes=(
            Node("n_b_attempt_help", "attempt", next="n_b_wait_after_hand", method_id="hand_to_A",
                 action_type="custody_transfer"),
            Node("n_b_wait_after_hand", "await", next="n_b_end_help",
                 wake_guards=(Guard("g-b-wake-after", "belief_is",
                                    (("axis", "custodian"), ("subject", "lamp"), ("value", "a"))),),
                 allow_infinite=True),
            Node("n_b_end_help", "end", end_reason="plan_help_route_attempted_and_observed"),
        ),
    )

    pt_b_decl = PlanTemplate(
        template_id="pt-decline-request", version=1, owner_role="holder",
        goal_template_id="gt-lamp-decline", entry="n_b_send_refusal",
        param_keys=("request_code",),
        param_sources=(("request_code", ("message_claim_value", REQ_AXIS, REQ_OPEN_VAL, REQ_CODE_AXIS)),),
        nodes=(
            Node("n_b_send_refusal", "send", next="n_b_end_decline", method_id="decline_request",
                 action_type="decline_transfer"),
            Node("n_b_end_decline", "end", end_reason="plan_route_declined_request"),
        ),
    )
    return (pt_a, pt_b_help, pt_b_decl)


def profiles_by_policy(b_policy="cooperate"):
    gt_a, gt_b_help, gt_b_decl = goal_templates()
    prof_a = SubjectProfile("a", roles=("requester",), known_object_ids=("lamp", "b", "c", "office"),
                            responsibilities=(Responsibility("deliver-duty", "转交职责", "lamp", 4),),
                            sources=(("role_institution", "profile-a"),))
    roles_b = ["holder"]
    gts_b = (gt_b_help,)
    if b_policy == "cooperate":
        roles_b.append("helper")
    elif b_policy == "refuse":
        roles_b.append("decliner")
        gts_b = (gt_b_decl,)
    elif b_policy == "silent":
        pass
    else:
        raise ValueError(f"未知乙策略 {b_policy!r}")
    prof_b = SubjectProfile("b", roles=tuple(roles_b), known_object_ids=("lamp", "a", "c", "office"),
                            responsibilities=(Responsibility("custody-duty", "保管职责", "lamp", 4),),
                            sources=(("role_institution", f"profile-b-{b_policy}"),))
    return {"a": (prof_a, (gt_a,)), "b": (prof_b, gts_b)}


def build_session_config(b_policy="cooperate", *, registry=None, bindings=None, repertoire=None,
                         strategy=None, methods_override=None, known_methods_override=None,
                         time_capacity=1, role_config_version=1):
    from simulation.planning.session import SessionConfig
    pt_a, pt_b_help, pt_b_decl = plan_templates()
    if registry is None:
        methods = tuple(method_infos().values())
        bindings_t = bindings if bindings is not None else effect_bindings()
        registry = TemplateRegistry(methods=methods, bindings=bindings_t)
        for t in (pt_a, pt_b_help, pt_b_decl):
            registry.register(t)
    else:
        bindings_t = tuple(bindings) if bindings is not None else effect_bindings()

    if methods_override is not None:
        mi = methods_override
    else:
        mi_map = method_infos()
        mi = tuple(mi_map.values())
    kms = known_methods_override if known_methods_override is not None else known_methods()

    prof_map = profiles_by_policy(b_policy)
    # 每个乙策略使用其公开角色策略对应的目标模板配置
    gt_map = {
        "a": prof_map["a"][1],
        "b": prof_map["b"][1],
    }
    profiles = (prof_map["a"][0], prof_map["b"][0])

    if repertoire is None:
        rep = [
            ("a", "pt-relay-custody", 1, "initial-repertoire", "task-briefing:pt-relay-custody"),
            ("b", "pt-help-handover", 1, "initial-repertoire", "task-briefing:pt-help-handover"),
        ]
        if b_policy == "refuse":
            rep = [r for r in rep if r[1] != "pt-help-handover"] + [
                ("b", "pt-decline-request", 1, "initial-repertoire", "task-briefing:pt-decline-request")]
        elif b_policy == "silent":
            rep = [r for r in rep if r[0] != "b"]
        repertoire = tuple(rep)

    return SessionConfig(
        profiles=profiles,
        goal_templates_by_subject=tuple((sid, tuple(gts)) for sid, gts in sorted(gt_map.items())),
        methods=tuple(mi),
        known_methods=tuple(kms),
        strategy=strategy or MotivationStrategy(failure_policy="keep_goal", inertia_on_tie=True),
        plan_registry=registry,
        bindings=bindings_t,
        repertoire=tuple(repertoire),
        time_capacity=time_capacity,
        role_config_version=role_config_version,
    )
