"""有限域上的可验证变量约束。"""
from __future__ import annotations

from dataclasses import dataclass

from .errors import ConstraintError
from .identity import AttributeAddress


def _address(value):
    if not isinstance(value, AttributeAddress):
        raise ConstraintError(f"约束变量必须是 AttributeAddress，得到 {value!r}")
    return value


def _ordered(addresses):
    return tuple(sorted(set(addresses), key=lambda a: a.key()))


@dataclass(frozen=True)
class Equals:
    left: AttributeAddress
    right: AttributeAddress | None = None
    value: object = None

    def __post_init__(self):
        _address(self.left)
        if self.right is None and self.value is None:
            raise ConstraintError("Equals 需要 right 或 value")
        if self.right is not None:
            _address(self.right)

    @property
    def variables(self):
        return _ordered([self.left] + ([self.right] if self.right is not None else []))

    def evaluate(self, assignment):
        return assignment.get(self.left) == (assignment.get(self.right) if self.right is not None else self.value)

    def to_dict(self):
        return {"type": "equals", "left": self.left.to_dict(),
                "right": None if self.right is None else self.right.to_dict(), "value": self.value}


@dataclass(frozen=True)
class NotEquals:
    left: AttributeAddress
    right: AttributeAddress | None = None
    value: object = None

    def __post_init__(self):
        _address(self.left)
        if self.right is None and self.value is None:
            raise ConstraintError("NotEquals 需要 right 或 value")
        if self.right is not None:
            _address(self.right)

    @property
    def variables(self):
        return _ordered([self.left] + ([self.right] if self.right is not None else []))

    def evaluate(self, assignment):
        return assignment.get(self.left) != (assignment.get(self.right) if self.right is not None else self.value)

    def to_dict(self):
        return {"type": "not_equals", "left": self.left.to_dict(),
                "right": None if self.right is None else self.right.to_dict(), "value": self.value}


@dataclass(frozen=True)
class CandidateRestriction:
    address: AttributeAddress
    values: tuple

    def __post_init__(self):
        _address(self.address)
        object.__setattr__(self, "values", tuple(self.values))
        if not self.values:
            raise ConstraintError("候选限制不能为空；无解请用空 Domain 或组合约束")

    @property
    def variables(self):
        return (self.address,)

    def evaluate(self, assignment):
        return assignment.get(self.address) in self.values

    def to_dict(self):
        return {"type": "restriction", "address": self.address.to_dict(), "values": list(self.values)}


@dataclass(frozen=True)
class AllowedCombinations:
    combinations: tuple

    def __init__(self, combinations):
        prepared = []
        for item in combinations:
            if not hasattr(item, "items") or not item:
                raise ConstraintError("AllowedCombinations 项必须是非空映射")
            row = tuple(sorted((( _address(key), value) for key, value in item.items()), key=lambda kv: kv[0].key()))
            prepared.append(row)
        if not prepared:
            raise ConstraintError("AllowedCombinations 至少需要一个合法组合；无合法组合用空值域")
        object.__setattr__(self, "combinations", tuple(prepared))

    @property
    def variables(self):
        return _ordered(key for row in self.combinations for key, _ in row)

    def evaluate(self, assignment):
        return any(all(assignment.get(key) == value for key, value in row) for row in self.combinations)

    def to_dict(self):
        return {"type": "combinations", "combinations": [
            [[key.to_dict(), value] for key, value in row] for row in self.combinations]}


@dataclass(frozen=True)
class MutuallyExclusive:
    addresses: tuple

    def __init__(self, addresses):
        addresses = tuple(_address(item) for item in addresses)
        if len(addresses) < 2:
            raise ConstraintError("互斥约束至少需要两个变量")
        object.__setattr__(self, "addresses", _ordered(addresses))

    @property
    def variables(self):
        return self.addresses

    def evaluate(self, assignment):
        return sum(1 for key in self.addresses if assignment.get(key) is True) <= 1

    def to_dict(self):
        return {"type": "mutually_exclusive", "addresses": [a.to_dict() for a in self.addresses]}
