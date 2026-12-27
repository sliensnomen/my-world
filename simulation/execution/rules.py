"""事件规则声明、注册表与共用条件辅助。

规则是**可信、显式注册**的代码：声明读／写范围、输入要求、前置条件、效果生成、时间与冲突
口径。执行器拒绝规则超出 `write_axes` 声明范围的写入。不支持运行时加载外部代码。
"""
from __future__ import annotations

from dataclasses import dataclass

from simulation import Status

from .conditions import ConditionResult
from .effective import EffectiveValue, EffectiveWorld
from .errors import RuleError


@dataclass(frozen=True)
class EffectSpec:
    """规则产生的一条期望效果（执行器校验写入范围后才转成差分）。"""

    axis: str
    subject: str
    value: str

    def __post_init__(self) -> None:
        for name in ("axis", "subject", "value"):
            val = getattr(self, name)
            if not isinstance(val, str) or not val:
                raise RuleError(f"EffectSpec.{name} 必须是非空字符串，得到 {val!r}")


def version_condition(proposal, rule_version: int) -> ConditionResult:
    ok = proposal.rule_version == rule_version
    return ConditionResult("rule_version", Status.TRUE if ok else Status.FALSE,
                           origin_refs=(f"proposal:{proposal.rule_version}",),
                           detail=f"提案规则版本 {proposal.rule_version}，注册版本 {rule_version}")


def time_condition(proposal, world: EffectiveWorld) -> ConditionResult:
    """必要前提：当前时刻原子执行。未知时间不转成零；未来事件不提前产生效果。"""
    now = world.clock().now
    at = proposal.at
    if at is None:
        return ConditionResult("time_current", Status.UNKNOWN, detail="事件未给世界时间 at")
    if now is None:
        return ConditionResult("time_current", Status.UNKNOWN, detail="世界时钟未锚定，无法确认当前时刻")
    if at < now:
        return ConditionResult("time_current", Status.FALSE,
                               detail=f"已提交事件不得发生在当前世界时间之前（at={at} < now={now}）")
    if at > now:
        return ConditionResult("time_current", Status.FALSE,
                               detail=f"未来事件不得提前产生效果（at={at} > now={now}）")
    return ConditionResult("time_current", Status.TRUE, detail=f"当前世界时刻 {now}")


def input_condition(name: str, ok: bool, detail: str) -> ConditionResult:
    return ConditionResult(name, Status.TRUE if ok else Status.FALSE, detail=detail)


def exists_condition(name: str, world: EffectiveWorld, entity_id: str) -> ConditionResult:
    status, evidence, detail = world.existence_of(entity_id)
    neg = evidence if status is Status.FALSE else ()
    sup = evidence if status is not Status.FALSE else ()
    return ConditionResult(name, status, support=sup, negation=neg,
                           origin_refs=(f"entity:{entity_id}",), detail=detail)


def value_condition(name: str, eff: EffectiveValue, expected, label: str) -> ConditionResult:
    """比较有效状态与期望值：运行期事件给出的值优先；基础冲突/未决不掩盖。"""
    resolved = eff.source == "event" or not eff.base_undecided
    refs = (f"event:{eff.event_id}",) if eff.source == "event" else tuple(
        f"card:{e.card_id}" for e in eff.evidence)
    if resolved:
        if eff.value is None:
            return ConditionResult(name, Status.UNKNOWN, origin_refs=refs, detail=f"{label}未知")
        if eff.value == expected:
            origin_note = "作者断言" if eff.source == "base-assertion" else (
                f"运行期事件 {eff.event_id}" if eff.source == "event" else "基础流水")
            return ConditionResult(name, Status.TRUE, support=eff.evidence, origin_refs=eff.direct_refs or refs,
                                   detail=f"{label}为 {eff.value}（来源：{origin_note}）")
        return ConditionResult(name, Status.FALSE, negation=eff.evidence, origin_refs=refs,
                               detail=f"{label}为 {eff.value}，不是 {expected}")
    if eff.base_status is Status.BOTH or eff.base_resolution == "conflict":
        return ConditionResult(name, Status.BOTH, origin_refs=refs,
                               detail=f"{label}存在冲突（{eff.base_resolution}），不掩盖不裁决")
    return ConditionResult(name, Status.UNKNOWN, origin_refs=refs,
                           detail=f"{label}未决（{eff.base_resolution}）")


class EventRule:
    """规则声明基类。子类给出声明字段并实现三个方法。"""

    rule_id: str = ""
    version: int = 1
    event_type: str = ""
    read_axes: tuple[str, ...] = ()
    write_axes: tuple[str, ...] = ()
    input_spec: str = ""
    time_spec: str = "当前时刻原子执行"
    conflict_spec: str = ""

    def check_inputs(self, proposal) -> tuple[ConditionResult, ...]:
        raise NotImplementedError

    def preconditions(self, proposal, world: EffectiveWorld) -> tuple[ConditionResult, ...]:
        raise NotImplementedError

    def effects(self, proposal, world: EffectiveWorld) -> tuple[EffectSpec, ...]:
        raise NotImplementedError


class RuleRegistry:
    """显式注册的规则表：同一事件类型不静默覆盖。"""

    def __init__(self):
        self._rules: dict[str, EventRule] = {}

    def register(self, rule: EventRule) -> None:
        if not isinstance(rule, EventRule):
            raise RuleError("只能注册 EventRule 实例（可信、显式注册）")
        if not isinstance(rule.rule_id, str) or not rule.rule_id:
            raise RuleError("rule_id 必须是非空字符串")
        if (isinstance(rule.version, bool) or not isinstance(rule.version, int)
                or rule.version < 1):
            raise RuleError(f"version 必须是正整数：{rule.version!r}")
        if not isinstance(rule.event_type, str) or not rule.event_type:
            raise RuleError("event_type 必须是非空字符串")
        if not isinstance(rule.input_spec, str) or not rule.input_spec:
            raise RuleError(f"规则 `{rule.rule_id}` 必须声明 input_spec")
        if not isinstance(rule.time_spec, str) or not rule.time_spec:
            raise RuleError(f"规则 `{rule.rule_id}` 必须声明 time_spec")
        if not rule.write_axes:
            raise RuleError(f"规则 `{rule.rule_id}` 必须声明非空 write_axes")
        if rule.event_type in self._rules:
            raise RuleError(f"事件类型 `{rule.event_type}` 已注册（不静默覆盖）")
        self._rules[rule.event_type] = rule

    def get(self, event_type: str, rule_version: int | None = None) -> EventRule:
        rule = self._rules.get(event_type)
        if rule is None:
            raise RuleError(f"未注册的事件类型 `{event_type}`")
        if rule_version is not None and rule.version != rule_version:
            raise RuleError(f"规则版本不符：注册 {rule.version}，请求 {rule_version}")
        return rule

    def versions(self) -> dict[str, int]:
        return {key: rule.version for key, rule in sorted(self._rules.items())}
