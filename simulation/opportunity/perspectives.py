"""四视角分离：客观、主观、实际考虑、社会认知各自只读自己的允许依据，互不替代。"""
from __future__ import annotations

from dataclasses import dataclass, replace

from simulation import Status
from simulation.cognition.view import SubjectView

from .errors import PerspectiveError
from .records import OpportunityRecord, _freeze_json, thaw_json

PERSPECTIVES = ("objective", "subjective", "considered", "social")

_VERDICT_TO_STATUS = {
    "valid": Status.TRUE, "rejected": Status.FALSE,
    "unresolved": Status.UNKNOWN, "conflict": Status.BOTH, None: Status.UNKNOWN,
}
_STATUS_TO_VERDICT = {
    Status.TRUE: "valid", Status.FALSE: "rejected",
    Status.UNKNOWN: "unresolved", Status.BOTH: "conflict",
}


def _status(value) -> Status:
    return value if isinstance(value, Status) else Status(value)


def _resolve_token(token, view: SubjectView, action):
    if token == "$actor":
        return action.actor if action is not None else None
    if token == "$self":
        return view.subject_id
    if isinstance(token, str) and token.startswith("$param:"):
        return action.param(token[len("$param:"):]) if action is not None else None
    return token


@dataclass(frozen=True)
class SubjectiveRule:
    """显式主观/社会判断规则：当主体或观察者视图支持全部信念条件时给出 outcome_status。

    - 条件格式 `(axis, entity_id, value)`；entity_id 支持占位符 `$actor`（目标行动主体）、
      `$self`（视图所属主体）、`$param:<参数名>`（动作参数值），避免把某人的证据套到另一人头上。
    - `match_params`：可选 `((参数名, 参数值), ...)`，仅当动作对应参数相等时本规则适用；不同对象或回应者用各自规则区分。
    - `subject_scoped=True` 时，所有条件 entity_id 必须是上述 `$` 占位符，禁止硬编码某个具体人物 ID。
    """

    rule_id: str
    version: int
    action_type: str
    conditions: tuple
    outcome_status: Status
    match_params: tuple = ()
    subject_scoped: bool = False

    def __post_init__(self):
        if not isinstance(self.rule_id, str) or not self.rule_id or not isinstance(self.action_type, str) or not self.action_type:
            raise PerspectiveError("SubjectiveRule.rule_id 与 action_type 必须非空")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise PerspectiveError("SubjectiveRule.version 必须是正整数")
        if not isinstance(self.subject_scoped, bool):
            raise PerspectiveError("SubjectiveRule.subject_scoped 必须是布尔值")
        conds = []
        for item in self.conditions:
            if len(item) != 3 or not all(isinstance(x, str) and x for x in item):
                raise PerspectiveError(f"SubjectiveRule 条件必须是 (axis, entity_id, value) 非空字符串三元组：{item!r}")
            if self.subject_scoped and not item[1].startswith("$"):
                raise PerspectiveError(f"subject_scoped 规则的条件主体必须用 $actor/$param 占位符，得到 {item!r}")
            conds.append(tuple(item))
        object.__setattr__(self, "conditions", tuple(conds))
        mp = []
        for name, value in self.match_params:
            if not isinstance(name, str) or not name:
                raise PerspectiveError("match_params 参数名必须非空")
            mp.append((name, _freeze_json(value)))
        object.__setattr__(self, "match_params", tuple(mp))
        object.__setattr__(self, "outcome_status", _status(self.outcome_status))

    def matches_action(self, action) -> bool:
        if action.action_type != self.action_type:
            return False
        params = action.params_dict()
        for name, value in self.match_params:
            if name not in params or params[name] != thaw_json(value):
                return False
        return True

    def evaluate(self, view: SubjectView, action=None) -> Status:
        statuses = []
        for axis, entity_tok, value_tok in self.conditions:
            entity_id = _resolve_token(entity_tok, view, action)
            value = _resolve_token(value_tok, view, action) if value_tok.startswith("$") else value_tok
            if entity_id is None or value is None:
                statuses.append(Status.UNKNOWN)
            else:
                statuses.append(view.belief(axis, entity_id, value).status)
        if all(st is Status.TRUE for st in statuses):
            return self.outcome_status
        if Status.BOTH in statuses:
            return Status.BOTH
        return Status.UNKNOWN

    def public_dict(self) -> dict:
        return {"rule_id": self.rule_id, "version": self.version, "action_type": self.action_type,
                "conditions": [list(c) for c in self.conditions], "outcome_status": self.outcome_status.value,
                "match_params": [[n, thaw_json(v)] for n, v in self.match_params],
                "subject_scoped": self.subject_scoped}


@dataclass(frozen=True)
class ConsiderationRecord:
    """调用方提供的受版本约束只读考虑记录；negated=True 才表示明确否认考虑过。"""

    subject: str
    action: object
    time: float | int
    source: str
    version: object
    negated: bool = False

    def __post_init__(self):
        if not self.subject or not self.source:
            raise PerspectiveError("ConsiderationRecord.subject 与 source 必须非空")
        if isinstance(self.time, bool) or not isinstance(self.time, (int, float)):
            raise PerspectiveError("ConsiderationRecord.time 必须是数字")
        if not isinstance(self.negated, bool):
            raise PerspectiveError("ConsiderationRecord.negated 必须是布尔值")


@dataclass(frozen=True)
class PerspectiveResult:
    """单视角结果；perspective 标明视角，source/sources 与 view_fingerprint 标明依据来源与动作绑定。"""

    perspective: str
    subject: str
    observer: str | None
    status: Status
    detail_code: str
    source: str
    source_version: object = None
    premise_verdict: str | None = None
    quantifier: str | None = None
    completion: str | None = None
    window_open: bool | None = None
    conditions: tuple = ()
    view_fingerprint: str | None = None
    view_local_version: int | None = None
    rule_id: str | None = None
    rule_version: int | None = None
    action_key: str = ""
    sources: tuple = ()

    def __post_init__(self):
        if self.perspective not in PERSPECTIVES:
            raise PerspectiveError(f"未知视角：{self.perspective!r}")
        object.__setattr__(self, "status", _status(self.status))
        object.__setattr__(self, "conditions", _freeze_json(tuple(self.conditions)))
        object.__setattr__(self, "sources", tuple(sorted(set(self.sources))))

    def to_dict(self) -> dict:
        return {
            "perspective": self.perspective, "subject": self.subject, "observer": self.observer,
            "status": self.status.value, "detail_code": self.detail_code, "source": self.source,
            "sources": list(self.sources), "action_key": self.action_key,
            "source_version": self.source_version, "premise_verdict": self.premise_verdict,
            "quantifier": self.quantifier, "completion": self.completion, "window_open": self.window_open,
            "conditions": thaw_json(self.conditions), "view_fingerprint": self.view_fingerprint,
            "view_local_version": self.view_local_version, "rule_id": self.rule_id, "rule_version": self.rule_version,
        }


@dataclass(frozen=True)
class PerspectiveBundle:
    objective: PerspectiveResult
    subjective: PerspectiveResult
    considered: PerspectiveResult
    social: PerspectiveResult

    def to_dict(self) -> dict:
        return {"objective": self.objective.to_dict(), "subjective": self.subjective.to_dict(),
                "considered": self.considered.to_dict(), "social": self.social.to_dict()}


def _rule_result_for_view(view: SubjectView, action, rules, *, perspective, source_prefix, rule_filter=None) -> PerspectiveResult:
    candidates = [r for r in rules if r.matches_action(action)]
    if rule_filter is not None:
        candidates = [r for r in candidates if rule_filter(r)]
    candidates.sort(key=lambda r: (-r.version, r.rule_id))
    if not candidates:
        source = "subject-view:no-matching-rule" if perspective == "subjective" else f"{source_prefix}:no-matching-rule"
        return PerspectiveResult(perspective=perspective, subject=(view.subject_id if perspective == "subjective" else action.actor),
                                 observer=(None if perspective == "subjective" else view.subject_id),
                                 status=Status.UNKNOWN, detail_code="no-subjective-rule", source=source,
                                 source_version=view.local_version, premise_verdict="unresolved",
                                 view_fingerprint=view.fingerprint(), view_local_version=view.local_version,
                                 action_key=action.key())
    rule = candidates[0]
    st = rule.evaluate(view, action)
    if perspective == "subjective":
        source = f"subject-view:subjective-rule:{rule.rule_id}"
        subject_id, observer_id = view.subject_id, None
    else:
        source = f"{source_prefix}:{rule.rule_id}"
        subject_id, observer_id = action.actor, view.subject_id
    return PerspectiveResult(
        perspective=perspective, subject=subject_id, observer=observer_id, status=st,
        detail_code="subjective-rule" if st is not Status.UNKNOWN else "subjective-unknown",
        source=source, source_version=view.local_version, premise_verdict=_STATUS_TO_VERDICT[st],
        conditions=tuple(f"{a}:{e}={v}" for a, e, v in rule.conditions),
        view_fingerprint=view.fingerprint(), view_local_version=view.local_version,
        rule_id=rule.rule_id, rule_version=rule.version, action_key=action.key())


def subjective_perspective(view: SubjectView, action, rules=()) -> PerspectiveResult:
    """主观机会：只读该主体自己的 SubjectView、已知主观规则；未知保留 UNKNOWN。"""
    if not isinstance(view, SubjectView):
        raise PerspectiveError("subjective_perspective 只接受 SubjectView")
    if view.subject_id != action.actor:
        raise PerspectiveError(f"主观视图主体 {view.subject_id!r} 与动作主体 {action.actor!r} 不一致")
    return _rule_result_for_view(view, action, rules, perspective="subjective", source_prefix="subject-view")


def social_perspective(observer_view: SubjectView, actor_subject: str, action, rules=()) -> PerspectiveResult:
    """社会认知：只读指定观察者 observer_view 自己的视图与规则，绝不回退当事人或全知视图。"""
    if not isinstance(observer_view, SubjectView):
        raise PerspectiveError("social_perspective 只接受观察者的 SubjectView")
    if not actor_subject or actor_subject != action.actor:
        if not isinstance(actor_subject, str) or not actor_subject:
            raise PerspectiveError("actor_subject 必须是非空字符串")
        target = replace(action, actor=actor_subject)
    else:
        target = action
    if target.actor != actor_subject:
        raise PerspectiveError("社会认知目标主体绑定不一致")
    return _rule_result_for_view(observer_view, target, rules, perspective="social",
                                 source_prefix=f"observer-view:{observer_view.subject_id}")


def considered_perspective(records, action, *, subject=None, version=None, as_of=None) -> PerspectiveResult:
    """实际考虑：只取 `time <= as_of` 的当前版本记录（as_of 缺省取动作窗口终点），按最新有效时点判定。

    - 无记录：`unrecorded`（Unknown）；只有明确否认记录：`explicitly_denied`（False）。
    - 同一有效时点同时存在正、反记录：保留 `Status.BOTH` 与 `detail_code="conflicted"` 及双方全部来源（`sources`）。
    - `version` 给定则只认该版本；`version=None` 且记录版本均为整数时，先按最大版本对齐（显式版本修正）。
    """
    who = subject or action.actor
    cutoff = action.window.end if as_of is None else as_of
    matched = []
    for r in records:
        if not isinstance(r, ConsiderationRecord):
            raise PerspectiveError("consideration_records 元素必须是 ConsiderationRecord")
        if r.subject != who or r.action.key() != action.key():
            continue
        if version is not None and r.version != version:
            continue
        if r.time > cutoff:
            continue
        matched.append(r)
    if version is None and matched and all(isinstance(r.version, int) and not isinstance(r.version, bool) for r in matched):
        max_ver = max(r.version for r in matched)
        matched = [r for r in matched if r.version == max_ver]
    if not matched:
        return PerspectiveResult(perspective="considered", subject=who, observer=None, status=Status.UNKNOWN,
                                 detail_code="unrecorded", source="no-consideration-record", source_version=version,
                                 premise_verdict=None, action_key=action.key(), sources=())
    t_max = max(r.time for r in matched)
    bucket = [r for r in matched if r.time == t_max]
    positive = [r for r in bucket if not r.negated]
    negative = [r for r in bucket if r.negated]
    all_sources = tuple(sorted({r.source for r in bucket}))
    if positive and negative:
        return PerspectiveResult(perspective="considered", subject=who, observer=None, status=Status.BOTH,
                                 detail_code="conflicted", source="consideration-conflict", source_version=version,
                                 premise_verdict=None, action_key=action.key(), sources=all_sources)
    if positive:
        sources = tuple(sorted({r.source for r in positive}))
        return PerspectiveResult(perspective="considered", subject=who, observer=None, status=Status.TRUE,
                                 detail_code="recorded", source=positive[0].source, source_version=positive[0].version,
                                 premise_verdict=None, action_key=action.key(), sources=sources)
    sources = tuple(sorted({r.source for r in negative}))
    return PerspectiveResult(perspective="considered", subject=who, observer=None, status=Status.FALSE,
                             detail_code="explicitly_denied", source=negative[0].source, source_version=negative[0].version,
                             premise_verdict=None, action_key=action.key(), sources=sources)


def objective_perspective(record: OpportunityRecord) -> PerspectiveResult:
    """客观机会：status 映射 PR03 前提真值（不等于『现在能做』，能否执行须另看 quantifier/window_open）。"""
    st = _VERDICT_TO_STATUS[record.premise_verdict]
    return PerspectiveResult(
        perspective="objective", subject=record.action.actor, observer=None, status=st,
        detail_code=record.quantifier, source=f"objective:{record.source}",
        source_version=record.rule_versions[0][1] if record.rule_versions else None,
        premise_verdict=record.premise_verdict, quantifier=record.quantifier,
        completion=record.completion, window_open=record.window_open,
        conditions=tuple(c.name for c in record.conditions), action_key=record.action.key())


def four_perspectives(*, objective_record, subject_view, observer_view, action, rules=(),
                      social_rules=None, consideration_records=(), version=None, as_of=None) -> PerspectiveBundle:
    if objective_record.action.key() != action.key():
        raise PerspectiveError(
            f"四视角必须对应同一次行动：客观记录 action={objective_record.action.key()} 与传入 action={action.key()} 不一致")
    if subject_view.subject_id != action.actor:
        raise PerspectiveError(f"四视角当事人视图 {subject_view.subject_id!r} 与行动主体 {action.actor!r} 不一致")
    return PerspectiveBundle(
        objective=objective_perspective(objective_record),
        subjective=subjective_perspective(subject_view, action, rules),
        considered=considered_perspective(consideration_records, action, version=version, as_of=as_of),
        social=social_perspective(observer_view, action.actor, action, social_rules if social_rules is not None else rules))


def perspective_integrity_error(p: PerspectiveResult) -> str | None:
    """校验视角来源自洽；返回出错字段名（如 source / detail_code / sources），合法返回 None。"""
    if p.perspective == "subjective":
        if not p.source.startswith("subject-view"):
            return "source"
        if not p.view_fingerprint:
            return "view_fingerprint"
    elif p.perspective == "social":
        if p.observer is None:
            return "observer"
        if not p.source.startswith("observer-view"):
            return "source"
        if not p.view_fingerprint:
            return "view_fingerprint"
    elif p.perspective == "objective":
        if not p.source.startswith("objective"):
            return "source"
    elif p.perspective == "considered":
        if p.detail_code == "unrecorded":
            return None if (p.status is Status.UNKNOWN and p.source == "no-consideration-record") else "source"
        if p.detail_code == "explicitly_denied":
            return None if (p.status is Status.FALSE and p.sources and p.source != "no-consideration-record") else "source"
        if p.detail_code == "recorded":
            return None if (p.status is Status.TRUE and p.sources and p.source != "no-consideration-record") else "source"
        if p.detail_code == "conflicted":
            if p.status is Status.BOTH and len(p.sources) >= 2 and p.source != "no-consideration-record":
                return None
            return "status" if p.status is not Status.BOTH else "sources"
        return "detail_code"
    else:
        return "perspective"
    return None


def perspective_is_current(p: PerspectiveResult, current_view: SubjectView) -> bool:
    """带角色视图绑定的主观/社会视角结果有效性核对。"""
    if p.view_fingerprint is None:
        return True
    if current_view is None:
        return False
    return current_view.fingerprint() == p.view_fingerprint and current_view.local_version == p.view_local_version
