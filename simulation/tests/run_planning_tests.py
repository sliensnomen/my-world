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
from simulation.motivation import (MotivationBook, initial_ledger)  # noqa: E402
from simulation.motivation.ledger import GoalLedger  # noqa: E402
from simulation.opportunity import ActionRef, Window, build_subject_input  # noqa: E402
from simulation.runtime.identity import content_fingerprint  # noqa: E402

from simulation.planning import (  # noqa: E402
    EffectBinding, Guard, Node, PlanBook, PlanInstance, PlanTemplate, PlanSession,
    PlanningError, PlanningInputError, PlanningStaleError, SessionFrozenError, StepReceipt,
    SubjectPlanInput, TemplateCompileError, TemplateRegistry, build_effect, compile_template,
    project_subject, validate_binding, SubjectStep,
)
from simulation.planning.subject import public_intention_projection  # noqa: E402

import planning_fixture as fx  # noqa: E402


def _expect_exc(exc_types, fn, label):
    try:
        fn()
    except exc_types:
        return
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
              "axis": "custodian", "expected_value": "c", "method_ids": ["request_lamp"], "pending_review": False}]
    si = project_subject(subject_id="a", view=view, menu=menu, goals=goals, roles=("requester",))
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
