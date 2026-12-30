"""可替换候选提议入口（LLM 兼容接口形状）与提议核验；V1 不联网、不训练。

`ExternalProposer` 只是接收主体侧 JSON 字典并返回提议字典列表的可调用协议；脚本固定样例明确标为
`provider_kind="scripted-fixture"`，绝不冒充真实 LLM 实验结果。
"""
from __future__ import annotations

from dataclasses import dataclass

from .model import GOAL_TYPES, SOURCE_TAGS, GoalSpec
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


def validate_external_proposals(raw_proposals, subject_input, *, templates) -> tuple[tuple, tuple]:
    """独立核验外部提议的主体、已知对象、可见证据、期限、模板与来源标签。

    返回 `(accepted_goal_specs, rejected_records)`。未获主观来源支持的提议只进 `rejected_records`
    （由调用方放入分析侧），绝不改写档案、模板、客观事实或跳过采纳程序。
    """
    view = subject_input.subject_view()
    prof = subject_input.profile
    vis_refs = set(visible_local_refs(view))
    accepted = {}
    rejected = []

    for idx, raw in enumerate(raw_proposals):
        d = thaw_json(raw)
        if not isinstance(d, dict):
            rejected.append({"index": idx, "reason_code": "proposal_not_mapping"})
            continue
        reason = None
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
            else:
                missing = [r for r in ev_refs if r not in vis_refs]
                if missing:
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
                        matching_t = next((t for t in sorted(templates, key=lambda x: (x.template_id, x.version))
                                           if t.goal_type == d["goal_type"] and t.axis == d["axis"]), None)
                        if matching_t is None:
                            reason = "template_or_axis_not_declared"
        if reason is not None:
            rejected.append({"index": idx, "reason_code": reason, "proposal": freeze_json(d)})
            continue

        gt = d["goal_type"]
        win_end = d.get("window_end") if gt in ("maintain", "avoid") else None
        g = GoalSpec(
            subject_id=subject_input.subject_id, goal_type=gt, object_id=d["object_id"],
            axis=d["axis"], expected_value=d["expected_value"], deadline=d.get("deadline"),
            window_end=win_end, source_tags=(d["source_tag"],), sources=tuple(sorted(set(d["evidence_refs"]))),
            template_id=matching_t.template_id, template_version=matching_t.version,
            wording=str(d.get("explanation", d["expected_value"])),
            priority_tag=str(d.get("priority_tag", d["axis"])),
            method_ids=tuple(d.get("method_ids", matching_t.method_ids)),
        )
        accepted[g.goal_id] = g

    return tuple(sorted(accepted.values(), key=lambda g: g.goal_id)), tuple(rejected)
