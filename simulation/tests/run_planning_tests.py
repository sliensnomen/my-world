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
              "axis": "custodian", "expected_value": "c", "method_ids": ["request_lamp"], "pending_review": False,
              "template_id": "gt-lamp-deliver-c"}]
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
        s4.end_reason is None, f"字段 P11_both_conflict Both 必须冲突待审：{s4.to_dict()}"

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

    r04 = sc.run_a_case("A04")
    _assert_oracle("A04", r04.oracle, "A04")
    assert r04.notes["b_t2"]["b_msgs_count"] == 0, "字段 receiver_before_delivery A04 在 T2 时请求尚未送达乙"
    assert r04.notes["b_t2"]["has_ticket"] is False


def check_p18_acceptance_a05_to_a08_and_hidden_fields():
    import planning_scenarios as sc
    r05 = sc.run_a_case("A05")
    _assert_oracle("A05", r05.oracle, "A05")
    assert r05.oracle["attempts"][0] == "B>A:Committed" and r05.oracle["final_custodian"] == "A", \
        "字段 committed_prefix 第一次交接成功不得被第二次失败撤销"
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
    _assert_oracle("A12", r12.oracle, "A12")
    z = r12.notes["a12_zero_budget"]
    assert z["outcome"] == "step_budget_zero" and z["executed"] is False and z["exec_delta"] == 0 and not z["receipt_added"], \
        "字段 step_budget_zero 零步骤预算不执行不写回执"
    assert z["attempts_after_zero"] == ["B>A:Committed"], "字段 step_budget_zero 零预算不消耗第二次机会"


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

    r1 = sess.reconcile()
    assert r1["reconciled"] == 1 and r1["pending"] == 0 and r1["changed"] is True
    assert br.runtime.execution_count() == exec_count_after_fault, "字段 external_effect_count 已写世界的核对恢复不得再执行一次事件"
    assert br.cognition.view_for("a").belief_status("custodian", "lamp", "a") is Status.TRUE
    bv1 = sess.plan_book.book_version
    r2 = sess.reconcile()
    assert r2["reconciled"] == 0 and r2["changed"] is False and sess.plan_book.book_version == bv1

    # 2) 未作用且前缀改变 -> 保留待核对不换 ID 重试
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
    br2.advance_clock(3)  # 外部时钟在前缀未确认时前进
    _expect_exc(PendingReconciliationError, lambda: sess2.reconcile(), "pending_reconciliation_prefix_changed")
    assert br2.runtime.execution_count() == 0 and sess2.has_pending_reconciliation, \
        "字段 external_effect_count 无法判明时不得换 ID 或重发作用"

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
    inst_b = next(i for i in sess.plan_book.instances if i.owner_id == "b")
    assert inst_b.node_id == "n_b_attempt_help", "Unresolved 停止有关结算，游标不前进到下一步"
    sp_again = sess.preview_step("b")
    assert sp_again.ticket is None and sp_again.step.selection_type != "attempt"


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
