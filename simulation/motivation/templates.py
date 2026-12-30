"""目标模板实例化与驱力来源归并：只读 `SubjectView` 信念四值与主体档案长期责任，不读后台世界。"""
from __future__ import annotations

from simulation import Status
from simulation.cognition.view import SubjectView

from .criteria import origin_groups_for_claims
from .model import DriveGap, GoalSpec, GoalTemplate, Responsibility, SubjectProfile


def resolve_ref_token(token: str, *, subject_id: str, resp: Responsibility | None) -> str:
    if token == "$self":
        return subject_id
    if token == "$responsibility_object":
        return resp.object_id if resp is not None else ""
    return token


def evaluate_template(view: SubjectView, profile: SubjectProfile, template: GoalTemplate) -> dict:
    """评估单个模板在主体当前视图与档案上的触发情况（含未满足条件明细与规则检查计数）。"""
    resp = profile.responsibility(template.required_responsibility_tag) if template.required_responsibility_tag else None
    unmet = []
    rule_checks = 0
    trigger_evidence_refs = []
    origin_labels = []
    trigger_subjects = []

    if template.required_responsibility_tag and resp is None:
        unmet.append({"kind": "responsibility", "tag": template.required_responsibility_tag, "observed": "missing"})

    for axis, subj_tok, val in template.trigger_beliefs:
        subj = resolve_ref_token(subj_tok, subject_id=view.subject_id, resp=resp)
        if not subj:
            unmet.append({"kind": "trigger_subject_unresolved", "axis": axis, "subject_ref": subj_tok, "value": val})
            continue
        rule_checks += 1
        st = view.belief_status(axis, subj, val)
        trigger_subjects.append(subj)
        refs, labels = origin_groups_for_claims(view, axis, subj, val)
        if st is Status.TRUE:
            trigger_evidence_refs.extend(refs)
            origin_labels.extend(labels)
        else:
            unmet.append({"kind": "trigger_belief", "axis": axis, "subject": subj, "value": val,
                          "observed_status": st.value})

    matched = not unmet
    goal = None
    drive = None
    if matched:
        if template.deadline_from == "responsibility":
            deadline = resp.deadline if resp is not None else None
        elif template.deadline_from == "explicit":
            deadline = template.explicit_deadline
        else:
            deadline = None
        object_id = template.object_override or (resp.object_id if resp is not None else (
            trigger_subjects[0] if trigger_subjects else view.subject_id))
        beneficiary = resp.object_id if resp is not None else object_id
        window_end = template.window_end if template.window_end is not None else (
            deadline if template.goal_type in ("maintain", "avoid") else None)
        src_tags = tuple(sorted({template.source_tag, *(r.source_tag for r in ([resp] if resp else []))}))
        srcs = tuple(sorted(set(trigger_evidence_refs) | set(template.source_refs) |
                            {r.source_ref for r in ([resp] if resp else []) if r.source_ref}))
        goal = GoalSpec(
            subject_id=view.subject_id, goal_type=template.goal_type, object_id=object_id,
            axis=template.axis, expected_value=template.expected_value, deadline=deadline,
            window_start=view.perceived_time if template.goal_type in ("maintain", "avoid") else None,
            window_end=window_end, source_tags=src_tags, sources=srcs,
            template_id=template.template_id, template_version=template.version,
            wording=f"{object_id} 的 {template.axis} 达到 {template.expected_value}（{template.goal_type}）",
            priority_tag=template.priority_tag, method_ids=template.method_ids,
        )
        independence = ("same-origin" if len(origin_labels) == 1 else
                        ("distinct-origins" if len(origin_labels) > 1 else "unknown"))
        drive = DriveGap(
            subject_id=view.subject_id, need_axis=template.axis, beneficiary=beneficiary,
            needed_state=template.expected_value, deadline=deadline, intensity=template.intensity,
            fear_of_loss=template.fear_of_loss, source_tags=src_tags,
            evidence_refs=tuple(sorted(set(trigger_evidence_refs))),
            origin_groups=tuple(origin_labels), independence_status=independence,
        )

    return {
        "template_id": template.template_id, "template_version": template.version,
        "matched": matched, "goal": goal, "drive": drive, "unmet_conditions": unmet,
        "rule_checks": rule_checks,
    }


def instantiate_from_templates(view: SubjectView, profile: SubjectProfile, templates) -> dict:
    """按模板列表评估候选生成；输入列表换序不改变返回结果（按 `template_id` 规范排序）。"""
    ordered = sorted(templates, key=lambda t: (t.template_id, t.version))
    outcomes = [evaluate_template(view, profile, t) for t in ordered]
    matched = [o for o in outcomes if o["matched"]]
    goals_by_id = {}
    for o in matched:
        g = o["goal"]
        if g.goal_id not in goals_by_id:
            goals_by_id[g.goal_id] = g
        else:
            prev = goals_by_id[g.goal_id]
            # 同一目标多来源支持合并来源与标签，不产生第二份目标；wording 取确定性较小值
            goals_by_id[g.goal_id] = GoalSpec(
                subject_id=g.subject_id, goal_type=g.goal_type, object_id=g.object_id,
                axis=g.axis, expected_value=g.expected_value, deadline=g.deadline,
                window_start=g.window_start, window_end=g.window_end,
                source_tags=tuple(sorted(set(prev.source_tags) | set(g.source_tags))),
                sources=tuple(sorted(set(prev.sources) | set(g.sources))),
                template_id=prev.template_id, template_version=prev.template_version,
                wording=min(prev.wording, g.wording), priority_tag=prev.priority_tag,
                method_ids=tuple(dict.fromkeys((*prev.method_ids, *g.method_ids))),
            )
    goals = tuple(sorted(goals_by_id.values(), key=lambda g: g.goal_id))
    drive_by_id = {}
    for o in matched:
        d = o["drive"]
        drive_by_id.setdefault(d.gap_id, d)
    drives = tuple(sorted(drive_by_id.values(), key=lambda d: d.gap_id))
    return {
        "goals": goals, "drives": drives,
        "unmet": tuple(o for o in outcomes if not o["matched"]),
        "rule_checks": sum(o["rule_checks"] for o in outcomes),
        "outcomes": tuple(outcomes),
    }
