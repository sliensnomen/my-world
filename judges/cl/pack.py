"""core-cl 元数据与 classlint 私有的 Finding 拼接日程。"""
from __future__ import annotations

from judges.model import Pack, Rule
from judges.registry import RegistryError, verify_schedule

from . import structure
from .model import PERSONAL_RELATIONS


INPUT_FIELDS = frozenset(
    set(structure.FLOW_FIELDS)
    | set(structure.FLOW_ENTITY_FIELDS)
    | set(structure.TIMELINE_FIELDS)
    | set(PERSONAL_RELATIONS)
)


PACK = Pack(
    name="core-cl",
    version="0.3",
    engine="classlint",
    ca106_fields=frozenset(),
    input_fields=INPUT_FIELDS,
    rules=(
        Rule(id="CL100", pack="core-cl", scope="entry", entry_domain="all_entries",
             check=structure.check_cl100, default_level="error",
             levels=frozenset({"error"}), order=100),
        Rule(id="CL101", pack="core-cl", scope="entry", entry_domain="all_entries",
             check=structure.check_cl101, default_level="error",
             levels=frozenset({"error"}), order=101),
        Rule(id="CL102", pack="core-cl", scope="entry", entry_domain="all_entries",
             check=structure.check_cl102, default_level="error",
             levels=frozenset({"error"}), order=102),
        Rule(id="CL103", pack="core-cl", scope="entry", entry_domain="all_entries",
             check=structure.check_cl103, default_level="error",
             levels=frozenset({"error"}), order=103),
        Rule(id="CL104", pack="core-cl", scope="entry", entry_domain="all_entries",
             check=structure.check_cl104, default_level="error",
             levels=frozenset({"error"}), order=104),
        Rule(id="CL105", pack="core-cl", scope="world", entry_domain="",
             check=structure.check_cl105, default_level="error",
             levels=frozenset({"error"}), order=105),
        Rule(id="CL106", pack="core-cl", scope="entry", entry_domain="all_entries",
             check=structure.check_cl106, default_level="warning",
             levels=frozenset({"warning"}), order=106),
        Rule(id="CL107", pack="core-cl", scope="entry", entry_domain="all_entries",
             check=structure.check_cl107, default_level="warning",
             levels=frozenset({"warning"}), order=107),
        Rule(id="CL108", pack="core-cl", scope="entry", entry_domain="all_entries",
             check=structure.check_cl108, default_level="error",
             levels=frozenset({"error"}), order=108),
        Rule(id="CL109", pack="core-cl", scope="entry", entry_domain="all_entries",
             check=structure.check_cl109, default_level="error",
             levels=frozenset({"error"}), order=109),
        Rule(id="CL110", pack="core-cl", scope="entry", entry_domain="all_entries",
             check=structure.check_cl110, default_level="error",
             levels=frozenset({"error"}), order=110),
    ),
)


def apply_core_cl(pack: Pack, entries, index, model, known_fields, emit) -> None:
    """保留 collect 的逐卡顺序、CL106 后扫与最后 CL105，而非按 Rule.order 排序。"""
    rules = {rule.id: rule for rule in pack.rules}
    context = {"all_entries": entries, "index": index, "model": model}
    dispatched: set[str] = set()

    def adapted_emit(rule: Rule, level, rel, message):
        actual_level = rule.default_level if level is None else level
        if actual_level not in rule.levels:
            raise RegistryError(f"规则 {rule.id} 发出未登记级别: {actual_level!r}")
        emit(rule.id, actual_level, rel, message)

    def run_entry(rule_id, entry, **kwargs):
        rule = rules[rule_id]
        if rule.scope != "entry" or rule.entry_domain != "all_entries":
            raise RegistryError(f"core-cl 不能在条目日程调度规则 {rule.id}")
        dispatched.add(rule.id)

        def add(level, message):
            adapted_emit(rule, level, entry.rel, message)

        try:
            return rule.check(entry, entry.rel, add, **kwargs)
        except RegistryError:
            raise
        except Exception as exc:
            emit('CL100', 'error', entry.rel,
                 f'规则 {rule_id} 无法处理该条目：{type(exc).__name__}: {exc}')
            return None

    def run_world(rule_id, **kwargs):
        rule = rules[rule_id]
        if rule.scope != "world":
            raise RegistryError(f"core-cl 不能在仓库日程调度规则 {rule.id}")
        dispatched.add(rule.id)
        return rule.check(
            context, lambda level, rel, message: adapted_emit(rule, level, rel, message),
            **kwargs)

    for entry in entries:
        run_entry("CL100", entry)
        if entry.parse_error:
            continue
        run_entry("CL101", entry)
        run_entry("CL103", entry, known_fields=known_fields)
        run_entry("CL107", entry)
        run_entry("CL108", entry)
        run_entry("CL109", entry)
        run_entry("CL110", entry)
        run_entry("CL102", entry, index=index)
        run_entry("CL104", entry)
    for entry in entries:
        run_entry("CL106", entry)
    run_world("CL105")
    verify_schedule(pack, dispatched, site="core-cl",
                    check_missing=any(not e.parse_error for e in entries))


def apply_unified_cl(pack: Pack, views, emit, governed) -> None:
    """统一模式的 CL 专属日程；由 CA 代理的结构规则不重复执行。"""
    rules = {rule.id: rule for rule in pack.rules}
    entries = views.class_entries
    index = views.class_index
    model = views.class_world
    context = {"all_entries": entries, "index": index, "model": model}
    dispatched: set[str] = set()

    def adapted_emit(rule: Rule, level, rel, message):
        actual_level = rule.default_level if level is None else level
        if actual_level not in rule.levels:
            raise RegistryError(f"规则 {rule.id} 发出未登记级别: {actual_level!r}")
        emit(rule.id, actual_level, rel, message)

    def run_entry(rule_id, entry, **kwargs):
        rule = rules[rule_id]
        if rule.scope != "entry" or rule.entry_domain != "all_entries":
            raise RegistryError(f"core-cl 不能在统一条目日程调度规则 {rule.id}")
        dispatched.add(rule.id)

        def add(level, message):
            adapted_emit(rule, level, entry.rel, message)

        try:
            return rule.check(entry, entry.rel, add, **kwargs)
        except RegistryError:
            raise
        except Exception as exc:
            emit("CL100", "error", entry.rel,
                 f"规则 {rule_id} 无法处理该条目：{type(exc).__name__}: {exc}")
            return None

    def run_world(rule_id, **kwargs):
        rule = rules[rule_id]
        if rule.scope != "world":
            raise RegistryError(f"core-cl 不能在统一仓库日程调度规则 {rule.id}")
        dispatched.add(rule.id)
        return rule.check(
            context, lambda level, rel, message: adapted_emit(rule, level, rel, message),
            **kwargs)

    for entry in entries:
        if entry.parse_error:
            continue
        if not governed(entry):
            run_entry("CL101", entry)
            run_entry("CL104", entry)
        run_entry("CL103", entry, placement_only=True)
        run_entry("CL108", entry)
        run_entry("CL109", entry)
        run_entry("CL110", entry, fields={"custody_of", "member_of"})
    run_world("CL105", include_relations=False)

    delegated = frozenset({
        "CL100", "CL101", "CL102", "CL104", "CL106", "CL107",
    })
    verify_schedule(pack, dispatched, conditional=delegated, site="core-cl-unified",
                    check_missing=any(not entry.parse_error for entry in entries))
