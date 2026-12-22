"""规则包加载、选择与元数据校验。"""
from __future__ import annotations

from dataclasses import dataclass
import importlib
from types import MappingProxyType
from typing import Mapping

from .model import Pack, Rule


def verify_schedule(pack: "Pack", dispatched: set[str], *,
                    conditional: frozenset[str] = frozenset(),
                    site: str = "core-ca", check_missing: bool = True) -> None:
    """登记规则集合必须与日程集合对账（#13）：登记了但日程从不调度的规则是死规则。

    check_missing=False 用于「这次世界没有可审条目」的情形——没有卡可审时，
    条目级规则本来就不会被调度，不算死规则。
    """
    registered = {rule.id for rule in pack.rules}
    missing = sorted(registered - dispatched - conditional) if check_missing else []
    unknown = sorted(dispatched - registered)
    if missing:
        raise RegistryError(
            f"{site} 日程与登记规则不一致：{missing} 已登记但从未被调度"
            "（新增规则要接进日程；条件性规则请显式列入 conditional）")
    if unknown:
        raise RegistryError(f"{site} 日程调度了未登记规则：{unknown}")


class RegistryError(ValueError):
    """规则包或后端配置无效。"""


def verify_suppressions(pack: "Pack") -> None:
    """核对规则的双报声明：目标存在、双向一致、无自指、无环。

    声明描述「同一主体上不要双报」；真正消费在 :func:`apply_suppressions`。
    这里只验证元数据，不改 Finding 的输出。
    """
    rules = {rule.id: rule for rule in pack.rules}
    for rule in pack.rules:
        for field, reverse in (("suppresses", "suppressed_by"),
                               ("suppressed_by", "suppresses")):
            declared = getattr(rule, field)
            if not isinstance(declared, frozenset):
                raise RegistryError(
                    f"规则 {rule.id} 的 {field} 必须是 frozenset[str]")
            if not all(isinstance(other, str) for other in declared):
                raise RegistryError(
                    f"规则 {rule.id} 的 {field} 含非字符串项: {declared!r}")
            for other_id in declared:
                if other_id == rule.id:
                    raise RegistryError(
                        f"规则 {rule.id} 的 {field} 不能自指")
                other = rules.get(other_id)
                if other is None:
                    raise RegistryError(
                        f"规则 {rule.id} 的 {field} 指向未登记规则 {other_id!r}")
                if rule.id not in getattr(other, reverse):
                    raise RegistryError(
                        f"规则 {rule.id} 声明 {field} {other_id!r}，"
                        f"但 {other_id!r} 的 {reverse} 没有反向登记 {rule.id!r}")

    graph = {rule.id: rule.suppresses for rule in pack.rules}
    color: dict[str, int] = {rule_id: 0 for rule_id in graph}

    def visit(node: str, path: list[str]) -> None:
        color[node] = 1
        for nxt in sorted(graph.get(node, ())):
            if color.get(nxt) == 1:
                start = path.index(nxt) if nxt in path else 0
                cycle = " → ".join(path[start:] + [nxt])
                raise RegistryError(f"规则双报声明存在环: {cycle}")
            if color.get(nxt, 0) == 0:
                visit(nxt, path + [nxt])
        color[node] = 2

    for rule_id in sorted(graph):
        if color[rule_id] == 0:
            visit(rule_id, [rule_id])


def apply_suppressions(findings, pack: "Pack") -> None:
    """消费双报声明：同一 ``subject`` 上，被压规则让位给已报的压制规则。

    只按 ``(rule, subject)`` 匹配，不做全局规则压制。没有 subject 的 Finding
    保持原样；这样 CA402 的 target、CA405 的 archived 条目、CA705/CA708 的
    同一事件 ``by`` 腿才能各自对齐，不误伤别的条目或别的腿。
    """
    rules = {rule.id: rule for rule in pack.rules}
    emitted = {(f.rule, f.subject) for f in findings if f.subject is not None}
    kept = []
    for finding in findings:
        suppressed = False
        rule = rules.get(finding.rule)
        if rule is not None and finding.subject is not None:
            for other in rule.suppressed_by:
                if (other, finding.subject) in emitted:
                    suppressed = True
                    break
        if not suppressed:
            kept.append(finding)
    findings[:] = kept


class PackImportError(RegistryError):
    """规则包模块导入失败，保留包名供调用方映射既有错误。"""

    def __init__(self, engine: str, name: str, detail: str):
        self.engine = engine
        self.name = name
        super().__init__(f"Pack {engine}/{name} 加载失败: {detail}")


_VALID_SCOPES = frozenset({"entry", "world"})
_VALID_ENTRY_DOMAINS = frozenset({"all_entries", "all_parseable", "index_parseable"})
_VALID_LEVELS = frozenset({"error", "warning", "info"})
_PACK_MODULES = {
    ("canonlint", "core-ca"): "judges.ca.pack",
    ("canonlint", "econ"): "judges.econ_pack",
    ("classlint", "core-cl"): "judges.cl.pack",
    ("classlint", "pe"): "judges.pe.pack",
    ("world", "core-ca"): "judges.ca.pack",
    ("world", "core-cl"): "judges.cl.pack",
    ("world", "pe"): "judges.pe.pack",
    ("world", "econ"): "judges.econ_pack",
}
_MODULE_CACHE = {}


@dataclass(frozen=True)
class Registry:
    packs: Mapping[str, Pack]
    selected: tuple[Pack, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "packs", MappingProxyType(dict(self.packs)))
        object.__setattr__(self, "selected", tuple(self.selected))
        self._validate()

    @property
    def ca106_fields(self) -> frozenset[str]:
        fields = set()
        for pack in self.selected:
            fields.update(pack.ca106_fields)
        return frozenset(fields)

    @property
    def input_fields(self) -> frozenset[str]:
        fields = set()
        for pack in self.selected:
            fields.update(pack.input_fields)
        return frozenset(fields)

    def _validate(self) -> None:
        for name, pack in self.packs.items():
            if name != pack.name:
                raise RegistryError(f"Pack 映射键 {name!r} 与 Pack 名 {pack.name!r} 不一致")
            _validate_pack(pack)

        selected_packs = set()
        rule_ids = set()
        field_owners = {}
        for pack in self.selected:
            if self.packs.get(pack.name) is not pack:
                raise RegistryError(f"选中的 Pack {pack.name!r} 不在注册表映射中")
            if pack.name in selected_packs:
                continue
            selected_packs.add(pack.name)
            for rule in pack.rules:
                if rule.id in rule_ids:
                    raise RegistryError(f"当前选择集存在重复规则 id: {rule.id}")
                rule_ids.add(rule.id)
            for field in pack.ca106_fields:
                if field.startswith("x-"):
                    continue
                if field in field_owners:
                    raise RegistryError(
                        f"当前选择集的 ca106_fields 冲突: {field!r} "
                        f"同时属于 {field_owners[field]!r} 与 {pack.name!r}")
                field_owners[field] = pack.name


def _validate_pack(pack: Pack) -> None:
    orders = set()
    rule_ids = set()
    for rule in pack.rules:
        if rule.pack != pack.name:
            raise RegistryError(f"规则 {rule.id} 的 pack={rule.pack!r} 与所属 Pack {pack.name!r} 不一致")
        if rule.id in rule_ids:
            raise RegistryError(f"Pack {pack.name!r} 存在重复规则 id: {rule.id}")
        rule_ids.add(rule.id)
        if rule.order in orders:
            raise RegistryError(f"Pack {pack.name!r} 存在重复 order: {rule.order}")
        orders.add(rule.order)
        _validate_rule(rule)
    verify_suppressions(pack)


def _validate_rule(rule: Rule) -> None:
    if rule.scope not in _VALID_SCOPES:
        raise RegistryError(f"规则 {rule.id} 的 scope 非法: {rule.scope!r}")
    if rule.scope == "entry" and rule.entry_domain not in _VALID_ENTRY_DOMAINS:
        raise RegistryError(f"规则 {rule.id} 的 entry_domain 非法: {rule.entry_domain!r}")
    if not rule.levels or not rule.levels <= _VALID_LEVELS:
        raise RegistryError(f"规则 {rule.id} 的 levels 非法: {sorted(rule.levels)!r}")
    if rule.default_level not in _VALID_LEVELS or rule.default_level not in rule.levels:
        raise RegistryError(
            f"规则 {rule.id} 的 default_level={rule.default_level!r} 不在 levels 中")
    if not callable(rule.check):
        raise RegistryError(f"规则 {rule.id} 的 check 不可调用")


def select_packs(engine: str, names) -> Registry:
    """按选择列表加载内置 Pack；模块缓存不影响重复选择语义。"""
    selected = []
    packs = {}
    for name in names:
        key = (engine, name)
        module_name = _PACK_MODULES.get(key)
        if module_name is None:
            raise RegistryError(f"未知 Pack: {engine}/{name}")
        if key not in _MODULE_CACHE:
            try:
                _MODULE_CACHE[key] = importlib.import_module(module_name)
            except ImportError as e:
                raise PackImportError(engine, name, str(e)) from e
        pack = getattr(_MODULE_CACHE[key], "PACK", None)
        if not isinstance(pack, Pack):
            raise RegistryError(f"Pack {engine}/{name} 未提供有效的 PACK 元数据")
        if pack.name != name or (engine != "world" and pack.engine != engine):
            raise RegistryError(f"Pack {engine}/{name} 的元数据名称或引擎不一致")
        packs.setdefault(name, pack)
        selected.append(pack)
    return Registry(packs, tuple(selected))
