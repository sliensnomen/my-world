"""主体动力与目标承诺的不可变数据模型：档案、模板、驱力、归因、目标、承诺与策略。

生产代码只认参数化字段与占位符，不包含任何特定人物、村名、机构或剧情常量。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType

from simulation import Status

from .errors import MotivationError
from .util import digest, freeze_json, thaw_json

SOURCE_TAGS = (
    "drive",                   # 驱力
    "value_identity",          # 价值与身份
    "role_institution",        # 职位与制度
    "relation_commitment",     # 关系与承诺
    "belief_attribution",      # 信念与归因
    "resource_opportunity",    # 资源与机会
    "social_influence",        # 社会影响
)
GOAL_TYPES = ("achieve", "maintain", "avoid", "inquire")
GOAL_STATES = ("candidate", "considered", "adopted", "suspended", "rejected", "abandoned", "closed")
ATTRIB_MODALITIES = ("unknown", "suspected", "believed")


def _nonempty(value, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise MotivationError(f"{label} 必须是非空字符串，得到 {value!r}")
    return value


def _version(value, label: str = "version") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise MotivationError(f"{label} 必须是正整数，得到 {value!r}")
    return value


def _num_or_none(value, label: str):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MotivationError(f"{label} 必须是有限数字或 None，得到 {value!r}")
    return value


def _source_tags(values, label: str = "source_tags") -> tuple:
    out = tuple(sorted(set(values)))
    for tag in out:
        if tag not in SOURCE_TAGS:
            raise MotivationError(f"{label} 含未知来源标签 {tag!r}，可选 {SOURCE_TAGS}")
    return out


def _str_tuple(values, label: str) -> tuple:
    out = tuple(sorted(set(values)))
    for v in out:
        _nonempty(v, label)
    return out


@dataclass(frozen=True)
class Responsibility:
    """主体长期承担的责任（来自职位、关系或承诺），不等于本轮已采纳的具体目标。"""

    tag: str
    label: str
    object_id: str
    deadline: float | int | None = None
    source_tag: str = "role_institution"
    source_ref: str = ""

    def __post_init__(self):
        for name in ("tag", "label", "object_id"):
            _nonempty(getattr(self, name), f"Responsibility.{name}")
        _num_or_none(self.deadline, "Responsibility.deadline")
        _source_tags((self.source_tag,), "Responsibility.source_tag")
        if not isinstance(self.source_ref, str):
            raise MotivationError("Responsibility.source_ref 必须是字符串")

    def to_dict(self) -> dict:
        return {"tag": self.tag, "label": self.label, "object_id": self.object_id,
                "deadline": self.deadline, "source_tag": self.source_tag, "source_ref": self.source_ref}


@dataclass(frozen=True)
class SubjectProfile:
    """主体档案：角色、关系、长期责任、价值底线、风险偏好与个人明示的优先关系及版本。

    `priority_order` 是主体本人公开声明给决策策略的内部优先标签顺序（可空，表示未给出先后）。
    档案不预填本轮要追求的具体目标；具体目标只能由可见触发经模板实例化产生。
    """

    subject_id: str
    roles: tuple
    social_positions: tuple = ()
    relations: tuple = ()
    responsibilities: tuple = ()
    bottom_lines: tuple = ()
    risk_preference: str = "neutral"
    priority_order: tuple = ()
    known_institutions: tuple = ()
    known_object_ids: tuple = ()
    sources: tuple = ()
    version: int = 1

    def __post_init__(self):
        _nonempty(self.subject_id, "SubjectProfile.subject_id")
        _version(self.version, "SubjectProfile.version")
        object.__setattr__(self, "roles", _str_tuple(self.roles, "roles"))
        object.__setattr__(self, "social_positions", _str_tuple(self.social_positions, "social_positions"))
        rels = []
        for item in self.relations:
            if len(item) != 2:
                raise MotivationError(f"relations 项必须是 (关系, 对象) 二元组：{item!r}")
            rels.append((_nonempty(item[0], "relation kind"), _nonempty(item[1], "relation object")))
        object.__setattr__(self, "relations", tuple(sorted(set(rels))))
        resp = tuple(self.responsibilities)
        for r in resp:
            if not isinstance(r, Responsibility):
                raise MotivationError("responsibilities 元素必须是 Responsibility")
        object.__setattr__(self, "responsibilities", tuple(sorted(resp, key=lambda r: (r.tag, r.object_id))))
        object.__setattr__(self, "bottom_lines", _str_tuple(self.bottom_lines, "bottom_lines"))
        _nonempty(self.risk_preference, "risk_preference")
        # priority_order 保留主体声明顺序（这是优先关系本身，不是列表遍历随机选），但校验标签唯一非空
        po = tuple(self.priority_order)
        for tag in po:
            _nonempty(tag, "priority_order 项")
        if len(set(po)) != len(po):
            raise MotivationError("priority_order 中优先标签不得重复")
        object.__setattr__(self, "priority_order", po)
        object.__setattr__(self, "known_institutions", _str_tuple(self.known_institutions, "known_institutions"))
        object.__setattr__(self, "known_object_ids", _str_tuple(self.known_object_ids, "known_object_ids"))
        srcs = []
        for item in self.sources:
            tag, ref = item[0], item[1]
            _source_tags((tag,), "SubjectProfile.sources tag")
            _nonempty(ref, "SubjectProfile.sources ref")
            srcs.append((tag, ref))
        object.__setattr__(self, "sources", tuple(sorted(set(srcs))))

    def responsibility(self, tag: str) -> Responsibility | None:
        return next((r for r in self.responsibilities if r.tag == tag), None)

    def to_dict(self) -> dict:
        return {
            "subject_id": self.subject_id, "roles": list(self.roles),
            "social_positions": list(self.social_positions),
            "relations": [[k, v] for k, v in self.relations],
            "responsibilities": [r.to_dict() for r in self.responsibilities],
            "bottom_lines": list(self.bottom_lines), "risk_preference": self.risk_preference,
            "priority_order": list(self.priority_order),
            "known_institutions": list(self.known_institutions),
            "known_object_ids": list(self.known_object_ids),
            "sources": [[t, r] for t, r in self.sources], "version": self.version,
        }


@dataclass(frozen=True)
class MethodInfo:
    """主体已知办法的公开信息：窗口、时长与审批权限归属（申请资格与批准权分离）。"""

    method_id: str
    action_type: str
    window: object  # PR07 Window
    duration: float | int = 1
    permission_authority: str = "self"  # self 或他人/机构标识（如审批者角色 id）
    label: str = ""
    controller: str | None = None
    required_role: str | None = None
    stage: str = "current"
    params: tuple = ()

    def __post_init__(self):
        _nonempty(self.method_id, "MethodInfo.method_id")
        _nonempty(self.action_type, "MethodInfo.action_type")
        _nonempty(self.permission_authority, "MethodInfo.permission_authority")
        from simulation.opportunity import Window
        if not isinstance(self.window, Window):
            raise MotivationError("MethodInfo.window 必须是 PR07 Window")
        if self.duration <= 0:
            raise MotivationError("MethodInfo.duration 必须为正数")
        if self.required_role is not None:
            _nonempty(self.required_role, "MethodInfo.required_role")
        _nonempty(self.stage, "MethodInfo.stage")
        ps = []
        for kv in self.params:
            if len(kv) != 2:
                raise MotivationError(f"MethodInfo.params 项必须是 (参数名, 值)：{kv!r}")
            ps.append((_nonempty(kv[0], "param name"), kv[1]))
        keys = [k for k, _ in ps]
        if len(set(keys)) != len(keys):
            raise MotivationError("MethodInfo.params 参数名不得重复")
        object.__setattr__(self, "params", tuple(sorted(ps, key=lambda x: x[0])))

    def to_dict(self) -> dict:
        return {"method_id": self.method_id, "action_type": self.action_type,
                "window": self.window.to_dict(), "duration": self.duration,
                "permission_authority": self.permission_authority, "label": self.label or self.action_type,
                "controller": self.controller, "required_role": self.required_role,
                "stage": self.stage, "params": [[k, v] for k, v in self.params]}


@dataclass(frozen=True)
class GoalTemplate:
    """可编辑的小型目标模板：适用触发（只读主体可见信念）、所需责任背景、期望状态与重审触发。

    `trigger_beliefs` 每项为 `(axis, subject_ref, value)`，其中 `subject_ref` 支持：
      - `$responsibility_object`：引用 `required_responsibility_tag` 对应责任的对象；
      - `$self`：主体本人；
      - 其他非 `$` 字符串：字面指称。
    模板期望 `axis`/`expected_value` 与 `priority_tag` 均由声明给出。
    """

    template_id: str
    version: int
    goal_type: str
    axis: str
    expected_value: str
    priority_tag: str
    source_tag: str
    trigger_beliefs: tuple = ()
    required_responsibility_tag: str | None = None
    deadline_from: str = "responsibility"  # responsibility 或 explicit 或 none
    explicit_deadline: float | int | None = None
    window_end: float | int | None = None
    reconsider_beliefs: tuple = ()
    method_ids: tuple = ()
    source_refs: tuple = ()
    intensity: str = "medium"
    fear_of_loss: str = "目标所指保障缺失风险"
    object_override: str | None = None
    remedy_deadline_offset: float | int | None = None

    def __post_init__(self):
        _nonempty(self.template_id, "GoalTemplate.template_id")
        _num_or_none(self.remedy_deadline_offset, "remedy_deadline_offset")
        if self.remedy_deadline_offset is not None and self.remedy_deadline_offset <= 0:
            raise MotivationError("remedy_deadline_offset 为正数或 None（只有显式声明才允许派生补救目标）")
        _version(self.version, "GoalTemplate.version")
        if self.goal_type not in GOAL_TYPES:
            raise MotivationError(f"未知目标类型 {self.goal_type!r}，可选 {GOAL_TYPES}")
        _nonempty(self.axis, "GoalTemplate.axis")
        _nonempty(self.expected_value, "GoalTemplate.expected_value")
        _nonempty(self.priority_tag, "GoalTemplate.priority_tag")
        _source_tags((self.source_tag,), "GoalTemplate.source_tag")
        if self.deadline_from not in ("responsibility", "explicit", "none"):
            raise MotivationError("deadline_from 只能是 responsibility/explicit/none")
        _num_or_none(self.explicit_deadline, "explicit_deadline")
        _num_or_none(self.window_end, "window_end")
        for label, seq in (("trigger_beliefs", self.trigger_beliefs), ("reconsider_beliefs", self.reconsider_beliefs)):
            cleaned = []
            for item in seq:
                if len(item) != 3:
                    raise MotivationError(f"{label} 项必须是 (axis, subject_ref, value) 三元组：{item!r}")
                cleaned.append(tuple(_nonempty(x, f"{label} 字段") for x in item))
            object.__setattr__(self, label, tuple(cleaned))
        object.__setattr__(self, "method_ids", tuple(self.method_ids))
        for mid in self.method_ids:
            _nonempty(mid, "method_ids 项")
        object.__setattr__(self, "source_refs", _str_tuple(self.source_refs, "source_refs"))
        if self.intensity not in ("high", "medium", "low"):
            raise MotivationError("GoalTemplate.intensity 必须是 high/medium/low")
        _nonempty(self.fear_of_loss, "GoalTemplate.fear_of_loss")
        if self.object_override is not None:
            _nonempty(self.object_override, "object_override")
        if self.required_responsibility_tag is not None:
            _nonempty(self.required_responsibility_tag, "required_responsibility_tag")

    def public_dict(self) -> dict:
        return {
            "template_id": self.template_id, "version": self.version, "goal_type": self.goal_type,
            "axis": self.axis, "expected_value": self.expected_value, "priority_tag": self.priority_tag,
            "source_tag": self.source_tag, "trigger_beliefs": [list(x) for x in self.trigger_beliefs],
            "required_responsibility_tag": self.required_responsibility_tag,
            "deadline_from": self.deadline_from, "explicit_deadline": self.explicit_deadline,
            "window_end": self.window_end, "reconsider_beliefs": [list(x) for x in self.reconsider_beliefs],
            "method_ids": list(self.method_ids), "source_refs": list(self.source_refs),
            "intensity": self.intensity, "fear_of_loss": self.fear_of_loss,
            "object_override": self.object_override,
            "remedy_deadline_offset": self.remedy_deadline_offset,
        }


@dataclass(frozen=True)
class DriveGap:
    """驱力/利益缺口：哪项需要有缺口、谁受益、害怕失去什么、时限、强度与去重后的触发来源。"""

    subject_id: str
    need_axis: str
    beneficiary: str
    needed_state: str
    deadline: float | int | None
    intensity: str
    fear_of_loss: str
    source_tags: tuple
    evidence_refs: tuple
    origin_groups: tuple
    independence_status: str = "unknown"

    def __post_init__(self):
        for name in ("subject_id", "need_axis", "beneficiary", "needed_state", "fear_of_loss"):
            _nonempty(getattr(self, name), f"DriveGap.{name}")
        if self.intensity not in ("high", "medium", "low"):
            raise MotivationError("intensity 必须是 high/medium/low 离散标签")
        _num_or_none(self.deadline, "DriveGap.deadline")
        object.__setattr__(self, "source_tags", _source_tags(self.source_tags))
        object.__setattr__(self, "evidence_refs", _str_tuple(self.evidence_refs, "evidence_refs"))
        object.__setattr__(self, "origin_groups", _str_tuple(self.origin_groups, "origin_groups"))
        if self.independence_status not in ("same-origin", "distinct-origins", "unknown"):
            raise MotivationError(f"非法来源独立性标记：{self.independence_status!r}")

    @property
    def gap_id(self) -> str:
        return digest(["drive", self.subject_id, self.need_axis, self.beneficiary,
                       self.needed_state, self.deadline])

    def to_dict(self) -> dict:
        return {
            "gap_id": self.gap_id, "subject_id": self.subject_id, "need_axis": self.need_axis,
            "beneficiary": self.beneficiary, "needed_state": self.needed_state, "deadline": self.deadline,
            "intensity": self.intensity, "fear_of_loss": self.fear_of_loss,
            "source_tags": list(self.source_tags), "evidence_refs": list(self.evidence_refs),
            "origin_groups": list(self.origin_groups), "independence_status": self.independence_status,
        }


@dataclass(frozen=True)
class AttributionHypothesis:
    """主观归因假设：模态区分 unknown/suspected/believed，永不充当客观事实。"""

    subject_id: str
    effect_axis: str
    effect_object: str
    fact_time: float | int | None
    cause_value: str
    modality: str
    evidence_refs: tuple = ()
    counter_refs: tuple = ()
    support_group_count: int = 0
    confidence_label: str = "low"
    rival_ids: tuple = ()
    reconsider_after: float | int | None = None
    source_tags: tuple = ()

    def __post_init__(self):
        for name in ("subject_id", "effect_axis", "effect_object", "cause_value"):
            _nonempty(getattr(self, name), f"AttributionHypothesis.{name}")
        if self.modality not in ATTRIB_MODALITIES:
            raise MotivationError(f"非法归因模态 {self.modality!r}，可选 {ATTRIB_MODALITIES}")
        if self.confidence_label not in ("low", "medium", "high"):
            raise MotivationError("confidence_label 必须是 low/medium/high")
        if isinstance(self.support_group_count, bool) or not isinstance(self.support_group_count, int) or self.support_group_count < 0:
            raise MotivationError("support_group_count 必须是非负整数")
        _num_or_none(self.fact_time, "fact_time")
        _num_or_none(self.reconsider_after, "reconsider_after")
        object.__setattr__(self, "evidence_refs", _str_tuple(self.evidence_refs, "evidence_refs"))
        object.__setattr__(self, "counter_refs", _str_tuple(self.counter_refs, "counter_refs"))
        object.__setattr__(self, "rival_ids", _str_tuple(self.rival_ids, "rival_ids"))
        object.__setattr__(self, "source_tags", _source_tags(self.source_tags or ("belief_attribution",)))

    @property
    def attrib_id(self) -> str:
        return digest(["attrib", self.subject_id, self.effect_axis, self.effect_object,
                       self.fact_time, self.cause_value])

    def to_dict(self) -> dict:
        return {
            "attrib_id": self.attrib_id, "subject_id": self.subject_id,
            "effect_axis": self.effect_axis, "effect_object": self.effect_object,
            "fact_time": self.fact_time, "cause_value": self.cause_value,
            "modality": self.modality, "evidence_refs": list(self.evidence_refs),
            "counter_refs": list(self.counter_refs),
            "support_group_count": self.support_group_count,
            "confidence_label": self.confidence_label, "rival_ids": list(self.rival_ids),
            "reconsider_after": self.reconsider_after, "source_tags": list(self.source_tags),
        }


@dataclass(frozen=True)
class GoalSpec:
    """可验收候选目标；`wording` 只是显示措辞，不参与目标身份，不同日期/批次/对象不合并。"""

    subject_id: str
    goal_type: str
    object_id: str
    axis: str
    expected_value: str
    deadline: float | int | None = None
    window_start: float | int | None = None
    window_end: float | int | None = None
    source_tags: tuple = ()
    sources: tuple = ()
    template_id: str = ""
    template_version: int = 1
    wording: str = ""
    priority_tag: str = ""
    method_ids: tuple = ()
    remedy_of_goal_id: str | None = None

    def __post_init__(self):
        if self.remedy_of_goal_id is not None:
            _nonempty(self.remedy_of_goal_id, "remedy_of_goal_id")
        for name in ("subject_id", "object_id", "axis", "expected_value"):
            _nonempty(getattr(self, name), f"GoalSpec.{name}")
        if self.goal_type not in GOAL_TYPES:
            raise MotivationError(f"非法目标类型 {self.goal_type!r}")
        for name in ("deadline", "window_start", "window_end"):
            _num_or_none(getattr(self, name), name)
        object.__setattr__(self, "source_tags", _source_tags(self.source_tags or ("drive",)))
        object.__setattr__(self, "sources", _str_tuple(self.sources, "sources"))
        if not isinstance(self.template_version, int) or isinstance(self.template_version, bool) or self.template_version < 1:
            raise MotivationError("template_version 必须是正整数")
        if not isinstance(self.wording, str) or not isinstance(self.priority_tag, str):
            raise MotivationError("wording 与 priority_tag 必须是字符串")
        object.__setattr__(self, "method_ids", tuple(self.method_ids))

    def identity_tuple(self) -> tuple:
        return (self.subject_id, self.goal_type, self.object_id, self.axis, self.expected_value,
                self.deadline, self.window_start, self.window_end)

    @property
    def goal_id(self) -> str:
        return digest(["goal", *self.identity_tuple()])

    def criterion_dict(self) -> dict:
        return {
            "goal_type": self.goal_type, "axis": self.axis, "object_id": self.object_id,
            "expected_value": self.expected_value, "deadline": self.deadline,
            "window_start": self.window_start, "window_end": self.window_end,
        }

    def to_dict(self) -> dict:
        return {
            "goal_id": self.goal_id, "subject_id": self.subject_id, "goal_type": self.goal_type,
            "object_id": self.object_id, "axis": self.axis, "expected_value": self.expected_value,
            "deadline": self.deadline, "window_start": self.window_start, "window_end": self.window_end,
            "criterion": self.criterion_dict(), "source_tags": list(self.source_tags),
            "sources": list(self.sources), "template_id": self.template_id,
            "template_version": self.template_version, "wording": self.wording,
            "priority_tag": self.priority_tag, "method_ids": list(self.method_ids),
            "remedy_of_goal_id": self.remedy_of_goal_id,
        }


@dataclass(frozen=True)
class CommitmentRecord:
    """内在承诺：采纳时点、愿承担代价、坚持/暂停/放弃条件、下一重审点与依据。"""

    goal_id: str
    adopted_at: float | int | None
    accepted_costs: tuple = ()
    persist_conditions: tuple = ()
    suspend_conditions: tuple = ()
    abandon_conditions: tuple = ()
    next_review_time: float | int | None = None
    priority_basis: str = ""
    reason_summary: tuple = ()
    origin: str = "spontaneous"  # spontaneous（自发）或 external（作者/外部干预）

    def __post_init__(self):
        _nonempty(self.goal_id, "CommitmentRecord.goal_id")
        _num_or_none(self.adopted_at, "adopted_at")
        _num_or_none(self.next_review_time, "next_review_time")
        if self.origin not in ("spontaneous", "external"):
            raise MotivationError("CommitmentRecord.origin 只能是 spontaneous 或 external")
        object.__setattr__(self, "accepted_costs", _str_tuple(self.accepted_costs, "accepted_costs"))
        object.__setattr__(self, "persist_conditions", freeze_json(tuple(self.persist_conditions)))
        object.__setattr__(self, "suspend_conditions", freeze_json(tuple(self.suspend_conditions)))
        object.__setattr__(self, "abandon_conditions", freeze_json(tuple(self.abandon_conditions)))
        if not self.priority_basis:
            raise MotivationError("CommitmentRecord.priority_basis 不得为空")
        object.__setattr__(self, "reason_summary", tuple(freeze_json(x) for x in self.reason_summary))

    def to_dict(self) -> dict:
        return {
            "goal_id": self.goal_id, "adopted_at": self.adopted_at,
            "accepted_costs": list(self.accepted_costs),
            "persist_conditions": thaw_json(self.persist_conditions),
            "suspend_conditions": thaw_json(self.suspend_conditions),
            "abandon_conditions": thaw_json(self.abandon_conditions),
            "next_review_time": self.next_review_time, "priority_basis": self.priority_basis,
            "reason_summary": thaw_json(self.reason_summary), "origin": self.origin,
        }


@dataclass(frozen=True)
class GoalEntry:
    """目标账本中的单目标状态记录：把生命周期、意愿、自评满足与进度分开。"""

    goal: GoalSpec
    state: str
    considered: bool
    entry_version: int
    subjective_satisfied: Status
    interval_complete: bool = True
    progress_status: Status = Status.UNKNOWN
    end_reason: str | None = None
    commitment: CommitmentRecord | None = None
    available_method_ids: tuple = ()
    method_progress: tuple = ()
    reject_reason: str | None = None
    satisfied_fact_time: float | int | None = None
    satisfied_learned_time: float | int | None = None
    satisfaction_ev_refs: tuple = ()

    def __post_init__(self):
        _num_or_none(self.satisfied_fact_time, "satisfied_fact_time")
        _num_or_none(self.satisfied_learned_time, "satisfied_learned_time")
        object.__setattr__(self, "satisfaction_ev_refs", _str_tuple(self.satisfaction_ev_refs, "satisfaction_ev_refs"))
        if not isinstance(self.goal, GoalSpec):
            raise MotivationError("GoalEntry.goal 必须是 GoalSpec")
        if self.state not in GOAL_STATES:
            raise MotivationError(f"非法目标状态 {self.state!r}，可选 {GOAL_STATES}")
        if not isinstance(self.considered, bool):
            raise MotivationError("considered 必须是布尔值")
        if self.state == "candidate" and self.considered:
            raise MotivationError("state=candidate 表示尚未进入考虑，considered 必须为 False")
        if self.state in ("considered", "adopted") and not self.considered:
            raise MotivationError(f"state={self.state} 必须已经考虑")
        if isinstance(self.entry_version, bool) or not isinstance(self.entry_version, int) or self.entry_version < 1:
            raise MotivationError("entry_version 必须是正整数")
        object.__setattr__(self, "subjective_satisfied", Status(self.subjective_satisfied))
        object.__setattr__(self, "progress_status", Status(self.progress_status))
        object.__setattr__(self, "available_method_ids", tuple(sorted(set(self.available_method_ids))))
        mp = tuple(sorted((str(k), str(v)) for k, v in (self.method_progress.items() if isinstance(self.method_progress, dict) else self.method_progress)))
        object.__setattr__(self, "method_progress", mp)
        if self.state == "closed" and not self.end_reason:
            raise MotivationError("state=closed 必须填写 end_reason")

    @property
    def goal_id(self) -> str:
        return self.goal.goal_id

    @property
    def pursuing(self) -> bool:
        """人物当前是否仍在追求此目标（意愿维度，与自评/客观满足分开）。"""
        return self.state == "adopted"

    def to_dict(self) -> dict:
        return {
            "goal": self.goal.to_dict(), "state": self.state, "considered": self.considered,
            "entry_version": self.entry_version, "pursuing": self.pursuing,
            "subjective_satisfied": self.subjective_satisfied.value,
            "interval_complete": self.interval_complete, "progress_status": self.progress_status.value,
            "end_reason": self.end_reason, "reject_reason": self.reject_reason,
            "commitment": self.commitment.to_dict() if self.commitment is not None else None,
            "available_method_ids": list(self.available_method_ids),
            "method_progress": [[k, v] for k, v in self.method_progress],
            "satisfied_fact_time": self.satisfied_fact_time, "satisfied_learned_time": self.satisfied_learned_time,
            "satisfaction_ev_refs": list(self.satisfaction_ev_refs),
        }


@dataclass(frozen=True)
class RevisionRecord:
    """修订记录：追加保存前后状态、反馈出处与变化层，永不覆盖原记录。"""

    from_ledger_version: int
    goal_id: str
    changed_layer: str
    reason_code: str
    feedback_ref: str | None
    before: tuple
    after: tuple
    revision_seq: int
    origin: str = ""

    def __post_init__(self):
        if self.origin not in ("", "spontaneous", "external_intervention"):
            raise MotivationError(f"非法 RevisionRecord.origin：{self.origin!r}")
        for name in ("changed_layer", "reason_code"):
            _nonempty(getattr(self, name), name)
        if isinstance(self.revision_seq, bool) or not isinstance(self.revision_seq, int) or self.revision_seq < 1:
            raise MotivationError("revision_seq 必须是正整数")
        object.__setattr__(self, "before", _freeze_json_copy(self.before))
        object.__setattr__(self, "after", _freeze_json_copy(self.after))

    @property
    def revision_id(self) -> str:
        return digest(["revision", self.from_ledger_version, self.revision_seq, self.goal_id,
                       self.changed_layer, self.reason_code, thaw_json(self.before), thaw_json(self.after)])

    def to_dict(self) -> dict:
        return {
            "revision_id": self.revision_id, "from_ledger_version": self.from_ledger_version,
            "revision_seq": self.revision_seq, "goal_id": self.goal_id,
            "changed_layer": self.changed_layer, "reason_code": self.reason_code,
            "feedback_ref": self.feedback_ref, "before": thaw_json(self.before),
            "after": thaw_json(self.after), "origin": self.origin,
        }


def _freeze_json_copy(value):
    return freeze_json(thaw_json(value))


@dataclass(frozen=True)
class MotivationStrategy:
    """带版本的显式主体策略：优先规则层级、平局惯性与受挫处理偏好，不宣称普遍心理规律。"""

    strategy_id: str = "priority-strategy"
    version: int = 1
    failure_policy: str = "keep_goal"  # keep_goal（目标保留改找办法）或 cautious_pause（唯一可见手段受阻时暂缓）
    inertia_on_tie: bool = True
    attention_limit: int | None = None  # 每轮最多进入实际考虑的候选数（None 为不限）；与竞争胜出分开
    external_intervention: bool = False  # 若显式标 True，本次新采纳标 origin="external"，不计入自发采纳

    def __post_init__(self):
        _nonempty(self.strategy_id, "MotivationStrategy.strategy_id")
        _version(self.version, "MotivationStrategy.version")
        if self.failure_policy not in ("keep_goal", "cautious_pause"):
            raise MotivationError("failure_policy 只能是 keep_goal 或 cautious_pause")
        if not isinstance(self.inertia_on_tie, bool) or not isinstance(self.external_intervention, bool):
            raise MotivationError("inertia_on_tie 与 external_intervention 必须是布尔值")
        if self.attention_limit is not None and (
                isinstance(self.attention_limit, bool) or not isinstance(self.attention_limit, int) or self.attention_limit < 0):
            raise MotivationError("attention_limit 必须是非负整数或 None")

    def public_dict(self) -> dict:
        return {
            "strategy_id": self.strategy_id, "version": self.version,
            "failure_policy": self.failure_policy, "inertia_on_tie": self.inertia_on_tie,
            "attention_limit": self.attention_limit,
        }
