"""可替换候选提议入口（LLM 兼容接口形状）与提议核验；V1 不联网、不训练。

`ExternalProposer` 只是接收主体侧 JSON 字典并返回提议字典列表的可调用协议；脚本固定样例明确标为
`provider_kind="scripted-fixture"`，绝不冒充真实 LLM 实验结果。
"""
from __future__ import annotations

from dataclasses import dataclass

from .model import GOAL_TYPES, SOURCE_TAGS, GoalSpec
from .templates import evaluate_template
from .util import freeze_json, thaw_json


@dataclass(frozen=True)
class ProposalBatch:
    proposals: tuple
    provider_kind: str  # scripted-fixture 或 external-callable；调用方自定义标签原样记录

    def to_dict(self) -> dict:
        return {"provider_kind": self.provider_kind, "proposals": thaw_json(self.proposals)}


def run_proposer(subject_input, proposer, *, provider_kind="scripted-fixture") -> ProposalBatch:
    """调用可替换提议函数（只传主体侧 JSON 字典，不传运行时/分支/视图对象本身）。"""
    raw = proposer(subject_input.to_dict())
    out = tuple(freeze_json(dict(p)) for p in raw)
    return ProposalBatch(proposals=out, provider_kind=provider_kind)


def scripted_sample_proposer(samples):
    """构造固定样例提议器（明确标记为脚本样例，不是真实 LLM 输出）。"""
    frozen = tuple(freeze_json(dict(s)) for s in samples)

    def _propose(_subject_payload):
        from .util import thaw_json as _thaw
        return _thaw(frozen)

    _propose.provider_kind = "scripted-fixture"
    return _propose


def visible_local_refs(view) -> tuple:
    refs = set()
    for b in view.beliefs:
        for e in b.evidence:
            refs.add(e.ev_id)
    for o in view.observations:
        refs.add(o.obs_id)
    for m in view.messages:
        refs.add(m.msg_id)
    return tuple(sorted(refs))


def subject_known_object(view, profile, object_id: str) -> bool:
    """对象是否为主角已知指称：只读 SubjectView 与本人档案，不查后台实体表（允许信念中虚构对象）。"""
    if object_id in view.known_referent_ids() or object_id in profile.known_object_ids:
        return True
    if any(b.subject == object_id for b in view.beliefs):
        return True
    return False


def describe_visible_ref(view, ref: str) -> dict:
    """把本人视图中的可见引用解析为证据种类、可见命题列表 `(axis, subject, value, negate, fact_time)` 与文本。"""
    ev_props = []
    for b in view.beliefs:
        for e in b.evidence:
            if e.ev_id == ref:
                ev_props.append((b.axis, b.subject, e.value, (not e.support), e.fact_time))
    if ev_props:
        return {"ref_type": "evidence", "props": ev_props, "text": "", "claim_count": len(ev_props)}
    for o in view.observations:
        if o.obs_id == ref:
            cdict = dict(o.content)
            claims = list(cdict.get("claims", ()) or ())
            props = [(c[0], c[1], c[2], bool(c[3]), c[4] if len(c) >= 5 else None) for c in claims if len(c) >= 4]
            return {"ref_type": "observation", "props": props, "text": cdict.get("text", "") or "", "claim_count": len(claims)}
    for m in view.messages:
        if m.msg_id == ref:
            cdict = dict(m.content)
            claims = list(cdict.get("claims", ()) or ())
            props = [(c[0], c[1], c[2], bool(c[3]), c[4] if len(c) >= 5 else None) for c in claims if len(c) >= 4]
            return {"ref_type": "message", "props": props, "text": cdict.get("text", "") or "", "claim_count": len(claims)}
    return {"ref_type": None, "props": [], "text": "", "claim_count": 0}


def _bound_object_for_template(t, profile):
    if t.object_override is not None:
        return t.object_override
    if t.required_responsibility_tag:
        r = profile.responsibility(t.required_responsibility_tag)
        return r.object_id if r is not None else None
    return None


def _check_one_template_fit(t, d, view, profile, templates, vis_refs) -> tuple[bool, str | None]:
    """核验单个具体模板的版本、对象绑定、取值约束、触发适用条件、方法来源与证据主题相关性。"""
    if d["goal_type"] != t.goal_type:
        return False, "template_goal_type_mismatch"
    if d["axis"] != t.axis:
        return False, "template_axis_mismatch"
    if t.required_responsibility_tag and profile.responsibility(t.required_responsibility_tag) is None:
        return False, "template_responsibility_missing"
    bound_obj = _bound_object_for_template(t, profile)
    if bound_obj is not None and d["object_id"] != bound_obj:
        return False, "template_object_binding_mismatch"
    if t.goal_type in ("achieve", "maintain", "avoid"):
        if d["expected_value"] != t.expected_value:
            return False, "template_expected_value_mismatch"
    else:
        # inquire 允许提出与模板默认值不同的假设答案，但须为本人可见信念中出现过的取值
        known_vals = {e.value for b in view.beliefs for e in b.evidence}
        if d["expected_value"] != t.expected_value and d["expected_value"] not in known_vals:
            return False, "template_expected_value_mismatch"
    if t.trigger_beliefs:
        inst = evaluate_template(view, profile, t)
        if not inst["matched"]:
            return False, "template_trigger_conditions_unmet"
    p_methods = tuple(d.get("method_ids", t.method_ids) or ())
    if not set(p_methods) <= set(t.method_ids):
        return False, "method_source_not_template_declared"

    # 证据主题相关性：可见证据命题须涉及提议对象或目标轴/模板触发主题，不能拿完全无关信件充数
    all_props = []
    for ref in d["evidence_refs"]:
        all_props.extend(describe_visible_ref(view, ref)["props"])
    trigger_pairs = set()
    r = profile.responsibility(t.required_responsibility_tag) if t.required_responsibility_tag else None
    if t.trigger_beliefs:
        from .templates import resolve_ref_token
        for t_ax, tok, _v in t.trigger_beliefs:
            subj = resolve_ref_token(tok, subject_id=view.subject_id, resp=r)
            if subj:
                trigger_pairs.add((t_ax, subj))
    topic_ok = any(p[1] == d["object_id"] or (p[0], p[1]) in trigger_pairs for p in all_props)
    if not topic_ok:
        return False, "proposal_evidence_topic_mismatch"
    return True, None


def validate_external_proposals(raw_proposals, subject_input, *, templates, known_methods=()) -> tuple[tuple, tuple]:
    """独立核验外部提议：主体、已知对象、可见证据、期限、具体模板与版本、对象绑定、取值约束、触发条件与方法来源。

    返回 `(accepted_goal_specs, rejected_records)`。不通过的提议只进 `rejected_records`（分析侧），
    绝不改写档案、模板、客观事实或跳过采纳程序。
    """
    view = subject_input.subject_view()
    prof = subject_input.profile
    vis_refs = set(visible_local_refs(view))
    templates = tuple(templates)
    accepted = {}
    rejected = []

    for idx, raw in enumerate(raw_proposals):
        d = thaw_json(raw)
        if not isinstance(d, dict):
            rejected.append({"index": idx, "reason_code": "proposal_not_mapping"})
            continue
        reason = None
        t_chosen = None
        if d.get("subject_id") != subject_input.subject_id:
            reason = "subject_mismatch"
        elif d.get("goal_type") not in GOAL_TYPES:
            reason = "goal_type_unsupported"
        elif d.get("source_tag") not in SOURCE_TAGS:
            reason = "source_tag_invalid"
        elif not isinstance(d.get("object_id"), str) or not subject_known_object(view, prof, d.get("object_id", "")):
            reason = "object_not_subject_known"
        else:
            ev_refs = d.get("evidence_refs") or ()
            if not isinstance(ev_refs, (list, tuple)) or not ev_refs:
                reason = "no_subjective_evidence_refs"
            elif any(r not in vis_refs for r in ev_refs):
                reason = "evidence_ref_not_in_subject_view"
            else:
                dl = d.get("deadline")
                now = subject_input.perceived_time
                if dl is not None and (isinstance(dl, bool) or not isinstance(dl, (int, float))):
                    reason = "deadline_not_numeric"
                elif dl is not None and now is not None and dl < now:
                    reason = "deadline_before_present"
                elif not d.get("axis") or not d.get("expected_value"):
                    reason = "criterion_missing"
                else:
                    if d.get("template_id") is not None:
                        t_list = [t for t in templates if t.template_id == d["template_id"]]
                        if not t_list:
                            reason = "template_id_not_declared"
                        elif d.get("template_version") != t_list[0].version:
                            reason = "template_version_mismatch"
                        else:
                            ok, reason = _check_one_template_fit(t_list[0], d, view, prof, templates, vis_refs)
                            if ok:
                                t_chosen = t_list[0]
                    else:
                        pool = sorted((t for t in templates if t.goal_type == d["goal_type"] and t.axis == d["axis"]),
                                      key=lambda t: (t.template_id, t.version))
                        if not pool:
                            reason = "template_or_axis_not_declared"
                        else:
                            fits = []
                            first_fail = None
                            for t in pool:
                                ok, rsn = _check_one_template_fit(t, d, view, prof, templates, vis_refs)
                                if ok:
                                    fits.append(t)
                                elif first_fail is None:
                                    first_fail = rsn
                            if len(fits) == 1:
                                t_chosen = fits[0]
                            elif len(fits) > 1:
                                reason = "ambiguous_template_for_proposal"
                            else:
                                reason = first_fail or "template_or_axis_not_declared"
        if reason is not None:
            rejected.append({"index": idx, "reason_code": reason, "proposal": freeze_json(d)})
            continue

        gt = d["goal_type"]
        win_end = d.get("window_end") if gt in ("maintain", "avoid") else None
        g = GoalSpec(
            subject_id=subject_input.subject_id, goal_type=gt, object_id=d["object_id"],
            axis=d["axis"], expected_value=d["expected_value"], deadline=d.get("deadline"),
            window_end=win_end, source_tags=(d["source_tag"],), sources=tuple(sorted(set(d["evidence_refs"]))),
            template_id=t_chosen.template_id, template_version=t_chosen.version,
            wording=str(d.get("explanation", d["expected_value"])),
            priority_tag=str(d.get("priority_tag", d["axis"])),
            method_ids=tuple(d.get("method_ids", t_chosen.method_ids) or ()),
        )
        accepted[g.goal_id] = g

    return tuple(sorted(accepted.values(), key=lambda g: g.goal_id)), tuple(rejected)
