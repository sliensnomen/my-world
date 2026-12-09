"""统一世界 CLI；旧 profile 转发到既有引擎，保持兼容。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from judges.registry import RegistryError
from store.contract import ContractError

from unified.audit import run_unified
from unified.config import ConfigError, detect_profile, load_world_config


def _error(message: object) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 2


def _finding_dict(finding) -> dict:
    return {
        "rule": finding.rule,
        "level": finding.level,
        "entry": finding.entry,
        "message": finding.message,
    }


def _run_unified_check(root: Path, args) -> int:
    if not 0.0 < args.dup_threshold <= 1.0:
        return _error(
            f"--dup-threshold 必须在 (0, 1] 内，收到 {args.dup_threshold}")
    if args.pack:
        config = load_world_config(root)
        missing = sorted(set(args.pack) - set(config.packs))
        if missing:
            return _error(
                f"--pack {missing} 未在 world.yaml 的 packs 中启用；统一世界由 manifest 决定规则包")
    result = run_unified(root, args.dup_threshold, args.impact)
    import canonlint
    from classlint import classlint as class_engine
    from judges.coverage import analyze_coverage, render_coverage

    coverage = (analyze_coverage(result.views, result.packs, result.disabled,
                                 root=result.views.root)
                if args.coverage else None)
    errors = [finding for finding in result.findings if finding.level == "error"]
    warnings = [finding for finding in result.findings if finding.level == "warning"]
    disabled = sorted(result.disabled)
    n_entries = sum(
        1 for entry in result.views.sources.raw_entries if not entry.parse_error)

    if args.json:
        print(json.dumps({
            "protocol_version": canonlint.PROTOCOL_VERSION,
            "classlint_version": class_engine.VERSION,
            "entries": n_entries,
            "packs": [pack.name for pack in result.packs],
            "findings": [_finding_dict(finding) for finding in result.findings],
            "reports": result.reports,
            "rules_disabled": disabled,
            "judgement_complete": not disabled,
            **({"coverage": coverage} if coverage is not None else {}),
        }, ensure_ascii=False, indent=2))
    else:
        for finding in result.findings:
            print(finding)
        for report in result.reports:
            print(f"[CA504] report  {report['subject']}: 下游待复核 → "
                  f"{report['downstream'] or '(无下游)'}")
        print(f"\n{n_entries} 个条目 | {len(errors)} 错误 | {len(warnings)} 警告"
              f" | CA {canonlint.PROTOCOL_VERSION}"
              f" / CL {class_engine.VERSION}"
              f" | packs: {', '.join(pack.name for pack in result.packs)}")
        if disabled and not args.accept_disabled_rules:
            print(f"判定不完整：{disabled} 被 rules: off 关闭，本次「通过」只覆盖"
                  f"仍开着的规则。确认这是有意的，请加 --accept-disabled-rules")
        if coverage is not None:
            print()
            print(render_coverage(coverage))

    if errors or (args.strict and warnings):
        return 1
    if disabled and not args.accept_disabled_rules:
        return 3
    return 0


def _check(args) -> int:
    root = Path(args.root).resolve()
    if not root.is_dir():
        return _error(f"{root} 不是目录")
    try:
        profile = detect_profile(root)
    except (ConfigError, ContractError) as exc:
        return _error(exc)

    if profile == "legacy-ca":
        import canonlint
        return canonlint.run_legacy_ca_check(
            root=root,
            strict=args.strict,
            dup_threshold=args.dup_threshold,
            as_json=args.json,
            impact_ids=args.impact,
            pack_names=args.pack,
            coverage=getattr(args, "coverage", False),
        )
    if profile == "legacy-class":
        from classlint import classlint as class_engine
        return class_engine.cmd_check(
            root, args.json, args.impact, args.accept_disabled_rules,
            getattr(args, "coverage", False))

    try:
        return _run_unified_check(root, args)
    except (ConfigError, ContractError, RegistryError) as exc:
        return _error(exc)
    except OSError as exc:
        return _error(exc)


def _migrate(args) -> int:
    from unified.migrate import (
        build_migration_plan,
        load_resolutions,
        validate_resolutions,
        write_unified,
    )

    if args.write and args.output is None:
        return _error("--write 需要 --output")
    if args.write and args.resolutions is None:
        return _error("--write 需要 --resolutions")

    try:
        plan = build_migration_plan(Path(args.canon_root), Path(args.class_root))
        resolutions = None
        if args.resolutions:
            resolutions = load_resolutions(args.resolutions)
            validate_resolutions(plan, resolutions)
    except (ConfigError, ContractError) as exc:
        return _error(exc)

    shared = len(plan.required_actions)
    canon_only = sum(1 for card in plan.cards.values() if card["class"] is None)
    class_only = sum(1 for card in plan.cards.values() if card["canon"] is None)
    print(f"迁移计划：共有 {shared} 张卡 | 单方 {canon_only} CA / {class_only} class"
          f" | 冲突 {len(plan.conflicts)} 处")
    for conflict in plan.conflicts:
        print(f"  [{conflict.entry_id}] {conflict.field}: canon ≠ class")
    if args.resolutions:
        print(f"resolutions 校验通过：{args.resolutions}")
    else:
        print("dry-run：未写任何文件。为共有 id 提供 action: merge 的 resolutions 后再写。")

    if not args.write:
        return 0
    try:
        result = write_unified(plan, resolutions, args.output)
    except (ConfigError, ContractError, RegistryError) as exc:
        return _error(exc)
    print(f"迁移写入：{result.output}")
    print(f"条目 {result.report['entries']} | 错误 {result.report['findings']['error']}"
          f" / 警告 {result.report['findings']['warning']}")
    for finding in result.remaining_findings:
        print(finding)
    return 1 if result.remaining_findings else 0


def _coverage(args) -> int:
    from judges.coverage import analyze_coverage, render_coverage
    from judges.registry import select_packs

    from unified.config import disabled_rules

    root = Path(args.root).resolve()
    if not root.is_dir():
        return _error(f"{root} 不是目录")
    try:
        profile = detect_profile(root)
    except (ConfigError, ContractError) as exc:
        return _error(exc)
    if profile != "unified":
        return _error("coverage 只支持统一世界；旧世界请用 check --coverage")
    try:
        config = load_world_config(root)
        registry = select_packs("world", config.packs)
        pe = next(pack for pack in registry.selected if pack.name == "pe")
        disabled = disabled_rules(config, {rule.id for rule in pe.rules})
        views = _unified_views(root)
        report = analyze_coverage(views, registry.selected, disabled,
                                  root=views.root)
    except (ConfigError, ContractError, RegistryError) as exc:
        return _error(exc)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_coverage(report))
    return 0


def _unified_views(root: Path):
    from unified.model import build_views, scan_sources

    return build_views(scan_sources(root))


def _dot_text(value) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def _dot(data: dict) -> str:
    lines = ["digraph world {"]
    for node in data["nodes"]:
        lines.append(f'  "{_dot_text(node["id"])}" '
                     f'[label="{_dot_text(node["title"])}"];')
    for edge in data["edges"]:
        lines.append(f'  "{_dot_text(edge["src"])}" -> "{_dot_text(edge["dst"])}" '
                     f'[label="{_dot_text(edge["rel"])}"];')
    lines.append("}")
    return "\n".join(lines)


def _graph(args) -> int:
    root = Path(args.root).resolve()
    if not root.is_dir():
        return _error(f"{root} 不是目录")
    try:
        profile = detect_profile(root)
    except (ConfigError, ContractError) as exc:
        return _error(exc)
    if profile == "legacy-class":
        from classlint import classlint as class_engine
        return class_engine.cmd_graph(root, args.format)
    if profile != "unified":
        return _error("graph 只支持 class 或统一世界（legacy CA 没有关系图）")
    from unified.projections import graph_data

    data = graph_data(_unified_views(root))
    if args.format == "json":
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
    else:
        print(_dot(data))
    return 0


def _view(args) -> int:
    root = Path(args.root).resolve()
    if not root.is_dir():
        return _error(f"{root} 不是目录")
    try:
        profile = detect_profile(root)
    except (ConfigError, ContractError) as exc:
        return _error(exc)
    if profile == "legacy-class":
        from classlint import classlint as class_engine
        return class_engine.cmd_view(root, args.out)
    if profile != "unified":
        return _error("view 只支持 class 或统一世界")
    from classlint import classlint as class_engine
    from unified.projections import graph_data, timeline_data

    views = _unified_views(root)
    data = {**graph_data(views), **timeline_data(views)}
    target = args.out if args.out is not None else root / "view.html"
    blob = json.dumps(data, ensure_ascii=False, default=str).replace("</", "<\\/")
    title = (root.name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    html = (class_engine.VIEW_TEMPLATE.replace("__TITLE__", title)
            .replace("__VERSION__", class_engine.VERSION).replace("__DATA__", blob))
    target.write_text(html, encoding="utf-8")
    print(f"视图已生成: {target}")
    return 0


def _fork(args) -> int:
    root = Path(args.root).resolve()
    if not root.is_dir():
        return _error(f"{root} 不是目录")
    try:
        profile = detect_profile(root)
    except (ConfigError, ContractError) as exc:
        return _error(exc)
    if profile == "legacy-class":
        from classlint import classlint as class_engine
        return class_engine.cmd_fork(root, args.name)
    if profile != "unified":
        return _error("fork 只支持 class 或统一世界")
    from unified.projections import fork_world

    return fork_world(root, args.name)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="canonlint")
    subparsers = parser.add_subparsers(dest="command", required=True)
    check = subparsers.add_parser("check", help="按 manifest 审计世界")
    check.add_argument("root", type=Path)
    check.add_argument("--strict", action="store_true")
    check.add_argument("--dup-threshold", type=float, default=0.85)
    check.add_argument("--json", action="store_true")
    check.add_argument("--impact", nargs="*", default=[], metavar="ID")
    check.add_argument("--pack", action="append", default=[], choices=["econ"])
    check.add_argument("--accept-disabled-rules", action="store_true")
    check.add_argument("--coverage", action="store_true",
                       help="附加跳过可见性报告（不改变判定与退出码）")
    check.set_defaults(handler=_check)

    coverage = subparsers.add_parser(
        "coverage", help="只输出判定跳过报告（不跑 Finding 日程）")
    coverage.add_argument("root", type=Path)
    coverage.add_argument("--json", action="store_true")
    coverage.set_defaults(handler=_coverage)

    migrate = subparsers.add_parser(
        "migrate", help="把独立 CA / class 世界合并为统一世界（默认 dry-run）")
    migrate.add_argument("target", choices=["unify"])
    migrate.add_argument("canon_root", type=Path)
    migrate.add_argument("class_root", type=Path)
    migrate.add_argument("--output", type=Path, default=None)
    migrate.add_argument("--write", action="store_true")
    migrate.add_argument("--resolutions", type=Path, default=None)
    migrate.set_defaults(handler=_migrate)

    graph = subparsers.add_parser("graph", help="关系图（DOT 或 JSON）")
    graph.add_argument("root", type=Path, nargs="?", default=Path("."))
    graph.add_argument("--format", choices=["dot", "json"], default="dot")
    graph.set_defaults(handler=_graph)

    view = subparsers.add_parser("view", help="生成关系图与时间线的自包含 HTML")
    view.add_argument("root", type=Path, nargs="?", default=Path("."))
    view.add_argument("--out", type=Path, default=None,
                      help="输出路径（默认 <root>/view.html）")
    view.set_defaults(handler=_view)

    fork = subparsers.add_parser("fork", help="开一条反事实分支（Git branch）")
    fork.add_argument("root", type=Path, nargs="?", default=Path("."))
    fork.add_argument("name", help="新分支名")
    fork.set_defaults(handler=_fork)

    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (ConfigError, ContractError, RegistryError) as exc:
        return _error(exc)
    except OSError as exc:
        return _error(exc)
