"""主体信念与证据：四值逻辑沿用 `simulation.Status`，不依赖 Runtime 或执行层。

语义口径：
- 一条 `EvidenceItem` 对 `(axis, subject, value)` 给出正向支持（`support=True`）或明确否定
  （`support=False`，如消息明确声称「不是王五保管」）。
- 对排他轴（默认全部轴排他，`BeliefPolicy.non_exclusive_axes` 可声明非排他轴），同一事实时间
  窗口内另一个值的正向支持构成当前命题的否定证据——因此「相信李成保管」支持「王五保管=False」，
  而完全没有证据时仍是 `Unknown`，绝不把无证据自动转成 False。
- 时间窗口：`fact_time` 参数给定时只看该事实时间的证据；未给定时只看该 `(axis, subject)` 现有
  活跃证据中最大 `fact_time` 窗口的证据，不同事实时间的值不会直接混判 Both。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from simulation import Status

UPDATE_MODES = ("record_only", "accept", "keep_conflict", "correct")


def check_time(value, name: str = "time"):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是有限数字或 None，得到 {value!r}")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{name} 不能是 NaN/Inf，得到 {value!r}")
    return value


def freeze_value(value):
    if isinstance(value, dict):
        return tuple((str(k), freeze_value(value[k])) for k in sorted(value, key=str))
    if isinstance(value, (tuple, list)):
        return tuple(freeze_value(item) for item in value)
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"浮点值必须有限：{value!r}")
        return value
    raise ValueError(f"内容值必须是 JSON 可序列化类型，得到 {type(value).__name__}")


def thaw_value(value):
    if isinstance(value, tuple):
        return [thaw_value(item) for item in value]
    return value


def ft_sort_key(ft):
    return (ft is not None, ft if ft is not None else 0)


@dataclass(frozen=True)
class BeliefClaim:
    """一条命题主张：`subject` 的 `axis` 为 `value`（`negate=True` 表示声称其否定）。"""

    axis: str
    subject: str
    value: str
    negate: bool = False
    fact_time: float | int | None = None

    def __post_init__(self) -> None:
        for name in ("axis", "subject", "value"):
            v = getattr(self, name)
            if not isinstance(v, str) or not v:
                raise ValueError(f"BeliefClaim.{name} 必须是非空字符串，得到 {v!r}")
        if not isinstance(self.negate, bool):
            raise ValueError("BeliefClaim.negate 必须是 bool")
        check_time(self.fact_time, "BeliefClaim.fact_time")

    def to_dict(self) -> dict:
        return {"axis": self.axis, "subject": self.subject, "value": self.value,
                "negate": self.negate, "fact_time": self.fact_time}

    @classmethod
    def from_dict(cls, data) -> "BeliefClaim":
        if not isinstance(data, dict):
            raise ValueError("BeliefClaim 必须是对象")
        for key in ("axis", "subject", "value", "negate", "fact_time"):
            if key not in data:
                raise ValueError(f"BeliefClaim 缺字段 {key}")
        return cls(data["axis"], data["subject"], data["value"], data["negate"],
                   data["fact_time"])


@dataclass(frozen=True)
class EvidenceItem:
    """主体持有的一条信念证据（永不物理删除，撤旧只写 `retracted_by`）。"""

    seq: int
    axis: str
    subject: str
    value: str
    support: bool
    fact_time: float | int | None
    learned_time: float | int | None
    source_obs_seq: int
    visible_origin: str
    update_mode: str
    rule_id: str
    rule_version: int
    retracted_by: int | None = None

    def __post_init__(self) -> None:
        if isinstance(self.seq, bool) or not isinstance(self.seq, int) or self.seq < 1:
            raise ValueError("EvidenceItem.seq 必须是正整数")
        for name in ("axis", "subject", "value", "visible_origin", "rule_id"):
            v = getattr(self, name)
            if not isinstance(v, str) or not v:
                raise ValueError(f"EvidenceItem.{name} 必须是非空字符串")
        if not isinstance(self.support, bool):
            raise ValueError("EvidenceItem.support 必须是 bool")
        if isinstance(self.source_obs_seq, bool) or not isinstance(self.source_obs_seq, int) \
                or self.source_obs_seq < 1:
            raise ValueError("EvidenceItem.source_obs_seq 必须是正整数")
        if self.retracted_by is not None and (isinstance(self.retracted_by, bool)
                                             or not isinstance(self.retracted_by, int)
                                             or self.retracted_by < 1):
            raise ValueError("EvidenceItem.retracted_by 必须是正整数或 None")
        if self.update_mode not in UPDATE_MODES:
            raise ValueError(f"未知更新模式：{self.update_mode!r}")
        check_time(self.fact_time, "EvidenceItem.fact_time")
        check_time(self.learned_time, "EvidenceItem.learned_time")

    def to_dict(self) -> dict:
        return {
            "seq": self.seq, "axis": self.axis, "subject": self.subject,
            "value": self.value, "support": self.support, "fact_time": self.fact_time,
            "learned_time": self.learned_time, "source_obs_seq": self.source_obs_seq,
            "visible_origin": self.visible_origin, "update_mode": self.update_mode,
            "rule_id": self.rule_id, "rule_version": self.rule_version,
            "retracted_by": self.retracted_by,
        }

    @classmethod
    def from_dict(cls, data) -> "EvidenceItem":
        if not isinstance(data, dict):
            raise ValueError("EvidenceItem 必须是对象")
        keys = ("seq", "axis", "subject", "value", "support", "fact_time", "learned_time",
                "source_obs_seq", "visible_origin", "update_mode", "rule_id", "rule_version",
                "retracted_by")
        for key in keys:
            if key not in data:
                raise ValueError(f"EvidenceItem 缺字段 {key}")
        return cls(**{k: data[k] for k in keys})


@dataclass(frozen=True)
class BeliefPolicy:
    """显式信念更新策略（可配置、带版本）。

    排他性必须**显式声明**在 `exclusive_axes` 中：默认只包含 PR 01 的单值轴
    `custodian` / `holder` / `location`，未声明的轴（职业、技能、身份、标签等天然多值轴）
    一律按非排他处理，避免把多值属性误当排他。
    """

    exclusive_axes: tuple[str, ...] = ("custodian", "holder", "location")
    default_event_mode: str = "accept"
    default_message_mode: str = "accept"
    retract_not_newer_fact_time: bool = True
    version: int = 1

    def __post_init__(self) -> None:
        object.__setattr__(self, "exclusive_axes", tuple(dict.fromkeys(self.exclusive_axes)))
        for axis in self.exclusive_axes:
            if not isinstance(axis, str) or not axis:
                raise ValueError("exclusive_axes 必须是非空字符串元组")
        if self.default_event_mode not in UPDATE_MODES \
                or self.default_message_mode not in UPDATE_MODES:
            raise ValueError("默认更新模式非法")
        if not isinstance(self.retract_not_newer_fact_time, bool):
            raise ValueError("retract_not_newer_fact_time 必须是 bool")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise ValueError("BeliefPolicy.version 必须是正整数")

    def is_exclusive(self, axis: str) -> bool:
        return axis in self.exclusive_axes

    def to_dict(self) -> dict:
        return {"exclusive_axes": list(self.exclusive_axes),
                "default_event_mode": self.default_event_mode,
                "default_message_mode": self.default_message_mode,
                "retract_not_newer_fact_time": self.retract_not_newer_fact_time,
                "version": self.version}

    @classmethod
    def from_dict(cls, data) -> "BeliefPolicy":
        if not isinstance(data, dict):
            raise ValueError("BeliefPolicy 必须是对象")
        return cls(tuple(data["exclusive_axes"]), data["default_event_mode"],
                   data["default_message_mode"], data["retract_not_newer_fact_time"],
                   data["version"])


def window_items(items, fact_time=None, *, exclusive: bool = True) -> tuple:
    """按事实时间窗口过滤证据：排他轴默认取最大事实时间窗口；非排他轴保留全部活跃证据。"""
    if not items:
        return ()
    if fact_time is not None:
        check_time(fact_time, "fact_time")
        return tuple(it for it in items if it.fact_time == fact_time)
    if not exclusive:
        return tuple(items)
    max_key = max(ft_sort_key(it.fact_time) for it in items)
    return tuple(it for it in items if ft_sort_key(it.fact_time) == max_key)


def evaluate_proposition(items, value: str, policy: BeliefPolicy, *, fact_time=None,
                         exclusive_override=None):
    """返回 `(Status, sup_items, neg_items, candidates)`。items 为某 `(axis, subject)` 的全部证据。"""
    is_excl = policy.is_exclusive(items[0].axis) if items else True
    win = window_items(items, fact_time, exclusive=is_excl)
    sup = tuple(it for it in win if it.support and it.value == value)
    neg = tuple(it for it in win if not it.support and it.value == value)
    is_excl = (policy.is_exclusive(items[0].axis) if items else True) \
        if exclusive_override is None else exclusive_override
    if is_excl:
        neg = neg + tuple(it for it in win if it.support and it.value != value)
    candidates = tuple(sorted({it.value for it in win if it.support}))
    return Status.from_evidence(sup, neg), sup, neg, candidates


def true_candidate_values(items, policy: BeliefPolicy, *, fact_time=None) -> tuple[str, ...]:
    """当前事实时间窗口内命题状态为 `True` 的值元组（排他冲突时通常为空）。"""
    win = window_items(items, fact_time)
    vals = sorted({it.value for it in win if it.support})
    if not win:
        return ()
    return tuple(v for v in vals
                 if evaluate_proposition(win, v, policy)[0] is Status.TRUE)


__all__ = [
    "UPDATE_MODES", "BeliefClaim", "EvidenceItem", "BeliefPolicy", "check_time",
    "freeze_value", "thaw_value", "ft_sort_key", "window_items",
    "evaluate_proposition", "true_candidate_values",
]
