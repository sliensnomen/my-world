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
    if args.pack:
        config = load_world_config(root)
        missing = sorted(set(args.pack) - set(config.packs))
        if missing:
            return _error(
                f"--pack {missing} 未在 world.yaml 的 packs 中启用；统一世界由 manifest 决定规则包")
    result = run_unified(root, args.dup_threshold, args.impact)
    import canonlint
    from classlint import classlint as class_engine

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
        )
    if profile == "legacy-class":
        from classlint import classlint as class_engine
        return class_engine.cmd_check(
            root, args.json, args.impact, args.accept_disabled_rules)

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
    except (ConfigError, ContractError) as exc:
        return _error(exc)
    print(f"迁移写入：{result.output}")
    print(f"条目 {result.report['entries']} | 错误 {result.report['findings']['error']}"
          f" / 警告 {result.report['findings']['warning']}")
    for finding in result.remaining_findings:
        print(finding)
    return 1 if result.remaining_findings else 0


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
    check.set_defaults(handler=_check)

    migrate = subparsers.add_parser(
        "migrate", help="把独立 CA / class 世界合并为统一世界（默认 dry-run）")
    migrate.add_argument("target", choices=["unify"])
    migrate.add_argument("canon_root", type=Path)
    migrate.add_argument("class_root", type=Path)
    migrate.add_argument("--output", type=Path, default=None)
    migrate.add_argument("--write", action="store_true")
    migrate.add_argument("--resolutions", type=Path, default=None)
    migrate.set_defaults(handler=_migrate)

    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (ConfigError, ContractError, RegistryError) as exc:
        return _error(exc)
    except OSError as exc:
        return _error(exc)
