#!/usr/bin/env python3
"""simulation/planning（有限条件计划与多主体协作）独立回归套件。

P01 起稳定编号，支持 PLANNING_CASE_ID 与 PLANNING_FILTER；不引 pytest。
"""
from __future__ import annotations

import atexit
import json
import os
import sys
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from types import MappingProxyType

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "simulation" / "tests"))

from simulation import Status  # noqa: E402
from simulation.execution import EffectiveWorld  # noqa: E402
from simulation.cognition import BeliefClaim  # noqa: E402
from simulation.motivation import (MotivationBook, initial_ledger)  # noqa: E402
from simulation.planning.model import canon, digest  # noqa: E402
from simulation.motivation.ledger import GoalLedger  # noqa: E402
from simulation.opportunity import ActionRef, Window, build_subject_input  # noqa: E402
from simulation.runtime.identity import content_fingerprint  # noqa: E402

from simulation.planning import (  # noqa: E402
    EffectBinding, Guard, Node, PlanBook, PlanInstance, PlanTemplate, PlanSession,
    PlanningCrossBranchError, PlanningError, PlanningInputError, PlanningStaleError,
    SessionFrozenError, StepReceipt,
    SubjectPlanInput, TemplateCompileError, TemplateRegistry, build_effect, compile_template,
    project_subject, validate_binding, SubjectStep,
)
from simulation.planning.subject import public_intention_projection  # noqa: E402

import planning_fixture as fx  # noqa: E402


def _expect_exc(exc_types, fn, label):
    try:
        fn()
    except exc_types as e:
        return e
    except Exception as e:
        raise AssertionError(f"字段 {label} 异常类型错误：期望 {exc_types}，实际 {type(e).__name__}: {e}") from e
    raise AssertionError(f"字段 {label} 应抛 {exc_types} 但未抛")


def _unwrap_mapping(d):
    if isinstance(d, MappingProxyType):
        return {k: _unwrap_mapping(v) for k, v in d.items()}
    if isinstance(d, tuple):
        return tuple(_unwrap_mapping(x) for x in d)
    if isinstance(d, list):
        return [_unwrap_mapping(x) for x in d]
    return d


def check_p01_frozen_value_objects_deep_isolation():
    nested = {"tags": ["x", "y"], "meta": {"k": [1, 2]}}
    inst = PlanInstance(
        plan_id="pl-test-1", owner_id="u1", goal_id="g1", template_id="t1", template_version=1,
        template_digest="td", params=(("ctx", nested), ("req", "r1")), node_id="n1",
        request_code="req-1", progress_version=1,
    )
    nested["tags"].append("mutated-outside")
    nested["meta"]["k"].append(99)
    assert inst.param("ctx")["tags"] == ("x", "y") and inst.param("ctx")["meta"]["k"] == (1, 2), \
        f"字段 P01_deep_freeze 外部引用修改影响了内部冻结值：{inst.param('ctx')}"
    import operator
    _expect_exc(TypeError, lambda: operator.setitem(inst.param("ctx"), "z", 1), "P01_mapping_readonly")
    _expect_exc(FrozenInstanceError, lambda: setattr(inst, "node_id", "other"), "P01_frozen_attr")

    d = inst.to_dict()
    d["params"][0][1]["tags"].append("mutate-dict-copy")
    d["params"].append(["new", 1])
    assert inst.param("ctx")["tags"] == ("x", "y") and len(inst.params) == 2, "字段 P01_to_dict_copy to_dict 泄漏可变引用"
    inst2 = PlanInstance.from_dict(inst.to_dict())
    assert inst2.to_dict() == inst.to_dict(), "字段 P01_roundtrip from_dict/to_dict 不一致"

    e1 = PlanInstance.from_dict({**inst.to_dict(), "plan_id": "pl-a", "goal_id": "goal-x"})
    e2 = PlanInstance.from_dict({**inst.to_dict(), "plan_id": "pl-b", "goal_id": "goal-x"})
    _expect_exc(PlanningInputError, lambda: PlanBook(instances=(e1, e2)), "P01_one_active_per_goal")
    e1_sup = replace(e1, status="superseded", end_reason="superseded_by_alternative")
    pb = PlanBook(book_version=1, instances=(e1_sup, e2))
    assert pb.active_for_goal("u1", "goal-x").plan_id == "pl-b" and e1_sup.supersedes is None

    _expect_exc(PlanningInputError, lambda: replace(inst, status="ended", end_reason=None), "P01_end_reason_required")
    g = Guard("g1", "belief_is", (("axis", "custodian"), ("subject", "$self"), ("value", "c")))
    _expect_exc(PlanningInputError, lambda: Guard("g2", "eval_python", (("expr", "1+1"),)), "P01_guard_no_expr")
    _expect_exc(PlanningInputError, lambda: Guard("g3", "belief_is", (("axis", "custodian"),)), "P01_guard_missing_param")


def _tpl_dict():
    return plan_templates()[0].to_dict()


def plan_templates():
    return fx.plan_templates()


def check_p02_template_compile_positive_and_limits():
    mi = tuple(fx.method_infos().values())
    binds = fx.effect_bindings()
    pt_a = plan_templates()[0]
    c1 = compile_template(pt_a, methods=mi, bindings=binds)
    c2 = compile_template(pt_a.to_dict(), methods=list(reversed(mi)), bindings=list(reversed(binds)))
    assert isinstance(c1, PlanTemplate) and c1.to_json() == c2.to_json(), "字段 P02_compile_deterministic 编译结果须与输入顺序无关"

    _expect_exc(TemplateCompileError, lambda: compile_template(pt_a, max_nodes=2), "P02_max_nodes_limit")
    ok_wide = compile_template(pt_a, methods=mi, bindings=binds, limits=__import__(
        "simulation.planning.templates", fromlist=["TemplateLimits"]).TemplateLimits(max_nodes=64, max_edges=100))
    assert ok_wide.template_id == pt_a.template_id

    reg1 = TemplateRegistry(methods=mi, bindings=binds)
    for t in (pt_a, plan_templates()[1], plan_templates()[2]):
        reg1.register(t)
    reg2 = TemplateRegistry(methods=mi, bindings=binds)
    for t in reversed((pt_a, plan_templates()[1], plan_templates()[2])):
        reg2.register(t)
    assert [t.template_id for t in reg1.all()] == [t.template_id for t in reg2.all()], "字段 P02_registry_order 注册顺序不得影响枚举顺序"


def check_p03_template_graph_and_registry_negative():
    base = _tpl_dict()

    def mutate_node(node_id, **kw):
        d = json.loads(json.dumps(base))
        for n in d["nodes"]:
            if n["node_id"] == node_id:
                n.update(kw)
        return d

    # 环（choose -> 回到入口）
    _expect_exc(TemplateCompileError, lambda: compile_template(mutate_node("n_choose_reply", else_target="n_send_request")),
                "P03_cycle_rejected")
    # 最小自循环模板
    loop_tpl = PlanTemplate("t-loop", 1, "role-x", "gt-x", "a1", (
        Node("a1", "await", next="a1", allow_infinite=True), Node("e1", "end", end_reason="end"),
    ))
    _expect_exc(TemplateCompileError, lambda: compile_template(loop_tpl), "P03_self_loop_rejected")

    # 孤儿节点（额外加一个不可达 end）
    orphan_d = json.loads(json.dumps(base))
    orphan_d["nodes"].append({"node_id": "orphan_end", "kind": "end", "end_reason": "unused"})
    _expect_exc(TemplateCompileError, lambda: compile_template(orphan_d), "P03_orphan_rejected")

    # send 后继直接指向 choose（非 await/end）
    _expect_exc(TemplateCompileError, lambda: compile_template(mutate_node("n_send_request", next="n_choose_reply")),
                "P03_send_next_rule")

    # 终点无后继却非 end：把 end 改成 await 无唤醒且 allow_infinite=True 无 next
    _expect_exc(TemplateCompileError, lambda: compile_template(mutate_node("n_end_timeout", kind="await", end_reason=None)),
                "P03_non_end_sink_rejected")

    # 重复 node_id 与空入口
    dup = json.loads(json.dumps(base))
    dup["nodes"] = list(dup["nodes"]) + [dict(dup["nodes"][0])]
    _expect_exc(TemplateCompileError, lambda: compile_template(dup), "P03_dup_node_rejected")
    _expect_exc(TemplateCompileError, lambda: compile_template({**base, "entry": "missing_node"}), "P03_bad_entry")

    # 同号异内容拒绝；同内容重复幂等
    mi = tuple(fx.method_infos().values())
    binds = fx.effect_bindings()
    reg = TemplateRegistry(methods=mi, bindings=binds)
    t0 = reg.register(plan_templates()[0])
    again = reg.register(PlanTemplate.from_dict(plan_templates()[0].to_dict()))
    assert again is t0 and len(reg) == 1, "字段 P03_idempotent_register 同内容重复注册必须幂等"
    modified = {**base, "owner_role": base["owner_role"] + "_other"}
    _expect_exc(TemplateCompileError, lambda: reg.register(modified), "P03_same_id_diff_content")


def check_p04_param_completeness_and_adapter_negative():
    base = _tpl_dict()
    # 守卫引用未声明参数
    d = json.loads(json.dumps(base))
    for n in d["nodes"]:
        if n["node_id"] == "n_choose_reply":
            n["cases"][0]["guard"]["params"].append(["$bad", 1])  # 未知 guard 参数键
    _expect_exc(TemplateCompileError, lambda: compile_template(d), "P04_unknown_guard_param_key")

    d2 = json.loads(json.dumps(base))
    for n in d2["nodes"]:
        if n["node_id"] == "n_choose_reply":
            # 引用未在 param_keys 声明的 $param
            for c in n["cases"]:
                if c["guard"]["guard_id"] == "g-refused-current-req":
                    for pair in c["guard"]["params"]:
                        if pair[0] == "subject":
                            pair[1] = "$param:not_declared"
    _expect_exc(TemplateCompileError, lambda: compile_template(d2), "P04_undeclared_template_param")

    # 绑定 claim 未映射的参数
    _expect_exc(PlanningInputError, lambda: EffectBinding(
        action_type="msg-x", kind="message", param_keys=("receiver", "extra_unused"),
        claims=(("ax", "$param:receiver", "v", False),)), "P04_binding_unmapped_param")
    # 不支持的物理事件类型
    _expect_exc(PlanningInputError, lambda: EffectBinding(
        action_type="relocation", kind="event", param_keys=("receiver", "item", "location"),
        item_param="item", location_param="location"), "P04_unsupported_event_type")

    # attempt 非瞬时 Window.duration>0
    mi_list = list(fx.method_infos().values())
    non_inst = []
    for m in mi_list:
        if m.method_id == "hand_to_C":
            from dataclasses import replace as dc_replace
            non_inst.append(dc_replace(m, window=Window(3, 3, duration=1, deadline_basis="arrival")))
        else:
            non_inst.append(m)
    _expect_exc(TemplateCompileError, lambda: compile_template(plan_templates()[0], methods=non_inst,
                                                               bindings=fx.effect_bindings()),
                "P04_non_instant_attempt_rejected")

    # send 节点配 event 绑定 / 缺方法声明
    _expect_exc(TemplateCompileError, lambda: compile_template(
        plan_templates()[0], methods=tuple(m for m in mi_list if m.method_id != "request_lamp"),
        bindings=fx.effect_bindings()), "P04_missing_method_decl")
    # send 节点误配 event 绑定（把 action_type 声明为 custody_transfer）须在适配类型核对拒绝
    cust_only = EffectBinding(action_type="custody_transfer", kind="event",
                              param_keys=("receiver", "item", "location"),
                              item_param="item", location_param="location")
    # 把 plan 中 send 的 action_type 改成 custody_transfer（send 配 event 绑定）且给 cust MethodInfo
    d_send_ev = json.loads(json.dumps(base))
    for n in d_send_ev["nodes"]:
        if n["node_id"] == "n_send_request":
            n["action_type"] = "custody_transfer"
            n["method_id"] = "hand_to_C"
            n["next"] = "n_await_reply"
    # 同时让入口就是 hand_to_C 的 MethodInfo 窗口满足，但 send 绑 event 适配须拒
    cust_methods = list(mi_list)
    _expect_exc(TemplateCompileError, lambda: compile_template(
        d_send_ev, methods=tuple(cust_methods), bindings=(cust_only,) + tuple(b for b in fx.effect_bindings() if b.action_type != "custody_transfer")),
        "P04_send_event_adapter_mismatch")


def check_p05_validate_binding_and_build_effect():
    b_req = next(b for b in fx.effect_bindings() if b.action_type == "request_transfer")
    w = Window(1, 1, duration=0)
    ar = ActionRef("a", "request_transfer",
                   (("receiver", "b"), ("item", "lamp"), ("to", "a"), ("request_code", "a-rq-1"), ("deliver_at", 2)),
                   "current", w)
    ok = validate_binding(ar, subject_id="a", binding=b_req)
    assert ok.key() == ar.key()
    e1 = build_effect(ar, binding=b_req, command_id="cmd-fixed", clock_now=1)
    e2 = build_effect(ar, binding=b_req, command_id="cmd-fixed", clock_now=1)
    assert e1.digest() == e2.digest(), "字段 P05_deterministic_effect 同输入须产出同消息 ID 与效果摘要"
    claims = [c.to_dict() for c in e1.to_send_kwargs()["claims"]]
    assert any(c["axis"] == "request_code" and c["value"] == "a-rq-1" for c in claims), "公开请求码须进入消息载荷"
    assert e1.to_send_kwargs()["receiver"] == "b" and e1.to_send_kwargs()["deliver_at"] == 2

    wrong_cases = [
        ActionRef("x", "request_transfer", ar.params, "current", w),  # 错 actor
        ActionRef("a", "other_action", ar.params, "current", w),  # 错 action_type
        ActionRef("a", "request_transfer", (("receiver", "b"), ("item", "lamp")), "current", w),  # 漏参
        ActionRef("a", "request_transfer", ar.params + (("extra", 1),), "current", w),  # 多参
    ]
    for i, bad in enumerate(wrong_cases):
        _expect_exc(PlanningInputError, lambda bad=bad: validate_binding(bad, subject_id="a", binding=b_req),
                    f"P05_bad_action_{i}")
    # 换收件人但沿用期望参数
    swapped = ActionRef("a", "request_transfer",
                        (("receiver", "c"), ("item", "lamp"), ("to", "a"), ("request_code", "a-rq-1"), ("deliver_at", 2)),
                        "current", w)
    _expect_exc(PlanningInputError, lambda: validate_binding(
        swapped, subject_id="a", binding=b_req, expected_params=dict(ar.params)), "P05_exact_action_binding")
    # 字典 key 篡改（同 key 换内容）
    forged = ar.to_dict()
    forged["params"] = [["receiver", "c"], ["item", "lamp"], ["to", "a"], ["request_code", "a-rq-1"], ["deliver_at", 2]]
    _expect_exc(PlanningInputError, lambda: validate_binding(forged, subject_id="a", binding=b_req),
                "P05_forged_key_same_key_new_content")

    b_cust = next(b for b in fx.effect_bindings() if b.kind == "event")
    arc = ActionRef("b", "custody_transfer", (("receiver", "a"), ("item", "lamp"), ("location", "office")),
                    "current", Window(2, 2, duration=0))
    ec = build_effect(arc, binding=b_cust, command_id="cmd-evt", clock_now=2)
    prop = ec.proposal
    assert prop.actor == "b" and dict(prop.participants) == {"receiver": "a"} and prop.objects == ("lamp",) and \
        prop.location == "office" and prop.at == 2 and prop.params == () and prop.origin == "decider"
    # 调用者另塞提案被拒绝
    try:
        build_effect(arc, binding=b_cust, command_id="cmd-evt", clock_now=2, proposal=prop)
    except TypeError:
        pass
    else:
        raise AssertionError("字段 P05_no_caller_proposal 调用者另塞 proposal 参数必须被拒绝")


def check_p06_subject_projection_whitelist_and_leaks():
    mgr, br, _ = fx.make_lamp_world()
    view = br.cognition.view_for("a")
    kms = [k for k in fx.known_methods() if k.label in ("request_lamp", "hand_to_C")]
    menu = build_subject_input(view, kms)
    led = initial_ledger("a", str(br.history_id))
    goals = [{"goal_id": "g-1", "state": "adopted", "pursuing": True, "subjective_satisfied": "Unknown",
              "progress_status": "Unknown", "has_commitment": True, "deadline": 4, "object_id": "lamp",
              "axis": "custodian", "expected_value": "c", "method_ids": ["request_lamp"], "pending_review": False,
              "template_id": "gt-lamp-deliver-c"}]
    si = project_subject(subject_id="a", view=view, menu=menu, goals=goals, roles=("requester",))
    assert set(si.to_dict()) == {"subject_id", "view", "menu", "goals", "intention", "plan", "templates", "roles",
                                 "public_seq_hint"}, f"字段 subject_input_equal 主体输入顶层字段超集：{sorted(si.to_dict())}"
    assert isinstance(si, SubjectPlanInput) and si.subject_id == "a"
    si_json = si.to_json()
    for bad_key in ("ledger_digest", "world_state_digest", "branch_runtime_id", "history_ref", "ledger_version"):
        assert f'"{bad_key}"' not in si_json, f"字段 P06_no_backend_key 主体输入泄漏 {bad_key}"

    d = si.to_dict()
    _expect_exc(PlanningInputError, lambda: SubjectPlanInput.from_dict({**d, "extra_field": 1}), "P06_unknown_top_key")
    bad_goals = json.loads(json.dumps(d))
    bad_goals["goals"][0]["world_state_digest"] = "abc"
    _expect_exc(PlanningInputError, lambda: SubjectPlanInput.from_dict(bad_goals), "P06_goal_backend_key")
    bad_plan = json.loads(json.dumps(d))
    bad_plan["plan"] = {"unknown_key": 1}
    _expect_exc(PlanningInputError, lambda: SubjectPlanInput.from_dict(bad_plan), "P06_plan_extra_key")

    _expect_exc(PlanningInputError, lambda: project_subject(subject_id="a", view=view, menu=menu, goals=[led]),
                "P06_reject_raw_ledger")
    _expect_exc(PlanningInputError, lambda: project_subject(subject_id="a", view=br, menu=menu, goals=[]),
                "P06_reject_branch_as_view")

    # 拼接不同视图菜单拒绝
    view_b = br.cognition.view_for("b")
    menu_b = build_subject_input(view_b, kms)
    _expect_exc(PlanningInputError, lambda: project_subject(subject_id="a", view=view, menu=menu_b, goals=[]),
                "P06_spliced_menu_rejected")

    # 外部修改源字典不影响已构造输入
    g0 = json.loads(json.dumps(goals[0]))
    si2 = project_subject(subject_id="a", view=view, menu=menu, goals=[g0], roles=("requester",))
    g0["state"] = "closed"
    assert si2.goals[0]["state"] == "adopted", "字段 P06_external_mutation_isolated 外部字典修改不得影响冻结输入"


def check_p07_minimal_connectivity_t1_t3_and_b_repertoire():
    mgr, br, _ = fx.make_lamp_world(c_place="office", visibility_mode="participants")
    cfg = fx.build_session_config("cooperate")
    sess = PlanSession.start(mgr, str(br.history_id), config=cfg)

    exec_before = br.runtime.execution_count()
    ra1 = sess.review("a")
    la = sess.goal_book.ledger_for("a")
    ea = next(e for e in la.entries if e.goal.template_id == "gt-lamp-deliver-c")
    assert la.entries and ra1.preview.completion == "complete" and ea.state == "adopted" and ea.commitment is not None
    assert ra1.preview.next_step_intention and ra1.preview.next_step_intention["method_id"] == "request_lamp"
    assert ra1.preview.next_step_intention["schedulable_now"] is True
    assert ra1.record.ledger_digest_after == la.content_digest(), "字段 P07_review_applied 回执须对应已应用账本"

    rb0 = sess.review("b")
    assert rb0.preview.next_step_intention is None, "字段 P07_b_no_intention_initial 乙无请求前不得有协作意向"

    # 用真实 PR08 意向 action + bindings.build_effect 生成并入队请求消息（验证接口贯通，stage 3 改走 commit_step）
    b_req = next(b for b in fx.effect_bindings() if b.action_type == "request_transfer")
    act_d = ra1.preview.next_step_intention["action"]
    eff = build_effect(ActionRef.from_dict(act_d), binding=b_req, command_id="manual-req-1",
                       clock_now=br.runtime.clock().now)
    br.send_message(**eff.to_send_kwargs())
    assert br.cognition.pending_delivery_count() == 1 and len(br.cognition.view_for("b").messages) == 0
    rb_q = sess.review("b")
    assert rb_q.preview.next_step_intention is None, "字段 P07_b_enqueue_not_received 已入队未投递时乙不得有协作意向"

    br.advance_clock(2)
    br.deliver_due()
    vb = br.cognition.view_for("b")
    assert vb.belief_status("lamp_request", "lamp", "open") is Status.TRUE and vb.perceived_time == 2
    rb2 = sess.review("b")
    assert rb2.preview.next_step_intention and rb2.preview.next_step_intention["method_id"] == "hand_to_A"
    assert sess.goal_book.ledger_for("b").entries[0].state == "adopted"

    b_cust = next(b for b in fx.effect_bindings() if b.kind == "event")
    eff_ba = build_effect(ActionRef.from_dict(rb2.preview.next_step_intention["action"]), binding=b_cust,
                          command_id="manual-ba-1", clock_now=br.runtime.clock().now)
    rba = br.execute_event(eff_ba.proposal)
    assert rba.status == "Committed"
    va_after = br.cognition.view_for("a")
    assert va_after.belief_status("custodian", "lamp", "a") is Status.TRUE

    br.advance_clock(3)
    fx.send_external_time_signal(br, to_subjects=("a",), at_time=3, tag="t3")
    br.deliver_due()
    va3 = br.cognition.view_for("a")
    assert va3.perceived_time == 3 and va3.belief_status("custodian", "lamp", "a") is Status.TRUE
    ra3 = sess.review("a")
    la3 = sess.goal_book.ledger_for("a")
    ea3 = next(e for e in la3.entries if e.goal.goal_id == ea.goal_id)
    assert ra3.preview.next_step_intention and ra3.preview.next_step_intention["method_id"] == "hand_to_C"
    assert ra3.preview.next_step_intention["for_goal_id"] == ea.goal_id and ea3.goal_id == ea.goal_id
    assert ea3.state == "adopted" and ea3.commitment is not None, "同目标重审不得换目标 ID 或丢承诺"
    assert br.runtime.execution_count() == exec_before + 1, "字段 P07_review_no_world_write 审议本身不得写世界"


def check_p08_unique_session_and_frozen_guard():
    mgr, br, _ = fx.make_lamp_world()
    cfg = fx.build_session_config("cooperate")
    sess = PlanSession.start(mgr, str(br.history_id), config=cfg)
    _expect_exc(SessionFrozenError, lambda: PlanSession.start(mgr, str(br.history_id), config=cfg),
                "P08_unique_active_session_per_branch")
    sess.review("a")
    mgr.freeze(str(br.history_id))
    _expect_exc(SessionFrozenError, lambda: sess.review("a"), "P08_frozen_branch_review_rejected")
    _expect_exc(PlanningError, lambda: PlanSession.start(mgr, "nonexistent-history", config=fx.build_session_config()), "P08_unknown_branch_start")


def check_p09_public_intention_whitelist_and_no_user_preview():
    mgr, br, _ = fx.make_lamp_world()
    cfg = fx.build_session_config("cooperate")
    sess = PlanSession.start(mgr, str(br.history_id), config=cfg)
    r = sess.review("a")
    ni = dict(r.preview.next_step_intention)
    ni["backend_note"] = "internal-only"
    pub = public_intention_projection(ni)
    assert set(pub) == {"for_goal_id", "method_id", "action_type", "action_key", "action"}, \
        f"字段 P09_intention_whitelist 意向公开字段超集：{sorted(pub)}"
    for bad_kw in ("preview", "subject_input", "ledger"):
        _expect_exc(PlanningInputError, lambda kw=bad_kw: sess.review("a", **{kw: object()}), f"P09_no_user_{bad_kw}")


def check_p10_review_zero_budget_and_unchanged_reapply():
    mgr, br, _ = fx.make_lamp_world()
    cfg = fx.build_session_config("cooperate")
    sess = PlanSession.start(mgr, str(br.history_id), config=cfg)
    sess.review("a")
    v0 = sess.goal_book.ledger_for("a").ledger_version
    r_unchanged = sess.review("a")
    assert r_unchanged.preview.completion == "complete" and sess.goal_book.ledger_for("a").ledger_version >= v0
    assert sess.current_public_intention("a") is not None, "有效非零重审后应有公开意向可读"

    r_zero = sess.review("a", review_budget=0)
    assert r_zero.preview.completion == "budget-exhausted" and r_zero.preview.reviews_performed == 0
    assert r_zero.preview.next_step_intention is None and sess.current_public_intention("a") is None, \
        "字段 P10_zero_budget_no_intention review_budget=0 不得产出可执行意向"
    _expect_exc(PlanningInputError, lambda: sess.review("a", review_budget=-1), "P10_negative_budget_rejected")


def _choose(si):
    from simulation.planning.policy import choose_step
    return choose_step(si)


def _mk_plan_pub(node_id, *, goal_id="g-goal", template_id="t-route", template_version=1, status="active",
                 params=None, request_code="rc-1", progress_version=1):
    return {
        "plan_id": "pl-unit-" + node_id, "template_id": template_id, "template_version": template_version,
        "goal_id": goal_id, "node_id": node_id, "progress_version": progress_version,
        "request_code": request_code, "used_attempts": 0, "status": status, "end_reason": None,
        "supersedes": None, "params": [list(x) for x in (params or ())], "public_seq": 1,
        "subject_progress": None, "template_source": "test-repertoire",
    }


def _si_for_view(view, *, plan=None, templates=(), roles=("r",), goals=None, intention=None, pub_seq=1):
    menu = build_subject_input(view, ())
    return project_subject(subject_id=view.subject_id, view=view, menu=menu,
                           goals=(goals if goals is not None else []), intention=intention,
                           plan=plan, templates=templates, roles=roles, public_seq_hint=pub_seq)


def check_p11_four_value_choose_and_order_invariance():
    from simulation.cognition import BeliefClaim
    mgr, br, _ = fx.make_lamp_world()
    base_tpl = PlanTemplate(
        template_id="t-route", version=1, owner_role="r", goal_template_id="gt-r", entry="c0",
        nodes=(
            Node(
                "c0", "choose",
                cases=(
                    (Guard("gA", "belief_is", (("axis", "flag_a"), ("subject", "obj"), ("value", "yes"))), "e_a"),
                    (Guard("gB", "belief_is", (("axis", "flag_b"), ("subject", "obj"), ("value", "yes"))), "e_b"),
                ),
                else_target="e_else",
            ),
            Node("e_a", "end", end_reason="reason-a"), Node("e_b", "end", end_reason="reason-b"),
            Node("e_else", "end", end_reason="reason-else"),
        ),
    )

    def view_for_tag(tag, claims_a, claims_b):
        at = {"flag_a": claims_a, "flag_b": claims_b}
        sid = "u_" + tag
        for ax, cl in at.items():
            if cl is not None:
                br.grant_initial(sid, cl, at_time=1, visible_origin=f"src-{tag}-{ax}", update_mode="keep_conflict")
        return br.cognition.view_for(sid)

    C = BeliefClaim
    # 1) 唯一 True + 其余 False -> 前进
    v1 = view_for_tag("tf", [C("flag_a", "obj", "yes", False, 1)], [C("flag_b", "obj", "yes", True, 1)])
    lt = [{"template": base_tpl.to_dict(), "source": "test", "source_ref": "s1"}]
    s1 = _choose(_si_for_view(v1, plan=_mk_plan_pub("c0"), templates=lt))
    assert s1.selection_type == "end" and s1.end_reason == "reason-a", f"字段 P11_true_advances 结果 {s1.to_dict()}"

    # 2) 唯一 True + 竞争 Unknown -> 等待；声明互斥组时才排除 Unknown
    v2 = view_for_tag("tu", [C("flag_a", "obj", "yes", False, 1)], None)
    s2 = _choose(_si_for_view(v2, plan=_mk_plan_pub("c0"), templates=lt))
    assert s2.selection_type == "wait" and s2.guard_status == "Unknown" and s2.wait_reason == "guard_unknown", "字段 P11_unknown_waits Unknown 竞争须等待"
    tpl_mutex = replace(base_tpl, nodes=tuple(
        replace(n, exclusive_group="grp") if n.node_id == "c0" else n for n in base_tpl.nodes))
    s2m = _choose(_si_for_view(v2, plan=_mk_plan_pub("c0"), templates=[{"template": tpl_mutex.to_dict(), "source": "t", "source_ref": "s"}]))
    assert s2m.selection_type == "end" and s2m.end_reason == "reason-a"

    # 3) 两个 True -> ambiguous，不看列表先后
    v3 = view_for_tag("tt", [C("flag_a", "obj", "yes", False, 1)], [C("flag_b", "obj", "yes", False, 1)])
    s3 = _choose(_si_for_view(v3, plan=_mk_plan_pub("c0"), templates=lt))
    assert s3.selection_type == "ambiguous" and s3.node_id == "c0", f"字段 P11_two_true_ambiguous 两个 True 必须 ambiguous：{s3.selection_type}"
    t_rev = json.loads(json.dumps(base_tpl.to_dict()))
    t_rev["nodes"] = list(reversed(t_rev["nodes"]))
    for n in t_rev["nodes"]:
        if n["kind"] == "choose":
            n["cases"] = list(reversed(n["cases"]))
    s3b = _choose(_si_for_view(v3, plan=_mk_plan_pub("c0"), templates=[{"template": t_rev, "source": "test", "source_ref": "s1"}]))
    assert s3b.to_json() == s3.to_json(), "字段 P11_case_order_invariant 交换 cases/节点顺序输出须一致"

    # 4) Both 进冲突待审，绝不走 else，也不当拒绝
    v4 = view_for_tag("both", [C("flag_a", "obj", "yes", False, 1), C("flag_a", "obj", "yes", True, 1)],
                      [C("flag_b", "obj", "yes", True, 1)])
    s4 = _choose(_si_for_view(v4, plan=_mk_plan_pub("c0"), templates=lt))
    assert s4.selection_type == "conflict" and s4.guard_status == "Both" and s4.wait_reason == "conflict_guard" and \
        s4.end_reason is None, f"字段 guard_status Both 必须冲突待审不得走 else：{s4.to_dict()}"

    # 5) 全 False 仅允许显式 else；无 else 保持等待
    v5 = view_for_tag("ff", [C("flag_a", "obj", "yes", True, 1)], [C("flag_b", "obj", "yes", True, 1)])
    s5 = _choose(_si_for_view(v5, plan=_mk_plan_pub("c0"), templates=lt))
    assert s5.selection_type == "end" and s5.end_reason == "reason-else"
    tpl_no_else = replace(base_tpl, nodes=tuple(
        replace(n, else_target=None) if n.node_id == "c0" else n for n in base_tpl.nodes))
    s5b = _choose(_si_for_view(v5, plan=_mk_plan_pub("c0"), templates=[{"template": tpl_no_else.to_dict(), "source": "t", "source_ref": "s"}]))
    assert s5b.selection_type == "wait" and s5b.wait_reason == "all_false_no_else" and s5b.node_id == "c0"

    # 同视图重复 choose_step 等选择
    outs = {_choose(_si_for_view(v1, plan=_mk_plan_pub("c0"), templates=lt)).to_json() for _ in range(10)}
    assert len(outs) == 1, "字段 P11_same_view_same_choice 同视图须等选择"


def check_p12_template_selection_repertoire_tie_priority_role():
    from simulation.cognition import BeliefClaim
    mgr, br, _ = fx.make_lamp_world()
    br.grant_initial("u1", [BeliefClaim("bg", "obj", "yes", False, 1)], at_time=1)
    view = br.cognition.view_for("u1")
    goal = {"goal_id": "g-goal", "state": "adopted", "pursuing": True, "subjective_satisfied": "Unknown",
            "progress_status": "Unknown", "has_commitment": True, "deadline": 5, "object_id": "lamp",
            "axis": "custodian", "expected_value": "x", "method_ids": [], "pending_review": False,
            "template_id": "gt-common"}
    t1 = PlanTemplate("tpl-1", 1, "role-r", "gt-common", "e1", (Node("e1", "end", end_reason="end-t1"),), priority=None)
    t2 = PlanTemplate("tpl-2", 1, "role-r", "gt-common", "e2", (Node("e2", "end", end_reason="end-t2"),), priority=None)

    # M15 未学模板不使用（只给 t1 时即便环境有 t2 也只选 t1；什么都没学时不选任何模板）
    s_only1 = _choose(_si_for_view(view, plan=None, templates=[{"template": t1.to_dict(), "source": "init", "source_ref": "src1"}],
                                   roles=("role-r",), goals=[goal]))
    assert s_only1.template_id == "tpl-1" and s_only1.selection_type == "end" and s_only1.end_reason == "end-t1"
    s_none = _choose(_si_for_view(view, plan=None, templates=[], roles=("role-r",), goals=[goal]))
    assert s_none.selection_type == "wait" and s_none.wait_reason == "no_learned_template" and s_none.template_id is None, \
        "字段 repertoire_boundary 未学任何模板时不得选择"

    # 两个相容无优先序 -> 平手未决不取首项，且换序不变
    lt12 = [{"template": t1.to_dict(), "source": "init", "source_ref": "s1"},
            {"template": t2.to_dict(), "source": "init", "source_ref": "s2"}]
    stie = _choose(_si_for_view(view, plan=None, templates=lt12, roles=("role-r",), goals=[goal]))
    assert stie.selection_type == "undecided" and stie.wait_reason == "template_tie" and stie.template_id is None, \
        f"字段 P12_template_tie 平手须未决：{stie.to_dict()}"
    stie_rev = _choose(_si_for_view(view, plan=None, templates=list(reversed(lt12)), roles=("role-r",), goals=[goal]))
    assert stie_rev.to_json() == stie.to_json()

    # 公开优先序生效；同优先仍平手
    t1p = replace(t1, priority=5)
    t2p = replace(t2, priority=2)
    sprio = _choose(_si_for_view(view, plan=None, templates=[{"template": t2p.to_dict(), "source": "i", "source_ref": "2"},
                                                             {"template": t1p.to_dict(), "source": "i", "source_ref": "1"}],
                                 roles=("role-r",), goals=[goal]))
    assert sprio.template_id == "tpl-1" and sprio.selection_type == "end"
    stie2 = _choose(_si_for_view(view, plan=None,
                                 templates=[{"template": t1p.to_dict(), "source": "i", "source_ref": "1"},
                                            {"template": replace(t2, priority=5).to_dict(), "source": "i", "source_ref": "2"}],
                                 roles=("role-r",), goals=[goal]))
    assert stie2.selection_type == "undecided"

    # 角色资格过滤与目标未采纳过滤
    s_role = _choose(_si_for_view(view, plan=None, templates=lt12, roles=("other-role",), goals=[goal]))
    assert s_role.wait_reason == "no_learned_template"
    goal_cand = dict(goal, state="considered", pursuing=False, has_commitment=False)
    s_cand = _choose(_si_for_view(view, plan=None, templates=lt12, roles=("role-r",), goals=[goal_cand]))
    assert s_cand.wait_reason == "no_learned_template"


def check_p13_preview_step_ten_times_zero_side_effects():
    mgr, br, _ = fx.make_lamp_world()
    sess = PlanSession.start(mgr, str(br.history_id), config=fx.build_session_config("cooperate"))
    sess.review("a")
    before = {
        "msgs": len(br.cognition.messages()), "pend": br.cognition.pending_delivery_count(),
        "exec": br.runtime.execution_count(), "clock": br.runtime.clock().now,
        "ledger_v": sess.goal_book.ledger_for("a").ledger_version,
        "plan_book_json": __import__("json").dumps(sess.plan_book.to_dict(), sort_keys=True),
        "ledger_digest": sess.goal_book.ledger_for("a").content_digest(),
    }
    previews = [sess.preview_step("a") for _ in range(10)]
    assert len({p.to_json() for p in previews}) == 1, "字段 preview_side_effects 十次预览输出必须一致"
    sp = previews[0]
    assert sp.step.selection_type == "send" and sp.step.action is not None and sp.ticket is not None
    assert not hasattr(sp.step, "ticket") and "ticket" not in sp.step.to_dict() and "command_id" not in sp.step.to_dict()
    for f in ("command_id", "branch_runtime_id", "session_generation", "ledger_digest", "view_fingerprint",
              "menu_fingerprint", "template_digest", "effect_digest", "execution_prefix_digest", "step_json"):
        assert getattr(sp.ticket, f) not in (None, ""), f"后台凭据字段 {f} 缺失"
    assert sp.ticket.session_generation == sess.generation

    after = {
        "msgs": len(br.cognition.messages()), "pend": br.cognition.pending_delivery_count(),
        "exec": br.runtime.execution_count(), "clock": br.runtime.clock().now,
        "ledger_v": sess.goal_book.ledger_for("a").ledger_version,
        "plan_book_json": __import__("json").dumps(sess.plan_book.to_dict(), sort_keys=True),
        "ledger_digest": sess.goal_book.ledger_for("a").content_digest(),
    }
    assert before == after, f"字段 preview_side_effects 预览改变了世界/账本/计划书：{before} vs {after}"
    assert sess.plan_book.instances == () and sess.plan_book.receipts == (), "预览不得新建计划落账或写回执"
    assert sess.current_public_intention("a") is not None, "预览不得消耗已应用意向"

    # 无已应用意向的乙 preview 不发写票
    sp_b = sess.preview_step("b")
    assert sp_b.ticket is None and sp_b.step.selection_type in ("wait", "need_review", "undecided")


def check_p14_applied_intention_only_deferred_and_window_basis():
    mgr, br, _ = fx.make_lamp_world()
    sess = PlanSession.start(mgr, str(br.history_id), config=fx.build_session_config("cooperate"))
    sp_no_review = sess.preview_step("a")
    assert sp_no_review.ticket is None and sp_no_review.step.selection_type == "wait", \
        "字段 applied_intention_only 未经过 session.review 不得发出写票"

    r_def = sess.review("a", time_capacity=0)
    assert r_def.preview.deferred_action_intention is not None and r_def.preview.next_step_intention is None, \
        "本用例须先确认 PR08 确实只给出 deferred 意向"
    assert sess.current_public_intention("a") is None and sess.preview_step("a").ticket is None, \
        "字段 applied_intention_only deferred 意向不得启动写步骤"

    # 视图变化未重审 -> 旧已应用意向失效（preview 不偷跑 PR08 新预览）
    mgr2, br2, _ = fx.make_lamp_world()
    sess2 = PlanSession.start(mgr2, str(br2.history_id), config=fx.build_session_config("cooperate"))
    sess2.review("a")
    assert sess2.preview_step("a").ticket is not None
    fx.deliver_external_message(br2, sender="b", receiver="a",
                                claims=(__import__("simulation.cognition", fromlist=["BeliefClaim"]).BeliefClaim("note_axis", "note_obj", "hello", fact_time=1),),
                                deliver_at=1, update_mode="accept", tag="change-view")
    br2.deliver_due()
    assert sess2.preview_step("a").ticket is None, "字段 applied_intention_only 视图改变未重审后旧意向不得继续发出写票"

    # M08 窗口判据：arrival basis 下到达超期拒绝、到达未超期放行（现场窗口用 Window.allows_start）
    from simulation.cognition import BeliefClaim
    mi_win = Window(10, 20, duration=5, deadline_basis="arrival")
    node_a = Node("att", "attempt", next="e1", method_id="m-att", action_type="custody_transfer")
    t_win = PlanTemplate("t-win", 1, "r", "gt-w", "att", (node_a, Node("e1", "end", end_reason="done")))
    lt = [{"template": t_win.to_dict(), "source": "t", "source_ref": "s"}]
    last_vw = None
    last_ar = None
    last_inten = None
    for at_t, want in ((18, False), (15, True)):
        _, b_w, _ = fx.make_lamp_world(history_id=f"hist-win-{at_t}")
        b_w.advance_clock(at_t)
        b_w.grant_initial("u-w", [BeliefClaim("tk", "o", "v", fact_time=at_t)], at_time=at_t)
        vw = b_w.cognition.view_for("u-w")
        assert vw.perceived_time == at_t
        ar_win = ActionRef(vw.subject_id, "custody_transfer",
                           (("receiver", "c"), ("item", "lamp"), ("location", "office")), "current", mi_win)
        inten_w = {"for_goal_id": "g-goal", "method_id": "m-att", "action_type": "custody_transfer",
                   "action_key": ar_win.key(), "action": ar_win.to_dict()}
        pl = _mk_plan_pub("att", template_id="t-win")
        si = _si_for_view(vw, plan=pl, templates=lt, goals=[{
            "goal_id": "g-goal", "state": "adopted", "pursuing": True, "subjective_satisfied": "Unknown",
            "progress_status": "Unknown", "has_commitment": True, "deadline": 30, "object_id": "lamp",
            "axis": "custodian", "expected_value": "c", "method_ids": ["m-att"], "pending_review": False,
            "template_id": "gt-w"}], intention=inten_w)
        st = _choose(si)
        assert (st.selection_type == "attempt") is want, f"字段 window_basis 在 t={at_t} arrival 窗口判定错误：{st.to_dict()}"
        if not want:
            assert st.wait_reason == "window_closed_at_perceived_time"
        last_vw, last_ar, last_inten = vw, ar_win, inten_w

    # 已消耗意向不得二次读取：提交一次真实发信后，未重新 review 时 current_public_intention 必须为 None
    mgr_c, br_c, _ = fx.make_lamp_world()
    sess_c = PlanSession.start(mgr_c, str(br_c.history_id), config=fx.build_session_config("cooperate"))
    sess_c.review("a")
    sess_c.commit_step(sess_c.preview_step("a").ticket)
    assert sess_c.current_public_intention("a") is None, \
        "字段 applied_intention_only 已消耗的发信意向不得在未重新 review 时重复返回"

    # 意向与当前节点办法不一致 -> need_review 不改写赢家
    pl_t = _mk_plan_pub("att", template_id="t-win")
    mismatch_inten = dict(last_inten, method_id="other-method", action_type="custody_transfer",
                          action=ActionRef(last_vw.subject_id, "custody_transfer", last_ar.params, "current", mi_win).to_dict())
    mismatch_inten["action_key"] = mismatch_inten["action"]["key"]
    b3 = _choose(_si_for_view(last_vw, plan=pl_t, templates=lt, goals=[{
        "goal_id": "g-goal", "state": "adopted", "pursuing": True, "subjective_satisfied": "Unknown",
        "progress_status": "Unknown", "has_commitment": True, "deadline": 30, "object_id": "lamp",
        "axis": "custodian", "expected_value": "c", "method_ids": ["m-att"], "pending_review": False,
        "template_id": "gt-w"}], intention=mismatch_inten))
    assert b3.selection_type == "need_review" and b3.wait_reason == "intention_mismatch" and b3.action is None


def check_p15_role_policy_blocks_silent_b_via_real_pr08():
    from simulation.cognition import BeliefClaim
    mgr, br, _ = fx.make_lamp_world()
    sess = PlanSession.start(mgr, str(br.history_id), config=fx.build_session_config("silent"))
    fx.deliver_external_message(br, sender="a", receiver="b",
                                claims=(BeliefClaim("lamp_request", "lamp", "open", fact_time=1),),
                                deliver_at=1, update_mode="accept", tag="req-silent")
    br.deliver_due()
    assert br.cognition.view_for("b").belief_status("lamp_request", "lamp", "open") is Status.TRUE
    rb = sess.review("b")
    ma = [r for r in rb.preview.method_assessment if r["method_id"] == "hand_to_A"]
    assert ma and ma[0]["reason"] == "role_not_eligible" and not ma[0]["schedulable_now"], \
        f"字段 P15_silent_b_role_basis 沉默乙须由 PR08 角色不适格给出不可办理：{ma}"
    assert sess.current_public_intention("b") is None and sess.preview_step("b").ticket is None, \
        "沉默乙不得产生 hand_to_A 写票"
    si_b = sess.build_subject_plan_input("b")
    b_learned_ids = {"pt-help-handover", "pt-decline-request"}
    learned_tids = {t["template"]["template_id"] for t in si_b.templates}
    assert not (learned_tids - b_learned_ids), \
        f"字段 repertoire_boundary 主体输入不得混入本人已学清单以外的模板：{learned_tids}"


def check_p16_choose_step_pure_signature_and_ast_boundary():
    import inspect
    from simulation.planning.policy import choose_step
    sig = inspect.signature(choose_step)
    params = list(sig.parameters.values())
    assert len(params) == 1 and params[0].name == "subject_input", f"字段 P16_signature choose_step 只能收 1 个主体输入参数：{sig}"

    src = (ROOT / "simulation" / "planning" / "policy.py").read_text(encoding="utf-8")
    tree = __import__("ast").parse(src)
    bad_mods = []
    for n in __import__("ast").walk(tree):
        names = []
        if isinstance(n, __import__("ast").Import):
            names = [a.name for a in n.names]
        elif isinstance(n, __import__("ast").ImportFrom) and n.module:
            names = [n.module]
        for m in names:
            if any(k in m for k in ("history", "runtime", "execution", "objective", "effective")):
                bad_mods.append(m)
    assert not bad_mods, f"字段 P16_policy_no_backend_import 纯策略禁止导入后台模块：{bad_mods}"

    _expect_exc(PlanningInputError, lambda: _choose(object()), "P16_reject_non_subject_input")


_ORACLE_PATH = Path(__file__).resolve().parent / "pr09_acceptance.json"
_ORACLE_CACHE = None


def _oracle_expected(case_id: str) -> dict:
    import hashlib
    global _ORACLE_CACHE
    raw = _ORACLE_PATH.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "8cea5cc1affb57344cfacd4a8a5a62fb6c06150c1ee6038d248426ee5dce081e", \
        "字段 oracle_immutable 验收 JSON 文件字节被修改"
    if _ORACLE_CACHE is None:
        doc = json.loads(raw.decode("utf-8"))
        assert doc["schema"] == "PR09-custody-oracle-v1"
        _ORACLE_CACHE = {c["id"]: c["expected"] for c in doc["cases"]}
    return _ORACLE_CACHE[case_id]


def _assert_oracle(case_id: str, oracle: dict, label_prefix: str = "oracle"):
    exp = _oracle_expected(case_id)
    assert set(oracle.keys()) == set(exp.keys()), f"字段 {label_prefix}_keys {case_id} 结果键集合不符：{sorted(oracle)}"
    for k in exp:
        assert oracle[k] == exp[k], f"字段 {label_prefix}_{k} {case_id}.{k} 期望 {exp[k]} 实际 {oracle[k]}"


def check_p17_acceptance_a01_to_a04():
    import planning_scenarios as sc
    r01 = sc.run_a_case("A01")
    _assert_oracle("A01", r01.oracle, "A01")
    assert r01.notes["b_t2"]["b_msgs_count"] == 1, "字段 receiver_before_delivery 乙实际投递后应收到 1 条请求"

    r02 = sc.run_a_case("A02")
    _assert_oracle("A02", r02.oracle, "A02")
    ref_rcpts = [x for x in r02.session.plan_book.receipts if x.effect_kind == "message" and x.action["action_type"] == "decline_transfer"]
    assert len(ref_rcpts) == 1 and ref_rcpts[0].action["actor"] == "b" and ref_rcpts[0].request_digest, \
        "字段 actor_decision_ref 拒信必须由乙自己的会话决定回执产生"
    assert r02.oracle["messages"] == ["request", "refusal"], "字段 refusal_preserved 拒信历史须保留"

    r03 = sc.run_a_case("A03")
    _assert_oracle("A03", r03.oracle, "A03")
    assert r03.notes["a_t3"]["selection_type"] != "attempt" and r03.notes["a_t3"]["end_reason"] is not None
    assert "refus" not in (r03.notes["a_t3"]["end_reason"] or "").lower(), "字段 timeout_reason 沉默超时不准命名成拒信"
    ge03 = r03.session.goal_entry("a", r03.notes["a_goal_t4"][0]["goal_id"])
    assert ge03 is not None and ge03.state != "closed" and ge03.subjective_satisfied.value != "True", \
        f"字段 goal_evidence_source 计划超时终止不得把 PR08 目标标为完成：{ge03.to_dict() if ge03 else None}"

    r04 = sc.run_a_case("A04")
    _assert_oracle("A04", r04.oracle, "A04")
    assert r04.notes["b_t2"]["b_msgs_count"] == 0, "字段 receiver_before_delivery A04 在 T2 时请求尚未送达乙"
    assert r04.notes["b_t2"]["has_ticket"] is False


def check_p18_acceptance_a05_to_a08_and_hidden_fields():
    import planning_scenarios as sc
    r05 = sc.run_a_case("A05")
    assert r05.oracle["attempts"] and r05.oracle["attempts"][0] == "B>A:Committed" and \
        r05.oracle["commits"] and r05.oracle["commits"][0] == "B>A" and r05.oracle["final_custodian"] == "A", \
        f"字段 committed_prefix 第一次交接成功不得被后续失败撤销或跳过规则：{r05.oracle}"
    _assert_oracle("A05", r05.oracle, "A05")
    assert r05.oracle["final_custodian"] == "A" and r05.oracle["commits"] == ["B>A"], \
        "字段 final_custodian A05 最终保管人须为 A"
    # M16：计划路线终结或待反馈不等于 PR08 目标完成
    for ge in r05.notes["a_goal_t4"]:
        assert not (ge["subjective_satisfied"] == "True" and ge["state"] == "closed"), \
            f"字段 goal_evidence_source 计划终止/被拒不得把目标标完成：{ge}"

    r06 = sc.run_a_case("A06")
    _assert_oracle("A06", r06.oracle, "A06")
    assert r06.notes["a_t3_custodian_a_status"] != "True" and r06.notes["a_t3"]["selection_type"] != "attempt", \
        "字段 subject_input_equal A06 甲未获知第一次交接时不得凭后台结果尝试"

    r07 = sc.run_a_case("A07")
    _assert_oracle("A07", r07.oracle, "A07")
    assert r07.notes["a07_a_custodian_belief_t2"] == "True", "A07 前置：甲收到误导收据后确以为已持灯"
    assert r07.notes["a_t3"]["selection_type"] == "attempt" and r07.oracle["attempts"] == ["A>C:Rejected"], \
        "字段 chosen_action_equal A07 错误信念须导致真实的 A>C 被拒尝试"

    r08 = sc.run_a_case("A08")
    from simulation import Status as _St
    va_after = r08.branch.cognition.view_for("a")
    assert va_after.belief_status("custodian", "lamp", "a") is _St.BOTH, "字段 guard_status A08 先确认本人确有 Both"
    assert r08.notes["a_t3_custodian_a_status"] == "Both" and r08.notes["a_t3"]["guard_status"] == "Both", \
        "字段 guard_status 选路必须看到 Both"
    _assert_oracle("A08", r08.oracle, "A08")
    assert r08.notes["a_t3"]["selection_type"] == "conflict" and "refus" not in (r08.notes["a_t3"]["wait_reason"] or "").lower(), \
        "字段 timeout_reason Both 不得当成拒信或超时拒绝"


def check_p19_acceptance_a09_to_a12_and_fault_counts():
    import planning_scenarios as sc
    r09 = sc.run_a_case("A09")
    _assert_oracle("A09", r09.oracle, "A09")
    assert len(r09.notes["a09_replays"]) == 2 and all(x["replayed"] and not x["executed"] for x in r09.notes["a09_replays"])
    assert r09.notes["a09_msgs_after_replays"] == 1, "字段 external_effect_count 原票重交不得多发消息"

    r10 = sc.run_a_case("A10")
    _assert_oracle("A10", r10.oracle, "A10")
    f10 = r10.notes["a10_fault"]
    assert f10["world_custodian_now"] == "a" and f10["a_belief_custodian_a_before_sync"] != "True", \
        "A10 前置：世界已提交第一次交接但甲尚未同步观察"
    assert r10.notes["a10_reconcile_2"]["reconciled"] == 0 and r10.notes["a10_reconcile_2"]["changed"] is False, \
        "字段 pending_reconciliation 无待核对时 reconcile 必须幂等"
    assert r10.oracle["attempts"].count("B>A:Committed") == 1

    r11 = sc.run_a_case("A11")
    _assert_oracle("A11", r11.oracle, "A11")
    f11 = r11.notes["a11_fault"]
    assert f11["envelope_count_after_fault"] == 1 and f11["pending_delivery"] == 1 and f11["receipts_after_fault"] == 0
    assert r11.notes["a11_envelopes_after_recovery"] == 1, "字段 external_effect_count A11 恢复后消息信封总数必须仍为 1"
    assert r11.notes["a11_reconcile_2"]["reconciled"] == 0

    r12 = sc.run_a_case("A12")
    z = r12.notes["a12_zero_budget"]
    assert z["outcome"] == "step_budget_zero" and z["executed"] is False and z["exec_delta"] == 0 and not z["receipt_added"], \
        "字段 step_budget_zero 零步骤预算不执行不写回执"
    assert z["attempts_after_zero"] == ["B>A:Committed"], "字段 step_budget_zero 零预算不消耗第二次机会"
    _assert_oracle("A12", r12.oracle, "A12")


def check_p20_reconcile_locks_and_stale_tickets():
    from simulation.cognition import BeliefClaim
    # 1) execute_event 内部已提交但向调用方抛错（返回前异常注入）+ 待核对期间写锁
    mgr, br, _ = fx.make_lamp_world()
    sess = PlanSession.start(mgr, str(br.history_id), config=fx.build_session_config("cooperate"))
    sess.review("a")
    sess.commit_step(sess.preview_step("a").ticket)
    br.advance_clock(2)
    br.deliver_due()
    sess.review("b")
    sp_b = sess.preview_step("b")
    assert sp_b.ticket is not None
    orig_exec = br.execute_event

    def exec_then_raise(proposal, **kw):
        out = orig_exec(proposal, **kw)
        br.execute_event = orig_exec
        raise RuntimeError("injected-after-world-commit-before-return")
    br.execute_event = exec_then_raise
    try:
        sess.commit_step(sp_b.ticket)
    except __import__("simulation.planning", fromlist=["PendingReconciliationError"]).PendingReconciliationError:
        pass
    else:
        raise AssertionError("注入 execute_event 后异常应抛 PendingReconciliationError")
    finally:
        br.execute_event = orig_exec

    exec_count_after_fault = br.runtime.execution_count()
    assert exec_count_after_fault == 1 and sess.has_pending_reconciliation
    from simulation.planning import PendingReconciliationError
    _expect_exc(PendingReconciliationError, lambda: sess.commit_step(sp_b.ticket), "pending_reconciliation_same_ticket")
    # 已提交命令的同票重交在待核对锁下也须先对账（不绕过写锁）
    _expect_exc(PendingReconciliationError, lambda: sess.commit_step(sp_b.ticket), "pending_reconciliation_blocks_new_write")

    try:
        r1 = sess.reconcile()
    except Exception as e:
        raise AssertionError(f"字段 external_effect_count 已写世界仅同步中断的尝试必须能 reconcile 完成：{type(e).__name__}: {e}") from e
    assert r1["reconciled"] == 1 and r1["pending"] == 0 and r1["changed"] is True, \
        f"字段 external_effect_count 已写世界仅同步中断的尝试须核对落定完成：{r1}"
    assert br.runtime.execution_count() == exec_count_after_fault, "字段 external_effect_count 已写世界的核对恢复不得再执行一次事件"
    assert br.cognition.view_for("a").belief_status("custodian", "lamp", "a") is Status.TRUE, \
        "字段 external_effect_count 已提交交接在核对后须同步到本人认知"
    bv1 = sess.plan_book.book_version
    r2 = sess.reconcile()
    assert r2["reconciled"] == 0 and r2["changed"] is False and sess.plan_book.book_version == bv1, \
        f"字段 external_effect_count 重复对账不得产生新效果或回执变化：{r2}"

    # 2) 未作用且时钟/窗口已变：外部确认未写且原窗口已关闭 -> 失效释放解锁，不换 ID 重发（R9 裁决更新）
    mgr2, br2, _ = fx.make_lamp_world()
    sess2 = PlanSession.start(mgr2, str(br2.history_id), config=fx.build_session_config("cooperate"))
    sess2.review("a")
    sess2.commit_step(sess2.preview_step("a").ticket)
    br2.advance_clock(2)
    br2.deliver_due()
    sess2.review("b")
    sp_b2 = sess2.preview_step("b")

    def exec_raise_before(proposal, **kw):
        raise RuntimeError("injected-before-world-write")
    br2.execute_event = exec_raise_before
    try:
        sess2.commit_step(sp_b2.ticket)
    except PendingReconciliationError:
        pass
    else:
        raise AssertionError("execute_event 前异常应抛 PendingReconciliationError")
    finally:
        br2.execute_event = orig_exec
    assert br2.runtime.execution_count() == 0 and sess2.has_pending_reconciliation
    br2.advance_clock(3)  # 外部时钟前进至 T5，B 的 hand_to_A 原窗口 [2,2] 已关闭且确认未写
    r2_to = sess2.reconcile()
    assert r2_to["invalidated"] == 1 and r2_to["reconciled"] == 0 and r2_to["pending"] == 0, \
        f"字段 reconcile_window_closed_invalidate 确认未写且窗口已关闭须失效释放：{r2_to}"
    assert br2.runtime.execution_count() == 0 and not sess2.has_pending_reconciliation, \
        "字段 external_effect_count 过窗失效释放不得换 ID 或重发作用"

    # 3) 同号异内容、篡改摘要与旧视图票据拒绝
    mgr3, br3, _ = fx.make_lamp_world()
    sess3 = PlanSession.start(mgr3, str(br3.history_id), config=fx.build_session_config("cooperate"))
    sess3.review("a")
    sp_t1 = sess3.preview_step("a")
    t3 = sp_t1.ticket
    bad_diff = replace(t3, effect_digest="f" * 64, ticket_digest="", ticket_id="")
    sess3.commit_step(t3)
    _expect_exc(PlanningInputError, lambda: sess3.commit_step(bad_diff), "command_same_id_diff_content")
    assert len(br3.cognition.messages()) == 1

    mgr4, br4, _ = fx.make_lamp_world()
    sess4 = PlanSession.start(mgr4, str(br4.history_id), config=fx.build_session_config("cooperate"))
    sess4.review("a")
    old_t = sess4.preview_step("a").ticket
    fx.deliver_external_message(br4, sender="b", receiver="a",
                                claims=(BeliefClaim("noise", "obj", "x", fact_time=1),),
                                deliver_at=1, update_mode="accept", tag="stale-view")
    br4.deliver_due()
    msgs_before_stale_commit = len(br4.cognition.messages())
    try:
        sess4.commit_step(old_t)
    except PlanningStaleError as e:
        assert "stale_ticket" in str(e)
    else:
        raise AssertionError("字段 stale_ticket 视图已变旧票必须按过期拒绝")
    assert len(br4.cognition.messages()) == msgs_before_stale_commit, "字段 stale_ticket 被拒旧票不得产生任何新消息"

    # 未投递请求在 T1 发出后，甲计划必须停在 await 等待（M02 入队未收/无回复不能穿墙走超时）
    mgr5, br5, _ = fx.make_lamp_world()
    sess5 = PlanSession.start(mgr5, str(br5.history_id), config=fx.build_session_config("cooperate"))
    sess5.review("a")
    sess5.commit_step(sess5.preview_step("a").ticket)
    sp_wait_t1 = sess5.preview_step("a")
    assert sp_wait_t1.step.selection_type == "wait" and sp_wait_t1.step.wait_reason == "awaiting_signal", \
        f"字段 receiver_before_delivery 无回复且未到时限时必须停在 await 等待：{sp_wait_t1.step.to_dict()}"


def check_p21_caller_boundaries_and_external_id_collision():
    from simulation.cognition import BeliefClaim
    # 外部占用同 event_id：首次提交拒绝，不覆盖外部已提交事件
    mgr, br, _ = fx.make_lamp_world()
    sess = PlanSession.start(mgr, str(br.history_id), config=fx.build_session_config("cooperate"))
    sess.review("a")
    sess.commit_step(sess.preview_step("a").ticket)
    br.advance_clock(2)
    br.deliver_due()
    sess.review("b")
    sp_b = sess.preview_step("b")
    from simulation.planning.model import digest
    cmd_id = sp_b.ticket.command_id
    expected_eid = f"pev-{digest(['pr09-event-id', cmd_id])[:32]}"
    from simulation.execution import EventProposal
    foreign = EventProposal(event_id=expected_eid, event_type="custody_transfer", actor="b",
                            participants=(("receiver", "a"),), objects=("lamp",), at=2, location="office", origin="decider")
    # 先在本地缓存好原 execute_event，外部手动经 branch.execute_event 占用 ID
    br.execute_event(foreign, sync_cognition=False)
    _expect_exc(PlanningError, lambda: sess.commit_step(sp_b.ticket), "external_event_id_occupied_rejected")
    assert br.runtime.execution_count() == 1, "外部占用事件未被覆盖或重复提交"

    # commit_step 拒绝调用者另传动作/提案/演员
    mgr2, br2, _ = fx.make_lamp_world()
    sess2 = PlanSession.start(mgr2, str(br2.history_id), config=fx.build_session_config("cooperate"))
    sess2.review("a")
    t2 = sess2.preview_step("a").ticket
    for bad_kw in ("actor", "receiver", "proposal", "action", "node_id"):
        _expect_exc(PlanningInputError, lambda kw=bad_kw: sess2.commit_step(t2, **{kw: "x"}), f"commit_no_caller_{bad_kw}")


def check_p22_unresolved_result_no_fake_failure_and_goal_source():
    from dataclasses import replace as dc_replace
    # 给世界加一件无保管/位置流水的物品 lamp2，乙对它发起交接 -> PR03 因保管人未决真实返回 Unresolved
    mgr, br, _ = fx.make_lamp_world(extra_items=("lamp2",))
    cfg0 = fx.build_session_config("cooperate")
    mi_old = next(m for m in cfg0.methods if m.method_id == "hand_to_A")
    mi_new = dc_replace(mi_old, params=tuple((k, "lamp2") if k == "item" else (k, v) for k, v in mi_old.params))
    kms_new = tuple(dc_replace(k, params_template=tuple(
        (n, kind, ("lamp2",) if n == "item" else vs) for n, kind, vs in k.params_template))
        if k.label == "hand_to_A" else k for k in cfg0.known_methods)
    ms_new = tuple(mi_new if m.method_id == "hand_to_A" else m for m in cfg0.methods)
    import dataclasses
    cfg_unres = dataclasses.replace(cfg0, methods=ms_new, known_methods=kms_new)
    sess = PlanSession.start(mgr, str(br.history_id), config=cfg_unres)
    sess.review("a")
    sess.commit_step(sess.preview_step("a").ticket)
    br.advance_clock(2)
    br.deliver_due()
    sess.review("b")
    sp_b = sess.preview_step("b")
    assert sp_b.ticket is not None, f"Unresolved 用例须有有效 B 写票：{sp_b.step.to_dict()}"
    out = sess.commit_step(sp_b.ticket)
    assert out.receipt is not None and out.receipt.result == "Unresolved", f"期望 Unresolved 实际 {out.receipt}"
    assert br.runtime.execution_count() == 0, "Unresolved 不得写入正式世界事件"
    assert out.receipt.effect_kind == "event" and out.receipt.message_id is None
    msg_receipts = [r for r in sess.plan_book.receipts if r.effect_kind == "message"]
    assert len(msg_receipts) == 1 and msg_receipts[0].action["action_type"] == "request_transfer", \
        "字段 refusal_preserved 未决结果禁止自动发拒信"
    # R2 裁决：无新可见材料时后台 Unresolved 不得让公开游标停在不同于其他结果的位置；游标与四结果统一推进到等待门，后台 result 保留 Unresolved
    inst_b = next(i for i in sess.plan_book.instances if i.owner_id == "b")
    assert inst_b.node_id == "n_b_wait_after_hand" and inst_b.subject_progress == "attempt_pending_feedback", \
        f"Unresolved 公开节点与进度须和 Committed/Rejected 一致：{inst_b.to_dict()}"
    sp_again = sess.preview_step("b")
    assert sp_again.ticket is None and sp_again.step.selection_type != "attempt"

    # PR03 返回 Error（工程故障）结果对象：进入待核对封锁，不写成世界内原因；恢复后经原 event_id 对账落定
    from simulation.execution.records import ExecutionResult
    from simulation.execution.identity import as_event_id
    from simulation.planning import PendingReconciliationError
    mgr_e, br_e, _ = fx.make_lamp_world(history_id="hist-pr03-error")
    sess_e = PlanSession.start(mgr_e, str(br_e.history_id), config=fx.build_session_config("cooperate"))
    sess_e.review("a")
    sess_e.commit_step(sess_e.preview_step("a").ticket)
    br_e.advance_clock(2)
    br_e.deliver_due()
    sess_e.review("b")
    sp_be = sess_e.preview_step("b")
    orig_exec_e = br_e.execute_event

    def return_error_once(proposal, **kw):
        br_e.execute_event = orig_exec_e
        return ExecutionResult(status="Error", event_id=proposal.event_id, reasons=("injected engine fault",))
    br_e.execute_event = return_error_once
    _expect_exc(PendingReconciliationError, lambda: sess_e.commit_step(sp_be.ticket), "pending_reconciliation")
    assert sess_e.has_pending_reconciliation and br_e.runtime.execution_count() == 0
    _expect_exc(PendingReconciliationError, lambda: sess_e.commit_step(sp_be.ticket), "pending_reconciliation")
    assert br_e.runtime.execution_count() == 0 and not [r for r in sess_e.plan_book.receipts if r.effect_kind == "event"]
    # 未作用前缀未变 -> reconcile 以原 event_id 受控重试一次并正常落定
    rec_e = sess_e.reconcile()
    assert rec_e["reconciled"] == 1 and not sess_e.has_pending_reconciliation and br_e.runtime.execution_count() == 1
    ev_rcpts = [r for r in sess_e.plan_book.receipts if r.effect_kind == "event"]
    assert len(ev_rcpts) == 1 and ev_rcpts[0].result == "Committed", "Error 工程故障恢复后只记一次真实确认结果"


def check_p23_b1_same_view_different_truth_a01_a05():
    import planning_scenarios as sc
    a01 = sc.run_a_case("A01")
    a05 = sc.run_a_case("A05")
    assert a01.notes["pre_a3_si_json"] == a05.notes["pre_a3_si_json"], \
        "字段 subject_input_equal A01/A05 第二次尝试前 SubjectPlanInput 须逐字节一致"
    assert a01.notes["pre_a3_menu_keys"] == a05.notes["pre_a3_menu_keys"], "字段 subject_input_equal 菜单次序须一致"
    assert a01.notes["pre_a3_step_json"] == a05.notes["pre_a3_step_json"] and \
        a01.notes["pre_a3_basis_json"] == a05.notes["pre_a3_basis_json"], \
        "字段 chosen_action_equal 选择与可见依据须一致"
    assert "storehouse" not in a05.notes["pre_a3_si_json"], "字段 subject_input_equal 丙位置不得泄漏进甲输入"
    assert a01.notes["a_t3"]["pr08_intention"] == "hand_to_C" and a05.notes["a_t3"]["pr08_intention"] == "hand_to_C"
    assert a01.oracle["attempts"][-1] == "A>C:Committed" and a05.oracle["attempts"][-1] == "A>C:Rejected", \
        "字段 chosen_action_equal 后台一允一拒须分别命中 PR03"

    # 不提供结果观察（仅接收者可见交接事件）时，尝试后两个世界的甲也不能凭内部结果区分
    b01 = sc.run_a_case("A01", visibility_override="receiver_only")
    b05 = sc.run_a_case("A05", visibility_override="receiver_only")
    assert b01.notes["pre_a3_si_json"] == b05.notes["pre_a3_si_json"], "字段 subject_input_equal 变体预览前仍一致"
    assert b01.notes["post_a3_view_json"] == b05.notes["post_a3_view_json"] and \
        b01.notes["post_a3_step_json"] == b05.notes["post_a3_step_json"], \
        "字段 subject_input_equal 无结果观察时尝试后主体视图与选路须一致"
    assert b01.oracle["final_custodian"] == "C" and b05.oracle["final_custodian"] == "A"
    # 预期文件断言独立核对（不因可见性变体改变 A01/A05 主夹具预期）
    _assert_oracle("A01", a01.oracle, "A01")
    _assert_oracle("A05", a05.oracle, "A05")


def check_p24_b2_a03_a06_same_visible_different_custodian():
    import planning_scenarios as sc
    from simulation.execution import EffectiveWorld
    r03 = sc.run_a_case("A03")
    r06 = sc.run_a_case("A06")
    # 先验证隐藏差异确实存在
    c03 = EffectiveWorld(r03.branch.runtime).effective("custodian", "lamp").value
    c06 = EffectiveWorld(r06.branch.runtime).effective("custodian", "lamp").value
    assert c03 == "b" and c06 == "a" and c03 != c06, "字段 B2_hidden_diff 须先确认真实保管人不同"
    assert r06.oracle["commits"] == ["B>A"] and r03.oracle["commits"] == []
    assert r03.notes["t2_after_b_si_a"] == r06.notes["t2_after_b_si_a"], \
        "字段 subject_input_equal A03/A06 甲可见主体输入须一致"
    assert r03.notes["t2_after_b_wait_a"] == r06.notes["t2_after_b_wait_a"] and \
        r03.notes["t2_after_b_wait_a"][0] == "wait", \
        "字段 timeout_reason A03/A06 等待理由须一致且为等待而非拒绝"
    _assert_oracle("A03", r03.oracle, "A03")
    _assert_oracle("A06", r06.oracle, "A06")


def check_p25_b3_correlation_negation_sender_claim_and_binding():
    from simulation.cognition import BeliefClaim
    from simulation.planning import build_effect, validate_binding
    # 真实会话中插入其他请求号的拒信、纯文本“已拒绝”与无关消息：当前请求路线不被触发
    mgr, br, _ = fx.make_lamp_world()
    sess = PlanSession.start(mgr, str(br.history_id), config=fx.build_session_config("cooperate"))
    sess.review("a")
    sess.commit_step(sess.preview_step("a").ticket)  # A 发出自己请求码 request_code

    plan_a = sess.plan_book.active_for_goal("a", next(e.goal_id for e in sess.goal_book.ledger_for("a").entries))
    cur_req_code = plan_a.request_code
    # 其他请求号的结构化拒信
    fx.deliver_external_message(br, sender="b", receiver="a",
                                claims=(BeliefClaim("plan_reply", "other-req-999", "refused", False, 2),),
                                deliver_at=2, sent_time=1, update_mode="accept", tag="old-req-refusal")
    # 显式否定当前请求被拒（negate=True 命题）
    fx.deliver_external_message(br, sender="b", receiver="a",
                                claims=(BeliefClaim("plan_reply", cur_req_code, "refused", True, 2),),
                                deliver_at=2, sent_time=1, update_mode="accept", tag="negated-refusal")
    # 无 claims 的纯文本关键词与无关消息
    br.send_message(message_id="ext-text-only", sender="b", receiver="a", text="拒绝！不同意！",
                    claims=(), deliver_at=2, sent_time=1, update_mode="accept")
    br.send_message(message_id="ext-unrelated", sender="c", receiver="a",
                    claims=(BeliefClaim("weather_note", "sky", "rain", False, 2),),
                    deliver_at=2, sent_time=1, update_mode="accept")
    br.advance_clock(2)
    br.deliver_due()
    va = br.cognition.view_for("a")
    assert len(va.messages) >= 4, "前置：外部消息确实已投递进本人 inbox"
    # 命题级极性核验：negate=True 的命题产生否定证据，belief_status 为 False 而非 True/Unknown
    assert va.belief_status("plan_reply", cur_req_code, "refused") is Status.FALSE, \
        "字段 guard_status 显式否定命题不得当正向拒绝或误判 Unknown"

    # 到 T3 超时时刻：当前请求既无有效拒信也无持灯证据 -> 超时终点，不是拒绝终点
    br.advance_clock(3)
    fx.send_external_time_signal(br, to_subjects=("a",), at_time=3, tag="t3-b3")
    br.deliver_due()
    sess.review("a")
    sp = sess.preview_step("a")
    assert sp.step.end_reason == "plan_route_timeout_unconfirmed" and \
        sp.step.end_reason != "plan_route_counterpart_refused", \
        f"字段 request_correlation 旧请求/否定/纯文本不得放行当前拒绝节点：{sp.step.to_dict()}"

    # 同轴同请求号但命题取值不是“refused”（如 accepted）的回信不得被当作拒信
    fx.deliver_external_message(br, sender="b", receiver="a",
                                claims=(BeliefClaim("plan_reply", cur_req_code, "accepted", False, 2),),
                                deliver_at=2, sent_time=2, update_mode="accept", tag="accept-not-refuse")
    br.deliver_due()
    from simulation.planning.policy import _eval_guard
    # 在未收到真拒信的干净主体上核对精确取值匹配（subject 同为 rq-x，只区分命题 value 取值）
    g_val_clean = Guard("g-val-clean", "message_match",
                        (("axis", "plan_reply"), ("value", "refused"), ("subject", "rq-x")))
    _, br_clean, _ = fx.make_lamp_world()
    fx.deliver_external_message(br_clean, sender="b", receiver="a",
                                claims=(BeliefClaim("plan_reply", "rq-x", "accepted", False, 1),),
                                deliver_at=1, sent_time=1, update_mode="accept", tag="only-accepted")
    br_clean.deliver_due()
    v_clean, _ = _eval_guard(g_val_clean, view=br_clean.cognition.view_for("a"),
                             goals=[], plan_params={"request_code": "rq-x"}, plan_goal_id="g1", subject_id="a")
    assert v_clean is Status.FALSE, f"字段 refusal_preserved accepted 取值必须判 False：{v_clean}"
    g_subj_only = Guard("g-subj-only", "message_match",
                        (("axis", "plan_reply"), ("value", "refused"), ("subject", "rq-subject-a")))
    v_subj_other, _ = _eval_guard(g_subj_only, view=br_clean.cognition.view_for("a"),
                                  goals=[], plan_params={}, plan_goal_id="g1", subject_id="a")
    # 再投一条同轴同值但 subject 为 rq-subject-a 的另一封信，先确认仅其他 subject 时不匹配本 subject
    fx.deliver_external_message(br_clean, sender="b", receiver="a",
                                claims=(BeliefClaim("plan_reply", "rq-subject-other", "refused", False, 1),),
                                deliver_at=1, sent_time=1, update_mode="accept", tag="other-subj-refusal")
    br_clean.deliver_due()
    v_subj_only, _ = _eval_guard(g_subj_only, view=br_clean.cognition.view_for("a"),
                                 goals=[], plan_params={}, plan_goal_id="g1", subject_id="a")
    assert v_subj_only is Status.FALSE, f"字段 request_correlation 不同请求号 subject 的拒信不得匹配当前请求号：{v_subj_only}"

    # 注入只有当前请求号的正式拒信（经正确 update_mode accept）才进入拒绝分支
    fx.deliver_external_message(br, sender="b", receiver="a",
                                claims=(BeliefClaim("plan_reply", cur_req_code, "refused", False, 3),
                                        BeliefClaim("plan_reply_item", "lamp", "refused", False, 3)),
                                deliver_at=3, sent_time=3, update_mode="accept", tag="real-refusal-now")
    br.deliver_due()
    sess.review("a")
    sp_ok = sess.preview_step("a")
    assert sp_ok.step.end_reason == "plan_route_counterpart_refused", \
        f"字段 request_correlation 正对照当前请求结构化拒信须触发拒绝分支：{sp_ok.step.to_dict()}"

    # 声称来源（claimed_sender）主观标记：guard 指定 claimed_sender 时 basis 明示 identity_basis=claimed_sender
    g_claim = Guard("g-claim-sender", "message_match",
                    (("axis", "plan_reply"), ("value", "refused"), ("subject", cur_req_code),
                     ("claimed_sender", "b")))
    t_claim = PlanTemplate("t-claim", 1, "r", "gt-r", "c0", (
        Node("c0", "choose", cases=((g_claim, "e1"),)), Node("e1", "end", end_reason="matched-claimed-sender"),
    ),)
    si_c = _si_for_view(br.cognition.view_for("a"),
                        plan=_mk_plan_pub("c0", template_id="t-claim", request_code=cur_req_code, params=(("request_code", cur_req_code),)),
                        templates=[{"template": t_claim.to_dict(), "source": "t", "source_ref": "s"}])
    st_c = _choose(si_c)
    assert st_c.selection_type == "end" and any(
        b.get("identity_basis") == "claimed_sender" for b in st_c.visible_basis), \
        "字段 request_correlation 靠 claimed_sender 匹配须标明主观判断来源"
    # 换 claimed_sender 不匹配
    g_claim_wrong = Guard("g-claim-wrong", "message_match",
                          (("axis", "plan_reply"), ("value", "refused"), ("subject", cur_req_code),
                           ("claimed_sender", "c")))
    t_cw = PlanTemplate("t-claim-w", 1, "r", "gt-r", "c0", (
        Node("c0", "choose", cases=((g_claim_wrong, "e1"),), else_target="e2"),
        Node("e1", "end", end_reason="m1"), Node("e2", "end", end_reason="m2")))
    st_cw = _choose(_si_for_view(br.cognition.view_for("a"),
                                 plan=_mk_plan_pub("c0", template_id="t-claim-w", request_code=cur_req_code, params=(("request_code", cur_req_code),)),
                                 templates=[{"template": t_cw.to_dict(), "source": "t", "source_ref": "s"}]))
    assert st_cw.end_reason == "m2"

    # exact_action_binding 标签正面对照：换 receiver 但给旧 expected_params 必须拒绝
    b_req = next(b for b in fx.effect_bindings() if b.action_type == "request_transfer")
    w = Window(1, 1, duration=0)
    ar_ok = ActionRef("a", "request_transfer",
                      (("receiver", "b"), ("item", "lamp"), ("to", "a"), ("request_code", cur_req_code), ("deliver_at", 2)),
                      "current", w)
    swapped = ActionRef("a", "request_transfer",
                        (("receiver", "c"), ("item", "lamp"), ("to", "a"), ("request_code", cur_req_code), ("deliver_at", 2)),
                        "current", w)
    _expect_exc(PlanningInputError, lambda: validate_binding(
        swapped, subject_id="a", binding=b_req, expected_params=dict(ar_ok.params)), "exact_action_binding")


def check_p26_b4_shuffle_rename_and_tie_stability():
    # 打乱方法/已知方法/绑定/模板/已学清单顺序 -> 同一会话输出逐字节相同
    mgr, br, _ = fx.make_lamp_world()
    cfg_base = fx.build_session_config("cooperate")
    import dataclasses, random
    rng = random.Random(9901)
    cfg_shuf = dataclasses.replace(
        cfg_base,
        methods=tuple(reversed(cfg_base.methods)),
        known_methods=tuple(reversed(cfg_base.known_methods)),
        bindings=tuple(reversed(cfg_base.bindings)),
        repertoire=tuple(reversed(cfg_base.repertoire)),
        goal_templates_by_subject=tuple(reversed(cfg_base.goal_templates_by_subject)),
    )
    s1 = PlanSession.start(mgr, str(br.history_id), config=cfg_base)
    # 同一管理器同分支只能有一个写会话，所以用两个独立分支（同视图历史）比较配置顺序
    mgr2, br2, _ = fx.make_lamp_world(history_id="hist-b4-shuffled")
    # 两个分支 history_id 不同但主体输入不含分支 ID -> SubjectPlanInput/SubjectStep 可比
    s1.review("a")
    s2 = PlanSession.start(mgr2, str(br2.history_id), config=cfg_shuf)
    s2.review("a")
    si1 = s1.build_subject_plan_input("a")
    si2 = s2.build_subject_plan_input("a")
    assert si1.to_json() == si2.to_json(), "字段 P26_shuffle_config 打乱配置顺序不得改变 SubjectPlanInput"
    assert s1.preview_step("a").step.to_json() == s2.preview_step("a").step.to_json(), "字段 chosen_action_equal 配置换序动作语义保持"

    # 等价改名节点 ID：选择出的 ActionRef key 不变
    t_a, _, _ = fx.plan_templates()
    td = json.loads(json.dumps(t_a.to_dict()))
    ren = {"n_send_request": "zeta_step_one", "n_await_reply": "alpha_wait",
           "n_choose_reply": "m_choose", "n_attempt_deliver": "beta_handover",
           "n_await_after_attempt": "y_wait2", "n_end_after_attempt": "omega_end",
           "n_end_refused": "delta_end_ref", "n_end_timeout": "gamma_end_timeout"}
    for n in td["nodes"]:
        old_id = n["node_id"]
        n["node_id"] = ren.get(old_id, old_id)
        if n.get("next") in ren:
            n["next"] = ren[n["next"]]
        for c in n.get("cases", ()):
            if c["target"] in ren:
                c["target"] = ren[c["target"]]
        if n.get("else_target") in ren:
            n["else_target"] = ren[n["else_target"]]
    td["entry"] = ren[td["entry"]]
    t_renamed = PlanTemplate.from_dict(td)
    # 两棵模板在不同 view/同一 plan 光标（改名映射后）选择结果 action key 相同
    sp_orig = s1.preview_step("a")
    # 用改名模板构造已学 SubjectPlanInput
    goals_pub = si1.to_dict()["goals"]
    si_orig = project_subject(subject_id="a", view=s1._branch.cognition.view_for("a"),
                              menu=s1._resolved_methods_and_menu("a", s1._branch.cognition.view_for("a"))[2],
                              goals=goals_pub, intention=s1.current_public_intention("a"), plan=None,
                              templates=[{"template": t_a.to_dict(), "source": "s", "source_ref": "1"}],
                              roles=("requester",), public_seq_hint=1)
    si_ren = project_subject(subject_id="a", view=s1._branch.cognition.view_for("a"),
                             menu=s1._resolved_methods_and_menu("a", s1._branch.cognition.view_for("a"))[2],
                             goals=goals_pub, intention=s1.current_public_intention("a"), plan=None,
                             templates=[{"template": t_renamed.to_dict(), "source": "s", "source_ref": "1"}],
                             roles=("requester",), public_seq_hint=1)
    st_orig = _choose(si_orig)
    st_ren = _choose(si_ren)
    assert st_orig.action and st_ren.action and st_orig.action["key"] == st_ren.action["key"] and \
        st_orig.selection_type == st_ren.selection_type == "send", \
        f"字段 chosen_action_equal 等价改名后动作 key 须保持：{st_orig.to_dict()} vs {st_ren.to_dict()}"


def check_p27_c1_fork_three_branches_checkpoint_prefix_and_missed_window():
    from simulation.planning import (PlanningCrossBranchError, SessionFrozenError, PlanningStaleError,
                                     restore_plan_session, save_plan_checkpoint)
    from simulation.execution import EffectiveWorld
    mgr, br, _ = fx.make_lamp_world(history_id="hist-c1-parent")
    sess = PlanSession.start(mgr, str(br.history_id), config=fx.build_session_config("cooperate"))
    sess.review("a")
    req_ticket = sess.preview_step("a").ticket
    sess.commit_step(req_ticket)
    req_mid = sess.plan_book.receipts[-1].message_id
    did = next(d.delivery_id for d in br.cognition.deliveries() if d.message_id == req_mid)

    bundle0 = save_plan_checkpoint(sess)
    bnd_snapshot_before = json.loads(json.dumps(bundle0.to_dict()))
    cpid = bundle0.paired_checkpoint().world_checkpoint_id
    root_clock = br.runtime.clock().now
    root_exec = br.runtime.execution_count()
    root_msgs = len(br.cognition.messages())
    root_plan = canon(sess.plan_book.to_dict())

    ch1 = mgr.fork(str(br.history_id), at_checkpoint_id=cpid, history_id="hist-c1-child1")
    ch2 = mgr.fork(str(br.history_id), at_checkpoint_id=cpid, history_id="hist-c1-child2")
    ch3 = mgr.fork(str(br.history_id), at_checkpoint_id=cpid, history_id="hist-c1-child3")

    # 子支 1：按时投递完成两次交接
    s1 = restore_plan_session(mgr, ch1, bundle0)
    assert s1.history_id == str(ch1.history_id) and s1 is not sess and s1._applied == {}, "子支恢复须用独立会话且不继承旧意向"
    assert s1.preview_step("a").ticket is None, "刚恢复未重审不得发出写票"
    ch1.advance_clock(2)
    ch1.deliver_due()
    s1.review("b")
    sp_b1 = s1.preview_step("b")
    assert sp_b1.ticket is not None
    s1.commit_step(sp_b1.ticket)
    ch1.advance_clock(3)
    fx.send_external_time_signal(ch1, to_subjects=("a",), at_time=3, tag="c1-b1-t3")
    ch1.deliver_due()
    s1.review("a")
    sp_a1 = s1.preview_step("a")
    assert sp_a1.step.selection_type == "attempt"
    s1.commit_step(sp_a1.ticket)
    assert EffectiveWorld(ch1.runtime).effective("custodian", "lamp").value == "c", "子支1须完成 A>C"

    # 子支 2：将请求投递改期到 T4，乙窗口只在 T2
    s2 = restore_plan_session(mgr, ch2, bundle0)
    ch2.cognition.reschedule_delivery(did, 4)
    ch2.advance_clock(2)
    ch2.deliver_due()
    assert br.cognition.view_for("b") is not None
    assert len(ch2.cognition.view_for("b").messages) == 0, "子支2改期后 T2 乙不应收到消息"
    s2.review("b")
    assert s2.preview_step("b").ticket is None
    ch2.advance_clock(4)
    ch2.deliver_due()
    s2.review("b")
    assert s2.preview_step("b").ticket is None, "子支2请求 T4 才送达时乙 T2 窗口已关闭"
    assert br.runtime.execution_count() == root_exec and ch2.runtime.execution_count() == 0

    # 子支 3：乙交甲后外部时钟推进到 T4 才让甲再次行动，错过 T3 窗口
    s3 = restore_plan_session(mgr, ch3, bundle0)
    ch3.advance_clock(2)
    ch3.deliver_due()
    s3.review("b")
    s3.commit_step(s3.preview_step("b").ticket)
    ch3.advance_clock(4)
    fx.send_external_time_signal(ch3, to_subjects=("a",), at_time=4, tag="c1-b3-t4")
    ch3.deliver_due()
    s3.review("a")
    sp_a3_late = s3.preview_step("a")
    assert sp_a3_late.ticket is None, "字段 missed_window T4 已错过 T3 窗口时不得发出转交写票"
    if sp_a3_late.step.action is not None:
        raise AssertionError("字段 missed_window 错过窗口时 step 不应带可执行 action")
    assert EffectiveWorld(ch3.runtime).effective("custodian", "lamp").value == "a"
    assert all(r.world_time is not None and r.world_time <= 4 for r in ch3.runtime.execution_records())
    exec_c3_after = ch3.runtime.execution_count()
    # 尝试提交 T3 早期在父支/其他支签发的请求票也应被拒（跨支或旧代次）
    _expect_exc((PlanningCrossBranchError, SessionFrozenError, PlanningStaleError),
                lambda: s3.commit_step(req_ticket), "fork_cross_old_ticket_rejected")
    assert ch3.runtime.execution_count() == exec_c3_after

    # 原请求消息只有一份、父支不动、早期包无未来行动
    for b in (br, ch1, ch2, ch3):
        sender_a_msgs = [m for m in b.cognition.messages() if m.sender == "a" and m.message_id == req_mid]
        assert len(sender_a_msgs) == 1, "字段 fork_plan_prefix 原请求消息在各支中都必须只有一份"
    assert br.runtime.clock().now == root_clock and br.runtime.execution_count() == root_exec and \
        len(br.cognition.messages()) == root_msgs and canon(sess.plan_book.to_dict()) == root_plan, \
        "字段 fork_plan_prefix 子支推进不得改动父支世界与计划书"
    assert json.loads(json.dumps(bundle0.to_dict())) == bnd_snapshot_before, \
        "字段 fork_plan_prefix 早期配套包内容不得被子支运行污染"
    assert len(bundle0.plan_book_dict["receipts"]) == 1 and \
        len(bundle0.plan_book_dict["instances"]) == 1, "字段 fork_plan_prefix 早期包不得含未来交接或乙计划"


def check_p28_c2_freeze_archive_resume_and_old_ticket_rejection():
    from simulation.planning import (PlanningCrossBranchError, SessionFrozenError, PlanningStaleError,
                                     restore_plan_session, save_plan_checkpoint)
    from simulation.execution import EffectiveWorld
    for mode in ("freeze", "archive"):
        mgr, br, _ = fx.make_lamp_world(history_id=f"hist-c2-{mode}")
        sess = PlanSession.start(mgr, str(br.history_id), config=fx.build_session_config("cooperate"))
        sess.review("a")
        old_req_ticket = sess.preview_step("a").ticket
        sess.commit_step(old_req_ticket)
        br.advance_clock(2)
        br.deliver_due()
        sess.review("b")
        sp_b = sess.preview_step("b")
        sess.commit_step(sp_b.ticket)
        exec_after_ba = br.runtime.execution_count()
        assert exec_after_ba == 1

        bundle1 = save_plan_checkpoint(sess)
        # 兄弟票：另一分支会话的票据
        mgr_s, br_s, _ = fx.make_lamp_world(history_id=f"hist-c2-sibling-{mode}")
        sess_s = PlanSession.start(mgr_s, str(br_s.history_id), config=fx.build_session_config("cooperate"))
        sess_s.review("a")
        sibling_ticket = sess_s.preview_step("a").ticket

        if mode == "freeze":
            mgr.freeze(str(br.history_id))
        else:
            mgr.archive(str(br.history_id))
        _expect_exc(SessionFrozenError, lambda: sess.review("a"), "session_generation")
        br_res = mgr.resume(str(br.history_id))
        assert br_res.runtime.runtime_id is not None
        sess_new = restore_plan_session(mgr, br_res, bundle1)
        assert sess_new.generation > sess.generation and sess_new is not sess

        # 旧会话、旧票、兄弟票全部拒绝且零副作用
        _expect_exc(SessionFrozenError, lambda: sess.preview_step("a"), "session_generation")
        _expect_exc(SessionFrozenError, lambda: sess.commit_step(old_req_ticket), "session_generation")
        exec_before_rej = br_res.runtime.execution_count()
        e_old_t = _expect_exc((SessionFrozenError, PlanningStaleError, PlanningCrossBranchError),
                              lambda: sess_new.commit_step(old_req_ticket), "session_generation")
        assert "session_generation" in str(e_old_t) or isinstance(e_old_t, (PlanningStaleError, PlanningCrossBranchError))
        _expect_exc((PlanningCrossBranchError, SessionFrozenError, PlanningStaleError, PlanningInputError),
                    lambda: sess_new.commit_step(sibling_ticket), "cross_branch_sibling_ticket_rejected")
        assert br_res.runtime.execution_count() == exec_before_rej

        # 恢复后须先重新审议才有意向；第二次交接完成且第一次交接仍只有一次
        assert sess_new.preview_step("a").ticket is None, "恢复后未 review 不得直接用旧意向"
        assert len(sess_new.plan_book.receipts) == 2, "计划回执前缀须保留请求与第一次交接"
        br_res.advance_clock(3)
        fx.send_external_time_signal(br_res, to_subjects=("a",), at_time=3, tag=f"c2-{mode}-t3")
        br_res.deliver_due()
        sess_new.review("a")
        sp_a = sess_new.preview_step("a")
        assert sp_a.ticket is not None and sp_a.step.selection_type == "attempt"
        out_a = sess_new.commit_step(sp_a.ticket)
        assert out_a.receipt.result == "Committed"
        recs = br_res.runtime.execution_records()
        assert len(recs) == 2 and br_res.runtime.execution_lookup(out_a.receipt.event_id) is not None
        assert EffectiveWorld(br_res.runtime).effective("custodian", "lamp").value == "c"
        ba_records = [r for r in recs if r.proposal.actor == "b" and r.proposal.participant("receiver") == "a"]
        assert len(ba_records) == 1, "字段 committed_prefix 恢复续跑后第一次交接只能出现一次"


def check_p29_c3_overwrite_ledger_swap_template_checkpoint_manager_rejections():
    from simulation.motivation.checkpoint import PairedCheckpoint
    from simulation.planning import PlanCheckpointBundle, PlanCheckpointError, restore_plan_session, save_plan_checkpoint
    mgr, br, _ = fx.make_lamp_world(history_id="hist-c3-main")
    sess = PlanSession.start(mgr, str(br.history_id), config=fx.build_session_config("cooperate"))
    sess.review("a")
    bundle_early = save_plan_checkpoint(sess)
    b_early_json0 = canon(bundle_early.to_dict())
    plan_before = sess.plan_book.to_dict()
    exec_before = br.runtime.execution_count()
    msg_before = len(br.cognition.messages())

    # 1) 仅改计划进度（在 T1 当前意向有效时实例化计划入 PlanBook）、世界与消息保持相同 -> 旧包不得覆盖
    ga = next(e.goal_id for e in sess.goal_book.ledger_for("a").entries)
    new_alt = sess.start_alternative_plan("a", goal_id=ga, template_id="pt-relay-custody", template_version=1,
                                          reason="alternative_route_test")
    assert new_alt.supersedes is None and new_alt.status == "active"
    assert br.runtime.execution_count() == exec_before and len(br.cognition.messages()) == msg_before
    plan_after_alt = canon(sess.plan_book.to_dict())
    e_over = _expect_exc(PlanCheckpointError, lambda: restore_plan_session(mgr, br, bundle_early),
                         "plan_checkpoint_overwrite")
    assert "plan_checkpoint_stale_overwrite" in str(e_over)
    assert canon(sess.plan_book.to_dict()) == plan_after_alt and br.runtime.execution_count() == exec_before

    # 2) 删除乙账本或交换两支账本（配对内容摘要自校验与配套核验拒绝）
    pair = bundle_early.paired_checkpoint()
    pair_d = pair.to_dict()
    swapped_le = [list(x) for x in pair_d["ledger_exports"]]
    if len(swapped_le) >= 2:
        swapped_le[0], swapped_le[1] = [swapped_le[1][0], swapped_le[0][1]], [swapped_le[0][0], swapped_le[1][1]]
    # 构造不同 pair_digest 的自洽 PairedCheckpoint 但内嵌主体不一致：verify_paired_checkpoint 拒绝
    from simulation.motivation.checkpoint import PairedCheckpoint as PC
    pc_bad = PC(world_checkpoint_id=pair.world_checkpoint_id, world_checkpoint_digest=pair.world_checkpoint_digest,
                source_history_ref=pair.source_history_ref, ledger_exports=tuple((x[0], x[1]) for x in swapped_le),
                world_state_digest=pair.world_state_digest)
    bd = bundle_early.to_dict()
    bd["pair_dict"] = pc_bad.to_dict()
    # 保持原 bundle_digest -> 篡改即拒
    e_tamper = _expect_exc(PlanCheckpointError, lambda: PlanCheckpointBundle.from_dict(bd), "bundle_tamper")
    assert "bundle_tampered" in str(e_tamper)

    # 删掉乙账本的新 pair（pair_digest 自洽但缺主体），restore_plan_session 包装核验拒绝且带字段
    bd2 = bundle_early.to_dict()
    p2 = PC(world_checkpoint_id=pair.world_checkpoint_id, world_checkpoint_digest=pair.world_checkpoint_digest,
            source_history_ref=pair.source_history_ref,
            ledger_exports=tuple(x for x in pair_d["ledger_exports"] if x[0] != "b"),
            world_state_digest=pair.world_state_digest)
    bd2["pair_dict"] = p2.to_dict()
    bd2["bundle_digest"] = ""
    b2 = PlanCheckpointBundle.from_dict(bd2)
    # 未在管理器按新摘要登记 -> 注册表核验先拒（明确字段、零副作用）
    e_reg = _expect_exc(PlanCheckpointError, lambda: restore_plan_session(mgr, br, b2), "checkpoint_missing_or_unregistered")
    assert "字段" in str(e_reg)
    # 直接调用 PR08 配套核验也拒绝缺主体恢复
    from simulation.motivation.checkpoint import restore_ledgers_for_branch
    from simulation.motivation.errors import CheckpointPairError
    _expect_exc(CheckpointPairError, lambda: restore_ledgers_for_branch(mgr, p2, br, subjects=("a", "b")),
                "pr08_missing_b_ledger_rejected")

    # 3) 改模板版本（config 参数与实例模板版本两种路径）
    import dataclasses
    cfg_other = fx.build_session_config("refuse")
    e_cfg = _expect_exc(PlanCheckpointError, lambda: restore_plan_session(mgr, br, bundle_early, config=cfg_other),
                        "config_template_version_mismatch")
    assert "plan_checkpoint_config_mismatch" in str(e_cfg)

    # 4) 用错误检查点（同管理器另一分支的合法已登记 bundle 恢复到本分支）
    mgr_r, br_other, _ = fx.make_lamp_world(history_id="hist-c3-other-branch")
    # 在 main 管理器再建一个独立根分支并保存合法 bundle
    from simulation import load_world_state
    from simulation.runtime import create_runtime
    # 直接用 mgr.fork 创建同管理器内另一支并推进后保存另一 bundle
    br_root2 = mgr.fork(str(br.history_id), at_checkpoint_id=bundle_early.world_checkpoint_id,
                        history_id="hist-c3-same-mgr-other")
    s_other = restore_plan_session(mgr, br_root2, bundle_early)
    s_other.review("a")
    bundle_other = save_plan_checkpoint(s_other)
    _expect_exc(PlanCheckpointError, lambda: restore_plan_session(mgr, br, bundle_other),
                "wrong_checkpoint_prefix_rejected")

    # 旧 PR05 裸检查点缺目标与计划配套材料：明确拒绝，禁止初始化为空账本
    bare_cp = mgr.save_checkpoint(str(br.history_id), reason="bare-pr05-only")
    _expect_exc(PlanCheckpointError, lambda: restore_plan_session(mgr, br, bare_cp), "bare_pr05_snapshot_rejected")

    # 5) 相同名字不同管理器：另一管理器建同名分支，旧管理器 bundle 不可恢复进去
    mgr_alt, br_alt, _ = fx.make_lamp_world(history_id=str(br.history_id))
    _expect_exc((PlanCheckpointError, PlanningCrossBranchError), lambda: restore_plan_session(mgr_alt, br_alt, bundle_early),
                "same_name_different_manager_rejected")
    assert canon(bundle_early.to_dict()) == b_early_json0 and br_alt.runtime.execution_count() == 0 and \
        mgr_alt.get(str(br_alt.history_id)) is br_alt, "跨管理器拒绝不得改动目标分支或篡改原包"


def check_p30_c4_competing_attempts_stale_vs_pr03_rejected():
    from simulation.planning import PlanningStaleError, PlanningError
    mgr, br, _ = fx.make_lamp_world(history_id="hist-c4-compete")
    sess = PlanSession.start(mgr, str(br.history_id), config=fx.build_session_config("cooperate"))
    sess.review("a")
    sess.commit_step(sess.preview_step("a").ticket)
    br.advance_clock(2)
    br.deliver_due()
    sess.review("b")
    ticket1 = sess.preview_step("b").ticket  # 旧状态上第一份尝试票 B->A

    # 另立计划实例得到不同 plan_id 的第二张尝试票（不同 command_id）
    ga_b = next(e.goal_id for e in sess.goal_book.ledger_for("b").entries if e.goal.template_id == "gt-lamp-help-to-a")
    alt_inst = sess.start_alternative_plan("b", goal_id=ga_b, template_id="pt-help-handover", template_version=1,
                                           reason="competing_second_attempt", public_seq=2)
    ticket2 = sess.preview_step("b", plan_id=alt_inst.plan_id).ticket
    assert ticket1.command_id != ticket2.command_id

    # 第一份（ticket2）先成功交付
    out2 = sess.commit_step(ticket2)
    assert out2.receipt.result == "Committed"
    exec_after_first = br.runtime.execution_count()
    assert exec_after_first == 1

    # 旧状态签发的 ticket1 先按过期处理（不是 PR03 拒绝，也不执行世界事件）
    receipts_before = len(sess.plan_book.receipts)
    try:
        sess.commit_step(ticket1)
    except PlanningStaleError as e:
        assert "stale_ticket" in str(e), f"过期错误须带 stale_ticket 字段：{e}"
    else:
        raise AssertionError("字段 stale_ticket 旧状态签发的第二张竞争票必须按过期拒绝")
    assert br.runtime.execution_count() == exec_after_first and len(sess.plan_book.receipts) == receipts_before, \
        "字段 external_effect_count 过期票不得产生任何 PR03 调用/事件"

    # 同支经重新审议的新尝试：票据新鲜、交 PR03 检查规则（丙在场则真实 Committed，且新事件由 PR03 正式提交）
    br.advance_clock(3)
    fx.send_external_time_signal(br, to_subjects=("a",), at_time=3, tag="c4-fresh-t3")
    br.deliver_due()
    sess.review("a")
    sp_fresh = sess.preview_step("a")
    assert sp_fresh.ticket is not None and sp_fresh.step.selection_type == "attempt"
    out_fresh = sess.commit_step(sp_fresh.ticket)
    assert out_fresh.receipt.result == "Committed" and br.runtime.execution_count() == 2

    # 配对 A05（丙不在场）：经重新审议的新鲜票据由 PR03 判 Rejected —— 与上面的 stale_ticket 明确分列
    r_a05_like = __import__("planning_scenarios", fromlist=["run_a_case"]).run_a_case("A05")
    assert r_a05_like.oracle["attempts"][-1] == "A>C:Rejected" and r_a05_like.oracle["commits"] == ["B>A"]


def check_p31_d_bounded_variants_and_budget_clock_forward_miss():
    import planning_scenarios as sc
    runs = {m: sc.run_bounded_variant(m) for m in ("full", "multi_preview", "zero_budget", "checkpoint")}
    base = runs["full"]
    for m, r in runs.items():
        for k in ("world_effects", "visible_messages", "views", "goal_biz", "final_world"):
            assert r[k] == base[k], f"字段 D_variant_{k} 模式 {m} 与 full 不一致：{r[k]} vs {base[k]}"
        assert r["exec_count"] == 2 and r["plan_msg_receipts"] == 1
        # 预览次数绝不计为世界事件或正式作用
        assert r["metrics"]["event_attempts"] == 2 and r["metrics"]["message_sends"] == 1
    assert runs["multi_preview"]["metrics"]["preview_calls"] > base["metrics"]["preview_calls"]
    assert runs["zero_budget"]["metrics"]["step_budget_zero"] == 3
    assert runs["checkpoint"]["metrics"]["restores"] == 2

    # 预算耗尽期间世界时间真的前进 -> 旧票过期且窗口允许错过，禁止回填过去
    from simulation.planning import PlanningStaleError
    mgr, br, _ = fx.make_lamp_world()
    sess = PlanSession.start(mgr, str(br.history_id), config=fx.build_session_config("cooperate"))
    sess.review("a")
    sess.commit_step(sess.preview_step("a").ticket)
    br.advance_clock(2)
    br.deliver_due()
    sess.review("b")
    sess.commit_step(sess.preview_step("b").ticket)
    br.advance_clock(3)
    fx.send_external_time_signal(br, to_subjects=("a",), at_time=3, tag="d-miss-t3")
    br.deliver_due()
    sess.review("a")
    sp3 = sess.preview_step("a")
    assert sp3.ticket is not None
    out0 = sess.commit_step(sp3.ticket, step_budget=0)
    assert not out0.executed and out0.no_change
    # 零预算暂停期间外部时间前进到 T4（不执行 T3 步骤）
    br.advance_clock(4)
    fx.send_external_time_signal(br, to_subjects=("a",), at_time=4, tag="d-miss-t4")
    br.deliver_due()
    _expect_exc(PlanningStaleError, lambda: sess.commit_step(sp3.ticket), "stale_ticket_budget_pause_clock_moved")
    sess.review("a")
    sp4 = sess.preview_step("a")
    assert sp4.ticket is None and sp4.step.selection_type != "attempt", \
        f"字段 missed_window 预算耗尽后时钟已到 T4，须允许错过 T3 窗口且不回填：{sp4.step.to_dict()}"
    assert EffectiveWorld(br.runtime).effective("custodian", "lamp").value == "a"


def check_p32_non_custody_archive_inquiry_mini_case():
    import planning_scenarios as sc
    r = sc.run_archive_inquiry_mini()
    assert r["exec_count"] == 0 and r["pr09_event_count"] == 0, "非库房用例不得产生任何保管/世界事件"
    assert r["msg_envelopes"] == 2 and r["pr09_msg_count"] == 2, "非库房用例仅询问与回复两封信"
    assert r["p_current_answer"] == "denied-copy" and r["p_goal_status"] == ["True"]
    assert r["p_plan_ended"] == "ended" and r["p_plan_end_reason"] == "archive_refusal_answer_received", \
        f"非库房询问收到结构化拒绝回信后应走对应终局：{r}"


def check_p33_tiered_runner_and_native_guards():
    import importlib.util, subprocess
    spec = importlib.util.spec_from_file_location("tc_planning_check", ROOT / "tools" / "check.py")
    tc = importlib.util.module_from_spec(spec)
    sys.modules["tc_planning_check"] = tc
    spec.loader.exec_module(tc)

    assert "planning" in tc.CASE_SUITES and tc.CASE_SUITES["planning"] == (
        "simulation/tests/run_planning_tests.py", "PLANNING_CASE_ID"), "字段 P33_case_registered planning case 套件注册不符"
    mod_scripts = set(tc.build_plan("module", "planning").scripts)
    required_mod = {
        "simulation/tests/run_planning_tests.py", "simulation/tests/run_motivation_tests.py",
        "simulation/tests/run_opportunity_tests.py", "simulation/tests/run_cognition_tests.py",
        "simulation/tests/run_execution_tests.py", "simulation/tests/run_history_tests.py",
    }
    assert required_mod <= mod_scripts, f"字段 P33_module_plan module planning 须覆盖规划/动力/机会/认知/执行/历史：{mod_scripts}"
    assert len(tc.FAST_SCRIPTS) == 10 and "simulation/tests/run_planning_tests.py" in tc.FAST_SCRIPTS and "simulation/tests/run_scheduling_tests.py" in tc.FAST_SCRIPTS
    assert len(tc.FULL_SCRIPTS) == 20 and "simulation/tests/run_planning_tests.py" in tc.FULL_SCRIPTS and "simulation/tests/run_scheduling_tests.py" in tc.FULL_SCRIPTS
    errs = tc.validate_manifest()
    assert errs == [], f"字段 P33_manifest_consistent 工作流/文档/调度器清单对账失败：{errs}"

    base_env = {k: v for k, v in os.environ.items()
                if k not in ("PLANNING_FILTER", "PLANNING_CASE_ID", "GITHUB_ACTIONS", "PYTHONOPTIMIZE")}
    base_env["PYTHONDONTWRITEBYTECODE"] = "1"
    script = str(ROOT / "simulation" / "tests" / "run_planning_tests.py")

    def run_child(args=(), extra_env=None):
        env = dict(base_env)
        env.update(extra_env or {})
        return subprocess.run([sys.executable, *args, script], cwd=str(ROOT), env=env,
                              capture_output=True, text=True, timeout=60)

    p_exact = run_child(extra_env={"PLANNING_CASE_ID": "P01"})
    assert p_exact.returncode == 0 and "PASS P01 " in p_exact.stdout and "PASS P02 " not in p_exact.stdout, \
        f"字段 P33_native_exact PLANNING_CASE_ID=P01 须精确只跑 P01：{p_exact.stdout[-300:]}"

    p_zero = run_child(extra_env={"PLANNING_CASE_ID": "P99"})
    assert p_zero.returncode != 0 and "case_zero_match" in p_zero.stdout, "字段 P33_native_zero 不存在编号须非零且报 case_zero_match"
    p_ambig = run_child(extra_env={"PLANNING_FILTER": "守卫", "PLANNING_CASE_ID": "P01"})
    assert p_ambig.returncode != 0 and "ambiguous_filter" in p_ambig.stdout, "字段 P33_native_ambig 双筛选须拒绝"
    p_ci = run_child(extra_env={"GITHUB_ACTIONS": "true", "PLANNING_CASE_ID": "P01"})
    assert p_ci.returncode != 0 and "ci_filter_forbidden" in p_ci.stdout, "字段 P33_native_ci CI 下筛选必须拒绝"
    p_opt = run_child(args=("-O",))
    assert p_opt.returncode != 0 and "assertions_disabled" in (p_opt.stdout + p_opt.stderr), \
        f"字段 P33_native_optimize -O 关闭断言必须非零退出：{(p_opt.stdout + p_opt.stderr)[-300:]}"

    # 官方 CLI case planning P01 通路
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        pc = subprocess.run([sys.executable, "-B", "tools/check.py", "case", "planning", "P01", "--out-dir", td],
                            cwd=str(ROOT), env=base_env, capture_output=True, text=True, timeout=60)
        assert pc.returncode == 0, f"字段 P33_cli_case tools/check.py case planning P01 失败：{pc.stdout[-400:]}"


def _bldr_world_conflict_both_custodian():
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="pr09-conflict-world-"))
    fx._TEMP_DIRS.append(str(tmp))
    en = tmp / "entries"
    en.mkdir()
    files = {
        "a": fx._card("a", "character"), "b": fx._card("b", "character"), "c": fx._card("c", "character"),
        "office": fx._card("office", "location"), "lamp": fx._card("lamp", "item"),
        "ev-ma": fx._ev_card("ev-ma", "move", 0.1, obj=("a",), to=("office",)),
        "ev-mb": fx._ev_card("ev-mb", "move", 0.1, obj=("b",), to=("office",)),
        "ev-ml": fx._ev_card("ev-ml", "move", 0.1, obj=("lamp",), to=("office",)),
        "ev-cb": fx._ev_card("ev-cb", "custody", 0.5, by=("b",), to=("b",), obj=("lamp",)),
        "ev-cc": fx._ev_card("ev-cc", "custody", 0.5, by=("b",), to=("c",), obj=("lamp",)),
    }
    for name, txt in files.items():
        (en / f"{name}.md").write_text(txt, encoding="utf-8")
    from simulation import load_world_state
    from simulation.runtime import create_runtime
    rt = create_runtime(load_world_state(tmp))
    rt.advance_clock(1)
    mgr = fx.HistoryManager()
    br = mgr.create_root(rt, history_id="hist-conflict-pair", execution_rules=[fx.CustodyTransferRule()], visibility_rules=())
    return mgr, br


def check_p34_r1_noncommit_receipts_survive_fork_and_same_branch_restore():
    import planning_scenarios as sc
    from simulation.planning import (PlanCheckpointError, save_plan_checkpoint, restore_plan_session,
                                     verify_plan_receipts_against_branch)
    from simulation.execution import EffectiveWorld

    for cid, exp_results, exp_cust in (
        ("A05", ["Enqueued", "Committed", "Rejected"], "a"),
        ("A07", ["Enqueued", "Rejected"], None),
    ):
        r = sc.run_a_case(cid)
        bundle = save_plan_checkpoint(r.session)  # 保存端共用检查必须通过
        child = r.manager.fork(str(r.branch.history_id),
                               at_checkpoint_id=bundle.paired_checkpoint().world_checkpoint_id)
        before_child_exec = child.runtime.execution_count()
        new_s = restore_plan_session(r.manager, child, bundle)
        assert new_s.plan_book.to_dict() == r.session.plan_book.to_dict(), f"{cid} 恢复后完整计划书与回执须一致"
        assert child.runtime.execution_count() == before_child_exec == len(r.oracle["commits"])
        if exp_cust is not None:
            assert EffectiveWorld(child.runtime).effective("custodian", "lamp").value == exp_cust
        rcpts = list(new_s.plan_book.receipts)
        ext_res = [x.result for x in rcpts if x.effect_kind in ("message", "event")]
        assert ext_res == exp_results, f"{cid} 外部回执序列不符：{ext_res}"
        for x in rcpts:
            if x.effect_kind == "event" and x.result != "Committed":
                assert x.committed_event_id is None and x.external_sequence is None and x.attempt_id

        # 同支恢复也通过（状态与 bundle 一致时允许安装新代次，不丢拒绝回执）
        same_s = restore_plan_session(r.manager, r.branch, bundle)
        assert same_s.plan_book.to_dict() == r.session.plan_book.to_dict()
        assert r.branch.runtime.execution_count() == len(r.oracle["commits"])

        # 共享核对函数本身的双向验证
        summary = verify_plan_receipts_against_branch(r.session.plan_book.receipts, r.branch)
        assert summary["committed_verified"] == len(r.oracle["commits"]), f"{cid} Committed 计数不符"

    # 正对照 A01 子支恢复
    r1 = sc.run_a_case("A01")
    b1 = save_plan_checkpoint(r1.session)
    ch1 = r1.manager.fork(str(r1.branch.history_id), at_checkpoint_id=b1.world_checkpoint_id)
    s1 = restore_plan_session(r1.manager, ch1, b1)
    assert s1.plan_book.to_dict() == r1.session.plan_book.to_dict() and ch1.runtime.execution_count() == 2

    # 负向 1：缺少真正已提交的正式记录时拒绝（Committed 回执不能脱离正式账本存在）
    r05 = sc.run_a_case("A05")
    b05 = save_plan_checkpoint(r05.session)
    _expect_exc(PlanCheckpointError,
                lambda: verify_plan_receipts_against_branch(r05.session.plan_book.receipts, r05.branch, exec_records=()),
                "receipt_commit_missing")

    # 负向 2：Committed 序号与正式记录不符拒绝
    comm_r = next(x for x in r05.session.plan_book.receipts if x.result == "Committed")
    bad_seq_r = replace(comm_r, external_sequence=comm_r.external_sequence + 1)
    _expect_exc(PlanCheckpointError,
                lambda: verify_plan_receipts_against_branch((bad_seq_r,), r05.branch, exec_records=(r05.branch.runtime.execution_records()[0],)),
                "receipt_commit_sequence")

    # 负向 2b：Committed 回执内容摘要被改拒绝
    bad_eff_r = replace(comm_r, effect_digest="0" * 64)
    _expect_exc(PlanCheckpointError,
                lambda: verify_plan_receipts_against_branch((bad_eff_r,), r05.branch),
                "receipt_commit_content")
    # 负向 3：非 Committed 回执冒领一个真实已提交的 event_id 拒绝
    non_r = next(x for x in r05.session.plan_book.receipts if x.effect_kind == "event" and x.result != "Committed")
    imposter = replace(non_r, event_id=comm_r.event_id, effect_digest="0" * 64)
    _expect_exc(PlanCheckpointError,
                lambda: verify_plan_receipts_against_branch((imposter,), r05.branch),
                "receipt_noncommit_ref")

    # 负向 4：模型层拒绝非 Committed 携带正式序号或 committed_event_id
    _expect_exc(PlanningInputError, lambda: replace(non_r, external_sequence=0), "r1_model_noncommit_no_sequence")
    _expect_exc(PlanningInputError, lambda: replace(non_r, committed_event_id="ev-fake"), "r1_model_noncommit_no_commit_ref")

    # 负向 5：恢复到世界前缀不足的早期子支拒绝且目标分支零副作用
    m, br, _ = fx.make_lamp_world(history_id="hist-r1-early")
    s_early = PlanSession.start(m, str(br.history_id), config=fx.build_session_config("cooperate"))
    early_cp = m.save_checkpoint(str(br.history_id), reason="before-request")
    s_early.review("a")
    s_early.commit_step(s_early.preview_step("a").ticket)
    late_bnd = save_plan_checkpoint(s_early)
    child_e = m.fork(str(br.history_id), at_checkpoint_id=early_cp.checkpoint_id)
    child_plan_before = child_e.cognition.messages()
    _expect_exc(PlanCheckpointError, lambda: restore_plan_session(m, child_e, late_bnd), "r1_restore_wrong_prefix")
    assert child_e.runtime.execution_count() == 0 and len(child_e.cognition.messages()) == len(child_plan_before)


def check_p35_r2_four_backend_results_same_visible_progress_and_next_choice():
    import tempfile
    from simulation import load_world_state
    from simulation.runtime import create_runtime

    def build_outcome(status):
        if status == "Conflict":
            mgr, br = _bldr_world_conflict_both_custodian()
        else:
            _, _, tmp = fx.make_lamp_world(visibility_mode="none")
            path = Path(tmp) / "entries" / "ev-mv-a.md"
            if status == "Unresolved":
                path.unlink()
            elif status == "Rejected":
                path.write_text(path.read_text(encoding="utf-8").replace("office", "storehouse"), encoding="utf-8")
            rt = create_runtime(load_world_state(tmp))
            rt.advance_clock(1)
            mgr = fx.HistoryManager()
            br = mgr.create_root(rt, history_id=f"hist-pair-{status}", execution_rules=[fx.CustodyTransferRule()],
                                 visibility_rules=())
        br.grant_initial("b", [BeliefClaim("custodian", "lamp", "b", fact_time=1)], at_time=1)
        br.advance_clock(2)
        fx.deliver_external_message(br, sender="a", receiver="b", claims=[
            BeliefClaim(fx.REQ_AXIS, "lamp", fx.REQ_OPEN_VAL, fact_time=2),
            BeliefClaim(fx.REQ_TARGET_AXIS, "lamp", "a", fact_time=2),
            BeliefClaim(fx.REQ_CODE_AXIS, "lamp", "req-pair-1", fact_time=2),
        ], deliver_at=2)
        br.deliver_due()
        s = PlanSession.start(mgr, str(br.history_id), config=fx.build_session_config("cooperate"))
        s.review("b")
        before_si = s.build_subject_plan_input("b").to_json()
        before_vf = br.cognition.view_for("b").fingerprint()
        r = s.commit_step(s.preview_step("b").ticket)
        after_vf = br.cognition.view_for("b").fingerprint()
        assert r.receipt.result == status, f"本用例须真实触发 PR03 {status}，实际 {r.receipt.result}"
        assert before_vf == after_vf, f"无观察可见性下四种结果后视图指纹必须不变：{status}"
        after_si = s.build_subject_plan_input("b").to_json()
        sp_after = s.preview_step("b")
        # 意图已消耗：无新材料时四种结果都不自动重试
        assert sp_after.ticket is None and s.current_public_intention("b") is None
        # 下一轮同视图重审对照（同刻再做一次 review）
        s.review("b")
        after_review_si = s.build_subject_plan_input("b").to_json()
        next_preview = s.preview_step("b")
        return {
            "before_si": before_si, "after_si": after_si, "after_vf": after_vf,
            "next_after": (sp_after.step.selection_type, sp_after.step.wait_reason),
            "review_si": after_review_si,
            "review_next": (next_preview.step.selection_type, next_preview.step.wait_reason),
            "review_intention_method": (s.current_public_intention("b") or {}).get("method_id"),
            "branch": br, "session": s,
        }

    runs = {st: build_outcome(st) for st in ("Committed", "Rejected", "Unresolved", "Conflict")}
    base = runs["Committed"]
    for st, r in runs.items():
        assert r["before_si"] == base["before_si"], "字段 R2_pre_inputs_equal 事前主体输入必须一致"
        assert r["after_vf"] == base["after_vf"], f"字段 R2_view_fingerprint 事后视图指纹须一致：{st}"
        assert r["after_si"] == base["after_si"], f"字段 R2_same_public_plan_progress 四种后台结果改变了公开计划进度：{st}"
        assert r["next_after"] == base["next_after"], f"字段 R2_same_next_wait 四种后台结果改变下一次等待原因：{st}"
        assert r["review_si"] == base["review_si"] and r["review_next"] == base["review_next"], \
            f"字段 R2_same_after_next_review 下一轮同视图重审结果仍不得受隐藏后台结果影响：{st}"

    # 一次真实可见材料到达后，选择才允许产生差异（给甲/乙发持灯可见消息使乙 await 唤醒到终点）
    br_c = base["branch"]
    br_c.advance_clock(3)
    fx.deliver_external_message(br_c, sender="a", receiver="b",
                                claims=(BeliefClaim("custodian", "lamp", "a", False, fact_time=3),),
                                deliver_at=3, sent_time=3, update_mode="accept", tag="visible-outcome")
    br_c.deliver_due()
    assert br_c.cognition.view_for("b").fingerprint() != base["after_vf"]
    sp_new = base["session"].preview_step("b")
    assert sp_new.step.selection_type != "wait" or sp_new.step.wait_reason != base["next_after"][1], \
        f"新可见观察到达后选择应产生差异：{sp_new.step.to_dict()}"


def check_p36_r3_lineage_guard_and_legal_start_entries():
    from simulation.planning import PlanCheckpointError, save_plan_checkpoint, restore_plan_session

    # 正对照 1：带普通非规划消息的根分支首次接入规划 -> 合法 start
    m1, b1, _ = fx.make_lamp_world(history_id="hist-first-pr09-root")
    fx.deliver_external_message(b1, sender="b", receiver="a",
                                claims=(BeliefClaim("plain_note", "lamp", "hello", fact_time=1),),
                                deliver_at=1, update_mode="accept", tag="pre-plan-plain")
    b1.deliver_due()
    assert len(b1.cognition.messages()) == 1
    s1 = PlanSession.start(m1, str(b1.history_id), config=fx.build_session_config("cooperate"))
    assert s1.plan_book.instances == ()

    # 正对照 2：分叉自【从未运行过规划】的普通分支，子支可正常普通 start（哪怕父支有普通消息）
    m2, b2, _ = fx.make_lamp_world(history_id="hist-unplanned-parent")
    fx.deliver_external_message(b2, sender="b", receiver="a",
                                claims=(BeliefClaim("plain_note", "lamp", "hi", fact_time=1),),
                                deliver_at=1, update_mode="accept", tag="unplanned-msg")
    b2.deliver_due()
    c_plain = m2.fork(str(b2.history_id))
    s_cp = PlanSession.start(m2, str(c_plain.history_id), config=fx.build_session_config("cooperate"))
    assert s_cp.history_id == str(c_plain.history_id)

    # 反例 + 正恢复链：根分支发信后保存，子支拒绝普通 start，可配套恢复；多代孙支同样拒绝普通 start、可配套恢复
    m, b, _ = fx.make_lamp_world(history_id="hist-r3-planned-root")
    s_root = PlanSession.start(m, str(b.history_id), config=fx.build_session_config("cooperate"))
    s_root.review("a")
    s_root.commit_step(s_root.preview_step("a").ticket)
    bnd0 = save_plan_checkpoint(s_root)
    root_msgs_before = len(b.cognition.messages())
    root_plan_before = canon(s_root.plan_book.to_dict())

    child1 = m.fork(str(b.history_id), at_checkpoint_id=bnd0.world_checkpoint_id)
    _expect_exc(PlanningError, lambda: PlanSession.start(m, str(child1.history_id), config=fx.build_session_config()),
                "plan_start_inherited_prefix")
    assert len(child1.cognition.messages()) == root_msgs_before, "被拒绝的普通 start 不得改动子支消息"

    s_c1 = restore_plan_session(m, child1, bnd0)
    # 正向恢复继续：重审后从 n_await_reply 等待门走，不重发请求
    s_c1.review("a")
    sp_after_restore = s_c1.preview_step("a")
    if sp_after_restore.ticket is not None:
        s_c1.commit_step(sp_after_restore.ticket)
    req_like_msgs_c1 = [x for x in child1.cognition.messages() if x.sender == "a"]
    assert len(req_like_msgs_c1) == 1, f"正向恢复继续不得产生第二封甲请求信：{len(req_like_msgs_c1)}"

    bnd_c1 = save_plan_checkpoint(s_c1)
    grand = m.fork(str(child1.history_id), at_checkpoint_id=bnd_c1.world_checkpoint_id)
    _expect_exc(PlanningError, lambda: PlanSession.start(m, str(grand.history_id), config=fx.build_session_config()),
                "plan_start_inherited_prefix")
    s_grand = restore_plan_session(m, grand, bnd_c1)
    assert len([x for x in grand.cognition.messages() if x.sender == "a"]) == 1 and s_grand.plan_book.to_dict() == s_c1.plan_book.to_dict()

    # 兄弟支：各自独立恢复，消息计数互不污染，父支与早期包不动
    sib = m.fork(str(b.history_id), at_checkpoint_id=bnd0.world_checkpoint_id)
    _expect_exc(PlanningError, lambda: PlanSession.start(m, str(sib.history_id), config=fx.build_session_config()),
                "plan_start_inherited_prefix")
    s_sib = restore_plan_session(m, sib, bnd0)
    assert len(s_sib.plan_book.receipts) == len(bnd0.plan_book_dict["receipts"])
    assert len(b.cognition.messages()) == root_msgs_before and canon(s_root.plan_book.to_dict()) == root_plan_before
    assert len(child1.cognition.messages()) == root_msgs_before and len(sib.cognition.messages()) == root_msgs_before
    # 早期包未因多代分叉而混入后续计划
    assert len(bnd0.plan_book_dict["instances"]) == 1 and bnd0.plan_book_dict["instances"][0]["owner_id"] == "a"


def check_p37_r4_reconcile_three_way_and_view_change_after_write():
    from simulation.planning import PendingReconciliationError

    # R4a 发送前抛错：查实未发生、前缀与意向未变 -> 原 ID 重试一次，幂等
    m, b, _ = fx.make_lamp_world()
    s = PlanSession.start(m, str(b.history_id), config=fx.build_session_config("cooperate"))
    s.review("a")
    t = s.preview_step("a").ticket
    orig_send = b.send_message
    def send_fail_before(**kw):
        raise RuntimeError("before-send-injection")
    b.send_message = send_fail_before
    _expect_exc(PendingReconciliationError, lambda: s.commit_step(t), "r4a_pending_injected")
    b.send_message = orig_send
    assert not b.cognition.messages() and s.has_pending_reconciliation
    try:
        r_a1 = s.reconcile()
    except Exception as e:
        raise AssertionError(f"字段 reconcile_retry_same_id 未发生发送且前缀/意向未变时必须能原 ID 重试：{type(e).__name__}: {e}") from e
    r_a2 = s.reconcile()
    assert r_a1["reconciled"] == 1 and r_a1["pending"] == 0 and r_a2["reconciled"] == 0 and r_a2["changed"] is False
    assert len(b.cognition.messages()) == 1 and not s.has_pending_reconciliation
    assert s.plan_book.receipts[0].command_id == t.command_id and b.cognition.deliveries()[0].deliver_at == 2

    # R4b 发送时改 deliver_at 后抛错：保留待核对、不记原命令成功、不改写外部信封
    m2, b2, _ = fx.make_lamp_world()
    s2 = PlanSession.start(m2, str(b2.history_id), config=fx.build_session_config("cooperate"))
    s2.review("a")
    t2 = s2.preview_step("a").ticket
    orig_send2 = b2.send_message
    def send_mutated_then_raise(**kw):
        kw2 = dict(kw)
        kw2["deliver_at"] = 4
        orig_send2(**kw2)
        b2.send_message = orig_send2
        raise RuntimeError("after-mutated-send")
    b2.send_message = send_mutated_then_raise
    _expect_exc(PendingReconciliationError, lambda: s2.commit_step(t2), "r4b_pending_injected")
    b2.send_message = orig_send2
    _expect_exc(PendingReconciliationError, lambda: s2.reconcile(), "pending_reconciliation_message_mismatch")
    assert s2.has_pending_reconciliation and s2.plan_book.receipts == () and \
        b2.cognition.deliveries()[0].deliver_at == 4 and b2.cognition.deliveries()[0].status == "pending", \
        "R4b 冲突信封须保留待核对、不改写外部送达时间、不写任何落定回执"

    # R4b2 claims 被改同判冲突
    m2b, b2b, _ = fx.make_lamp_world()
    s2b = PlanSession.start(m2b, str(b2b.history_id), config=fx.build_session_config("cooperate"))
    s2b.review("a")
    t2b = s2b.preview_step("a").ticket
    orig_sb = b2b.send_message
    def claims_mutated(**kw):
        kw2 = dict(kw)
        kw2["text"] = "tampered-text"
        orig_sb(**kw2)
        b2b.send_message = orig_sb
        raise RuntimeError("after-text-mutation")
    b2b.send_message = claims_mutated
    _expect_exc(PendingReconciliationError, lambda: s2b.commit_step(t2b), "pending_reconciliation")
    b2b.send_message = orig_sb
    _expect_exc(PendingReconciliationError, lambda: s2b.reconcile(), "pending_reconciliation_message_mismatch")
    assert s2b.has_pending_reconciliation and s2b.plan_book.receipts == ()

    # R4c-control（无新消息原 ID 重试成功）与 R4c（可见撤回消息后旧意向失效释放，不重试、可重新审议）
    for changed in (False, True):
        me, be, _ = fx.make_lamp_world()
        se = PlanSession.start(me, str(be.history_id), config=fx.build_session_config("cooperate"))
        se.review("a")
        se.commit_step(se.preview_step("a").ticket)
        be.advance_clock(2)
        be.deliver_due()
        se.review("b")
        tb = se.preview_step("b").ticket
        orig_exec = be.execute_event
        def exec_fail_before(*args, **kw):
            raise RuntimeError("before-event")
        be.execute_event = exec_fail_before
        _expect_exc(PendingReconciliationError, lambda: se.commit_step(tb), "pending_reconciliation")
        be.execute_event = orig_exec
        assert se.has_pending_reconciliation and be.runtime.execution_count() == 0
        if changed:
            fx.deliver_external_message(be, sender="a", receiver="b",
                                        claims=(BeliefClaim(fx.REQ_AXIS, "lamp", "cancelled", fact_time=2),),
                                        deliver_at=2, update_mode="accept", tag=f"cancel-{changed}")
            be.deliver_due()
            assert se.current_public_intention("b") is None
        r_ev = se.reconcile()
        if changed:
            assert be.runtime.execution_count() == 0 and not se.has_pending_reconciliation, \
                "字段 applied_intention_only 可见失效后不得重试旧交接"
            assert r_ev["invalidated"] == 1 and r_ev["reconciled"] == 0 and r_ev["pending"] == 0, \
                f"字段 applied_intention_only 失效释放须返回 invalidated=1 且清空待核对：{r_ev}"
            assert not [x for x in se.plan_book.receipts if x.effect_kind == "event"]
            rv = se.review("b")
            assert rv.preview.completion == "complete", "失效释放封锁后必须能立即重新审议"
        else:
            assert r_ev["reconciled"] == 1 and be.runtime.execution_count() == 1 and not se.has_pending_reconciliation
            assert be.runtime.execution_count() == 1

    # 已发生外部写入后即使视图随后变更，reconcile 也只补同步/补记不重复执行（事件与消息各一）
    me2, be2, _ = fx.make_lamp_world()
    se2 = PlanSession.start(me2, str(be2.history_id), config=fx.build_session_config("cooperate"))
    se2.review("a")
    ta = se2.preview_step("a").ticket
    orig_s3 = be2.send_message
    def send_ok_raise(**kw):
        orig_s3(**kw)
        be2.send_message = orig_s3
        raise RuntimeError("after-send-before-return")
    be2.send_message = send_ok_raise
    _expect_exc(PendingReconciliationError, lambda: se2.commit_step(ta), "pending_reconciliation")
    # 视图变化：给发件人甲另投一封外部消息
    fx.deliver_external_message(be2, sender="b", receiver="a",
                                claims=(BeliefClaim("later_note", "obj", "v", fact_time=1),),
                                deliver_at=1, update_mode="accept", tag="after-crash-view-change")
    be2.deliver_due()
    r_after_v = se2.reconcile()
    assert r_after_v["reconciled"] == 1 and len(be2.cognition.messages()) == 2, \
        "已发生入队后即使视图变化也只能补记原消息不得重发（另一封为外部注入消息）"
    # 2 封里只有 1 封来自 PR09
    assert len([x for x in se2.plan_book.receipts if x.effect_kind == "message"]) == 1


def check_p38_r5_alternative_shared_eligibility_and_monotonic_seq():
    from simulation.planning.policy import evaluate_template_candidate
    from simulation.motivation import MotivationStrategy

    def snap(sess, br):
        return (canon(sess.plan_book.to_dict()), dict(sess.metrics), len(br.cognition.messages()),
                br.runtime.execution_count(), canon(sess.goal_book.to_dict()))

    # R5a 不存在目标拒绝且零副作用
    m, b, _ = fx.make_lamp_world()
    s = PlanSession.start(m, str(b.history_id), config=fx.build_session_config("cooperate"))
    s.review("a")
    before = snap(s, b)
    e1 = _expect_exc(PlanningError, lambda: s.start_alternative_plan(
        "a", goal_id="missing-goal", template_id="pt-relay-custody", template_version=1), "alternative_goal_missing")
    assert "alternative_goal_missing" in str(e1) and snap(s, b) == before

    # 纯共享资格校验：未采纳、无承诺、待审状态分别拒绝
    tpl_a = fx.plan_templates()[0]
    base_goal = {"goal_id": "g1", "state": "adopted", "pursuing": True, "has_commitment": True,
                 "pending_review": False, "template_id": tpl_a.goal_template_id}
    view_a = b.cognition.view_for("a")
    assert evaluate_template_candidate(tpl_a, subject_id="a", goal=None, goals=[], roles=("requester",),
                                       learned_source="s", learned_source_ref="r", view=view_a, intention=None).code == "goal_not_found", \
        "字段 alternative_goal_adopted 无目标应判 goal_not_found"
    assert evaluate_template_candidate(tpl_a, subject_id="a", goal=dict(base_goal, state="considered"), goals=[],
                                       roles=("requester",), learned_source="s", learned_source_ref="r",
                                       view=view_a, intention=None).code == "goal_not_adopted", "字段 alternative_goal_adopted 未采纳或无承诺目标不得通过共享资格"
    assert evaluate_template_candidate(tpl_a, subject_id="a", goal=dict(base_goal, has_commitment=False), goals=[],
                                       roles=("requester",), learned_source="s", learned_source_ref="r",
                                       view=view_a, intention=None).code == "goal_not_adopted", "字段 alternative_goal_adopted 未采纳或无承诺目标不得通过共享资格"
    assert evaluate_template_candidate(tpl_a, subject_id="a", goal=dict(base_goal, pending_review=True), goals=[],
                                       roles=("requester",), learned_source="s", learned_source_ref="r",
                                       view=view_a, intention=None).code == "goal_pending_review", "字段 alternative_goal_adopted 待重审目标不得通过共享资格"

    # 模板目标类型不匹配 / 未学模板 / 不存在模板：全部拒绝且会话零变化
    t_b_help = fx.plan_templates()[1]
    import planning_scenarios as _sc38
    r_a01_c = _sc38.run_a_case("A01")
    closed_gid = next(e.goal_id for e in r_a01_c.session.goal_book.ledger_for("a").entries if e.state == "closed")
    e_closed = _expect_exc(PlanningError, lambda: r_a01_c.session.start_alternative_plan(
        "a", goal_id=closed_gid, template_id="pt-relay-custody", template_version=1), "alternative_goal_adopted")
    assert "goal_not_adopted" in str(e_closed)
    e_mis = _expect_exc(PlanningError, lambda: s.start_alternative_plan(
        "a", goal_id=next(e.goal_id for e in s.goal_book.ledger_for("a").entries), template_id=t_b_help.template_id,
        template_version=1), "alternative_template_mismatch")
    assert snap(s, b) == before
    _expect_exc(PlanningError, lambda: s.start_alternative_plan(
        "a", goal_id=next(e.goal_id for e in s.goal_book.ledger_for("a").entries),
        template_id="never-registered-tpl", template_version=1), "alternative_unknown_template")
    assert snap(s, b) == before

    # 入口守卫 False / Unknown / Both 三态统一拒绝，且不改旧实例、计数或回执
    for mode, guard, exp_code in (
        ("False", Guard("g-f", "belief_is", (("axis", "custodian"), ("subject", "lamp"), ("value", "a"))), "entry_guard_false"),
        ("Unknown", Guard("g-u", "belief_is", (("axis", "axis_never_observed"), ("subject", "lamp"), ("value", "z"))), "entry_guard_unknown"),
        ("Both", Guard("g-b", "belief_is", (("axis", "custodian"), ("subject", "lamp"), ("value", "a"))), "entry_guard_conflict"),
    ):
        mm, bb, _ = fx.make_lamp_world()
        if mode == "Both":
            bb.grant_initial("a", [BeliefClaim("custodian", "lamp", "a", False, 1),
                                   BeliefClaim("custodian", "lamp", "b", False, 1)], at_time=1, update_mode="keep_conflict")
            from simulation import Status as _S
            assert bb.cognition.view_for("a").belief_status("custodian", "lamp", "a") is _S.BOTH
        from dataclasses import replace as drep
        tpl_g = drep(tpl_a, entry_guard=guard)
        reg = fx.TemplateRegistry(methods=tuple(fx.method_infos().values()), bindings=fx.effect_bindings())
        for t in (tpl_g, *fx.plan_templates()[1:]):
            reg.register(t)
        cfg_g = fx.build_session_config(registry=reg)
        sg = PlanSession.start(mm, str(bb.history_id), config=cfg_g)
        sg.review("a")
        before_g = snap(sg, bb)
        gid_g = sg.goal_book.ledger_for("a").entries[0].goal_id
        eg = _expect_exc(PlanningError, lambda: sg.start_alternative_plan(
            "a", goal_id=gid_g, template_id=tpl_g.template_id, template_version=1), f"alternative_entry_guard_{mode}")
        assert exp_code in str(eg) and snap(sg, bb) == before_g, f"入口 {mode} 拒绝路径不符或产生副作用：{eg}"

    # 有效替代替换正对照：先立实例 P1（有当前意向），再替代为 P2（supersedes 链 + 单调 public_seq）
    mv, bv, _ = fx.make_lamp_world()
    sv = PlanSession.start(mv, str(bv.history_id), config=fx.build_session_config("cooperate"))
    sv.review("a")
    gid_v = sv.goal_book.ledger_for("a").entries[0].goal_id
    p1 = sv.start_alternative_plan("a", goal_id=gid_v, template_id=tpl_a.template_id, template_version=1,
                                   reason="valid_initial_selection")
    assert p1.public_seq == 1 and p1.supersedes is None and bv.cognition.messages() == ()  # 纯计划实例化不写世界
    s_before_bad_seq = snap(sv, bv)
    _expect_exc(PlanningError, lambda: sv.start_alternative_plan(
        "a", goal_id=gid_v, template_id=tpl_a.template_id, template_version=1, public_seq=1),
        "public_seq_monotonic")
    assert snap(sv, bv) == s_before_bad_seq
    p2 = sv.start_alternative_plan("a", goal_id=gid_v, template_id=tpl_a.template_id, template_version=1,
                                   reason="valid_second_route")
    assert p2.supersedes == p1.plan_id and p2.public_seq == 2 and p2.request_code != p1.request_code
    old_in_book = sv.plan_book.instance(p1.plan_id)
    assert old_in_book is not None and old_in_book.status == "superseded"
    assert sv.plan_book.active_for_goal("a", gid_v).plan_id == p2.plan_id
    active_cnt = sum(1 for i in sv.plan_book.instances if i.goal_id == gid_v and i.status in ("active", "pending_review"))
    assert active_cnt == 1

    # 旧拒信不串单：给新计划 P2 的参数核对旧 request_code 的合法拒信 -> 不匹配
    br_advance = bv
    br_advance.advance_clock(2)
    fx.deliver_external_message(br_advance, sender="b", receiver="a",
                                claims=(BeliefClaim("plan_reply", p1.request_code, "refused", False, 2),
                                        BeliefClaim("plan_reply_item", "lamp", "refused", False, 2)),
                                deliver_at=2, sent_time=2, update_mode="accept", tag="old-req-refusal-to-new-plan")
    br_advance.deliver_due()
    from simulation.planning.policy import _eval_guard
    ref_g = next(g for n in tpl_a.nodes if n.kind == "choose" for g, _ in n.cases if g.kind == "message_match")
    st_old_on_new, _ = _eval_guard(ref_g, view=br_advance.cognition.view_for("a"), goals=[],
                                   plan_params=p2.params_dict(), plan_goal_id=gid_v, subject_id="a")
    assert st_old_on_new is not Status.TRUE, "字段 request_correlation 旧请求号拒信不得触发替代新计划"


def check_p39_r6_joint_reply_protocol_and_split_letters():
    from simulation.planning.policy import _eval_guard

    # 正对照：审计四种组合精确核对
    for sender, item, should_refuse in (("b", "lamp", True), ("c", "lamp", False), ("b", "another-item", False)):
        m, b, _ = fx.make_lamp_world()
        s = PlanSession.start(m, str(b.history_id), config=fx.build_session_config("cooperate"))
        s.review("a")
        t = s.preview_step("a").ticket
        s.commit_step(t)
        rc = s.plan_book.instances[0].request_code
        b.advance_clock(3)
        fx.deliver_external_message(b, sender=sender, receiver="a",
                                    claims=[BeliefClaim(fx.REPLY_AXIS, rc, fx.REFUSED_VAL, fact_time=3),
                                            BeliefClaim("plan_reply_item", item, fx.REFUSED_VAL, fact_time=3)],
                                    deliver_at=3)
        b.deliver_due()
        s.review("a")
        p = s.preview_step("a")
        assert (p.step.end_reason == "plan_route_counterpart_refused") is should_refuse, \
            f"字段 joint_reply_binding 来源/物件绑定不符 sender={sender} item={item} got {p.step.end_reason}"

    # 唤醒与选路共用同一条件：T2 未到超时就收到合法拒信也应立即穿过 await 走到拒绝终点；拆成两封信则不能唤醒
    for split_mode in ("none", "split_two_letters", "polarity_negated", "item_polarity_negated", "fact_time_before_req",
                       "fact_time_future", "fact_time_none", "sender_claimed_other"):
        m, b, _ = fx.make_lamp_world()
        s = PlanSession.start(m, str(b.history_id), config=fx.build_session_config("cooperate"))
        s.review("a")
        s.commit_step(s.preview_step("a").ticket)
        inst = s.plan_book.instances[0]
        rc = inst.request_code
        b.advance_clock(2)
        ft_base = 2 if split_mode != "fact_time_before_req" else 0
        if split_mode == "fact_time_future":
            ft_base = 99
        c_main = BeliefClaim(fx.REPLY_AXIS, rc, fx.REFUSED_VAL,
                             (split_mode == "polarity_negated"), fact_time=ft_base) if split_mode != "fact_time_none" else \
            BeliefClaim(fx.REPLY_AXIS, rc, fx.REFUSED_VAL, False, None)
        c_item = BeliefClaim("plan_reply_item", "lamp", fx.REFUSED_VAL,
                             (split_mode == "item_polarity_negated"), fact_time=ft_base)
        if split_mode == "split_two_letters":
            # 两封信各持一半信息，单独任何一封都不满足联合条件，不得跨信拼接
            fx.deliver_external_message(b, sender="b", receiver="a", claims=[c_main], deliver_at=2, sent_time=2)
            fx.deliver_external_message(b, sender="b", receiver="a", claims=[c_item], deliver_at=2, sent_time=2)
        elif split_mode == "sender_claimed_other":
            b.send_message(message_id="m-claimed-c", sender="b", receiver="a", claimed_sender="c",
                           claims=(c_main, c_item), deliver_at=2, sent_time=2, update_mode="accept", fact_time=ft_base)
        else:
            b.send_message(message_id=f"m-{split_mode}", sender="b", receiver="a", claimed_sender="b",
                           claims=(c_main, c_item), deliver_at=2, sent_time=2, update_mode="accept", fact_time=ft_base)
        b.deliver_due()
        s.review("a")
        sp = s.preview_step("a")
        if split_mode == "none":
            assert sp.step.end_reason == "plan_route_counterpart_refused" and sp.step.base_node_id == "n_await_reply", \
                "T2 真实拒信须同时唤醒 await 与通过 choose 拒绝守卫（唤醒与选路共用同一条件）"
        else:
            assert sp.step.end_reason is None and sp.step.selection_type in ("wait", "need_review"), \
                f"字段 joint_claim_polarity_time 模式 {split_mode} 在 T2 未超时时应保持等待而不触发拒信：{sp.step.to_dict()}"

    # 原 A02 / A03 / A08 验收正路径不回退
    import planning_scenarios as sc
    for cid in ("A02", "A03", "A08"):
        rr = sc.run_a_case(cid)
        exp = _oracle_expected(cid)
        assert rr.oracle == exp, f"{cid} 原验收预期须保持通过"


def check_p40_r7_alternative_param_change_invalidates_old_intention():
    # R7：替换计划后凡行动绑定参数变化，旧 PR08 意向必须失效；重审后计划参数、行动参数与实际发出消息三者一致
    for switch_after_first_review_only in (True, False):
        m, b, _ = fx.make_lamp_world()
        s = PlanSession.start(m, str(b.history_id), config=fx.build_session_config("cooperate"))
        s.review("a")
        gid = s.goal_book.ledger_for("a").entries[0].goal_id
        tpl_a = fx.plan_templates()[0]
        p1 = s.start_alternative_plan("a", goal_id=gid, template_id=tpl_a.template_id,
                                      template_version=tpl_a.version, reason="r7_first_plan")
        assert p1.request_code == "a-rq-1", f"字段 r7_first_request_code 首份计划请求号应为 a-rq-1：{p1.request_code}"

        if not switch_after_first_review_only:
            # 先验证 P1 本身可预览（不提交），再替换为 P2
            sp1 = s.preview_step("a")
            assert sp1.ticket is not None and sp1.step.action["params"] and \
                dict(sp1.step.action["params"])["request_code"] == p1.request_code
        else:
            sp1 = s.preview_step("a")
            assert sp1.ticket is not None and dict(sp1.step.action["params"])["request_code"] == "a-rq-1"
            old_ticket = sp1.ticket

        p2 = s.start_alternative_plan("a", goal_id=gid, template_id=tpl_a.template_id,
                                      template_version=tpl_a.version, reason="r7_second_plan")
        assert p2.request_code == "a-rq-2" and p2.request_code != p1.request_code

        # 未重新审议：旧意向不得再被认作当前有效，预览不得给出携带 a-rq-1 的写票，提交也不得发出旧请求号
        assert s.current_public_intention("a") is None, \
            "字段 r7_old_intention_invalidated 计划参数变化后旧 PR08 意向必须立即失效"
        sp_after = s.preview_step("a")
        assert sp_after.ticket is None and sp_after.step.selection_type not in ("send", "attempt"), \
            f"字段 r7_preview_no_stale_request 替换后未重审不得预览出旧参数写票：{sp_after.step.to_dict()}"
        if switch_after_first_review_only:
            _expect_exc(PlanningError, lambda: s.commit_step(old_ticket), "r7_stale_ticket_commit_rejected")
        assert len(b.cognition.messages()) == 0, \
            f"字段 r7_no_old_request_sent 未重审期间不得发出任何消息（不得发 a-rq-1）：{b.cognition.messages()}"

        # 重新审议后：计划参数、预览/提交行动参数、真实发出消息载荷三者一致
        s.review("a")
        sp_new = s.preview_step("a")
        assert sp_new.ticket is not None and sp_new.step.selection_type == "send", \
            f"字段 r7_re_review_preview 重审后应恢复可写预览：{sp_new.step.to_dict()}"
        act_rc = dict(sp_new.step.action["params"])["request_code"]
        assert act_rc == p2.request_code, (
            f"字段 r7_action_param_matches_plan 行动 request_code 必须等于新计划参数：{act_rc} vs {p2.request_code}")
        out = s.commit_step(sp_new.ticket)
        assert out.executed and out.receipt is not None
        msgs = list(b.cognition.messages())
        assert len(msgs) == 1, f"字段 r7_exactly_one_message 只应发出一封新请求信：{len(msgs)}"
        code_claims = [c for c in msgs[0].claims if c.axis == fx.REQ_CODE_AXIS]
        assert len(code_claims) == 1 and code_claims[0].value == p2.request_code and code_claims[0].value != p1.request_code, \
            f"字段 r7_sent_claim_matches_new_plan 实际发出信封的 request_code 主张须为新计划号 {p2.request_code}：{code_claims}"
        # 旧请求号定向拒信不串新计划（继续满足 R6 绑定）
        b.advance_clock(2)
        fx.deliver_external_message(b, sender="b", receiver="a",
                                    claims=(BeliefClaim(fx.REPLY_AXIS, p1.request_code, fx.REFUSED_VAL, False, 2),
                                            BeliefClaim("plan_reply_item", "lamp", fx.REFUSED_VAL, False, 2)),
                                    deliver_at=2, sent_time=2)
        b.deliver_due()
        s.review("a")
        assert s.preview_step("a").step.end_reason != "plan_route_counterpart_refused"


def check_p41_r8_fork_point_state_not_parent_future():
    # R8：分叉点之后才在父历史发生的规划，不能反推影响早已分出的子历史
    m, b, _ = fx.make_lamp_world(history_id="hist-r8-unplanned-root")
    early_cp = m.save_checkpoint(str(b.history_id), reason="before-any-planning")
    child_early = m.fork(str(b.history_id), at_checkpoint_id=early_cp.checkpoint_id)

    # 父历史随后才首次启用规划并发送请求、保存计划检查点
    s_parent = PlanSession.start(m, str(b.history_id), config=fx.build_session_config("cooperate"))
    s_parent.review("a")
    s_parent.commit_step(s_parent.preview_step("a").ticket)
    bnd_parent_late = s_parent.save_plan_checkpoint()
    assert len(b.cognition.messages()) == 1
    assert len(child_early.cognition.messages()) == 0, "提前分出的子支不应看到父支后来才发的请求信封"

    # 子支首次启用规划：普通 start 必须成功，且子支自身规划与父支互不污染
    try:
        s_child = PlanSession.start(m, str(child_early.history_id), config=fx.build_session_config("cooperate"))
        s_child.review("a")
        s_child.commit_step(s_child.preview_step("a").ticket)
    except Exception as e:
        raise AssertionError(f"字段 r8_early_fork_allowed 提前分叉子支须能普通 start 并独立规划：{type(e).__name__}: {e}") from e
    assert len(child_early.cognition.messages()) == 1 and len(b.cognition.messages()) == 1
    assert s_child.plan_book.to_dict() != s_parent.plan_book.to_dict() or \
        s_child.history_id != s_parent.history_id

    # 正反对照 1：父支普通 save_checkpoint（非配套计划包）但位置在父首次规划之后 -> 继承规划前缀，拒绝空 start
    plain_late_cp = m.save_checkpoint(str(b.history_id), reason="plain-after-plan")
    child_at_plain_late = m.fork(str(b.history_id), at_checkpoint_id=plain_late_cp.checkpoint_id)
    _expect_exc(PlanningError, lambda: PlanSession.start(m, str(child_at_plain_late.history_id),
                                                        config=fx.build_session_config("cooperate")),
                "r8_post_plan_fork_rejects_plain_start")

    # 正反对照 2：父启用规划之后才 fork 的子支继承了请求信封 -> 拒绝普通 start；其孙支同样拒绝
    child_late = m.fork(str(b.history_id))
    _expect_exc(PlanningError, lambda: PlanSession.start(m, str(child_late.history_id),
                                                        config=fx.build_session_config("cooperate")),
                "r8_late_fork_rejects_plain_start")
    grand_late = m.fork(str(child_late.history_id))
    _expect_exc(PlanningError, lambda: PlanSession.start(m, str(grand_late.history_id),
                                                        config=fx.build_session_config("cooperate")),
                "r8_late_fork_grandchild_rejects_plain_start")
    _expect_exc(PlanningError, lambda: PlanSession.start(m, str(m.fork(str(b.history_id), at_checkpoint_id=bnd_parent_late.world_checkpoint_id).history_id),
                                                        config=fx.build_session_config("cooperate")),
                "r8_plan_bundle_checkpoint_fork_rejects_plain_start")



def check_p42_r9_reconcile_window_closed_release_vs_true_conflict():
    from simulation.planning import PendingReconciliationError
    from simulation.execution import EventProposal

    # 1) R9 原始场景：T1 准备发送请求，发送前异常（信封未产生）-> 时钟推进 T2（原 [1,1] 窗口已关闭）
    #    reconcile 两次均须可完成并解除封锁；不写信、不写回执；之后可重新审议、提交新命令并保存配套检查点
    m, b, _ = fx.make_lamp_world()
    s = PlanSession.start(m, str(b.history_id), config=fx.build_session_config("cooperate"))
    s.review("a")
    t_req = s.preview_step("a").ticket
    orig_send = b.send_message

    def fail_before_send(**kw):
        raise RuntimeError("r9-injected-before-envelope")
    b.send_message = fail_before_send
    _expect_exc(PendingReconciliationError, lambda: s.commit_step(t_req), "r9_send_before_exception")
    b.send_message = orig_send
    assert b.cognition.messages() == () and s.has_pending_reconciliation
    _expect_exc(PendingReconciliationError, lambda: s.save_plan_checkpoint(), "r9_save_blocked_while_pending")
    b.advance_clock(2)
    assert b.runtime.clock().now == 2

    try:
        r_first = s.reconcile()
    except Exception as e:
        raise AssertionError(f"字段 reconcile_window_closed_invalidate 确认未发信封且窗口已关闭须失效解锁：{type(e).__name__}: {e}") from e
    assert r_first["invalidated"] == 1 and r_first["reconciled"] == 0 and r_first["pending"] == 0, \
        f"字段 reconcile_window_closed_invalidate 确认未发信封且窗口已关闭须失效解锁：{r_first}"
    r_second = s.reconcile()
    assert r_second["reconciled"] == 0 and r_second["invalidated"] == 0 and r_second["pending"] == 0 and r_second["changed"] is False
    assert b.cognition.messages() == () and s.has_pending_reconciliation is False
    assert not [r for r in s.plan_book.receipts if r.effect_kind == "message"], \
        "字段 r9_no_receipt_on_invalidate 失效释放不得伪造发送回执"

    # 解除封锁后：可在 T2 给乙一条当前窗口内的新命令（乙 hand_to_A 窗口 [2,2]）走完整审议+提交+配套保存
    fx.deliver_external_message(b, sender="a", receiver="b",
                                claims=(BeliefClaim(fx.REQ_AXIS, "lamp", fx.REQ_OPEN_VAL, False, 2),),
                                deliver_at=2, sent_time=2, tag="r9-after-unlock-req")
    try:
        b.deliver_due()
        rv_b = s.review("b")
        sp_b_after = s.preview_step("b")
        assert rv_b.preview.completion == "complete" and sp_b_after.ticket is not None
        out_b = s.commit_step(sp_b_after.ticket)
        assert out_b.executed and b.runtime.execution_count() == 1
        bundle_after = s.save_plan_checkpoint()
        assert bundle_after.plan_checkpoint_id
    except AssertionError:
        raise
    except Exception as e:
        raise AssertionError(f"字段 r9_session_unlocked_resume 解锁后重新审议提交与配套保存须恢复：{type(e).__name__}: {e}") from e

    # 2) 事件未写入且时钟前进导致窗口关闭：同样失效释放、不重复执行、不留待核对
    m2, b2, _ = fx.make_lamp_world()
    s2 = PlanSession.start(m2, str(b2.history_id), config=fx.build_session_config("cooperate"))
    s2.review("a")
    s2.commit_step(s2.preview_step("a").ticket)
    b2.advance_clock(2)
    b2.deliver_due()
    s2.review("b")
    tb2 = s2.preview_step("b").ticket
    orig_exec2 = b2.execute_event

    def fail_before_event(*args, **kw):
        raise RuntimeError("r9-before-event-write")
    b2.execute_event = fail_before_event
    _expect_exc(PendingReconciliationError, lambda: s2.commit_step(tb2), "r9_event_before_exception")
    b2.execute_event = orig_exec2
    assert b2.runtime.execution_count() == 0 and s2.has_pending_reconciliation
    b2.advance_clock(3)  # T3，hand_to_A 窗口 [2,2] 已关闭
    r_ev_to = s2.reconcile()
    assert r_ev_to["invalidated"] == 1 and r_ev_to["pending"] == 0 and not s2.has_pending_reconciliation
    assert b2.runtime.execution_count() == 0 and not [r for r in s2.plan_book.receipts if r.effect_kind == "event"]

    # 3) 真正无法确认/外部占用冲突：同 event_id 已被异内容正式记录占用 -> 保留待核对、拒绝换内容补记
    m3, b3, _ = fx.make_lamp_world()
    s3 = PlanSession.start(m3, str(b3.history_id), config=fx.build_session_config("cooperate"))
    s3.review("a")
    s3.commit_step(s3.preview_step("a").ticket)
    b3.advance_clock(2)
    b3.deliver_due()
    s3.review("b")
    sp_b3 = s3.preview_step("b")

    orig_exec3 = b3.execute_event

    def fail_before_event3(*args, **kw):
        raise RuntimeError("r9-event-conflict-inject")
    b3.execute_event = fail_before_event3
    _expect_exc(PendingReconciliationError, lambda: s3.commit_step(sp_b3.ticket), "r9_event_conflict_inject")
    b3.execute_event = orig_exec3
    # 用同 event_id、不同 origin（异提案摘要）经正式 PR03 写入占用
    cmd_id3 = sp_b3.ticket.command_id
    eid3 = f"pev-{digest(['pr09-event-id', cmd_id3])[:32]}"
    foreign = EventProposal(event_id=eid3, event_type="custody_transfer", actor="b",
                            participants=(("receiver", "a"),), objects=("lamp",), at=2, location="office", origin="author")
    b3.execute_event(foreign, sync_cognition=False)
    exec_cnt_occupied = b3.runtime.execution_count()
    assert exec_cnt_occupied == 1
    _expect_exc(PendingReconciliationError, lambda: s3.reconcile(), "pending_reconciliation_event_conflict_kept")
    assert s3.has_pending_reconciliation and b3.runtime.execution_count() == exec_cnt_occupied and \
        not [r for r in s3.plan_book.receipts if r.effect_kind == "event"], \
        "字段 r9_true_conflict_keeps_lock 事件 ID 被异内容占用时须保留待核对且不补假回执"


CHECKS = [
    ('P01 冻结值对象深冻结与外部引用隔离', check_p01_frozen_value_objects_deep_isolation),
    ('P02 模板编译正例与规模上限显式配置', check_p02_template_compile_positive_and_limits),
    ('P03 模板图反例与注册表同号异内容拒绝', check_p03_template_graph_and_registry_negative),
    ('P04 参数完整性与动作适配边界拒绝', check_p04_param_completeness_and_adapter_negative),
    ('P05 validate_binding 与 build_effect 双向精确绑定', check_p05_validate_binding_and_build_effect),
    ('P06 主体计划输入白名单与后台字段隔离', check_p06_subject_projection_whitelist_and_leaks),
    ('P07 接口贯通：甲 T1/T3 同目标两意向与乙收信意向', check_p07_minimal_connectivity_t1_t3_and_b_repertoire),
    ('P08 单分支唯一写会话与冻结分支拦截', check_p08_unique_session_and_frozen_guard),
    ('P09 意向公开白名单与拒绝外部 preview 注入', check_p09_public_intention_whitelist_and_no_user_preview),
    ('P10 审议零预算与无变化重审兼容', check_p10_review_zero_budget_and_unchanged_reapply),
    ('P11 四值守卫选路与换序不变', check_p11_four_value_choose_and_order_invariance),
    ('P12 模板选择已学边界与平手优先序', check_p12_template_selection_repertoire_tie_priority_role),
    ('P13 预览十次零副作用与凭据字段', check_p13_preview_step_ten_times_zero_side_effects),
    ('P14 已应用意向硬约束与窗口判据', check_p14_applied_intention_only_deferred_and_window_basis),
    ('P15 沉默乙由 PR08 角色资格真实拦截', check_p15_role_policy_blocks_silent_b_via_real_pr08),
    ('P16 纯选择器签名与后台依赖边界', check_p16_choose_step_pure_signature_and_ast_boundary),
    ('P17 实验 A01–A04 独立验收对照', check_p17_acceptance_a01_to_a04),
    ('P18 实验 A05–A08 独立验收与 Both 边界', check_p18_acceptance_a05_to_a08_and_hidden_fields),
    ('P19 实验 A09–A12 独立验收与故障对账计数', check_p19_acceptance_a09_to_a12_and_fault_counts),
    ('P20 异常对账写锁与前缀保护、过期票据', check_p20_reconcile_locks_and_stale_tickets),
    ('P21 外部 ID 占用与调用者参数边界', check_p21_caller_boundaries_and_external_id_collision),
    ('P22 Unresolved 不伪造物理失败与目标来源分离', check_p22_unresolved_result_no_fake_failure_and_goal_source),
    ('P23 B1 同视图不同真相主体输入与结果隔离', check_p23_b1_same_view_different_truth_a01_a05),
    ('P24 B2 A03/A06 可见一致而真实保管人不同', check_p24_b2_a03_a06_same_visible_different_custodian),
    ('P25 B3 请求关联否定文本与声称来源边界', check_p25_b3_correlation_negation_sender_claim_and_binding),
    ('P26 B4 配置换序等价改名与平手稳定', check_p26_b4_shuffle_rename_and_tie_stability),
    ('P27 C1 配套检查点三分叉投递改期与错过窗口', check_p27_c1_fork_three_branches_checkpoint_prefix_and_missed_window),
    ('P28 C2 冻结归档恢复与旧会话旧票兄弟票拒绝', check_p28_c2_freeze_archive_resume_and_old_ticket_rejection),
    ('P29 C3 旧包覆盖账本交换模板检查点跨管理器拒绝', check_p29_c3_overwrite_ledger_swap_template_checkpoint_manager_rejections),
    ('P30 C4 竞争尝试票过期与真实规则拒绝分列', check_p30_c4_competing_attempts_stale_vs_pr03_rejected),
    ('P31 D 四种有界运行方式业务终局对照与超时错过', check_p31_d_bounded_variants_and_budget_clock_forward_miss),
    ('P32 非库房档案询问与拒绝回信通用适配', check_p32_non_custody_archive_inquiry_mini_case),
    ('P33 分级入口注册与原生筛选断言守卫', check_p33_tiered_runner_and_native_guards),
    ('P34 R1 非提交尝试回执恢复保留与正式记录严核', check_p34_r1_noncommit_receipts_survive_fork_and_same_branch_restore),
    ('P35 R2 四种后台结果无观察下公开进度一致', check_p35_r2_four_backend_results_same_visible_progress_and_next_choice),
    ('P36 R3 规划谱系普通启动保护与合法入口', check_p36_r3_lineage_guard_and_legal_start_entries),
    ('P37 R4 对账补记重试失效与写后视图变化', check_p37_r4_reconcile_three_way_and_view_change_after_write),
    ('P38 R5 替代方案共享资格与单调公开序号', check_p38_r5_alternative_shared_eligibility_and_monotonic_seq),
    ('P39 R6 联合拒信协议极性时间窗与跨信拼接拒绝', check_p39_r6_joint_reply_protocol_and_split_letters),
    ('P40 R7 替代计划参数变化使旧意向失效与三方一致', check_p40_r7_alternative_param_change_invalidates_old_intention),
    ('P41 R8 分叉点状态决定规划继承不受父未来影响', check_p41_r8_fork_point_state_not_parent_future),
    ('P42 R9 对账过窗失效释放与真冲突保留待核对', check_p42_r9_reconcile_window_closed_release_vs_true_conflict),
]


def _case_id_of_name(name: str) -> str:
    import re as _re
    m = _re.match(r"^(P\d+)(?:\s|$)", name)
    return m.group(1) if m else name


def main() -> int:
    if sys.flags.optimize != 0:
        print(f"字段 assertions_disabled 检测到 Python 断言被关闭（sys.flags.optimize={sys.flags.optimize}），拒绝运行测试")
        return 1
    only = os.environ.get("PLANNING_FILTER")
    exact_id = os.environ.get("PLANNING_CASE_ID")
    active_filters = [k for k, v in (("PLANNING_FILTER", only), ("PLANNING_CASE_ID", exact_id)) if v]
    if os.environ.get("GITHUB_ACTIONS") == "true" and active_filters:
        print(f"字段 ci_filter_forbidden CI 环境禁止筛选变量缩小回归：{active_filters}")
        return 1
    if only and exact_id:
        print("字段 ambiguous_filter 不能同时设置 PLANNING_FILTER 与 PLANNING_CASE_ID")
        return 1
    if exact_id:
        selected = [item for item in CHECKS if _case_id_of_name(item[0]) == exact_id or item[0] == exact_id]
        if not selected:
            print(f"字段 case_zero_match PLANNING_CASE_ID={exact_id!r} 零匹配：未命中任何用例")
            return 1
        if len(selected) > 1:
            print(f"字段 case_ambiguous PLANNING_CASE_ID={exact_id!r} 命中多项用例：{[n for n, _ in selected]}")
            return 1
        print(f"定向实际命中用例: {[n for n, _ in selected]}")
    elif only:
        selected = [item for item in CHECKS if only in item[0]]
        if not selected:
            print(f"字段 filter_zero_match PLANNING_FILTER={only!r} 零匹配：未命中任何用例")
            return 1
    else:
        selected = CHECKS
    failed = 0
    for name, fn in selected:
        try:
            fn()
        except AssertionError as e:
            print(f"FAIL {name}: {e}")
            failed += 1
        except Exception as e:  # noqa: BLE001
            print(f"FAIL {name}: {type(e).__name__}: {e}")
            failed += 1
        else:
            print(f"PASS {name}")
    total = len(selected)
    print(f"\n{total} 项检查 | {failed} 项失败" if failed else f"\n{total} 项检查 | 全部通过")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
