"""纯主体侧预览引擎：`preview_decision` 只做确定性计算，不接触运行时、分支、客观世界或副作用。

模块刻意不导入 `Runtime`、`Branch`、`EffectiveWorld` 或 `objective.py`；只使用 `SubjectMotivationInput`、
主体档案、模板、已知办法声明与主体策略。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields as dc_fields, replace
from types import MappingProxyType

from simulation import Status
from simulation.opportunity import ActionRef

from .attribution import CauseSpec, build_attributions, supported_inquiry_proposals_from_attributions
from .criteria import evaluate_subjective_goal
from .errors import MotivationError, SubjectInputError
from .feedback import FeedbackRule, normalize_feedback_mapping, validate_feedback_events
from .ledger import entry_from_dict
from .model import (CommitmentRecord, GoalEntry, GoalSpec, GoalTemplate, MethodInfo,
                    MotivationStrategy, RevisionRecord)
from .proposal import validate_external_proposals, visible_local_refs
from .templates import instantiate_from_templates, resolve_ref_token
from .util import digest, freeze_json, thaw_json

FEEDBACK_KINDS = (
    "application_submitted",   # 申请已递交
    "approved_unpaid",         # 已批准但钱粮尚未交付
    "method_rejected",         # 某办法被拒
    "window_closed",           # 本人得知办法窗口已闭
    "late_failure_notice",     # 截止后才得知失败/结果
    "mind_changed",            # 人物主动改变主意（value 指定 suspended 或 abandoned）
    "correction_evidence",     # 更正/反证信息（结合当前信念状态判定是否重开）
)


@dataclass(frozen=True)
class FeedbackEvent:
    """人物已获知的反馈输入；`source_ref` 必须存在于本人当前 `SubjectView` 的局部证据/观察/消息引用中。"""

    kind: str
    source_ref: str
    goal_id: str | None = None
    method_id: str | None = None
    value: str = ""
    reason_label: str = ""
    claim: tuple | None = None
    origin_kind: str = "perception"

    def __post_init__(self):
        if self.kind not in FEEDBACK_KINDS:
            raise MotivationError(f"未知反馈类型 {self.kind!r}")
        if not isinstance(self.source_ref, str) or not self.source_ref:
            raise MotivationError("FeedbackEvent.source_ref 必须非空（必须能追溯到本人已收到的信息）")
        if self.origin_kind not in ("perception", "intrinsic", "intervention"):
            raise MotivationError(f"非法 FeedbackEvent.origin_kind：{self.origin_kind!r}")
        if self.claim is not None:
            c = tuple(self.claim)
            if len(c) not in (3, 4):
                raise MotivationError("FeedbackEvent.claim 必须是 (axis, subject, value[, negate])")
            object.__setattr__(self, "claim", c)


@dataclass(frozen=True)
class DecisionPreview:
    """一次预览决定的不可变结果；未显式应用前对世界和目标账本均无任何效果。"""

    subject_id: str
    view_fingerprint: str
    subject_input_digest: str
    ledger_version_before: int
    ledger_digest_before: str
    config_digest: str
    triggered: bool
    trigger_reason: str
    completion: str  # complete / budget-exhausted
    reviews_performed: int
    deliberations: int
    drives: tuple
    attributions: tuple
    proposed_entries: tuple
    proposed_revisions: tuple
    competition_summary: MappingProxyType
    method_assessment: tuple
    analysis_candidates: tuple
    unsupported_proposals: tuple
    pending_review_keys: tuple
    metrics: MappingProxyType
    strategy_version: int = 1
    next_step_intention: object = None
    strategy_digest: str = ""
    preview_context: object = None
    review_progress: tuple = ()
    review_context_digest: str = ""
    deferred_action_intention: object = None
    decision_origin: str = "spontaneous"
    review_cache: tuple = ()
    unverified_feedback_candidates: tuple = ()

    def __post_init__(self):
        if self.completion not in ("complete", "budget-exhausted"):
            raise MotivationError(f"非法预览完成度：{self.completion!r}")
        if self.decision_origin not in ("spontaneous", "external_intervention"):
            raise MotivationError(f"非法预览 decision_origin：{self.decision_origin!r}")
        if isinstance(self.reviews_performed, bool) or not isinstance(self.reviews_performed, int) or self.reviews_performed < 0:
            raise MotivationError("reviews_performed 必须是非负整数")
        object.__setattr__(self, "competition_summary", freeze_json(dict(self.competition_summary)))
        object.__setattr__(self, "metrics", freeze_json(dict(self.metrics)))
        if self.next_step_intention is not None:
            object.__setattr__(self, "next_step_intention", freeze_json(thaw_json(self.next_step_intention)))
        if self.preview_context is not None:
            object.__setattr__(self, "preview_context", freeze_json(dict(self.preview_context)))
        object.__setattr__(self, "review_progress", tuple(sorted((str(k), str(v)) for k, v in self.review_progress)))
        object.__setattr__(self, "review_cache", tuple(sorted(
            (freeze_json(dict(item)) for item in self.review_cache), key=lambda d: d["goal_id"])))
        object.__setattr__(self, "unverified_feedback_candidates", freeze_json(
            tuple(dict(c) for c in self.unverified_feedback_candidates)))
        if self.deferred_action_intention is not None:
            object.__setattr__(self, "deferred_action_intention", freeze_json(thaw_json(self.deferred_action_intention)))

    @property
    def decision_id(self) -> str:
        return digest(self.to_dict())

    def to_dict(self) -> dict:
        return {
            "subject_id": self.subject_id, "view_fingerprint": self.view_fingerprint,
            "subject_input_digest": self.subject_input_digest,
            "ledger_version_before": self.ledger_version_before,
            "ledger_digest_before": self.ledger_digest_before, "config_digest": self.config_digest,
            "triggered": self.triggered, "trigger_reason": self.trigger_reason,
            "completion": self.completion, "reviews_performed": self.reviews_performed,
            "deliberations": self.deliberations,
            "drives": [d.to_dict() for d in self.drives],
            "attributions": [a.to_dict() for a in self.attributions],
            "proposed_entries": [e.to_dict() for e in self.proposed_entries],
            "proposed_revisions": [r.to_dict() for r in self.proposed_revisions],
            "competition_summary": thaw_json(self.competition_summary),
            "method_assessment": thaw_json(self.method_assessment),
            "analysis_candidates": thaw_json(self.analysis_candidates),
            "unsupported_proposals": thaw_json(self.unsupported_proposals),
            "pending_review_keys": list(self.pending_review_keys),
            "metrics": thaw_json(self.metrics), "strategy_version": self.strategy_version, "next_step_intention": thaw_json(self.next_step_intention),
            "strategy_digest": self.strategy_digest,
            "preview_context": thaw_json(self.preview_context) if self.preview_context is not None else None,
            "review_progress": [[k, v] for k, v in self.review_progress],
            "review_context_digest": self.review_context_digest,
            "deferred_action_intention": thaw_json(self.deferred_action_intention),
            "decision_origin": self.decision_origin,
            "review_cache": thaw_json(self.review_cache),
            "unverified_feedback_candidates": thaw_json(self.unverified_feedback_candidates),
        }


_SE_STATUS_KEYS = ("status", "progress_status", "raw_belief_status")


def _se_to_cache(goal_id: str, se: dict) -> dict:
    out = {k: (v.value if isinstance(v, Status) else (list(v) if isinstance(v, tuple) else v)) for k, v in se.items()}
    out["goal_id"] = goal_id
    return out


def _se_from_cache(item) -> dict:
    d = {k: v for k, v in thaw_json(item).items() if k != "goal_id"}
    for k in _SE_STATUS_KEYS:
        d[k] = Status(d[k])
    for k in ("satisfaction_evidence_refs", "violation_fact_times"):
        if k in d:
            d[k] = tuple(d[k])
    return d


def strategy_digest_of(strategy: MotivationStrategy) -> str:
    """策略完整内容摘要（含 `external_intervention` 等同版本下不得静默切换的字段），按字段值而非实例身份比较。"""
    return digest({f.name: getattr(strategy, f.name) for f in dc_fields(strategy)})


def feedback_to_dict(fb: FeedbackEvent) -> dict:
    return {
        "kind": fb.kind, "source_ref": fb.source_ref, "goal_id": fb.goal_id,
        "method_id": fb.method_id, "value": fb.value, "reason_label": fb.reason_label,
        "claim": list(fb.claim) if fb.claim is not None else None, "origin_kind": fb.origin_kind,
    }


def feedback_from_dict(d: dict) -> FeedbackEvent:
    return FeedbackEvent(kind=d["kind"], source_ref=d["source_ref"], goal_id=d.get("goal_id"),
                         method_id=d.get("method_id"), value=d.get("value", ""), reason_label=d.get("reason_label", ""),
                         claim=tuple(d["claim"]) if d.get("claim") is not None else None,
                         origin_kind=d.get("origin_kind", "perception"))


def _build_preview_context(*, feedback, review_budget, time_capacity, external_proposals,
                           attribution_targets, cause_specs, default_reconsider_after, trigger_kind, feedback_mapping=None) -> dict:
    return {
        "feedback": [feedback_to_dict(fb) for fb in feedback],
        "review_budget": review_budget, "time_capacity": time_capacity,
        "external_proposals": thaw_json(freeze_json(tuple(dict(p) for p in external_proposals))),
        "attribution_targets": [list(t) for t in attribution_targets],
        "cause_specs": [asdict(c) for c in cause_specs],
        "default_reconsider_after": default_reconsider_after, "trigger_kind": trigger_kind,
        "feedback_mapping": [r.public_dict() for r in sorted((feedback_mapping or ()), key=lambda r: r.kind)],
    }


def preview_kwargs_from_context(ctx) -> dict:
    """由 `preview_context` 还原调用 `preview_decision` 所需的额外关键字参数（供 apply 重算核验）。"""
    c = thaw_json(ctx) if ctx is not None else {}
    return {
        "feedback": tuple(feedback_from_dict(d) for d in c.get("feedback", ())),
        "review_budget": c.get("review_budget"), "time_capacity": c.get("time_capacity"),
        "external_proposals": tuple(c.get("external_proposals", ())),
        "attribution_targets": tuple(tuple(t) for t in c.get("attribution_targets", ())),
        "cause_specs": tuple(CauseSpec(**d) for d in c.get("cause_specs", ())),
        "default_reconsider_after": c.get("default_reconsider_after"),
        "trigger_kind": c.get("trigger_kind", "review"),
        "feedback_mapping": ([FeedbackRule(**d) for d in c["feedback_mapping"]] if c.get("feedback_mapping") else None),
    }


def config_digest_of(templates, methods) -> str:
    ts = sorted(templates, key=lambda t: (t.template_id, t.version))
    ms = sorted(methods, key=lambda m: m.method_id)
    return digest({"templates": [t.public_dict() for t in ts], "methods": [m.to_dict() for m in ms]})


def _visible_feedback_refs(view) -> tuple:
    return visible_local_refs(view)


def _bind_method_to_menu(mi: MethodInfo, view, menu_items) -> tuple:
    """按 PR07 菜单中的 ActionRef（主体、动作类型、参数、阶段与窗口）绑定 MethodInfo；多候选歧义不取第一个。"""
    matches = []
    by_key = {}
    for item in menu_items:
        act = item.get("action") if isinstance(item, dict) else None
        if not isinstance(act, dict):
            continue
        if act.get("actor") != view.subject_id or act.get("action_type") != mi.action_type:
            continue
        if act.get("stage", "current") != mi.stage:
            continue
        if dict(act.get("window") or {}) != mi.window.to_dict():
            continue
        act_params = dict(tuple(act.get("params") or ()))
        if any(k not in act_params or act_params[k] != v for k, v in mi.params):
            continue
        real_key = ActionRef.from_dict(act).key()
        if act.get("key") != real_key:
            continue
        act_clean = dict(act)
        act_clean["key"] = real_key
        matches.append(act_clean)
        by_key[real_key] = act_clean
    if not matches:
        return False, None, "method_not_in_pr07_menu", []
    if len(by_key) != 1:
        return False, None, "method_action_ambiguous", sorted(by_key)
    only_key = next(iter(by_key))
    return True, by_key[only_key], "ok", [only_key]


def _method_rows_for_entry(e: GoalEntry, view, methods_by_id, mp_map, profile, time_capacity=None, method_bindings=None):
    """计算一个目标各已知办法的菜单绑定、窗口、权限与当前可及时/可办理状态。"""
    rows = []
    viable_ids = []
    for mid in e.goal.method_ids:
        mi = methods_by_id.get(mid)
        if mi is None:
            rows.append({"goal_id": e.goal_id, "method_id": mid, "declared": False, "bound": False, "timely": False,
                         "viable": False, "schedulable_now": False, "reason": "method-not-declared"})
            continue
        bound_info = (method_bindings or {}).get(mid)
        if bound_info is not None and not bound_info[0]:
            rows.append({
                "goal_id": e.goal_id, "method_id": mid, "declared": True, "bound": False,
                "timely": False, "viable": False, "schedulable_now": False, "reason": bound_info[2],
                "candidate_action_keys": list(bound_info[3]), "action_key": None, "action": None,
                "window": mi.window.to_dict(), "window_end": mi.window.end, "duration": mi.duration,
                "method_progress": mp_map.get(mid, "") or "none",
            })
            continue
        win = mi.window
        open_at_view = bool(win.allows_start(view.perceived_time)) if view.perceived_time is not None else False
        mstate = mp_map.get(mid, "")
        rejected_or_closed = mstate in ("rejected", "window_closed")
        role_ok = True if mi.required_role is None else (mi.required_role in profile.roles)
        timely = bool(open_at_view and not rejected_or_closed and role_ok)
        reason = "ok"
        if not role_ok:
            reason = "role_not_eligible"
        elif rejected_or_closed:
            reason = "method_rejected" if mstate == "rejected" else "window_closed"
        elif view.perceived_time is None:
            reason = "perceived-time-unknown"
        elif not open_at_view:
            reason = "window_closed_at_time"
        if timely:
            viable_ids.append(mid)
        dur_ok = (time_capacity is None or mi.duration <= time_capacity)
        schedulable_now = bool(timely and dur_ok)
        unsched_reason = ("insufficient_time_capacity_now" if (timely and not dur_ok) else (None if timely else reason))
        rows.append({
            "goal_id": e.goal_id, "method_id": mid, "declared": True, "bound": True, "bound_reason": "ok",
            "action_key": bound_info[1]["key"] if (bound_info and bound_info[1]) else None,
            "action": thaw_json(bound_info[1]) if (bound_info and bound_info[1]) else None,
            "window": win.to_dict(), "window_end": win.end,
            "timely": timely, "viable": timely, "reason": reason,
            "duration": mi.duration, "schedulable_now": schedulable_now, "unschedulable_reason": unsched_reason,
            "role_eligible": role_ok, "required_role": mi.required_role,
            "permission_authority": mi.permission_authority, "controller": mi.controller or mi.permission_authority,
            "applicant": view.subject_id, "approval_needed": mi.permission_authority != view.subject_id,
            "method_progress": mstate or "none",
        })
    return rows, tuple(sorted(viable_ids))


def _same_entry_ignoring_version(a: GoalEntry, b: GoalEntry) -> bool:
    return all(getattr(a, f.name) == getattr(b, f.name) for f in dc_fields(a) if f.name != "entry_version")


def _refresh_subjective(e: GoalEntry, view) -> GoalEntry:
    se = evaluate_subjective_goal(e.goal, view)
    return replace(e, subjective_satisfied=se["status"], progress_status=se["progress_status"],
                   interval_complete=se["interval_complete"])


def _goal_min_duration(e: GoalEntry, methods_by_id) -> float | int:
    ds = [methods_by_id[mid].duration for mid in e.available_method_ids if mid in methods_by_id]
    return min(ds) if ds else 0


def preview_decision(subject_input, *, strategy, templates, methods=(), feedback=(),
                     review_budget=None, time_capacity=None, external_proposals=(),
                     attribution_targets=(), cause_specs=(), default_reconsider_after=None,
                     trigger_kind="review", feedback_mapping=None) -> DecisionPreview:
    """纯预览一次目标重审。只读主体输入与声明规则/策略，不产生任何副作用。

    预算说明：`review_budget` 限制本轮新进入竞争审议的候选数。`review_budget=0` 一律返回 `budget-exhausted`、
    `reviews_performed=0`、无胜者、无下一步意向：只允许对已被有效反证推翻的 `self_satisfied` 条目做幂等失效标记
    （`satisfaction_basis_invalidated_pending_review`）并持续保留 `pending_review_keys` 待审义务；已标待审的条目在
    无新信息重复零预算下不重复改条目或增版本。给到正预算恢复重审后业务结论与一次性直接重审一致（G101）。
    """
    if subject_input.__class__.__name__ != "SubjectMotivationInput":
        raise SubjectInputError("preview_decision 只接受 SubjectMotivationInput（拒绝 Runtime/Branch/客观报告）")
    if not isinstance(strategy, MotivationStrategy):
        raise MotivationError("strategy 必须是 MotivationStrategy")
    if review_budget is not None and (isinstance(review_budget, bool) or not isinstance(review_budget, int) or review_budget < 0):
        raise MotivationError("review_budget 必须是非负整数或 None")
    if time_capacity is not None and (isinstance(time_capacity, bool) or not isinstance(time_capacity, (int, float)) or time_capacity < 0):
        raise MotivationError("time_capacity 必须是非负数字或 None")
    templates = tuple(templates)
    methods = tuple(methods)
    for t in templates:
        if not isinstance(t, GoalTemplate):
            raise MotivationError("templates 元素必须是 GoalTemplate")
    for m in methods:
        if not isinstance(m, MethodInfo):
            raise MotivationError("methods 元素必须是 MethodInfo")

    view = subject_input.subject_view()
    profile = subject_input.profile
    prior_entries = {e.goal_id: e for e in (entry_from_dict(thaw_json(d)) for d in subject_input.prior_goals)}
    methods_by_id = {m.method_id: m for m in methods}
    menu_items = list(thaw_json(subject_input.menu_payload).get("menu", ()))
    method_bindings = {m.method_id: _bind_method_to_menu(m, view, menu_items) for m in methods}
    cfg_digest = config_digest_of(templates, methods)
    strat_digest = strategy_digest_of(strategy)
    rules_map = normalize_feedback_mapping(feedback_mapping)
    p_ctx = _build_preview_context(
        feedback=feedback, review_budget=review_budget, time_capacity=time_capacity,
        external_proposals=external_proposals, attribution_targets=attribution_targets,
        cause_specs=cause_specs, default_reconsider_after=default_reconsider_after, trigger_kind=trigger_kind,
        feedback_mapping=tuple(rules_map.values()))

    vis_refs = set(_visible_feedback_refs(view))
    fb_list = list(feedback)
    for fb in fb_list:
        if not isinstance(fb, FeedbackEvent):
            raise MotivationError("feedback 元素必须是 FeedbackEvent")
    decision_origin = "external_intervention" if (strategy.external_intervention or
                                                 any(fb.origin_kind == "intervention" for fb in fb_list)) else "spontaneous"

    inst = instantiate_from_templates(view, profile, templates)
    rule_checks = int(inst["rule_checks"])

    # 增量预算续跑上下文绑定（含 PR07 行动菜单与主体档案）：菜单变化同样使旧进度/缓存失效
    in_ctx = {
        "view_fingerprint": view.fingerprint(), "menu_digest": digest(thaw_json(subject_input.menu_payload)),
        "profile_digest": digest(profile.to_dict()), "config_digest": cfg_digest, "strategy_digest": strat_digest,
        "time_capacity": time_capacity, "feedback": p_ctx["feedback"], "external_proposals": p_ctx["external_proposals"],
    }
    in_ctx_digest = digest(in_ctx)
    prior_prog_raw = {str(k): str(v) for k, v in (getattr(subject_input, "review_progress", ()) or ())}
    prior_bctx = getattr(subject_input, "review_context_digest", "")
    review_progress_invalidated = bool(prior_prog_raw or prior_bctx) and prior_bctx != in_ctx_digest
    context_valid = (bool(prior_bctx) and prior_bctx == in_ctx_digest and not review_progress_invalidated)
    prior_cache_by_goal = {}
    if context_valid:
        for item in (getattr(subject_input, "review_cache", ()) or ()):
            prior_cache_by_goal[item["goal_id"]] = _se_from_cache(item)

    criteria_calls = 0
    se_memo = {}

    def _eval_goal(goal, prior_e, gid=None, allow_prior_cache=False):
        nonlocal criteria_calls
        if gid is not None and gid in se_memo:
            return se_memo[gid]
        if allow_prior_cache and gid is not None and gid in prior_cache_by_goal:
            se_memo[gid] = prior_cache_by_goal[gid]
            return prior_cache_by_goal[gid]
        criteria_calls += 1
        res = evaluate_subjective_goal(goal, view, prior_entry=prior_e)
        if gid is not None:
            se_memo[gid] = res
        return res

    # 触发判定：初始账本、本人反馈、重审信念条件、新候选集合变化或显式 initial
    matched_ids_now = {o["goal"].goal_id for o in inst["outcomes"] if o["matched"]}
    new_candidate_ids = matched_ids_now - set(prior_entries)
    reconsider_hit = False
    for t in templates:
        for axis, subj_tok, val in t.reconsider_beliefs:
            rule_checks += 1
            resp = profile.responsibility(t.required_responsibility_tag) if t.required_responsibility_tag else None
            subj = resolve_ref_token(subj_tok, subject_id=view.subject_id, resp=resp)
            if subj and view.belief_status(axis, subj, val) is Status.TRUE:
                reconsider_hit = True
    pending_budget_resume = bool(prior_prog_raw)
    status_changed = False
    method_avail_changed = False
    for gid, pe in prior_entries.items():
        if pe.state == "closed":
            continue
        rule_checks += 1
        if not pending_budget_resume and _eval_goal(pe.goal, None, gid=f"__trig__:{gid}")["status"] != pe.subjective_satisfied:
            status_changed = True
        mp_now = dict(pe.method_progress)
        _, viable_now = _method_rows_for_entry(pe, view, methods_by_id, mp_now, profile, time_capacity=time_capacity, method_bindings=method_bindings)
        if tuple(viable_now) != tuple(pe.available_method_ids):
            method_avail_changed = True
    is_initial = subject_input.ledger_version == 0 or (subject_input.ledger_version == 1 and not prior_entries)
    triggered = (trigger_kind in ("initial", "review", "explicit_review") or is_initial or bool(fb_list) or reconsider_hit
                 or bool(new_candidate_ids) or status_changed or method_avail_changed or
                 bool(getattr(subject_input, "review_progress", ())))

    # 归因（只生成主观归因与可选核查候选）
    attributions = build_attributions(view, attribution_targets, cause_specs,
                                      default_reconsider_after=default_reconsider_after)
    inquiry_goals = supported_inquiry_proposals_from_attributions(view, attributions, cause_specs, profile) if cause_specs else ()

    # 组装候选工作集（先复制既有条目，再并入模板/核查/外部合格提议；外部不合格提议只进分析侧）
    cur = dict(prior_entries)
    notes = {gid: [] for gid in prior_entries}
    origin_kind = {gid: "prior" for gid in prior_entries}

    def _add_or_merge_candidate(g: GoalSpec, kind: str):
        gid = g.goal_id
        if gid not in cur:
            se = _eval_goal(g, None, gid=g.goal_id, allow_prior_cache=True)
            cur[gid] = GoalEntry(goal=g, state="candidate", considered=False, entry_version=1,
                                 subjective_satisfied=se["status"], progress_status=se["progress_status"],
                                 interval_complete=se["interval_complete"], method_progress=())
            notes.setdefault(gid, [])
            origin_kind[gid] = kind
        else:
            old = cur[gid]
            merged_sources = tuple(sorted(set(old.goal.sources) | set(g.sources)))
            merged_tags = tuple(sorted(set(old.goal.source_tags) | set(g.source_tags)))
            merged_methods = tuple(dict.fromkeys((*old.goal.method_ids, *g.method_ids)))
            if (merged_sources, merged_tags, merged_methods) != (old.goal.sources, old.goal.source_tags, old.goal.method_ids):
                new_goal = replace(old.goal, sources=merged_sources, source_tags=merged_tags, method_ids=merged_methods)
                cur[gid] = replace(old, goal=new_goal)
                notes.setdefault(gid, []).append((old, cur[gid], "evidence", "sources_merged", None))

    for o in inst["outcomes"]:
        if o["matched"]:
            _add_or_merge_candidate(o["goal"], "template")
    for g in inquiry_goals:
        _add_or_merge_candidate(g, "attribution_inquiry")
    accepted_ext, rejected_ext = validate_external_proposals(external_proposals, subject_input, templates=templates)
    for g in accepted_ext:
        _add_or_merge_candidate(g, "external_supported")

    formal_fbs, text_candidates = validate_feedback_events(
        view, fb_list, vis_refs=vis_refs, rules_by_kind=rules_map,
        entry_for_fn=lambda gid: cur.get(gid), profile=profile, templates=templates)

    # 若未触发（例如无新信息的 tick 心跳），复用既有承诺，不生成新目标或重审
    if not triggered:
        # 未触发时不创建本轮刚生成的候选条目（不逐轮创造新目标）
        only_prior = tuple(sorted(prior_entries.values(), key=lambda e: e.goal_id))
        return DecisionPreview(
            subject_id=view.subject_id, view_fingerprint=view.fingerprint(), strategy_version=strategy.version,
            subject_input_digest=subject_input.input_digest(), ledger_version_before=subject_input.ledger_version,
            ledger_digest_before=subject_input.ledger_digest, config_digest=cfg_digest,
            strategy_digest=strat_digest, preview_context=p_ctx, decision_origin=decision_origin,
            review_progress=tuple(getattr(subject_input, "review_progress", ()) or ()),
            review_context_digest=getattr(subject_input, "review_context_digest", ""),
            review_cache=tuple(getattr(subject_input, "review_cache", ()) or ()),
            unverified_feedback_candidates=text_candidates,
            triggered=False, trigger_reason="no_relevant_change_reuse_commitment",
            completion="complete", reviews_performed=0, deliberations=0,
            drives=tuple(sorted(inst["drives"], key=lambda d: d.gap_id)), attributions=attributions,
            proposed_entries=only_prior, proposed_revisions=(),
            competition_summary={"kind": "idle_keep_commitment", "winner_goal_ids": [e.goal_id for e in only_prior if e.state == "adopted"],
                                 "reason": "无新触发依据，延续既有承诺"},
            method_assessment=(), analysis_candidates=tuple({"goal": e.goal.to_dict(), "considered": e.considered} for e in only_prior),
            unsupported_proposals=rejected_ext, pending_review_keys=(),
            metrics={"rule_checks": rule_checks, "candidates_generated": 0, "reviews_performed": 0,
                     "deliberations": 0, "unconsidered_candidates": 0, "budget": review_budget,
                     "criteria_evaluations": criteria_calls},
        )

    def _apply_entry_change(gid, new_e, layer, code, fb_ref=None):
        prev = cur.get(gid)
        if prev is None:
            new_e = replace(new_e, entry_version=1)
            cur[gid] = new_e
            notes.setdefault(gid, []).append((None, new_e, layer, code, fb_ref))
            return
        if not _same_entry_ignoring_version(prev, new_e):
            bumped = replace(new_e, entry_version=prev.entry_version + 1)
            cur[gid] = bumped
            notes.setdefault(gid, []).append((prev, bumped, layer, code, fb_ref))

    # 注意范围（考虑）选择：旧采纳承诺优先保留在考虑集内，其余按确定性公开键（截止、goal_id）排定顺序后受 attention_limit 截断
    active_ids = sorted(gid for gid, e in cur.items() if e.state not in ("closed", "rejected", "abandoned"))
    prior_adopted_ids = sorted(gid for gid in active_ids if prior_entries.get(gid) is not None and prior_entries[gid].state == "adopted")
    rest_ids = sorted((gid for gid in active_ids if gid not in prior_adopted_ids),
                      key=lambda gid: (cur[gid].goal.deadline is None,
                                       cur[gid].goal.deadline if cur[gid].goal.deadline is not None else 0, gid))
    lim = strategy.attention_limit
    if lim is None:
        considered_ids = set(active_ids)
    else:
        keep = list(prior_adopted_ids)
        room = max(0, lim - len(keep))
        considered_ids = set(keep + rest_ids[:room])

    for gid in sorted(considered_ids):
        e = cur[gid]
        if not e.considered or e.state == "candidate":
            _apply_entry_change(gid, replace(e, considered=True, state="considered" if e.state == "candidate" else e.state),
                                "consideration", "entered_attention_scope")

    # 预算闸口与增量续跑：零预算绝不做新竞争承诺；部分预算只推进未审候选并保存已审判据缓存供下轮真实复用
    ordered_considered = sorted(considered_ids)
    done_prior = {} if review_progress_invalidated else {k: v for k, v in prior_prog_raw.items() if k in ordered_considered}
    completed_same_ctx = (not prior_prog_raw and context_valid)
    remaining = [] if completed_same_ctx else [gid for gid in ordered_considered if gid not in done_prior]

    # 零预算原则（R19）：零预算一律返回 budget-exhausted，绝不进入竞争或重新采纳；只允许对已被有效反证推翻的
    # 完成依据做幂等失效标记并保留待审义务，给预算恢复重审后才收敛到与直接重审一致的业务结论。
    if review_budget == 0:
        zero_work_map = dict(prior_entries)
        zero_revs = []
        keep_pending_ids = set()
        for zg in sorted(prior_entries):
            ze = prior_entries[zg]
            if ze.end_reason == "satisfaction_basis_invalidated_pending_review":
                # 已标待重审：继续保留待审义务且不重复改条目（幂等）
                keep_pending_ids.add(zg)
                continue
            if ze.state != "closed" or ze.end_reason != "self_satisfied":
                continue
            z_fbs = [fb for fb in formal_fbs if fb.goal_id in (None, zg)]
            z_cprops = _goal_counter_props(ze.goal, view, z_fbs)
            z_refs = set(ze.satisfaction_ev_refs)
            z_retract = any(z_refs & set(rv.retracted_ev_ids) for rv in view.revisions)
            z_st = view.belief_status(ze.goal.axis, ze.goal.object_id, ze.goal.expected_value)
            if (z_cprops or z_retract) and z_st is not Status.TRUE:
                z_src = next((r for _, r in z_cprops), next((fb.source_ref for fb in z_fbs if fb.kind == "correction_evidence"), None))
                z_new = replace(ze, end_reason="satisfaction_basis_invalidated_pending_review",
                                subjective_satisfied=z_st, entry_version=ze.entry_version + 1)
                zero_work_map[zg] = z_new
                keep_pending_ids.add(zg)
                zero_revs.append(RevisionRecord(
                    from_ledger_version=subject_input.ledger_version, goal_id=zg, changed_layer="goal",
                    reason_code="basis_invalidated_zero_budget_mark_pending_review",
                    feedback_ref=z_src, before=ze.to_dict(), after=z_new.to_dict(),
                    revision_seq=len(zero_revs) + 1, origin=decision_origin))
        pending_zero = tuple(sorted(set(remaining) | keep_pending_ids))
        unchanged_entries = tuple(sorted(zero_work_map.values(), key=lambda e: e.goal_id))
        return DecisionPreview(
            subject_id=view.subject_id, view_fingerprint=view.fingerprint(), strategy_version=strategy.version,
            strategy_digest=strat_digest, preview_context=p_ctx, decision_origin=decision_origin,
            review_progress=tuple(sorted(done_prior.items())),
            review_context_digest=(in_ctx_digest if done_prior else ""),
            review_cache=tuple(_se_to_cache(gid, prior_cache_by_goal[gid]) for gid in sorted(done_prior) if gid in prior_cache_by_goal),
            unverified_feedback_candidates=text_candidates,
            subject_input_digest=subject_input.input_digest(), ledger_version_before=subject_input.ledger_version,
            ledger_digest_before=subject_input.ledger_digest, config_digest=cfg_digest,
            triggered=True, trigger_reason="zero_budget_no_new_commitment",
            completion="budget-exhausted", reviews_performed=0, deliberations=0,
            drives=tuple(sorted(inst["drives"], key=lambda d: d.gap_id)), attributions=attributions,
            proposed_entries=unchanged_entries, proposed_revisions=tuple(zero_revs),
            competition_summary={"kind": "budget_incomplete", "winner_goal_ids": [],
                                 "tied_goal_ids": [], "partial_review_notes": [],
                                 "note": "零预算不做竞争承诺；仅保留既有待审与已失效完成依据标记"},
            method_assessment=(),
            analysis_candidates=tuple({"goal": cur[gid].goal.to_dict(), "considered": True} for gid in ordered_considered if gid in cur),
            unsupported_proposals=rejected_ext, pending_review_keys=pending_zero,
            metrics={"rule_checks": rule_checks, "candidates_generated": len(ordered_considered),
                     "reviews_performed": 0, "deliberations": 0,
                     "unconsidered_candidates": 0, "budget": 0,
                     "cumulative_reviews": len(done_prior), "criteria_evaluations": criteria_calls,
                     "review_progress_invalidated": review_progress_invalidated},
        )

    if review_budget is not None and review_budget < len(remaining):
        new_gids = remaining[:review_budget]
        progress_map = dict(done_prior)
        partial_notes = []
        for gid in new_gids:
            e = cur[gid]
            se = _eval_goal(e.goal, prior_entries.get(gid), gid=gid)
            progress_map[gid] = se["status"].value
            partial_notes.append({"goal_id": gid, "local_subjective_status": se["status"].value})
        new_progress = tuple(sorted(progress_map.items()))
        new_cache = tuple(_se_to_cache(gid, se_memo[gid]) for gid in sorted(ordered_considered) if gid in se_memo) if new_progress else ()
        pending = tuple(sorted(set(remaining[review_budget:])))
        unchanged_entries = tuple(sorted(prior_entries.values(), key=lambda e: e.goal_id))
        return DecisionPreview(
            subject_id=view.subject_id, view_fingerprint=view.fingerprint(), strategy_version=strategy.version,
            strategy_digest=strat_digest, preview_context=p_ctx, decision_origin=decision_origin,
            review_progress=new_progress, review_context_digest=(in_ctx_digest if new_progress else ""),
            review_cache=new_cache, unverified_feedback_candidates=text_candidates,
            subject_input_digest=subject_input.input_digest(), ledger_version_before=subject_input.ledger_version,
            ledger_digest_before=subject_input.ledger_digest, config_digest=cfg_digest,
            triggered=True, trigger_reason="budget_incomplete_no_commitment",
            completion="budget-exhausted", reviews_performed=len(new_gids), deliberations=len(new_gids),
            drives=tuple(sorted(inst["drives"], key=lambda d: d.gap_id)), attributions=attributions,
            proposed_entries=unchanged_entries, proposed_revisions=(),
            competition_summary={"kind": "budget_incomplete", "winner_goal_ids": [],
                                 "tied_goal_ids": [], "partial_review_notes": partial_notes,
                                 "note": "预算不足未完成竞争，不选择胜者也不记自愿不作为；已审进度与判据缓存按上下文绑定保存"},
            method_assessment=(),
            analysis_candidates=tuple({"goal": cur[gid].goal.to_dict(), "considered": True} for gid in ordered_considered if gid in cur),
            unsupported_proposals=rejected_ext, pending_review_keys=pending,
            metrics={"rule_checks": rule_checks, "candidates_generated": len(ordered_considered),
                     "reviews_performed": len(new_gids), "deliberations": len(new_gids),
                     "unconsidered_candidates": 0, "budget": review_budget,
                     "cumulative_reviews": len(progress_map), "criteria_evaluations": criteria_calls,
                     "review_progress_invalidated": review_progress_invalidated},
        )

    reviews_now = len(remaining)

    # 完整预算：依次处理反馈与生命周期（在原目标 ID 上更新或重开），再做竞争
    protected_ids = set()
    all_method_rows = []
    entries_with_mp = {}
    for gid in sorted(cur):
        e = cur[gid]
        mp_map = dict(e.method_progress)
        fb_for_goal = [fb for fb in formal_fbs if (fb.goal_id is None or fb.goal_id == gid) and
                       (fb.method_id is None or fb.kind not in ("method_rejected", "window_closed", "application_submitted", "approved_unpaid") or fb.method_id in e.goal.method_ids)]
        mp_changed = False
        for fb in fb_for_goal:
            if fb.method_id is not None and fb.kind in ("application_submitted", "approved_unpaid", "method_rejected", "window_closed"):
                new_st = {"application_submitted": "submitted", "approved_unpaid": "approved_unpaid",
                          "method_rejected": "rejected", "window_closed": "window_closed"}[fb.kind]
                if mp_map.get(fb.method_id) != new_st:
                    mp_map[fb.method_id] = new_st
                    mp_changed = True
        if mp_changed:
            _apply_entry_change(gid, replace(cur[gid], method_progress=tuple(sorted(mp_map.items()))),
                                "method", "method_feedback_progress_or_block", fb_for_goal[0].source_ref if fb_for_goal else None)

        # 方法可用性与主观自评刷新
        e2 = cur[gid]
        mp_map2 = dict(e2.method_progress)
        method_rows, viable_ids = _method_rows_for_entry(e2, view, methods_by_id, mp_map2, profile, time_capacity=time_capacity, method_bindings=method_bindings)
        all_method_rows.extend(method_rows)
        prior_e_loop = prior_entries.get(gid)
        se = _eval_goal(e2.goal, prior_e_loop or e2, gid=gid, allow_prior_cache=True)
        new_e = replace(e2, available_method_ids=viable_ids, subjective_satisfied=se["status"],
                        progress_status=se["progress_status"], interval_complete=se["interval_complete"],
                        satisfied_fact_time=(se.get("satisfied_fact_time") if e2.goal.goal_type == "achieve" else e2.satisfied_fact_time),
                        satisfied_learned_time=(se.get("satisfied_learned_time") if e2.goal.goal_type == "achieve" else e2.satisfied_learned_time),
                        satisfaction_ev_refs=(se.get("satisfaction_evidence_refs", ()) if (e2.goal.goal_type == "achieve" and e2.state != "closed") else e2.satisfaction_ev_refs))
        fb_ref_for_change = next((fb.source_ref for fb in fb_for_goal), None)

        # 主动改变主意（显式内在决定或干预，属于人物因果行动差异）
        mind_fb = next((fb for fb in fb_for_goal if fb.kind == "mind_changed" and (fb.goal_id is None or fb.goal_id == gid)), None)
        if mind_fb is not None and e2.state != "closed":
            target_state = mind_fb.value if mind_fb.value in ("suspended", "abandoned", "rejected") else "suspended"
            new_e_m = replace(new_e, state=target_state, end_reason=None,
                              reject_reason="mind_changed_explicit_reject" if target_state == "rejected" else None)
            _apply_entry_change(gid, new_e_m, "commitment", "active_mind_change", mind_fb.source_ref)
            protected_ids.add(gid)
            continue

        now = view.perceived_time
        # 仍在采纳且过截止收到合法迟到失败反馈 → 到期未达成（补救需模板规则）
        late_fb = next((fb for fb in fb_for_goal if fb.kind == "late_failure_notice"), None)
        if late_fb is not None and e2.state not in ("closed",) and e2.goal.deadline is not None and now is not None and now > e2.goal.deadline and se["status"] is not Status.TRUE:
            expired_entry = replace(new_e, state="closed", end_reason="expired_unfulfilled_at_deadline")
            _apply_entry_change(gid, expired_entry, "goal", "late_failure_preserve_expiry", late_fb.source_ref)
            _spawn_remedy_goal(cur, notes, prior_entries, e2, view, templates=templates)
            continue

        if e2.goal.goal_type == "achieve":
            # R14 核心原则：相同证据历史产生相同完成事实判断——只看当前证据四值与各事实时点窗口，不看审议批次
            cur_p_st = view.belief_status(e2.goal.axis, e2.goal.object_id, e2.goal.expected_value)
            corr_fb_src = next((fb.source_ref for fb in fb_for_goal if fb.kind == "correction_evidence"), fb_ref_for_change)
            if cur_p_st is Status.TRUE:
                if se["met_on_time"] is True:
                    ach_e = replace(new_e, state="closed", end_reason="self_satisfied",
                                    subjective_satisfied=Status.TRUE, progress_status=Status.TRUE,
                                    satisfied_fact_time=se["satisfied_fact_time"],
                                    satisfied_learned_time=se["satisfied_learned_time"],
                                    satisfaction_ev_refs=se["satisfaction_evidence_refs"])
                    _apply_entry_change(gid, ach_e, "goal", "self_satisfied_close_pursuit", fb_ref_for_change)
                elif se["met_on_time"] is False:
                    # 原完成依据已被证据历史推翻（或本就迟到满足）：按当前真实满足事实时点判迟到
                    keep_exp = e2.state == "closed" and e2.end_reason == "expired_unfulfilled_at_deadline"
                    keep_late = e2.state == "closed" and e2.end_reason == "satisfied_after_deadline_late"
                    end_r = ("expired_unfulfilled_at_deadline" if keep_exp else "satisfied_after_deadline_late")
                    sub_s = (se["status"] if not (keep_exp or keep_late) else Status.FALSE)
                    ach_late_e = replace(new_e, state="closed", end_reason=end_r,
                                         subjective_satisfied=Status.FALSE, progress_status=Status.TRUE,
                                         satisfied_fact_time=se["satisfied_fact_time"],
                                         satisfied_learned_time=se["satisfied_learned_time"],
                                         satisfaction_ev_refs=se["satisfaction_evidence_refs"])
                    _apply_entry_change(gid, ach_late_e, "goal",
                                        ("satisfied_after_deadline_late" if end_r == "satisfied_after_deadline_late" else "expired_unfulfilled_at_deadline"),
                                        fb_ref_for_change)
                else:
                    # 当前相信满足但事实时点未知：不冒充按时完成
                    unk_e = replace(new_e, state=(e2.state if e2.state != "candidate" else "considered"),
                                    end_reason=e2.end_reason if e2.state == "closed" else None,
                                    subjective_satisfied=se["status"], progress_status=se["progress_status"])
                    _apply_entry_change(gid, unk_e, "evidence", "satisfied_fact_time_unknown_refresh", fb_ref_for_change)
                continue

            # 当前不再相信达成：曾经达成、按时达成、目前满足三问分开；曾经满足时点从当前证据历史读出，不依赖中途审议
            is_completion_closed = e2.state == "closed" and e2.end_reason in (
                "self_satisfied", "satisfaction_basis_corrected", "satisfied_after_deadline_late",
                "satisfaction_basis_invalidated_pending_review")
            grp_l = next((bg for bg in view.beliefs if bg.axis == e2.goal.axis and bg.subject == e2.goal.object_id), None)
            hist_true_fts = sorted({ev.fact_time for ev in grp_l.evidence if ev.fact_time is not None and
                                    view.belief_status(e2.goal.axis, e2.goal.object_id, e2.goal.expected_value,
                                                       fact_time=ev.fact_time) is Status.TRUE}) if grp_l is not None else []
            ev_hist_ft = hist_true_fts[0] if hist_true_fts else None
            c_props = _goal_counter_props(e2.goal, view, fb_for_goal)
            prior_refs = set(e2.satisfaction_ev_refs)
            retracted_hit = any(prior_refs & set(rv.retracted_ev_ids) for rv in view.revisions)
            has_counter = bool(c_props or retracted_hit)

            # 已关闭完成条目无有效反证（且非待重审标记）保持不动；开放条目无反证且无历史满足证据走下方常规刷新
            if is_completion_closed and not has_counter and e2.end_reason != "satisfaction_basis_invalidated_pending_review":
                continue
            handle_hist_block = is_completion_closed or (
                e2.state in ("adopted", "suspended", "considered") and has_counter and ev_hist_ft is not None)
            if handle_hist_block:
                orig_ft = ev_hist_ft if ev_hist_ft is not None else e2.satisfied_fact_time
                orig_st = (view.belief_status(e2.goal.axis, e2.goal.object_id, e2.goal.expected_value, fact_time=orig_ft)
                           if orig_ft is not None else None)
                counter_at_orig = [ft for ft, _ in c_props if ft is None or orig_ft is None or ft <= orig_ft]
                later_loss_fts = [ft for ft, _ in c_props if ft is not None and orig_ft is not None and ft > orig_ft]
                basis_valid = (True if orig_ft is None else (orig_st is Status.TRUE)) and (not retracted_hit) and (not counter_at_orig)
                later_loss = bool(later_loss_fts) and cur_p_st is not Status.TRUE
                fb_src_used = fb_ref_for_change or (next((r for _, r in c_props), None))
                before_deadline = (e2.goal.deadline is None or now is None or now <= e2.goal.deadline)

                if basis_valid and later_loss:
                    # 曾经按时/曾经达成（fact_time 仍 True），后来状态被新事实转移：closed + 后来丧失 + 曾经达成时点
                    lost_e = replace(new_e, state="closed", end_reason="fulfillment_lost_after_satisfaction",
                                     subjective_satisfied=Status.FALSE, progress_status=Status.FALSE,
                                     satisfied_fact_time=orig_ft, satisfied_learned_time=e2.satisfied_learned_time,
                                     satisfaction_ev_refs=e2.satisfaction_ev_refs)
                    _apply_entry_change(gid, lost_e, "goal", "fulfillment_lost_after_satisfaction", fb_src_used)
                    continue
                if basis_valid and not later_loss and is_completion_closed:
                    continue  # 原完成依据有效且无后来丧失：保持原关闭
                if not basis_valid or e2.end_reason == "satisfaction_basis_invalidated_pending_review":
                    if before_deadline:
                        base_comm = e2.commitment or CommitmentRecord(
                            goal_id=gid, adopted_at=now, accepted_costs=("重开目标",),
                            next_review_time=e2.goal.deadline, priority_basis="reopened_on_correction",
                            reason_summary=({"code": "correction_reopen_before_deadline"},))
                        reopened = replace(new_e, state="adopted", end_reason=None, commitment=base_comm,
                                           satisfied_fact_time=None, satisfied_learned_time=None, satisfaction_ev_refs=())
                        _apply_entry_change(gid, reopened, "goal", "reopen_before_deadline_on_counterevidence", fb_src_used)
                        protected_ids.add(gid)
                        continue
                    corr_e = replace(new_e, state="closed", end_reason="satisfaction_basis_corrected",
                                     subjective_satisfied=se["status"], progress_status=se["progress_status"],
                                     satisfied_fact_time=(orig_ft if orig_ft is not None else e2.satisfied_fact_time),
                                     satisfied_learned_time=e2.satisfied_learned_time,
                                     satisfaction_ev_refs=e2.satisfaction_ev_refs)
                    _apply_entry_change(gid, corr_e, "goal", "satisfaction_basis_corrected", fb_src_used)
                    continue

            # 开放的 achieve 条目当前未满足：办法受阻按策略处理，否则普通刷新自评
            method_fb_rejected = any(fb.kind in ("method_rejected", "window_closed") and
                                     (fb.goal_id is None or fb.goal_id == gid) for fb in fb_for_goal)
            if method_fb_rejected and e2.goal.method_ids and not viable_ids and e2.state != "closed":
                unblocked_other = any(
                    mid not in mp_map2 or mp_map2.get(mid) not in ("rejected", "window_closed")
                    for mid in e2.goal.method_ids if mid not in viable_ids)
                if strategy.failure_policy == "cautious_pause" and not unblocked_other:
                    pause_e = replace(new_e, state="suspended" if e2.state == "adopted" else e2.state, commitment=e2.commitment)
                    _apply_entry_change(gid, pause_e, "commitment", "unique_method_blocked_policy_pause", fb_ref_for_change)
                    protected_ids.add(gid)
                    continue
                keep_e = replace(new_e, state=("adopted" if e2.state == "adopted" else e2.state))
                _apply_entry_change(gid, keep_e, "method", "method_blocked_goal_retained_policy", fb_ref_for_change)
                protected_ids.add(gid)
                continue

        else:
            # R17 通用达成关闭：maintain / avoid / inquire 判据 status 为 True 时正常关闭为 self_satisfied，停止追求
            if se["status"] is Status.TRUE and e2.state != "closed":
                closed_ok = replace(new_e, state="closed", end_reason="self_satisfied",
                                    subjective_satisfied=Status.TRUE, progress_status=se["progress_status"],
                                    interval_complete=se["interval_complete"])
                _apply_entry_change(gid, closed_ok, "goal", "self_satisfied_close_pursuit", fb_ref_for_change)
                continue
            # 非 achieve（maintain / avoid / inquire）保留原有反证重开与生命周期逻辑
            if e2.state == "closed" and e2.end_reason == "self_satisfied":
                c_props = _goal_counter_props(e2.goal, view, fb_for_goal)
                prior_refs = set(e2.satisfaction_ev_refs)
                retracted_hit = any(prior_refs & set(rv.retracted_ev_ids) for rv in view.revisions)
                if not c_props and not retracted_hit:
                    continue
                before_deadline = (e2.goal.deadline is None or now is None or now <= e2.goal.deadline)
                if before_deadline:
                    base_comm = e2.commitment or CommitmentRecord(
                        goal_id=gid, adopted_at=now, accepted_costs=("重开目标",),
                        next_review_time=e2.goal.deadline, priority_basis="reopened_on_correction",
                        reason_summary=({"code": "correction_reopen_before_deadline"},))
                    reopened = replace(new_e, state="adopted", end_reason=None, commitment=base_comm)
                    _apply_entry_change(gid, reopened, "goal", "reopen_before_deadline_on_counterevidence", fb_ref_for_change)
                    protected_ids.add(gid)
                else:
                    corr_e = replace(new_e, state="closed", end_reason="satisfaction_basis_corrected")
                    _apply_entry_change(gid, corr_e, "goal", "satisfaction_basis_corrected", fb_ref_for_change)
                continue

            method_fb_rejected = any(fb.kind in ("method_rejected", "window_closed") and
                                     (fb.goal_id is None or fb.goal_id == gid) for fb in fb_for_goal)
            if method_fb_rejected and e2.state != "closed" and e2.goal.method_ids and not viable_ids:
                unblocked_other = any(
                    mid not in mp_map2 or mp_map2.get(mid) not in ("rejected", "window_closed")
                    for mid in e2.goal.method_ids if mid not in viable_ids)
                if strategy.failure_policy == "cautious_pause" and not unblocked_other:
                    pause_e = replace(new_e, state="suspended" if e2.state == "adopted" else e2.state, commitment=e2.commitment)
                    _apply_entry_change(gid, pause_e, "commitment", "unique_method_blocked_policy_pause", fb_ref_for_change)
                    protected_ids.add(gid)
                    continue
                keep_e = replace(new_e, state=("adopted" if e2.state == "adopted" else e2.state))
                _apply_entry_change(gid, keep_e, "method", "method_blocked_goal_retained_policy", fb_ref_for_change)
                protected_ids.add(gid)
                continue

        if e2.state in ("rejected", "abandoned"):
            continue
        if e2.state == "adopted" and new_e.commitment is None:
            new_e = replace(new_e, commitment=e2.commitment)
        _apply_entry_change(gid, new_e, "evidence", "subjective_status_refresh", fb_ref_for_change)

    all_method_rows.sort(key=lambda r: (r["goal_id"], r["method_id"]))

    # 竞争与采纳：只对已考虑、未关闭、未明确拒绝且本人尚未自评满足的目标做本轮新采纳裁决
    pool_active = [cur[gid] for gid in sorted(cur)
                   if gid not in protected_ids and cur[gid].considered and
                   cur[gid].state in ("candidate", "considered", "suspended", "adopted")
                   and cur[gid].subjective_satisfied is not Status.TRUE]
    contenders = pool_active
    prior_adopted_set = set(prior_adopted_ids) - protected_ids
    mutex_pairs = []
    sequential_pairs = []
    csorted = sorted(contenders, key=lambda e: e.goal_id)
    for i in range(len(csorted)):
        for j in range(i + 1, len(csorted)):
            mk = _classify_achieve_pair_mutex(csorted[i].goal, csorted[j].goal, view)
            if mk == "simultaneous_mutex":
                mutex_pairs.append([csorted[i].goal_id, csorted[j].goal_id])
            elif mk == "sequential_feasible":
                sequential_pairs.append([csorted[i].goal_id, csorted[j].goal_id])
    comp_summary = {"kind": "no_candidate", "winner_goal_ids": [], "tied_goal_ids": [], "deferred_goal_ids": [],
                    "reasons": [], "mutual_exclusion_goal_pairs": [], "sequential_compatible_pairs": sequential_pairs}

    if contenders:
        contends = time_capacity is not None and len(contenders) > time_capacity
        need_contention = contends or bool(mutex_pairs)
        if not need_contention:
            new_winners = []
            winner_ids = []
            for e in contenders:
                if e.goal_id in prior_adopted_set:
                    if e.state != "adopted":
                        _apply_entry_change(e.goal_id, replace(e, state="adopted"), "commitment", "keep_prior_commitment")
                    winner_ids.append(e.goal_id)
                else:
                    basis = "coexist" if len(contenders) > 1 else "sole_candidate"
                    comm = _make_commitment(e, view, basis, (), [{"rule": basis, "goal_id": e.goal_id}], strategy, external_origin=(decision_origin == "external_intervention"))
                    _apply_entry_change(e.goal_id, replace(e, state="adopted", end_reason=None, commitment=comm),
                                        "commitment", "adopt_candidate_commitment")
                    new_winners.append(e.goal_id)
                    winner_ids.append(e.goal_id)
            comp_summary = {"kind": "coexist" if len(winner_ids) > 1 else "sole_candidate",
                            "winner_goal_ids": sorted(set(winner_ids)), "newly_adopted_goal_ids": sorted(new_winners),
                            "tied_goal_ids": [], "deferred_goal_ids": [], "mutual_exclusion_goal_pairs": [],
                            "sequential_compatible_pairs": sequential_pairs,
                            "reasons": [{"rule": "goals_compatible_or_capacity_sufficient",
                                         "time_capacity": time_capacity, "candidate_count": len(contenders)}]}
        else:
            # 时段争用或同刻单值互斥：都走竞争裁决而非并存；互斥对与非重叠先后顺序对分别记录
            def prio_key(e):
                # 维度 1：可及时办理办法中最早关闭窗口的紧迫度（数字越大越紧迫；无及时办法给低固定键）
                ends = []
                for mid in e.available_method_ids:
                    if mid in methods_by_id and methods_by_id[mid].window.end is not None and view.perceived_time is not None:
                        gap = max(0, int(round((methods_by_id[mid].window.end - view.perceived_time) * 1000)))
                        ends.append(gap)
                w_key = -min(ends) if ends else -(10 ** 9)
                # 维度 2：主体公开声明的个人优先顺序（priority_order 越靠前 -index 越大；空表全员并列 0）
                po = profile.priority_order
                idx = po.index(e.goal.priority_tag) if e.goal.priority_tag in po else len(po)
                return (w_key, -idx)

            by_key = {}
            for e in contenders:
                by_key.setdefault(prio_key(e), []).append(e)
            best_key = max(by_key.keys())
            top_group = sorted(by_key[best_key], key=lambda e: e.goal_id)
            win_keys_all = {prio_key(e)[0] for e in contenders}

            if len(top_group) == 1:
                chosen = top_group[0]
                basis = "irreversible_window" if len(win_keys_all) > 1 and prio_key(chosen)[0] == max(win_keys_all) and \
                    sum(1 for e in contenders if prio_key(e)[0] == best_key[0]) == 1 else "personal_priority_order"
                comm = _make_commitment(chosen, view, basis,
                                        tuple(sorted({f"defer:{o.goal.priority_tag}" for o in contenders if o.goal_id != chosen.goal_id})),
                                        [{"rule": basis, "winner_priority_tag": chosen.goal.priority_tag,
                                          "competing_priority_tags": sorted(o.goal.priority_tag for o in contenders if o.goal_id != chosen.goal_id),
                                          "window_gap_ticks": (-prio_key(chosen)[0]) if prio_key(chosen)[0] > -(10 ** 8) else None}],
                                        strategy, external_origin=(decision_origin == "external_intervention"))
                _apply_entry_change(chosen.goal_id, replace(chosen, state="adopted", end_reason=None, commitment=comm),
                                    "commitment", f"adopt_by_{basis}")
                # 非胜出者：暂缓而非放弃/拒绝，保留理由
                for e in contenders:
                    if e.goal_id != chosen.goal_id:
                        _apply_entry_change(e.goal_id, replace(e, state="suspended", commitment=e.commitment),
                                            "commitment", "slot_contention_deferred_keep_goal", None)
                comp_summary = {
                    "kind": "contention_choice", "winner_goal_ids": [chosen.goal_id], "newly_adopted_goal_ids": [chosen.goal_id] if chosen.goal_id not in prior_adopted_set else [],
                    "tied_goal_ids": [], "deferred_goal_ids": sorted(e.goal_id for e in contenders if e.goal_id != chosen.goal_id),
                    "mutual_exclusion_goal_pairs": [list(p) for p in mutex_pairs], "sequential_compatible_pairs": [list(p) for p in sequential_pairs],
                    "reasons": [{"rule": basis, "winner_priority_tag": chosen.goal.priority_tag,
                                 "priority_order": list(profile.priority_order),
                                 "accepted_tradeoff": f"当前时段优先 {chosen.goal.priority_tag}，其余候选保留而非放弃"}],
                }
            else:
                # 最高优先级组内部平手：先看有来源的平局惯性，否则未决不选首项
                prior_tied = [e for e in top_group if e.goal_id in prior_adopted_set]
                if strategy.inertia_on_tie and len(prior_tied) == 1:
                    chosen = prior_tied[0]
                    # 延续原承诺记录（保留原 adopted_at 与原承诺对象）
                    _apply_entry_change(chosen.goal_id, replace(chosen, state="adopted", commitment=chosen.commitment),
                                        "commitment", "inertia_keep_prior_commitment")
                    for e in contenders:
                        if e.goal_id != chosen.goal_id:
                            _apply_entry_change(e.goal_id, replace(e, state="suspended" if e.state == "adopted" else e.state, commitment=e.commitment),
                                                "commitment", "inertia_other_deferred")
                    comp_summary = {
                        "kind": "inertia_continue", "winner_goal_ids": [chosen.goal_id], "newly_adopted_goal_ids": [],
                        "tied_goal_ids": [], "deferred_goal_ids": sorted(e.goal_id for e in contenders if e.goal_id != chosen.goal_id),
                        "mutual_exclusion_goal_pairs": [list(p) for p in mutex_pairs], "sequential_compatible_pairs": [list(p) for p in sequential_pairs],
                        "reasons": [{"rule": "inertia_prior_commitment", "inertia_on_tie": True,
                                     "source_commitment_adopted_at": chosen.commitment.adopted_at if chosen.commitment else None}],
                    }
                else:
                    top_ids = {e.goal_id for e in top_group}
                    for e in contenders:
                        if e.goal_id in top_ids:
                            _apply_entry_change(e.goal_id, replace(e, state="considered", commitment=e.commitment if e.goal_id in prior_adopted_set else None),
                                                "competition", "tie_undecided_no_first_item")
                        else:
                            _apply_entry_change(e.goal_id, replace(e, state="considered"), "competition", "tie_other_not_chosen")
                    comp_summary = {
                        "kind": "undecided_tie", "winner_goal_ids": [], "newly_adopted_goal_ids": [],
                        "tied_goal_ids": sorted(top_ids), "deferred_goal_ids": sorted(g for g in {e.goal_id for e in contenders} - top_ids),
                        "mutual_exclusion_goal_pairs": [list(p) for p in mutex_pairs], "sequential_compatible_pairs": [list(p) for p in sequential_pairs],
                        "reasons": [{"rule": "no_decisive_basis_no_enumeration_pick", "inertia_on_tie": strategy.inertia_on_tie,
                                     "reason": "无优先先后且无适用旧承诺，保留未决不靠顺序选一个"}],
                    }

    # 目标预期结果互斥的额外记录（即使非时段争用也可识别，但不因互斥自动删除）
    final_entries = tuple(sorted(cur.values(), key=lambda e: e.goal_id))
    revs = []
    seq = 1
    for gid in sorted(notes):
        for prev_e, after_e, layer, code, fb_ref in notes[gid]:
            revs.append(RevisionRecord(
                from_ledger_version=subject_input.ledger_version, goal_id=gid,
                changed_layer=layer, reason_code=code, feedback_ref=fb_ref, origin=decision_origin,
                before=prev_e.to_dict() if prev_e is not None else {"state": "absent"},
                after=after_e.to_dict(), revision_seq=seq))
            seq += 1

    unconsidered_count = sum(1 for e in final_entries if e.state == "candidate" and not e.considered)
    analysis_candidates = tuple(
        {"goal": e.goal.to_dict(), "considered": e.considered, "state": e.state, "origin_kind": origin_kind.get(e.goal_id, "prior")}
        for e in final_entries)

    next_intent = None
    deferred_intent = None
    win_ids = list(comp_summary.get("winner_goal_ids", ()))
    if len(win_ids) == 1:
        we = next((e for e in final_entries if e.goal_id == win_ids[0] and e.state == "adopted"), None)
        if we is not None and we.available_method_ids:
            sched_now_set = {r["method_id"] for r in all_method_rows
                             if r.get("goal_id") == we.goal_id and r.get("schedulable_now")}
            cand_all = [methods_by_id[mid] for mid in we.available_method_ids if mid in methods_by_id]
            cand_sched = [m for m in cand_all if m.method_id in sched_now_set] if (time_capacity is None or time_capacity > 0) else []
            if cand_sched:
                chosen_m = sorted(cand_sched, key=lambda m: (m.window.end if m.window.end is not None else 10 ** 9, m.method_id))[0]
                row_for_c = next((r for r in all_method_rows if r["goal_id"] == we.goal_id and r["method_id"] == chosen_m.method_id), {})
                next_intent = {
                    "method_id": chosen_m.method_id, "action_type": chosen_m.action_type,
                    "window": chosen_m.window.to_dict(), "window_end": chosen_m.window.end,
                    "permission_authority": chosen_m.permission_authority, "for_goal_id": we.goal_id,
                    "is_proposal_only": True, "executed": False, "schedulable_now": True,
                    "action_key": row_for_c.get("action_key"),
                    "action": thaw_json(row_for_c["action"]) if row_for_c.get("action") is not None else None,
                }
            elif cand_all:
                later_m = sorted(cand_all, key=lambda m: (m.window.end if m.window.end is not None else 10 ** 9, m.method_id))[0]
                row_for_d = next((r for r in all_method_rows if r["goal_id"] == we.goal_id and r["method_id"] == later_m.method_id), {})
                deferred_intent = {
                    "method_id": later_m.method_id, "action_type": later_m.action_type,
                    "window": later_m.window.to_dict(), "window_end": later_m.window.end,
                    "permission_authority": later_m.permission_authority, "for_goal_id": we.goal_id,
                    "reason": "insufficient_time_capacity_now", "schedulable_now": False,
                    "is_future_intention_only": True, "is_proposal_only": True, "executed": False,
                    "action_key": row_for_d.get("action_key"),
                    "action": thaw_json(row_for_d["action"]) if row_for_d.get("action") is not None else None,
                }

    return DecisionPreview(
        subject_id=view.subject_id, view_fingerprint=view.fingerprint(), strategy_version=strategy.version,
        strategy_digest=strat_digest, preview_context=p_ctx, decision_origin=decision_origin,
        next_step_intention=next_intent, deferred_action_intention=deferred_intent,
        review_progress=(), review_context_digest=in_ctx_digest,
        review_cache=(), unverified_feedback_candidates=text_candidates,
        subject_input_digest=subject_input.input_digest(), ledger_version_before=subject_input.ledger_version,
        ledger_digest_before=subject_input.ledger_digest, config_digest=cfg_digest,
        triggered=True, trigger_reason="triggered_review", completion="complete",
        reviews_performed=reviews_now, deliberations=reviews_now,
        drives=tuple(sorted(inst["drives"], key=lambda d: d.gap_id)), attributions=attributions,
        proposed_entries=final_entries, proposed_revisions=tuple(revs),
        competition_summary=comp_summary, method_assessment=tuple(all_method_rows),
        analysis_candidates=analysis_candidates, unsupported_proposals=rejected_ext,
        pending_review_keys=(), metrics={
            "rule_checks": rule_checks, "candidates_generated": len(inst["goals"]) + len(accepted_ext) + len(inquiry_goals),
            "reviews_performed": reviews_now, "deliberations": reviews_now,
            "unconsidered_candidates": unconsidered_count, "budget": review_budget,
            "cumulative_reviews": len(ordered_considered),
            "review_progress_invalidated": review_progress_invalidated,
            "criteria_evaluations": criteria_calls,
        },
    )


def _make_commitment(e: GoalEntry, view, basis: str, costs, reasons, strategy: MotivationStrategy,
                     external_origin: bool | None = None) -> CommitmentRecord:
    next_rev = e.goal.deadline
    if next_rev is None and view.perceived_time is not None:
        next_rev = view.perceived_time + 1
    return CommitmentRecord(
        goal_id=e.goal_id, adopted_at=view.perceived_time, accepted_costs=tuple(costs),
        persist_conditions=(), suspend_conditions=(), abandon_conditions=(),
        next_review_time=next_rev, priority_basis=basis, reason_summary=tuple(reasons),
        origin=("external" if (strategy.external_intervention if external_origin is None else external_origin) else "spontaneous"),
    )




def _classify_achieve_pair_mutex(a: GoalSpec, b: GoalSpec, view) -> str | None:
    """区分同刻单值互斥（simultaneous_mutex）与可先后实现（sequential_feasible）；非排他轴不同取值不互斥。"""
    if a.goal_type != "achieve" or b.goal_type != "achieve":
        return None
    if a.object_id != b.object_id or a.axis != b.axis or a.expected_value == b.expected_value:
        return None
    if a.axis not in view.exclusive_axes:
        return None
    lo_a = a.window_start
    hi_a = a.window_end if a.window_end is not None else a.deadline
    lo_b = b.window_start
    hi_b = b.window_end if b.window_end is not None else b.deadline
    overlap = (hi_a is None or lo_b is None or hi_a >= lo_b) and (hi_b is None or lo_a is None or hi_b >= lo_a)
    return "simultaneous_mutex" if overlap else "sequential_feasible"


def _goal_counter_props(goal: GoalSpec, view, fb_for_goal) -> list:
    out = []
    for fb in fb_for_goal:
        if fb.kind != "correction_evidence":
            continue
        for ax, subj, val, neg, ft in _propositions_of_ref(view, fb.source_ref):
            if ax == goal.axis and subj == goal.object_id and (
                    (neg and val == goal.expected_value) or
                    (not neg and val != goal.expected_value and goal.axis in view.exclusive_axes)):
                out.append((ft, fb.source_ref))
    return out


def _propositions_of_ref(view, ref: str) -> list:
    """把可见引用（ev_id / obs_id / msg_id）解析为可见命题列表 `(axis, subject, value, negate, fact_time)`。"""
    out = []
    for b in view.beliefs:
        for e in b.evidence:
            if e.ev_id == ref:
                out.append((b.axis, b.subject, e.value, not e.support, e.fact_time))
    if out:
        return out
    for coll in (view.observations, view.messages):
        for item in coll:
            if (getattr(item, "obs_id", None) == ref) or (getattr(item, "msg_id", None) == ref):
                cdict = dict(item.content)
                for c in cdict.get("claims", ()) or ():
                    if len(c) >= 5:
                        out.append((c[0], c[1], c[2], bool(c[3]), c[4]))
                return out
    return out




def _spawn_remedy_goal(cur, notes, prior_entries, old_entry, view, templates=()):
    """仅在当前模板显式声明 `remedy_deadline_offset` 规则且目标有办法来源时派生补救目标；否则不凭空派生。"""
    old_g = old_entry.goal
    tpl = next((t for t in templates if old_g.template_id and t.template_id == old_g.template_id and t.version == old_g.template_version), None)
    if tpl is None:
        tpl = next((t for t in sorted(templates, key=lambda x: (x.template_id, x.version))
                    if t.axis == old_g.axis and t.goal_type == old_g.goal_type), None)
    if tpl is None or tpl.remedy_deadline_offset is None or tpl.remedy_deadline_offset <= 0:
        return
    method_ids = tuple(old_g.method_ids) or tuple(tpl.method_ids)
    if not method_ids:
        return
    now = view.perceived_time
    if now is None:
        return
    new_deadline = now + tpl.remedy_deadline_offset
    remedy_goal = GoalSpec(
        subject_id=old_g.subject_id, goal_type="achieve", object_id=old_g.object_id,
        axis=old_g.axis, expected_value=old_g.expected_value, deadline=new_deadline,
        source_tags=old_g.source_tags, sources=old_g.sources,
        template_id=old_g.template_id, template_version=old_g.template_version,
        wording=f"补救：{old_g.object_id} 的 {old_g.axis} 重新达标", priority_tag=old_g.priority_tag,
        method_ids=method_ids, remedy_of_goal_id=old_g.goal_id,
    )
    if remedy_goal.goal_id not in cur:
        cur[remedy_goal.goal_id] = GoalEntry(
            goal=remedy_goal, state="candidate", considered=False, entry_version=1,
            subjective_satisfied=Status.UNKNOWN, progress_status=Status.UNKNOWN, commitment=None)
        notes.setdefault(remedy_goal.goal_id, []).append((
            None, cur[remedy_goal.goal_id], "goal", "spawn_remedy_after_deadline", None))
