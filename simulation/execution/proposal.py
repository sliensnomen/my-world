"""事件提案（EventProposal）：希望发生的候选事件。

提案**没有写权限**：它不能自带验证结果，也不能携带可任意写入世界的状态差分。提案的来源
（作者、测试、未来的主体决策器或 LLM）只是追溯信息，不赋予绕过验证的权力。
"""
from __future__ import annotations

from dataclasses import dataclass

from simulation.runtime.clock import ClockError, checked_number
from simulation.runtime.identity import IdentityError, content_fingerprint
from simulation.runtime.serde import canonical_json

from .errors import ProposalError

from .identity import EventId, as_event_id

#: 提案参数里禁止出现的键——它们试图自带差分或验证结果。
FORBIDDEN_PARAM_KEYS = frozenset({
    "delta", "deltas", "state_delta", "effect", "effects", "after",
    "value_override", "verdict", "status",
})
ORIGINS = ("author", "test", "decider", "llm")


def _scalar(value, what: str):
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        try:
            return checked_number(value, what)
        except ClockError as e:
            raise ProposalError(str(e)) from e
    raise ProposalError(f"{what} 必须是 JSON 标量，得到 {value!r}")


def _check_param_value(value, where: str):
    if isinstance(value, (list, tuple)):
        return tuple(_scalar(item, f"{where}[]") for item in value)
    return _scalar(value, where)


@dataclass(frozen=True)
class EventProposal:
    """候选事件：希望发生，不等于已经发生。"""

    event_id: EventId | str
    event_type: str
    actor: str | None = None
    participants: tuple[tuple[str, str], ...] = ()
    objects: tuple[str, ...] = ()
    at: float | int | None = None
    location: str | None = None
    params: tuple[tuple[str, object], ...] = ()
    origin: str = "author"
    parents: tuple[EventId | str, ...] = ()
    rule_version: int = 1

    def __post_init__(self) -> None:
        object.__setattr__(self, "event_id", as_event_id(self.event_id))
        if not isinstance(self.event_type, str) or not self.event_type:
            raise ProposalError(f"event_type 必须是非空字符串，得到 {self.event_type!r}")
        for name in ("actor", "location"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value):
                raise ProposalError(f"{name} 必须是非空字符串或 None，得到 {value!r}")
        if not isinstance(self.origin, str) or self.origin not in ORIGINS:
            raise ProposalError(f"origin 必须是 {ORIGINS} 之一，得到 {self.origin!r}")
        if (isinstance(self.rule_version, bool) or not isinstance(self.rule_version, int)
                or self.rule_version < 1):
            raise ProposalError(f"rule_version 必须是正整数，得到 {self.rule_version!r}")
        if self.at is not None:
            try:
                checked_number(self.at, "at ")
            except ClockError as e:
                raise ProposalError(str(e)) from e

        raw_participants = self.participants
        if isinstance(raw_participants, dict):
            raw_participants = tuple(sorted(raw_participants.items()))
        pairs = []
        for item in tuple(raw_participants):
            if (not isinstance(item, (tuple, list)) or len(item) != 2
                    or not isinstance(item[0], str) or not item[0]
                    or not isinstance(item[1], str) or not item[1]):
                raise ProposalError(f"participants 的项必须是 (角色, id) 对，得到 {item!r}")
            pairs.append((item[0], item[1]))
        roles = [role for role, _ in pairs]
        if len(set(roles)) != len(roles):
            raise ProposalError("participants 的角色不得重复")
        object.__setattr__(self, "participants", tuple(sorted(pairs)))

        objects = tuple(self.objects)
        if any(not isinstance(item, str) or not item for item in objects):
            raise ProposalError(f"objects 的项必须是非空 id 字符串，得到 {objects!r}")
        object.__setattr__(self, "objects", objects)

        raw_params = self.params
        if isinstance(raw_params, dict):
            raw_params = tuple(sorted(raw_params.items()))
        items = []
        for pair in tuple(raw_params):
            if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                raise ProposalError(f"params 的项必须是 (键, 值) 对，得到 {pair!r}")
            key, value = pair
            if not isinstance(key, str) or not key:
                raise ProposalError(f"params 的键必须是非空字符串，得到 {key!r}")
            if key in FORBIDDEN_PARAM_KEYS:
                raise ProposalError(f"提案不得携带状态差分或验证结果参数 `{key}`")
            items.append((key, _check_param_value(value, f"params.{key}")))
        keys = [key for key, _ in items]
        if len(set(keys)) != len(keys):
            raise ProposalError("params 的键不得重复")
        object.__setattr__(self, "params", tuple(sorted(items)))

        object.__setattr__(self, "parents", tuple(as_event_id(p) for p in tuple(self.parents)))

    def param(self, key: str, default=None):
        for k, value in self.params:
            if k == key:
                return value
        return default

    def participant(self, role: str) -> str | None:
        for r, value in self.participants:
            if r == role:
                return value
        return None

    def to_dict(self) -> dict:
        params = {}
        for key, value in self.params:
            params[key] = list(value) if isinstance(value, tuple) else value
        return {
            "event_id": self.event_id.value,
            "event_type": self.event_type,
            "actor": self.actor,
            "participants": dict(self.participants),
            "objects": list(self.objects),
            "at": self.at,
            "location": self.location,
            "params": params,
            "origin": self.origin,
            "parents": [parent.value for parent in self.parents],
            "rule_version": self.rule_version,
        }

    def digest(self) -> str:
        return content_fingerprint(canonical_json(self.to_dict()))

    @classmethod
    def from_dict(cls, data) -> "EventProposal":
        if not isinstance(data, dict):
            raise ProposalError(f"提案必须是对象，得到 {type(data).__name__}")
        keys = ("event_id", "event_type", "actor", "participants", "objects", "at",
                "location", "params", "origin", "parents", "rule_version")
        for key in keys:
            if key not in data:
                raise ProposalError(f"提案缺字段 `{key}`")
        try:
            return cls(
                event_id=data["event_id"], event_type=data["event_type"], actor=data["actor"],
                participants=data["participants"], objects=data["objects"], at=data["at"],
                location=data["location"], params=data["params"], origin=data["origin"],
                parents=data["parents"], rule_version=data["rule_version"],
            )
        except IdentityError as e:
            raise ProposalError(str(e)) from e
