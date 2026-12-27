"""认知层身份类型：观察、消息、投递、证据、会话各用独立类型，禁止混用字符串。"""
from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4


def _non_empty(value: str, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{what} 必须是非空字符串，得到 {value!r}")
    return value


@dataclass(frozen=True)
class _CogId:
    value: str

    def __post_init__(self) -> None:
        _non_empty(self.value, type(self).__name__)

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class ObservationId(_CogId):
    pass


@dataclass(frozen=True)
class MessageId(_CogId):
    pass


@dataclass(frozen=True)
class DeliveryId(_CogId):
    pass


@dataclass(frozen=True)
class EvidenceId(_CogId):
    pass


@dataclass(frozen=True)
class CognitionSessionId(_CogId):
    pass


def new_session_id() -> CognitionSessionId:
    return CognitionSessionId(f"cog-{uuid4().hex}")


def as_observation_id(value) -> ObservationId:
    if isinstance(value, ObservationId):
        return value
    if type(value) is str:
        return ObservationId(value)
    raise ValueError(f"不能作为 ObservationId：{type(value).__name__}")


def as_message_id(value) -> MessageId:
    if isinstance(value, MessageId):
        return value
    if type(value) is str:
        return MessageId(value)
    raise ValueError(f"不能作为 MessageId：{type(value).__name__}")


def as_delivery_id(value) -> DeliveryId:
    if isinstance(value, DeliveryId):
        return value
    if type(value) is str:
        return DeliveryId(value)
    raise ValueError(f"不能作为 DeliveryId：{type(value).__name__}")


__all__ = [
    "ObservationId", "MessageId", "DeliveryId", "EvidenceId", "CognitionSessionId",
    "new_session_id", "as_observation_id", "as_message_id", "as_delivery_id",
]
