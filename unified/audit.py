"""统一世界的组合判定日程。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from judges.ca.pack import apply_core_ca, apply_core_ca_reports
from judges.ca.vocab import KNOWN_FIELDS
from judges.cl.pack import apply_unified_cl
from judges.model import Pack
from judges.pe.pack import apply_pe
from judges.registry import select_packs

import canonlint

from unified.config import disabled_rules, require_unified_config
from unified.model import WorldViews, build_views, is_governed, scan_sources


@dataclass
class UnifiedResult:
    views: WorldViews
    findings: list[canonlint.Finding]
    reports: list[dict]
    disabled: set[str]
    packs: tuple[Pack, ...]


def run_unified(root: Path, dup_threshold: float = 0.85,
                impact_ids: list[str] | tuple[str, ...] = (),
                coverage=None) -> UnifiedResult:
    config = require_unified_config(Path(root))
    views = build_views(scan_sources(Path(root)))
    registry = select_packs("world", config.packs)
    findings: list[canonlint.Finding] = []

    def emit(rule, level, rel, message, subject=None):
        findings.append(canonlint.Finding(rule, level, rel, message, subject))

    core_ca = next(pack for pack in registry.selected if pack.name == "core-ca")
    known_fields = KNOWN_FIELDS | registry.input_fields | registry.ca106_fields
    apply_core_ca(
        core_ca, views.ca_entries, views.ca_index, views.sources.issues,
        known_fields, emit, dup_threshold=dup_threshold,
        governed=is_governed, unified=True,
    )
    canonlint.apply_suppressions(findings, core_ca)

    core_cl = next(pack for pack in registry.selected if pack.name == "core-cl")
    apply_unified_cl(core_cl, views, emit, is_governed)

    pe = next(pack for pack in registry.selected if pack.name == "pe")
    disabled = disabled_rules(config, {rule.id for rule in pe.rules})
    apply_pe(pe, views.class_world, disabled, emit)

    for pack in registry.selected:
        if pack.name not in {"core-ca", "core-cl", "pe"}:
            canonlint._apply_registry_pack(
                pack, views.ca_index, findings, Path(root))

    findings.sort(key=lambda finding: (
        canonlint.LEVEL_ORDER[finding.level],
        finding.rule,
        finding.entry,
        finding.message,
    ))
    reports = (
        apply_core_ca_reports(core_ca, views.ca_index, list(impact_ids),
                              entries=views.ca_entries)
        if impact_ids else []
    )
    return UnifiedResult(views, findings, reports, disabled, registry.selected)
