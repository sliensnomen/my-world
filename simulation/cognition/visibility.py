"""声明式可见性规则与观察字段提取（默认不可见，显式授权才可见）。

规则只声明：作用于哪类事件、接收者如何选择、需要满足什么位置条件、允许看见哪些字段、
哪些可见字段能转成信念主张、采用哪种信念更新模式、规则版本与优先级。
"""
from __future__ import annotations

from dataclasses import dataclass

from .belief import UPDATE_MODES, BeliefClaim

RECEIVER_MODES = ("roles", "at_location", "audience")
RULE_OBS_TYPES = ("participant", "witness", "notification", "public_notice")


@dataclass(frozen=True)
class VisibilityRule:
    """一条声明式可见性规则。规则本身不含任何具体世界的人物或物品 ID 硬编码。"""

    rule_id: str
    event_type: str
    observation_type: str
    receiver_mode: str
    version: int = 1
    match_roles: tuple[str, ...] = ()
    watchers: tuple[str, ...] = ()
    audience: tuple[str, ...] = ()
    require_same_location: bool = False
    visible_fields: tuple[str, ...] = ()
    claim_axes: tuple[str, ...] = ("custodian", "holder", "location")
    update_mode: str = "accept"
    priority: int = 0
    label: str = ""

    def __post_init__(self) -> None:
        for name in ("rule_id", "event_type"):
            v = getattr(self, name)
            if not isinstance(v, str) or not v:
                raise ValueError(f"VisibilityRule.{name} 必须是非空字符串")
        if self.observation_type not in RULE_OBS_TYPES:
            raise ValueError(f"VisibilityRule.observation_type 非法：{self.observation_type!r}")
        if self.receiver_mode not in RECEIVER_MODES:
            raise ValueError(f"VisibilityRule.receiver_mode 非法：{self.receiver_mode!r}")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise ValueError("VisibilityRule.version 必须是正整数")
        if self.update_mode not in UPDATE_MODES:
            raise ValueError(f"VisibilityRule.update_mode 非法：{self.update_mode!r}")
        for name in ("match_roles", "watchers", "audience", "visible_fields", "claim_axes"):
            vals = tuple(getattr(self, name))
            for v in vals:
                if not isinstance(v, str) or not v:
                    raise ValueError(f"VisibilityRule.{name} 元素必须是非空字符串")
            object.__setattr__(self, name, vals)
        if not isinstance(self.require_same_location, bool):
            raise ValueError("VisibilityRule.require_same_location 必须是 bool")
        if isinstance(self.priority, bool) or not isinstance(self.priority, int):
            raise ValueError("VisibilityRule.priority 必须是整数")
        if not isinstance(self.label, str):
            raise ValueError("VisibilityRule.label 必须是字符串")

    def candidate_receivers(self, proposal) -> tuple[str, ...]:
        out: list[str] = []
        if self.receiver_mode == "roles":
            for role in self.match_roles:
                if role == "actor":
                    rid = proposal.actor
                else:
                    rid = proposal.participant(role) if hasattr(proposal, "participant") else None
                    if rid is None:
                        for r, val in proposal.participants:
                            if r == role:
                                rid = val
                                break
                if isinstance(rid, str) and rid and rid not in out:
                    out.append(rid)
        elif self.receiver_mode == "at_location":
            out = [w for w in self.watchers]
        else:
            out = [a for a in self.audience]
        return tuple(out)

    def allows_receiver(self, proposal, observer_location) -> bool:
        """按声明条件判断：给定观察者在事件现场的位置，是否满足可见条件。"""
        if self.require_same_location or self.receiver_mode == "at_location":
            place = proposal.location
            if place is None or observer_location is None or observer_location != place:
                return False
        return True

    def project_content(self, available: dict) -> tuple[tuple[str, object], ...]:
        """只投影 `visible_fields` 白名单内的字段，按字段名排序输出。"""
        names = sorted(set(self.visible_fields))
        return tuple((name, available[name]) for name in names if name in available)

    def claims_from_content(self, content, fact_time) -> tuple[BeliefClaim, ...]:
        """只从**已经可见**且声明在 `claim_axes` 的字段提取信念主张。"""
        by_name = dict(content)
        out: list[BeliefClaim] = []
        for axis in self.claim_axes:
            if axis not in self.visible_fields or axis not in by_name:
                continue
            val = by_name[axis]
            if not isinstance(val, tuple):
                continue
            for item in val:
                if (isinstance(item, tuple) and len(item) == 2
                        and isinstance(item[0], str) and item[0]
                        and isinstance(item[1], str) and item[1]):
                    out.append(BeliefClaim(axis, item[0], item[1], False, fact_time))
        return tuple(out)


@dataclass(frozen=True)
class FeedbackRule:
    """行动结果反馈的可见性授权规则：不授权则主体收不到任何反馈，更不返回后台原因。"""

    rule_id: str
    version: int = 1
    allowed_statuses: tuple[str, ...] = ("Rejected", "Unresolved", "Conflict")
    update_mode: str = "record_only"

    def __post_init__(self) -> None:
        if not isinstance(self.rule_id, str) or not self.rule_id:
            raise ValueError("FeedbackRule.rule_id 必须是非空字符串")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise ValueError("FeedbackRule.version 必须是正整数")
        if self.update_mode not in UPDATE_MODES:
            raise ValueError(f"FeedbackRule.update_mode 非法：{self.update_mode!r}")
        object.__setattr__(self, "allowed_statuses", tuple(self.allowed_statuses))


def extract_event_fields(record) -> dict:
    """从一条 PR03 正式记录提取可供规则挑选的候选字段（本函数本身不做可见性裁剪）。"""
    proposal = record.proposal
    available: dict[str, object] = {
        "objects": tuple(proposal.objects),
        "fact_time": record.world_time,
    }
    if proposal.actor is not None:
        available["actor"] = proposal.actor
    if proposal.location is not None:
        available["place"] = proposal.location
    if proposal.participants:
        available["participants"] = tuple(proposal.participants)

    by_axis_after: dict[str, list] = {}
    for d in record.deltas:
        by_axis_after.setdefault(d.axis, []).append((d.subject, d.value))
    for axis, pairs in by_axis_after.items():
        available[axis] = tuple(pairs)

    by_axis_before: dict[str, list] = {}
    for axis, subject, old_val in record.before:
        by_axis_before.setdefault(axis, []).append((subject, old_val))
    for axis, pairs in by_axis_before.items():
        available[f"{axis}_before"] = tuple(pairs)

    for key, val in proposal.params:
        available[f"params:{key}"] = val
    return available


__all__ = ["VisibilityRule", "FeedbackRule", "extract_event_fields",
           "RECEIVER_MODES", "RULE_OBS_TYPES"]
