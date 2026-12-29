"""四视角分离：客观、主观、实际考虑、社会认知各自只读自己的允许依据，互不替代。"""
from __future__ import annotations

from dataclasses import dataclass

from simulation import Status
from simulation.cognition.view import SubjectView

from .errors import PerspectiveError
from .records import OpportunityRecord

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


@dataclass(frozen=True)
class SubjectiveRule:
    """显式主观/社会判断规则：当主体或观察者视图支持全部信念条件时给出 outcome_status。

    条件格式为 (axis, entity_id, value)，读取 `SubjectView.belief(axis, entity_id, value).status`。
    条件未全部成立时：存在 Both 冲突返回 Both，否则返回 Unknown（不编造否定证据）。
    """

    rule_id: str
    version: int
    action_type: str
    conditions: tuple
    outcome_status: Status

    def __post_init__(self):
        if not isinstance(self.rule_id, str) or not self.rule_id or not isinstance(self.action_type, str) or not self.action_type:
            raise PerspectiveError("SubjectiveRule.rule_id 与 action_type 必须非空")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise PerspectiveError("SubjectiveRule.version 必须是正整数")
        conds = []
        for item in self.conditions:
            if len(item) != 3 or not all(isinstance(x, str) and x for x in item):
                raise PerspectiveError(f"SubjectiveRule 条件必须是 (axis, entity_id, value) 非空字符串三元组：{item!r}")
            conds.append(tuple(item))
        object.__setattr__(self, "conditions", tuple(conds))
        object.__setattr__(self, "outcome_status", _status(self.outcome_status))

    def evaluate(self, view: SubjectView) -> Status:
        statuses = [view.belief(axis, entity_id, value).status for axis, entity_id, value in self.conditions]
        if all(st is Status.TRUE for st in statuses):
            return self.outcome_status
        if Status.BOTH in statuses:
            return Status.BOTH
        return Status.UNKNOWN

    def public_dict(self) -> dict:
        return {"rule_id": self.rule_id, "version": self.version, "action_type": self.action_type,
                "conditions": [list(c) for c in self.conditions], "outcome_status": self.outcome_status.value}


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
        if not isinstance(self.negated, bool):
            raise PerspectiveError("ConsiderationRecord.negated 必须是布尔值")


@dataclass(frozen=True)
class PerspectiveResult:
    """单视角结果；perspective 标明视角，source 与 view_fingerprint 标明依据来源。"""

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

    def __post_init__(self):
        if self.perspective not in PERSPECTIVES:
            raise PerspectiveError(f"未知视角：{self.perspective!r}")
        object.__setattr__(self, "status", _status(self.status))
        object.__setattr__(self, "conditions", tuple(self.conditions))

    def to_dict(self) -> dict:
        return {
            "perspective": self.perspective, "subject": self.subject, "observer": self.observer,
            "status": self.status.value, "detail_code": self.detail_code, "source": self.source,
            "source_version": self.source_version, "premise_verdict": self.premise_verdict,
            "quantifier": self.quantifier, "completion": self.completion, "window_open": self.window_open,
            "conditions": list(self.conditions), "view_fingerprint": self.view_fingerprint,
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
    candidates = [r for r in rules if r.action_type == action.action_type]
    if rule_filter is not None:
        candidates = [r for r in candidates if rule_filter(r)]
    candidates.sort(key=lambda r: (-r.version, r.rule_id))
    if not candidates:
        source = "subject-view:no-matching-rule" if perspective == "subjective" else f"{source_prefix}:no-matching-rule"
        return PerspectiveResult(perspective=perspective, subject=(view.subject_id if perspective == "subjective" else action.actor),
                                 observer=(None if perspective == "subjective" else view.subject_id),
                                 status=Status.UNKNOWN, detail_code="no-subjective-rule", source=source,
                                 source_version=view.local_version, premise_verdict="unresolved",
                                 view_fingerprint=view.fingerprint(), view_local_version=view.local_version)
    rule = candidates[0]
    st = rule.evaluate(view)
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
        rule_id=rule.rule_id, rule_version=rule.version)


def subjective_perspective(view: SubjectView, action, rules=()) -> PerspectiveResult:
    """主观机会：只读该主体自己的 SubjectView、已知主观规则；未知保留 UNKNOWN。"""
    if not isinstance(view, SubjectView):
        raise PerspectiveError("subjective_perspective 只接受 SubjectView")
    return _rule_result_for_view(view, action, rules, perspective="subjective", source_prefix="subject-view")


def social_perspective(observer_view: SubjectView, actor_subject: str, action, rules=()) -> PerspectiveResult:
    """社会认知：只读指定观察者 observer_view 自己的视图与规则，绝不回退当事人或全知视图。"""
    if not isinstance(observer_view, SubjectView):
        raise PerspectiveError("social_perspective 只接受观察者的 SubjectView")
    target = action if action.actor == actor_subject else type(action)(
        actor_subject, action.action_type, action.params, action.stage, action.window)
    return _rule_result_for_view(observer_view, target, rules, perspective="social",
                                 source_prefix=f"observer-view:{observer_view.subject_id}")


def considered_perspective(records, action, *, subject=None, version=None) -> PerspectiveResult:
    """实际考虑：有明确考虑记录才报 recorded；明确否认记录才报 explicitly_denied；否则 unrecorded。"""
    who = subject or action.actor
    matched = []
    for r in records:
        if not isinstance(r, ConsiderationRecord):
            raise PerspectiveError("consideration_records 元素必须是 ConsiderationRecord")
        if r.subject != who or r.action.key() != action.key():
            continue
        if version is not None and r.version != version:
            continue
        matched.append(r)
    positive = [r for r in matched if not r.negated]
    if positive:
        r = positive[0]
        return PerspectiveResult(perspective="considered", subject=who, observer=None, status=Status.TRUE,
                                 detail_code="recorded", source=r.source, source_version=r.version,
                                 premise_verdict=None)
    negative = [r for r in matched if r.negated]
    if negative:
        r = negative[0]
        return PerspectiveResult(perspective="considered", subject=who, observer=None, status=Status.FALSE,
                                 detail_code="explicitly_denied", source=r.source, source_version=r.version,
                                 premise_verdict=None)
    return PerspectiveResult(perspective="considered", subject=who, observer=None, status=Status.UNKNOWN,
                             detail_code="unrecorded", source="no-consideration-record", source_version=version,
                             premise_verdict=None)


def objective_perspective(record: OpportunityRecord) -> PerspectiveResult:
    """客观机会：映射 OpportunityRecord 的 PR03 前提判定与量化/完成度，不读取主体信念。"""
    st = _VERDICT_TO_STATUS[record.premise_verdict]
    return PerspectiveResult(
        perspective="objective", subject=record.action.actor, observer=None, status=st,
        detail_code=record.quantifier, source=f"objective:{record.source}",
        source_version=record.rule_versions[0][1] if record.rule_versions else None,
        premise_verdict=record.premise_verdict, quantifier=record.quantifier,
        completion=record.completion, window_open=record.window_open,
        conditions=tuple(c.name for c in record.conditions))


def four_perspectives(*, objective_record, subject_view, observer_view, action, rules=(),
                      social_rules=None, consideration_records=(), version=None) -> PerspectiveBundle:
    return PerspectiveBundle(
        objective=objective_perspective(objective_record),
        subjective=subjective_perspective(subject_view, action, rules),
        considered=considered_perspective(consideration_records, action, version=version),
        social=social_perspective(observer_view, action.actor, action, social_rules if social_rules is not None else rules))


def perspective_integrity_error(p: PerspectiveResult) -> str | None:
    """校验视角来源自洽；返回出错字段名（如 source / detail_code），合法返回 None。"""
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
            return None if (p.status is Status.FALSE and p.source != "no-consideration-record") else "source"
        if p.detail_code == "recorded":
            return None if (p.status is Status.TRUE and p.source != "no-consideration-record") else "source"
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
