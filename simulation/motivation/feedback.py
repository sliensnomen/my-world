"""显式、可编辑的可见反馈映射与内容核验：核对证据种类、命题、对象、关联申请、时间与来源类型。"""
from __future__ import annotations

from dataclasses import asdict, dataclass

from .errors import SubjectInputError
from .proposal import describe_visible_ref
from .templates import resolve_ref_token


@dataclass(frozen=True)
class FeedbackRule:
    """一种反馈类型的来源规则（调用方可复制替换后经 `feedback_mapping` 传入修改）。"""

    kind: str
    allowed_ref_types: tuple = ("evidence", "observation", "message")
    allowed_claim_axes: tuple = ()
    allowed_claim_values: tuple = ()
    text_any_keywords: tuple = ()
    text_only_when_no_claims: bool = True
    match_goal_proposition: bool = False
    match_trigger_belief_proposition: bool = False
    require_method_match: bool = False
    method_claim_subject_is_method_id: bool = False
    allowed_origin_kinds: tuple = ("perception",)

    def __post_init__(self):
        if not isinstance(self.kind, str) or not self.kind:
            raise ValueError("FeedbackRule.kind 必须非空")
        for name in ("allowed_ref_types", "allowed_claim_axes", "allowed_claim_values",
                     "text_any_keywords", "allowed_origin_kinds"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        for o in self.allowed_origin_kinds:
            if o not in ("perception", "intrinsic", "intervention"):
                raise ValueError(f"非法 origin_kind：{o!r}")

    def public_dict(self) -> dict:
        return asdict(self)


DEFAULT_FEEDBACK_MAPPING = (
    FeedbackRule(
        kind="method_rejected",
        allowed_claim_axes=("method_outcome", "application_status", "approval_status", "method_status", "application_result"),
        allowed_claim_values=("rejected", "denied", "refused"),
        text_any_keywords=("拒", "不予批准", "未获批准", "驳回"),
        require_method_match=True, method_claim_subject_is_method_id=True,
    ),
    FeedbackRule(
        kind="approved_unpaid",
        allowed_claim_axes=("approval_status", "method_outcome", "application_status"),
        allowed_claim_values=("approved_unpaid",),
        text_any_keywords=("批准未到账", "已批准但未", "未到账", "尚未拨付"),
        require_method_match=True, method_claim_subject_is_method_id=True,
    ),
    FeedbackRule(
        kind="application_submitted",
        allowed_claim_axes=("application_status", "method_outcome"),
        allowed_claim_values=("submitted", "delivered"),
        text_any_keywords=("已递交", "已提交", "已受理"),
        require_method_match=True, method_claim_subject_is_method_id=True,
    ),
    FeedbackRule(
        kind="window_closed",
        allowed_claim_axes=("window_status", "method_outcome"),
        allowed_claim_values=("window_closed", "closed"),
        text_any_keywords=("窗口已闭", "窗口关闭", "已过窗口", "窗口截止"),
        require_method_match=True, method_claim_subject_is_method_id=True,
    ),
    FeedbackRule(
        kind="late_failure_notice",
        match_trigger_belief_proposition=True,
    ),
    FeedbackRule(
        kind="mind_changed",
        allowed_ref_types=(),
        allowed_origin_kinds=("intrinsic", "intervention"),
    ),
    FeedbackRule(
        kind="correction_evidence",
        match_goal_proposition=True,
    ),
)


def normalize_feedback_mapping(mapping=None) -> dict:
    """把默认映射与调用方覆盖合并为 `{kind: FeedbackRule}`（按 kind 覆盖，允许只传要改的规则）。"""
    out = {r.kind: r for r in DEFAULT_FEEDBACK_MAPPING}
    if mapping is None:
        return out
    items = mapping.values() if isinstance(mapping, dict) else tuple(mapping)
    for r in items:
        if not isinstance(r, FeedbackRule):
            raise SubjectInputError(f"feedback_mapping 元素必须是 FeedbackRule，得到 {type(r).__name__}")
        out[r.kind] = r
    return out


def _time_ok(ft, perceived_time) -> bool:
    return ft is None or perceived_time is None or ft <= perceived_time


def validate_feedback_events(view, fb_list, *, vis_refs, rules_by_kind, entry_for_fn, profile, templates) -> None:
    """逐条核验反馈来源类型、可见引用、证据种类、命题/对象/申请绑定、时间与接收人。不符抛 `SubjectInputError`。"""
    for fb in fb_list:
        rule = rules_by_kind.get(fb.kind)
        if rule is None:
            raise SubjectInputError(f"反馈映射缺少类型 {fb.kind!r} 的规则")
        if fb.origin_kind not in rule.allowed_origin_kinds:
            raise SubjectInputError(
                f"反馈 {fb.kind!r} 要求来源类型 {rule.allowed_origin_kinds}，实际 origin_kind={fb.origin_kind!r}（外部信件不能冒充内在改意）")

        if fb.origin_kind == "intrinsic":
            if not fb.source_ref.startswith("intrinsic:") or not fb.source_ref[len("intrinsic:"):]:
                raise SubjectInputError("origin_kind=intrinsic 的反馈 source_ref 须为非空 'intrinsic:<说明>' 标识")
            continue
        if fb.origin_kind == "intervention":
            if not fb.source_ref.startswith("intervention:") or not fb.reason_label:
                raise SubjectInputError("origin_kind=intervention 的反馈须用 'intervention:...' 标识并填写非空 reason_label 以便审计")
            continue

        # perception：外部已获知信息，必须在本人当前 SubjectView 可见引用中
        if fb.source_ref not in vis_refs:
            raise SubjectInputError(f"反馈出处 {fb.source_ref!r} 不在本人当前可见引用中，不能把未获知结果当反馈")
        desc = describe_visible_ref(view, fb.source_ref)
        r_type = desc["ref_type"]
        props = desc["props"]
        text = desc["text"] or ""
        if r_type not in rule.allowed_ref_types:
            raise SubjectInputError(f"反馈 {fb.kind!r} 不允许引用证据种类 {r_type!r}（允许 {rule.allowed_ref_types}）")

        goal_e = entry_for_fn(fb.goal_id) if fb.goal_id is not None else None
        if fb.goal_id is not None and goal_e is None:
            raise SubjectInputError(f"反馈指向的目标 {fb.goal_id!r} 不在主体当前目标工作集中，拒绝模糊绑定")
        if goal_e is not None and goal_e.goal.subject_id != view.subject_id:
            raise SubjectInputError("反馈目标所属主体与当前视图接收人主体不一致")

        if rule.require_method_match:
            if not fb.method_id:
                raise SubjectInputError(f"反馈 {fb.kind!r} 须给出 method_id 以核对关联申请")
            if goal_e is not None and goal_e.goal.method_ids and fb.method_id not in goal_e.goal.method_ids:
                raise SubjectInputError(
                    f"反馈 method_id={fb.method_id!r} 不是目标声明的办法 {goal_e.goal.method_ids}，拒绝串接其他申请的结果")

        # 引用的证据条目本身不能带未来事实时点（例如 T1 感知引用 T99 事实）
        if r_type == "evidence" and any(not _time_ok(p[4], view.perceived_time) for p in props):
            raise SubjectInputError("反馈引用的事实时点晚于本人当前感知时间，不能把未来事实当已获知反馈")

        match_props = list(props)
        if fb.claim is not None:
            c = tuple(fb.claim)
            if len(c) not in (3, 4):
                raise SubjectInputError("FeedbackEvent.claim 必须是 (axis, subject, value[, negate])")
            c_axis, c_subj, c_val = c[0], c[1], c[2]
            c_neg = bool(c[3]) if len(c) == 4 else False
            match_props = [p for p in props if p[0] == c_axis and p[1] == c_subj and p[2] == c_val and p[3] == c_neg]
            if not match_props:
                raise SubjectInputError(f"反馈显式声明的 claim {c} 在出处 {fb.source_ref!r} 的可见命题中不存在")

        claim_ok = False
        if rule.match_goal_proposition:
            claim_ok = bool(goal_e is not None and any(
                p[0] == goal_e.goal.axis and p[1] == goal_e.goal.object_id and _time_ok(p[4], view.perceived_time)
                for p in match_props))
        elif rule.match_trigger_belief_proposition and goal_e is not None:
            allowed_pairs = {(goal_e.goal.axis, goal_e.goal.object_id)}
            for t in templates:
                if t.axis != goal_e.goal.axis or not t.trigger_beliefs:
                    continue
                if goal_e.goal.template_id and t.template_id != goal_e.goal.template_id:
                    continue
                resp = profile.responsibility(t.required_responsibility_tag) if t.required_responsibility_tag else None
                for t_ax, subj_tok, _val in t.trigger_beliefs:
                    subj = resolve_ref_token(subj_tok, subject_id=view.subject_id, resp=resp)
                    if subj:
                        allowed_pairs.add((t_ax, subj))
            claim_ok = any((p[0], p[1]) in allowed_pairs and _time_ok(p[4], view.perceived_time) for p in match_props)
        elif rule.allowed_claim_axes:
            claim_ok = any(
                p[0] in rule.allowed_claim_axes and
                (not rule.allowed_claim_values or p[2] in rule.allowed_claim_values) and
                (not rule.method_claim_subject_is_method_id or p[1] == fb.method_id) and
                _time_ok(p[4], view.perceived_time)
                for p in match_props)

        # 文本兜底：仅在允许纯文本来源（默认出处无结构化主张时）且文本命中规则关键词时生效；已给显式 claim 时不绕过
        text_ok = False
        if fb.claim is None and rule.text_any_keywords and r_type in ("message", "observation") and text:
            no_claims = (desc["claim_count"] == 0) if rule.text_only_when_no_claims else True
            text_ok = bool(no_claims and any(kw in text for kw in rule.text_any_keywords))

        if not (claim_ok or text_ok):
            raise SubjectInputError(
                f"反馈 {fb.kind!r} 的出处内容（命题/对象/办法关联/关键词）与规则不匹配：ref={fb.source_ref!r}，"
                f"可见命题轴={sorted({p[0] for p in props})}，拒绝仅凭可见引用包装反馈含义")
