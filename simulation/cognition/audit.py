"""认知来源与泄漏审计（后台专用模块，绝不暴露给主体视图）。

审计器可以读取客观世界（PR03 `EffectiveWorld`）与引擎后台账本，用来对照「客观事实 / 主体
信念 / 来源链路」，并检查 `SubjectView` 的结构与内容来源是否符合隔离约束。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass

from simulation import Status
from simulation.execution.effective import EffectiveWorld
from simulation.runtime.runtime import Runtime

from .engine import CognitionEngine
from .memory import Mind
from .view import _FORBIDDEN_JSON_KEYS, SubjectView


@dataclass(frozen=True)
class PropositionComparison:
    """同一命题在客观世界与某主体信念里的独立结论。"""

    axis: str
    subject: str
    value: str
    objective_status: Status
    subject_belief_status: Status


@dataclass(frozen=True)
class ExistenceComparison:
    """客观存在性与主体存在信念对照：区分客观明确不存在（False）与存在未知（Unknown）。"""

    entity_id: str
    objective_existence: Status
    subject_existence_belief: Status
    objective_detail: str


@dataclass(frozen=True)
class BeliefTrace:
    """一条信念证据的完整后台溯源：观察源、传播源、信念更新依据分开列出。"""

    ev_seq: int
    axis: str
    subject: str
    value: str
    support: bool
    active: bool
    retracted_by: int | None
    fact_time: float | int | None
    learned_time: float | int | None
    observation_seq: int
    observation_id: str
    observation_type: str
    source_kind: str
    propagation_ref: str | None
    source_event_id: str | None
    visible_origin: str
    actual_origin: str
    update_mode: str
    rule_id: str
    rule_version: int


@dataclass(frozen=True)
class LeakAuditResult:
    ok: bool
    findings: tuple[str, ...]


class CognitionAuditor:
    """后台审计器（只允许持有引擎或运行实例的后台代码创建）。"""

    def __init__(self, engine: CognitionEngine):
        if not isinstance(engine, CognitionEngine):
            raise TypeError("CognitionAuditor 必须绑定 CognitionEngine")
        self._engine = engine

    def compare(self, subject_id: str, axis: str, subject: str, value: str, *,
                fact_time=None) -> PropositionComparison:
        rt = self._engine._runtime
        eff = EffectiveWorld(rt).effective(axis, subject)
        if eff.base_status is Status.BOTH and eff.source != "event":
            obj = Status.BOTH
        elif eff.value is not None:
            obj = Status.TRUE if eff.value == value else Status.FALSE
        else:
            obj = Status.UNKNOWN
        belief = self._engine.view_for(subject_id).belief_status(
            axis, subject, value, fact_time=fact_time)
        return PropositionComparison(axis, subject, value, obj, belief)

    def compare_existence(self, subject_id: str, entity_id: str) -> ExistenceComparison:
        eff_world = EffectiveWorld(self._engine._runtime)
        st, _ev, detail = eff_world.existence_of(entity_id)
        belief = self._engine.view_for(subject_id).belief_status(
            "exists", entity_id, "true")
        return ExistenceComparison(entity_id, st, belief, detail)

    def trace_belief(self, subject_id: str, axis: str, subject: str, value: str,
                     *, include_retracted: bool = True) -> tuple[BeliefTrace, ...]:
        mind = self._engine._minds.get(subject_id)
        if mind is None:
            return ()
        obs_by_seq = {o.seq: o for o in mind.observations}
        out = []
        for ev in mind.evidence_for(axis, subject):
            if ev.value != value:
                continue
            if not include_retracted and ev.retracted_by is not None:
                continue
            obs = obs_by_seq[ev.source_obs_seq]
            out.append(BeliefTrace(
                ev_seq=ev.seq, axis=ev.axis, subject=ev.subject, value=ev.value,
                support=ev.support, active=ev.retracted_by is None,
                retracted_by=ev.retracted_by, fact_time=ev.fact_time,
                learned_time=ev.learned_time, observation_seq=obs.seq,
                observation_id=obs.observation_id, observation_type=obs.observation_type,
                source_kind=obs.source_kind, propagation_ref=obs.propagation_ref,
                source_event_id=obs.source_event_id, visible_origin=obs.visible_origin,
                actual_origin=obs.actual_origin, update_mode=ev.update_mode,
                rule_id=ev.rule_id, rule_version=ev.rule_version))
        return tuple(out)

    def audit_view(self, view: SubjectView, expected_subject: str | None = None) -> LeakAuditResult:
        """检查主体视图的结构隔离与内容来源边界。"""
        findings: list[str] = []
        if not isinstance(view, SubjectView):
            return LeakAuditResult(False, ("对象不是 SubjectView",))
        if expected_subject is not None and view.subject_id != expected_subject:
            findings.append(f"视图主体 {view.subject_id} 与期望 {expected_subject} 不符")

        forbidden_types = (Runtime, Mind, CognitionEngine, EffectiveWorld)

        def walk(obj, path: str):
            if callable(obj) and not isinstance(obj, type):
                findings.append(f"{path} 含可调用对象")
                return
            if isinstance(obj, forbidden_types):
                findings.append(f"{path} 含后台类型 {type(obj).__name__}")
                return
            if isinstance(obj, (dict, list, set, bytearray)):
                findings.append(f"{path} 含可变容器 {type(obj).__name__}")
            if is_dataclass(obj) and not isinstance(obj, type):
                params = getattr(type(obj), "__dataclass_params__", None)
                if params is not None and not params.frozen:
                    findings.append(f"{path} 的 dataclass 非 frozen")
                for f in fields(obj):
                    walk(getattr(obj, f.name), f"{path}.{f.name}")
            elif isinstance(obj, tuple) or isinstance(obj, frozenset):
                for i, item in enumerate(obj):
                    walk(item, f"{path}[{i}]")
            elif not isinstance(obj, (str, int, float, bool, type(None), Status, Mapping)):
                if not hasattr(obj, "_data"):
                    findings.append(f"{path} 含未预期的对象 {type(obj).__name__}")

        walk(view, "view")

        doc = view.to_dict()
        found_keys: set[str] = set()

        def walk_doc(d):
            if isinstance(d, dict):
                for k, v in d.items():
                    if k in _FORBIDDEN_JSON_KEYS:
                        found_keys.add(k)
                    walk_doc(v)
            elif isinstance(d, list):
                for v in d:
                    walk_doc(v)
        walk_doc(doc)
        if found_keys:
            findings.append(f"视图 JSON 出现禁止字段：{sorted(found_keys)}")

        # 视图观察序号集合必须与后台该主体自己的观察序号一一对应（不多不少）
        backend_obs = self._engine.observations_of(view.subject_id)
        expected_ids = tuple(f"obs-{o.seq}" for o in backend_obs)
        actual_ids = tuple(o.obs_id for o in view.observations)
        if actual_ids != expected_ids:
            findings.append("视图观察序列与主体后台观察账本不一致")

        return LeakAuditResult(not findings, tuple(findings))


__all__ = ["CognitionAuditor", "PropositionComparison", "ExistenceComparison",
           "BeliefTrace", "LeakAuditResult"]
