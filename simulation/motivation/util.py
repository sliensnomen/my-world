"""内部序列化与不可变化工具：规范 JSON、内容指纹与深冻结副本。"""
from __future__ import annotations

from types import MappingProxyType

from simulation.runtime.identity import content_fingerprint
from simulation.runtime.serde import canonical_json


def freeze_json(value):
    if isinstance(value, MappingProxyType):
        return MappingProxyType({k: freeze_json(v) for k, v in value.items()})
    if isinstance(value, dict):
        return MappingProxyType({str(k): freeze_json(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze_json(v) for v in value)
    return value


def thaw_json(value):
    if isinstance(value, (MappingProxyType, dict)):
        return {k: thaw_json(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [thaw_json(v) for v in value]
    return value


def canon(value) -> str:
    return canonical_json(thaw_json(value))


def digest(value) -> str:
    return content_fingerprint(canon(value))
