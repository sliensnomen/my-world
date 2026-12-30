"""主观归因与候选解释：区分 unknown/suspected/believed 模态与同源证据，永不写客观事实。"""
from __future__ import annotations

from dataclasses import dataclass

from simulation import Status

from .criteria import origin_groups_for_claims
from .model import AttributionHypothesis, MotivationError


@dataclass(frozen=True)
class CauseSpec:
    """一种人物可知的候选解释声明。

    - `support_axis`/`support_subject`/`support_value`：本人视图中支撑该解释的信念命题；为空表示无直接支持命题。
    - `suspicion_cap`：默认 `"suspected"`，即使信念为 True 也只形成「怀疑」；显式设 `"believed"` 才允许升为采信解释。
    - `is_fallback`：未知原因兜底项，始终保留，避免仅凭一个结果把未证解释当唯一原因。
    - `person_known_alternative`：人物已知的备选解释标签（无支持证据时也以 `unknown` 模态列入竞争解释清单）。
    - `inquiry_axis`/`produce_inquiry_on_suspicion`：形成怀疑且确有可见证据引用时，可建议一个核查目标（非惩罚、非定罪）。
    """

    cause_value: str
    support_axis: str | None = None
    support_subject: str = ""
    support_value: str = ""
    suspicion_cap: str = "suspected"
    is_fallback: bool = False
    person_known_alternative: bool = True
    inquiry_axis: str | None = None
    produce_inquiry_on_suspicion: bool = False

    def __post_init__(self):
        if not self.cause_value:
            raise MotivationError("CauseSpec.cause_value 必须非空")
        if self.suspicion_cap not in ("suspected", "believed"):
            raise MotivationError("suspicion_cap 只能是 suspected 或 believed")


def build_attributions(view, targets, cause_specs, *, default_reconsider_after=None) -> tuple:
    """为指定效果目标 `(effect_axis, effect_object, fact_time)` 构造归因假设并双向链接竞争项。"""
    specs = list(cause_specs)
    for t in targets:
        if len(t) != 3:
            raise MotivationError(f"归因目标必须是 (axis, object, fact_time)：{t!r}")

    by_target = []
    for axis, obj, fact_time in targets:
        items = []
        for spec in specs:
            refs, labels = ((), ())
            st = Status.UNKNOWN
            counter_refs = []
            if spec.support_axis:
                st = view.belief_status(spec.support_axis, spec.support_subject, spec.support_value)
                refs, labels = origin_groups_for_claims(view, spec.support_axis, spec.support_subject, spec.support_value)
                group = next((b for b in view.beliefs if b.axis == spec.support_axis and b.subject == spec.support_subject), None)
                if group is not None:
                    counter_refs = sorted({e.ev_id for e in group.evidence if not e.support})

            group_count = len(labels)
            if spec.is_fallback:
                # 兜底未知原因：当已有支持某一非未知解释时仍保留为弱备选，模态恒为 unknown
                modality = "unknown"
                conf = "low"
                support_groups = 0
                ev_refs = ()
            else:
                if st is Status.TRUE:
                    modality = spec.suspicion_cap
                    support_groups = group_count
                    conf = "medium" if group_count >= 2 else "low"
                    ev_refs = refs
                elif st is Status.BOTH:
                    modality = "suspected" if spec.suspicion_cap == "suspected" else "suspected"
                    support_groups = group_count
                    conf = "low"
                    ev_refs = refs
                elif spec.person_known_alternative:
                    modality = "unknown"
                    support_groups = 0
                    conf = "low"
                    ev_refs = ()
                else:
                    continue

            h = AttributionHypothesis(
                subject_id=view.subject_id, effect_axis=axis, effect_object=obj, fact_time=fact_time,
                cause_value=spec.cause_value, modality=modality,
                evidence_refs=tuple(ev_refs), counter_refs=tuple(counter_refs),
                support_group_count=support_groups, confidence_label=conf,
                reconsider_after=default_reconsider_after, source_tags=("belief_attribution",),
            )
            items.append((h, spec, refs))

        # 双向链接同目标下的竞争解释（按 attrib_id 排序，不依赖输入列表顺序）
        with_rivals = []
        all_ids = sorted({h.attrib_id for h, _, _ in items})
        for h, spec, refs in sorted(items, key=lambda x: x[0].attrib_id):
            rivals = tuple(i for i in all_ids if i != h.attrib_id)
            with_rivals.append(AttributionHypothesis(
                subject_id=h.subject_id, effect_axis=h.effect_axis, effect_object=h.effect_object,
                fact_time=h.fact_time, cause_value=h.cause_value, modality=h.modality,
                evidence_refs=h.evidence_refs, counter_refs=h.counter_refs,
                support_group_count=h.support_group_count, confidence_label=h.confidence_label,
                rival_ids=rivals, reconsider_after=h.reconsider_after, source_tags=h.source_tags,
            ))
        by_target.extend(with_rivals)

    unique = {h.attrib_id: h for h in by_target}
    return tuple(sorted(unique.values(), key=lambda h: h.attrib_id))


def supported_inquiry_proposals_from_attributions(view, hypotheses, specs, profile) -> tuple:
    """从确有本人可见证据引用支撑的怀疑生成核查目标（只生成 inquire 候选，不定罪、不改客观事实）。"""
    spec_by_cause = {s.cause_value: s for s in specs}
    out = []
    for h in hypotheses:
        spec = spec_by_cause.get(h.cause_value)
        if spec is None or not spec.produce_inquiry_on_suspicion or not spec.inquiry_axis:
            continue
        if h.modality != "suspected" or not h.evidence_refs:
            continue
        from .model import GoalSpec
        out.append(GoalSpec(
            subject_id=view.subject_id, goal_type="inquire", object_id=h.effect_object,
            axis=spec.inquiry_axis, expected_value="resolved", deadline=h.reconsider_after,
            source_tags=("belief_attribution",), sources=tuple(h.evidence_refs),
            template_id="attribution-inquiry", template_version=1,
            wording=f"核查 {h.effect_object} 上 {spec.inquiry_axis} 的真实情况",
            priority_tag=spec.cause_value, method_ids=(),
        ))
    unique = {g.goal_id: g for g in out}
    return tuple(sorted(unique.values(), key=lambda g: g.goal_id))
