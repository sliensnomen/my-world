"""classlint 的无判定扫描与 CL100–CL108 逐规则实现。"""
from __future__ import annotations

from store import ID_RE
from store import parse as shared


REQUIRED_FIELDS = ["id", "title", "type"]

# #43（classlint 半边，协议 v0.10）：断言/关系字段显式写 `null` 不是「没写」。
# 存储层把 null 与缺省都解析成空列表，判定层若不单独查，`custody_of: null` /
# `member_of: null` 就完全静默——形状错误从这一层报出来（canonlint 侧由 CA109 管）。
NULL_ASSERTION_FIELDS = frozenset({"relations", "custody_of", "member_of"}) | frozenset(shared.ALL_RELATION_NAMES)

# 流量层数据模型（协议 v0.2；core-cl Pack 的实现，词表只有这一份）。
# classlint 引擎的 CL103 字段政策由本文件与 classlint/tests 的夹具期望钉死。
FLOW_LINES = ("logistics", "violence", "information", "people")
FLOW_COMMON_FIELDS = {"line", "from", "to", "note", "trend", "when"}
FLOW_LINE_FIELDS = {
    "logistics": {"what", "amount", "unit"},
    "violence": {"amount", "unit", "supply_radius", "radius_unit"},
    "information": {"delay"},
    "people": {"what", "amount", "unit"},
}
FLOW_OPTIONAL_FIELDS = {"needs"}
FLOW_FIELDS = (set(FLOW_COMMON_FIELDS) | set().union(*FLOW_LINE_FIELDS.values())
               | FLOW_OPTIONAL_FIELDS)
FLOW_TRENDS = ("rising", "flat", "falling")

# 需求侧数据模型（协议 v0.3）：`demand`/`population` 只允许出现在非 flow 条目上。
FLOW_ENTITY_FIELDS = {"demand", "population", "surplus"}
# ---- 时间线层（协议 v0.6） -----------------------------------------------------
TIMELINE_TYPES = ("moment", "shift")
TIMELINE_MOMENT_FIELDS = {"at", "text", "affects", "source", "note"}
TIMELINE_SHIFT_FIELDS = {"begin", "end", "change", "before", "after", "source", "note"}
TIMELINE_FIELDS = TIMELINE_MOMENT_FIELDS | TIMELINE_SHIFT_FIELDS


def _timeline_fields_for(kind):
    return TIMELINE_MOMENT_FIELDS if kind == "moment" else TIMELINE_SHIFT_FIELDS



def _is_finite_number(value) -> bool:
    """bool 是 int 的子类，不能当数字收下（同 canonlint 的 CA601）。"""
    return (isinstance(value, int | float) and not isinstance(value, bool)
            and value == value and value not in (float("inf"), float("-inf")))


def _nonempty_str(value) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _demand_errors(entry) -> list[str]:
    """CL108（v0.3/v0.8 扩展）：实体卡需求侧与剩余声明的格式。"""
    errors: list[str] = []

    if "population" in entry.meta:
        value = entry.meta["population"]
        if not _is_finite_number(value) or value <= 0:
            errors.append("`population` 必须是大于 0 的数字")

    def check_quantity_map(field: str) -> None:
        value = entry.meta.get(field)
        if value is None:
            return
        if not isinstance(value, dict):
            errors.append(f"`{field}` 必须是映射（物资名 → {{amount, unit}}）")
            return
        for what, spec in value.items():
            if not _nonempty_str(what):
                errors.append(f"`{field}` 的物资名必须是非空字符串")
                continue
            if not isinstance(spec, dict):
                errors.append(f"`{field}.{what}` 必须是映射（含 amount/unit）")
                continue
            amount = spec.get("amount")
            if not _is_finite_number(amount) or amount <= 0:
                errors.append(f"`{field}.{what}.amount` 必须是大于 0 的数字")
            if not _nonempty_str(spec.get("unit")):
                errors.append(f"`{field}.{what}.unit` 必须是非空字符串")
            for key in spec:
                if key not in ("amount", "unit"):
                    errors.append(f"`{field}.{what}` 不接受字段 `{key}`")

    check_quantity_map("demand")
    check_quantity_map("surplus")
    return errors


def timeline_schema_errors(entry) -> list[str]:
    """CL109 的全部消息：时间线条目格式（协议 §2.6）。"""
    kind = entry.meta.get("type")
    if kind not in TIMELINE_TYPES:
        return []
    errors: list[str] = []
    allowed = _timeline_fields_for(kind)
    for key in entry.meta:
        if key in TIMELINE_FIELDS and key not in allowed:
            errors.append(f"{kind} 不接受字段 `{key}`")
    if kind == "moment":
        if not _is_finite_number(entry.meta.get("at")):
            errors.append("`at` 必须是数字（世界内时间轴，越大越晚）")
        if not _nonempty_str(entry.meta.get("text")):
            errors.append("`text` 必须是非空字符串（事件描述）")
        affects = entry.meta.get("affects")
        if not isinstance(affects, list) or not affects:
            errors.append("`affects` 必须是非空列表（受影响实体的 id）")
        else:
            for item in affects:
                if not _nonempty_str(item):
                    errors.append("`affects` 的元素必须是字符串 id")
    else:
        for key in ("begin", "end"):
            if not _is_finite_number(entry.meta.get(key)):
                errors.append(f"`{key}` 必须是数字（区间端点）")
        begin, end = entry.meta.get("begin"), entry.meta.get("end")
        if _is_finite_number(begin) and _is_finite_number(end) and begin > end:
            errors.append("`begin` 不能晚于 `end`")
        for key in ("change", "before", "after"):
            if not _nonempty_str(entry.meta.get(key)):
                errors.append(f"`{key}` 必须是非空字符串")
    source = entry.meta.get("source")
    if source is not None and not _nonempty_str(source):
        errors.append("`source` 必须是字符串 id（第一条目世界外历史/设定来源，不进时间线）")
    if "note" in entry.meta and not isinstance(entry.meta["note"], str):
        errors.append("`note` 必须是字符串")
    return errors


def check_cl109(entry, rel, add) -> None:
    for error in timeline_schema_errors(entry):
        add("error", error)


def flow_schema_errors(entry) -> list[str]:
    """CL108 的全部消息（flow 条目：四线 schema；其它条目：需求侧声明）。"""
    if entry.meta.get("type") != "flow":
        return _demand_errors(entry)

    errors: list[str] = []

    line = entry.meta.get("line")
    if line is None:
        errors.append("流量条目必须声明 `line`（logistics/violence/information/people）")
    elif line not in FLOW_LINES:
        errors.append(f"`line` 必须是 logistics/violence/information/people 之一，收到 {line!r}")

    for leg, label in (("from", "起点"), ("to", "终点")):
        value = entry.meta.get(leg)
        if value is None:
            errors.append(f"流量条目缺少必填字段 `{leg}`（{label} id）")
        elif not isinstance(value, str):
            errors.append(f"`{leg}` 必须是字符串 id")

    if isinstance(line, str) and line in FLOW_LINES:
        allowed = FLOW_COMMON_FIELDS | FLOW_LINE_FIELDS[line]
        if line == "violence":
            allowed = allowed | FLOW_OPTIONAL_FIELDS
        for key in entry.meta:
            if key in FLOW_FIELDS and key not in allowed:
                errors.append(f"line={line} 的流量不接受字段 `{key}`")
        for key in sorted(FLOW_LINE_FIELDS[line]):
            if key not in entry.meta:
                errors.append(f"{line} 流量缺少必填字段 `{key}`")
            elif key == "amount":
                value = entry.meta[key]
                if not _is_finite_number(value) or value <= 0:
                    errors.append("`amount` 必须是大于 0 的数字")
            elif key in ("supply_radius", "delay"):
                value = entry.meta[key]
                if not _is_finite_number(value) or value < 0:
                    errors.append(f"`{key}` 必须是 ≥0 的数字")
            elif key in ("unit", "radius_unit", "what"):
                if not _nonempty_str(entry.meta[key]):
                    errors.append(f"`{key}` 必须是非空字符串")

    trend = entry.meta.get("trend")
    if trend is not None and trend not in FLOW_TRENDS:
        errors.append("`trend` 只能是 rising/flat/falling")
    if "note" in entry.meta and not isinstance(entry.meta["note"], str):
        errors.append("`note` 必须是字符串")
    needs = entry.meta.get("needs")
    if needs is not None and line == "violence":
        if not isinstance(needs, dict):
            errors.append("`needs` 必须是映射（含 what/amount/unit）")
        else:
            if not _nonempty_str(needs.get("what")):
                errors.append("`needs.what` 必须是非空字符串")
            if not _is_finite_number(needs.get("amount")) or needs.get("amount") <= 0:
                errors.append("`needs.amount` 必须是大于 0 的数字")
            if not _nonempty_str(needs.get("unit")):
                errors.append("`needs.unit` 必须是非空字符串")
            for key in needs:
                if key not in ("what", "amount", "unit"):
                    errors.append(f"`needs` 不接受字段 `{key}`")
    when = entry.meta.get("when")
    if when is not None and not _is_finite_number(when):
        errors.append("`when` 必须是数字（世界内时间轴；不写则不判时延律）")
    return errors



def scan(root, parse_entry, entry_root="codex", skip_dirs=frozenset({".git"})):
    """只扫描和建索引，不发射 Finding；首个合法 id 按路径序入索引。"""
    entries = []
    codex = root / entry_root
    if codex.is_dir():
        for path in sorted(codex.rglob("*.md")):
            if not path.is_file():
                continue
            if set(skip_dirs) & set(path.relative_to(root).parts):
                continue
            entries.append(parse_entry(path, root))

    index = {}
    for entry in entries:
        if entry.parse_error or entry.id is None or not ID_RE.match(entry.id):
            continue
        if entry.id not in index:
            index[entry.id] = entry
    return entries, index


def check_cl100(entry, rel, add) -> None:
    if entry.parse_error:
        add("error", entry.parse_error)


def check_cl101(entry, rel, add) -> None:
    for field in REQUIRED_FIELDS:
        if field not in entry.meta:
            add("error", f"缺少必填字段 `{field}`")


def check_cl110(entry, rel, add, fields=NULL_ASSERTION_FIELDS) -> None:
    """#43：关系/断言字段写了显式 null——契约要求数组，null 不等于「没写」。"""
    if entry.parse_error:
        return
    for field in sorted(fields):
        if field in entry.meta and entry.meta[field] is None:
            add("error", f"字段 `{field}` 写了显式 null；契约要求数组，null 不等于"
                         f"「没写」——请删掉该字段或写成 []")


def check_cl102(entry, rel, add, index) -> None:
    if entry.id is not None and not ID_RE.match(entry.id):
        add("error", f"id={entry.id!r} 非法（仅允许小写字母/数字/连字符）")
    elif entry.id is not None and index.get(entry.id) is not entry:
        add("error", f"id `{entry.id}` 重复：{index[entry.id].rel} 与 {entry.rel}")


EVENT_PLACEMENT_FIELDS = frozenset({
    "event_kind", "when", "when_sort", "by", "to", "object", "from", "result",
})


def field_placement_errors(entry) -> list[str]:
    errors: list[str] = []
    kind = entry.meta.get("type")
    class_special_types = {"flow", *TIMELINE_TYPES}
    for key in entry.meta:
        if not isinstance(key, str) or key.startswith("x-"):
            continue
        if kind == "flow" and key in FLOW_FIELDS:
            continue
        if kind != "flow" and key in FLOW_ENTITY_FIELDS:
            continue
        if kind in TIMELINE_TYPES and key in TIMELINE_FIELDS:
            continue
        if key in EVENT_PLACEMENT_FIELDS:
            if kind == "event" or kind not in class_special_types:
                continue
        elif key not in FLOW_FIELDS | FLOW_ENTITY_FIELDS | TIMELINE_FIELDS:
            continue
        errors.append(f"未定义字段 `{key}`（扩展字段须 x- 前缀）")
    return errors


def check_cl103(entry, rel, add, known_fields=(), placement_only: bool = False) -> None:
    if placement_only:
        for error in field_placement_errors(entry):
            add("error", error)
        return
    for key in entry.meta:
        if key not in known_fields and not str(key).startswith("x-"):
            # 流量层字段只在 `type: flow` 的条目上合法（协议 v0.2 §2.3）。
            if entry.meta.get("type") == "flow" and key in FLOW_FIELDS:
                continue
            # 需求侧字段只在非 flow 的条目上合法（协议 v0.3 §2.4）。
            if entry.meta.get("type") != "flow" and key in FLOW_ENTITY_FIELDS:
                continue
            # 时间线字段只在对应类型上合法（协议 v0.6 §2.6）。
            if entry.meta.get("type") in TIMELINE_TYPES and key in TIMELINE_FIELDS:
                continue
            add("error", f"未定义字段 `{key}`（扩展字段须 x- 前缀）")


def check_cl104(entry, rel, add) -> None:
    for error in entry.edges[1]:
        add("error", error.message)


def check_cl105(context, emit, include_relations=True) -> None:
    model = context["model"]
    index = context["index"]
    from .model import PERSONAL_RELATIONS
    for _src, edge, src_rel in model.edges:
        if not include_relations and edge.rel not in PERSONAL_RELATIONS:
            continue
        if edge.target not in index:
            emit("error", src_rel, f"{edge.rel} 目标 `{edge.target}` 不存在")
    # 时间线条目的 source/affects 同样是跨条目引用（协议 v0.6 §2.6）。
    for entry in context["all_entries"]:
        if entry.meta.get("type") not in TIMELINE_TYPES:
            continue
        source = entry.meta.get("source")
        if isinstance(source, str) and source not in index:
            emit("error", entry.rel, f"时间线来源 `{source}` 不存在")
        affects = entry.meta.get("affects")
        if isinstance(affects, list):
            for target in affects:
                if isinstance(target, str) and target not in index:
                    emit("error", entry.rel, f"时间线受影响实体 `{target}` 不存在")

    # 流量条目的 from/to 同样是跨条目引用（协议 v0.2 §2.3）。
    for entry in context["all_entries"]:
        if entry.meta.get("type") != "flow":
            continue
        for leg, label in (("from", "流量起点"), ("to", "流量终点")):
            target = entry.meta.get(leg)
            if isinstance(target, str) and target not in index:
                emit("error", entry.rel, f"{label} `{target}` 不存在")


def check_cl106(entry, rel, add) -> None:
    for error in entry.relation_migrations:
        add("warning", error.msg)


def check_cl107(entry, rel, add) -> None:
    for raw_name in entry.raw_relation_names:
        near = shared.nearest_relation_name(raw_name)
        if near is not None:
            add("warning", f"关系名 `{raw_name}` 与规范名 `{near}` 只差一个字符，疑似拼写错误，"
                f"已按 `{near}` 判定；确是新关系请改用其它名字或加 `x-` 前缀")


def check_cl108(entry, rel, add) -> None:
    for message in flow_schema_errors(entry):
        add("error", message)
