"""稳定属性地址与变量身份；值、历史 ID 和显示名称不充当身份。"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from simulation.runtime.serde import canonical_json

from .errors import AddressError

_NAMESPACE = uuid.UUID("7f2f7b2a-8e8b-4b5a-9f19-000000000001")


def _nonempty(value, what: str) -> str:
    if not isinstance(value, str) or not value or value.strip() != value or any(ord(c) < 32 for c in value):
        raise AddressError(f"{what} 必须是非空且不含首尾空白或控制字符的字符串，得到 {value!r}")
    return value


@dataclass(frozen=True)
class AttributeAddress:
    entity_id: str
    attribute: str
    stage: str = "current"
    origin_id: str = "base"

    def __post_init__(self):
        _nonempty(self.entity_id, "entity_id")
        _nonempty(self.attribute, "attribute")
        _nonempty(self.stage, "stage")
        _nonempty(self.origin_id, "origin_id")

    def key(self) -> str:
        return canonical_json([self.entity_id, self.attribute, self.stage, self.origin_id])

    def to_dict(self) -> dict:
        return {"entity_id": self.entity_id, "attribute": self.attribute,
                "stage": self.stage, "origin_id": self.origin_id}


@dataclass(frozen=True)
class VariableId:
    value: str

    def __post_init__(self):
        _nonempty(self.value, "VariableId")

    def __str__(self):
        return self.value

    def to_dict(self) -> dict:
        return {"variable_id": self.value}


def variable_id(address: AttributeAddress) -> VariableId:
    if not isinstance(address, AttributeAddress):
        raise AddressError("variable_id 只接受 AttributeAddress")
    return VariableId(str(uuid.uuid5(_NAMESPACE, address.key())))


def domain_for_address(address: AttributeAddress, domain):
    from .domains import Domain
    if not isinstance(address, AttributeAddress) or not isinstance(domain, Domain):
        raise AddressError("domain_for_address 需要 AttributeAddress 与 Domain")
    return {address: domain}
