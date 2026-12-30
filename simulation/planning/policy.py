"""唯一选路纯函数 choose_step：只读 SubjectPlanInput，不接触 Branch/Manager/后台结果/闭包。"""
from __future__ import annotations

from simulation import Status
from simulation.opportunity.model import Window

from .bindings import param_token_name
from .errors import PlanningInputError
from .model import (PlanTemplate, compute_plan_id, instantiate_plan_params,
                    public_request_code_for)
from .subject import SubjectPlanInput, SubjectStep


def _resolve_token(value, plan_params: dict, subject_id: str):
    if value == "$self":
        return subject_id
    tn = param_token_name(value)
    if tn is not None:
        return plan_params.get(tn)
    return value


def _is_unresolved_token(raw_value, resolved_value) -> bool:
    return raw_value is not None and param_token_name(raw_value) is not None and resolved_value is None


def _eval_guard(g, *, view, goals, plan_params: dict, plan_goal_id, subject_id: str):
    """返回 `(Status, basis_extra_dict)`。所有判断仅来自本人视图与公开目标/计划字段。"""
    kind = g.kind
    if kind in ("belief_is", "belief_status"):
        axis = g.param("axis")
        subj = _resolve_token(g.param("subject"), plan_params, subject_id)
        val = _resolve_token(g.param("value"), plan_params, subject_id)
        if (_is_unresolved_token(g.param("subject"), subj) or _is_unresolved_token(g.param("value"), val)
                or not isinstance(subj, str) or not subj or not isinstance(val, str) or not val):
            return Status.UNKNOWN, {"axis": axis, "param_unresolved": True}
        ft = g.param("fact_time")
        ans = view.belief(axis, subj, val, fact_time=ft)
        basis = {"kind": kind, "axis": axis, "subject": subj, "value": val, "status": ans.status.value,
                 "refs": list(ans.evidence_refs)}
        if kind == "belief_is":
            return ans.status, basis
        exp = g.param("status")
        return (Status.TRUE if ans.status.value == exp else Status.FALSE), basis

    if kind == "message_match":
        axis = g.param("axis")
        val = _resolve_token(g.param("value"), plan_params, subject_id)
        raw_subj = g.param("subject") if "subject" in g.params_dict() else None
        subj = _resolve_token(raw_subj, plan_params, subject_id) if raw_subj is not None else None
        neg = bool(g.param("negate", False))
        cs = _resolve_token(g.param("claimed_sender"), plan_params, subject_id) if "claimed_sender" in g.params_dict() else None
        mst = _resolve_token(g.param("min_sent_time"), plan_params, subject_id) if "min_sent_time" in g.params_dict() else None
        if _is_unresolved_token(g.param("value"), val) or _is_unresolved_token(raw_subj, subj) or val is None:
            return Status.UNKNOWN, {"kind": kind, "axis": axis, "param_unresolved": True}
        matched_msg_ids = []
        for m in view.messages:
            if cs is not None and m.claimed_sender != cs:
                continue
            if mst is not None and m.sent_time < mst:
                continue
            claims = dict(m.content).get("claims", ()) or ()
            ok = False
            for c in claims:
                if len(c) < 4:
                    continue
                if c[0] == axis and c[2] == val and bool(c[3]) == neg and (subj is None or c[1] == subj):
                    ok = True
                    break
            if ok:
                matched_msg_ids.append(m.msg_id)
        basis = {"kind": kind, "axis": axis, "value": val, "subject": subj,
                 "matched_local_msgs": sorted(matched_msg_ids),
                 "identity_basis": "claimed_sender" if cs is not None else "receipt_local_only"}
        return (Status.TRUE if matched_msg_ids else Status.FALSE), basis

    if kind == "time_compare":
        th = _resolve_token(g.param("threshold"), plan_params, subject_id)
        pt = view.perceived_time
        op = g.param("op")
        basis = {"kind": kind, "op": op, "threshold": th, "perceived_time": pt}
        if th is None or pt is None:
            return Status.UNKNOWN, basis
        cmp_res = {">=": pt >= th, "<=": pt <= th, ">": pt > th, "<": pt < th, "==": pt == th}[op]
        return (Status.TRUE if cmp_res else Status.FALSE), basis

    if kind == "goal_field":
        gid = g.param("goal_id") or plan_goal_id
        g0 = next((gg for gg in goals if gg["goal_id"] == gid), None)
        field = g.param("field")
        if g0 is None or field not in g0:
            return Status.UNKNOWN, {"kind": kind, "field": field, "goal_found": False}
        val = g0[field]
        exp = g.param("value")
        if isinstance(val, bool) and isinstance(exp, str):
            exp = exp == "True"
        basis = {"kind": kind, "field": field, "observed": val, "expected": exp}
        return (Status.TRUE if val == exp else Status.FALSE), basis

    raise PlanningInputError(f"未支持的守卫类型：{kind!r}")


def _mk_step(subject_id, *, node_id, base_node_id, selection_type, plan_ctx, template, path, basis,
             guard_status=None, action=None, wait_reason=None, end_reason=None, goal_id=None) -> SubjectStep:
    return SubjectStep(
        subject_id=subject_id, node_id=node_id, base_node_id=base_node_id,
        selection_type=selection_type,
        goal_id=(goal_id if goal_id is not None else (plan_ctx.get("goal_id") if plan_ctx else None)),
        plan_id=(plan_ctx.get("plan_id") if plan_ctx else None),
        template_id=(template.template_id if template else None),
        template_version=(template.version if template else None),
        path=tuple(path), visible_basis=tuple(basis), guard_status=guard_status,
        action=action, wait_reason=wait_reason, end_reason=end_reason,
        request_code=(plan_ctx.get("request_code") if plan_ctx else None),
        template_source=(plan_ctx.get("template_source") if plan_ctx else None),
    )


def _trace_from_node(subject_input, template: PlanTemplate, plan_ctx: dict, view) -> SubjectStep:
    subject_id = subject_input.subject_id
    goals = [dict(g) for g in subject_input.goals]
    plan_params = dict(plan_ctx.get("params") or {})
    if plan_ctx.get("request_code") is not None:
        plan_params.setdefault("request_code", plan_ctx["request_code"])
    base_node_id = plan_ctx["node_id"]
    cur = base_node_id
    crossed = []
    basis_all = []
    max_steps = len(template.nodes) + 1

    for _ in range(max_steps):
        node = template.node(cur)
        if node is None:
            raise PlanningInputError(f"计划游标指向模板中不存在的节点：{cur!r}")
        plan_goal_id = plan_ctx.get("goal_id")

        if node.kind == "choose":
            case_evals = []
            for g, target in node.cases:
                st, b = _eval_guard(g, view=view, goals=goals, plan_params=plan_params,
                                    plan_goal_id=plan_goal_id, subject_id=subject_id)
                basis_all.append({"guard_id": g.guard_id, **b})
                case_evals.append((g, target, st))

            trues = [(g, t) for g, t, st in case_evals if st is Status.TRUE]
            if len(trues) >= 2:
                return _mk_step(subject_id, node_id=node.node_id, base_node_id=base_node_id,
                                selection_type="ambiguous", plan_ctx=plan_ctx, template=template,
                                path=crossed, basis=basis_all, guard_status="True",
                                wait_reason="ambiguous_guards")

            if len(trues) == 1:
                # 其余路线是否已明确排除：False 排除；显式 exclusive_group 只排除 Unknown 竞争者，不排除 Both 冲突
                unresolved_unknown = []
                has_both_other = False
                for g, t, st in case_evals:
                    if st is Status.TRUE or st is Status.FALSE:
                        continue
                    if st is Status.BOTH:
                        has_both_other = True
                    elif st is Status.UNKNOWN:
                        if not node.exclusive_group:
                            unresolved_unknown.append(g.guard_id)
                if has_both_other:
                    return _mk_step(subject_id, node_id=node.node_id, base_node_id=base_node_id,
                                    selection_type="conflict", plan_ctx=plan_ctx, template=template,
                                    path=crossed, basis=basis_all, guard_status="Both",
                                    wait_reason="conflict_guard")
                if unresolved_unknown:
                    return _mk_step(subject_id, node_id=node.node_id, base_node_id=base_node_id,
                                    selection_type="wait", plan_ctx=plan_ctx, template=template,
                                    path=crossed, basis=basis_all, guard_status="Unknown",
                                    wait_reason="guard_unknown")
                crossed.append(node.node_id)
                cur = trues[0][1]
                continue

            # 0 个 True
            has_both = any(st is Status.BOTH for _, _, st in case_evals)
            has_unknown = any(st is Status.UNKNOWN for _, _, st in case_evals)
            if has_both:
                return _mk_step(subject_id, node_id=node.node_id, base_node_id=base_node_id,
                                selection_type="conflict", plan_ctx=plan_ctx, template=template,
                                path=crossed, basis=basis_all, guard_status="Both",
                                wait_reason="conflict_guard")
            if has_unknown:
                return _mk_step(subject_id, node_id=node.node_id, base_node_id=base_node_id,
                                selection_type="wait", plan_ctx=plan_ctx, template=template,
                                path=crossed, basis=basis_all, guard_status="Unknown",
                                wait_reason="guard_unknown")
            if node.else_target is not None:
                basis_all.append({"kind": "explicit_else", "node_id": node.node_id, "status": "False"})
                crossed.append(node.node_id)
                cur = node.else_target
                continue
            return _mk_step(subject_id, node_id=node.node_id, base_node_id=base_node_id,
                            selection_type="wait", plan_ctx=plan_ctx, template=template,
                            path=crossed, basis=basis_all, guard_status="False",
                            wait_reason="all_false_no_else")

        if node.kind == "await":
            wake_ids = []
            wake_status = None
            basis_await = []
            for g in node.wake_guards:
                st, b = _eval_guard(g, view=view, goals=goals, plan_params=plan_params,
                                    plan_goal_id=plan_goal_id, subject_id=subject_id)
                basis_await.append({"guard_id": g.guard_id, **b})
                if st in (Status.TRUE, Status.BOTH):
                    wake_ids.append(g.guard_id)
                    if st is Status.BOTH or wake_status is None:
                        wake_status = st.value
            timeout_at = node.timeout_at
            if isinstance(timeout_at, str):
                timeout_at = _resolve_token(timeout_at, plan_params, subject_id)
            timed_out = (timeout_at is not None and view.perceived_time is not None
                         and view.perceived_time >= timeout_at)
            basis_all.append({"kind": "await_gate", "node_id": node.node_id,
                              "wake_guard_ids": sorted(wake_ids), "timed_out": bool(timed_out),
                              "timeout_at": timeout_at, "perceived_time": view.perceived_time})
            if not wake_ids and not timed_out:
                any_unknown = any(item.get("status") == "Unknown" for item in basis_await)
                gstat = "Unknown" if (any_unknown or (timeout_at is not None and view.perceived_time is None)) else "False"
                return _mk_step(subject_id, node_id=node.node_id, base_node_id=base_node_id,
                                selection_type="wait", plan_ctx=plan_ctx, template=template,
                                path=crossed, basis=basis_all, guard_status=gstat,
                                wait_reason="awaiting_signal")
            crossed.append(node.node_id)
            cur = node.next
            continue

        if node.kind in ("send", "attempt"):
            inten = subject_input.intention
            if inten is None:
                return _mk_step(subject_id, node_id=node.node_id, base_node_id=base_node_id,
                                selection_type="wait", plan_ctx=plan_ctx, template=template,
                                path=crossed, basis=basis_all, wait_reason="no_current_intention")
            if (inten.get("for_goal_id") != plan_ctx.get("goal_id") or
                    inten.get("method_id") != node.method_id or
                    inten.get("action_type") != node.action_type):
                basis_all.append({"kind": "intention_check", "node_method_id": node.method_id,
                                  "intention_method_id": inten.get("method_id")})
                return _mk_step(subject_id, node_id=node.node_id, base_node_id=base_node_id,
                                selection_type="need_review", plan_ctx=plan_ctx, template=template,
                                path=crossed, basis=basis_all, wait_reason="intention_mismatch")
            win = Window.from_dict(inten["action"]["window"])
            if view.perceived_time is None or not win.allows_start(view.perceived_time):
                basis_all.append({"kind": "window_basis", "perceived_time": view.perceived_time,
                                  "window": win.to_dict(), "basis_field": "perceived_time"})
                return _mk_step(subject_id, node_id=node.node_id, base_node_id=base_node_id,
                                selection_type="wait", plan_ctx=plan_ctx, template=template,
                                path=crossed, basis=basis_all, wait_reason="window_closed_at_perceived_time")
            basis_all.append({"kind": "applied_intention", "method_id": inten["method_id"],
                              "for_goal_id": inten["for_goal_id"], "action_key": inten["action_key"]})
            return _mk_step(subject_id, node_id=node.node_id, base_node_id=base_node_id,
                            selection_type=node.kind, plan_ctx=plan_ctx, template=template,
                            path=crossed, basis=basis_all, action=inten["action"])

        if node.kind == "end":
            basis_all.append({"kind": "plan_route_end", "node_id": node.node_id,
                              "end_reason": node.end_reason})
            return _mk_step(subject_id, node_id=node.node_id, base_node_id=base_node_id,
                            selection_type="end", plan_ctx=plan_ctx, template=template,
                            path=crossed, basis=basis_all, end_reason=node.end_reason)

        raise PlanningInputError(f"未知节点类型：{node.kind!r}")

    raise PlanningInputError(f"模板 {template.template_id} 轨迹步数超过节点上限（未通过编译检查或异常图）")


def _select_new_template_context(subject_input, view):
    """plan 为空时的模板选择：目标模板匹配 + 已学清单 + 角色资格 + 入口条件 + 完整意向过滤 + 公开优先序。"""
    subject_id = subject_input.subject_id
    roles = set(subject_input.roles)
    adopted_goals = [g for g in subject_input.goals if g["state"] == "adopted" and g["pursuing"]]
    goal_map = {g["goal_id"]: g for g in adopted_goals}

    candidates = []
    uncertain_entry = []
    plan_params_default = {}
    for t in subject_input.learned_plan_templates():
        if t.owner_role not in roles:
            continue
        for g in adopted_goals:
            if g["template_id"] != t.goal_template_id:
                continue
            public_seq = subject_input.public_seq_hint
            req_code = public_request_code_for(subject_id, public_seq)
            params_d, unresolved, _ = instantiate_plan_params(t, view=view, owner_id=subject_id, request_code=req_code)
            plan_ctx_probe = {
                "plan_id": compute_plan_id(subject_id, g["goal_id"], t.template_id, t.version, public_seq),
                "node_id": t.entry, "goal_id": g["goal_id"], "request_code": req_code,
                "params": params_d, "template_source": _source_for(subject_input, t),
            }
            if t.entry_guard is not None:
                eg_st, _ = _eval_guard(t.entry_guard, view=view, goals=list(subject_input.goals),
                                       plan_params=params_d, plan_goal_id=g["goal_id"], subject_id=subject_id)
                if eg_st is not Status.TRUE:
                    if eg_st in (Status.UNKNOWN, Status.BOTH):
                        uncertain_entry.append((eg_st.value, t))
                    continue

            # 完整意向过滤：若无需跨越 await 立即到达写入节点，PR08 意向已明确选了别的办法则此方案当前不相容
            dry_step = _trace_from_node(subject_input, t, plan_ctx_probe, view)
            if dry_step.selection_type == "need_review" and dry_step.wait_reason == "intention_mismatch":
                continue
            candidates.append((t, g["goal_id"], plan_ctx_probe, dry_step))

    if not candidates:
        if uncertain_entry:
            st_vals = sorted({s for s, _ in uncertain_entry})
            gstat = st_vals[0] if len(st_vals) == 1 else "Both"
            return _mk_step(subject_id, node_id=None, base_node_id=None, selection_type="wait",
                            plan_ctx=None, template=None, path=(), basis=[],
                            guard_status=gstat, wait_reason="entry_guard_unknown")
        return _mk_step(subject_id, node_id=None, base_node_id=None, selection_type="wait",
                        plan_ctx=None, template=None, path=(), basis=[], wait_reason="no_learned_template")

    # 事先公开的明确优先序：若有候选声明 priority，取最大优先值组；组内唯一才选，否则未决
    with_prio = [c for c in candidates if c[0].priority is not None]
    pool = with_prio if with_prio else candidates
    if with_prio:
        max_p = max(c[0].priority for c in with_prio)
        pool = [c for c in with_prio if c[0].priority == max_p]
    pool = sorted(pool, key=lambda c: (c[0].template_id, c[0].version, c[1]))
    if len(pool) != 1:
        basis = [{"kind": "template_candidates", "candidate_template_ids": sorted({c[0].template_id for c in pool}),
                  "count": len(pool), "priority_basis": ("declared_priority_tie" if with_prio else "no_priority_declared")}]
        return _mk_step(subject_id, node_id=None, base_node_id=None, selection_type="undecided",
                        plan_ctx=None, template=None, path=(), basis=basis, wait_reason="template_tie")

    t, goal_id, plan_ctx, _ = pool[0]
    return t, goal_id, plan_ctx


def _source_for(subject_input, template) -> str:
    for item in subject_input.templates:
        td = item["template"]
        if td["template_id"] == template.template_id and td["version"] == template.version:
            return item["source"]
    return "unknown-source"


def choose_step(subject_input: SubjectPlanInput) -> SubjectStep:
    """唯一纯选路函数：预览、正式执行前重算与回放验证共用（独立参照表不得调用本函数）。"""
    if not isinstance(subject_input, SubjectPlanInput):
        raise PlanningInputError(f"choose_step 只接受 SubjectPlanInput，得到 {type(subject_input).__name__}")
    view = subject_input.subject_view()
    plan = subject_input.plan
    if plan is not None:
        basic_ctx = {"plan_id": plan["plan_id"], "node_id": plan["node_id"], "goal_id": plan["goal_id"],
                     "request_code": plan["request_code"], "params": {}, "template_source": None}
        if plan["status"] == "ended":
            return _mk_step(subject_input.subject_id, node_id=plan["node_id"], base_node_id=plan["node_id"],
                            selection_type="end", plan_ctx=basic_ctx, template=None, path=(), basis=[],
                            wait_reason="plan_already_ended", end_reason=plan["end_reason"], goal_id=plan["goal_id"])
        if plan["status"] == "superseded":
            return _mk_step(subject_input.subject_id, node_id=plan["node_id"], base_node_id=plan["node_id"],
                            selection_type="need_review", plan_ctx=basic_ctx, template=None, path=(), basis=[],
                            wait_reason="plan_superseded", goal_id=plan["goal_id"])
        tpl = next((t for t in subject_input.learned_plan_templates()
                    if t.template_id == plan["template_id"] and t.version == plan["template_version"]), None)
        if tpl is None:
            return _mk_step(subject_input.subject_id, node_id=plan["node_id"], base_node_id=plan["node_id"],
                            selection_type="need_review", plan_ctx=basic_ctx, template=None, path=(), basis=[],
                            wait_reason="no_learned_template", goal_id=plan["goal_id"])
        if tpl.owner_role not in set(subject_input.roles):
            return _mk_step(subject_input.subject_id, node_id=plan["node_id"], base_node_id=plan["node_id"],
                            selection_type="need_review", plan_ctx=basic_ctx, template=None, path=(), basis=[],
                            wait_reason="role_not_eligible", goal_id=plan["goal_id"])
        plan_ctx = {
            "plan_id": plan["plan_id"], "node_id": plan["node_id"], "goal_id": plan["goal_id"],
            "request_code": plan["request_code"], "params": dict(plan["params"]),
            "template_source": plan.get("template_source") or _source_for(subject_input, tpl),
        }
        return _trace_from_node(subject_input, tpl, plan_ctx, view)

    sel = _select_new_template_context(subject_input, view)
    if isinstance(sel, SubjectStep):
        return sel
    tpl, goal_id, plan_ctx = sel
    return _trace_from_node(subject_input, tpl, plan_ctx, view)


__all__ = ["choose_step"]
