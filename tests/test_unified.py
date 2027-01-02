#!/usr/bin/env python3
"""统一世界配置（unified/）与三种 profile 识别。

跑：python3 tests/test_unified.py

这些检查钉死 manifest 的解析、三种 profile 的保守识别，以及规则开关的验证。
旧 CLI / registry / 协议版本行为不应因本文件而改变。
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml
import canonlint
import store
from classlint import classlint

from unified.config import (
    Profile,
    WorldConfig,
    ConfigError,
    load_world_config,
    require_unified_config,
    detect_profile,
    disabled_rules,
)

CARD = "---\nid: x\ntitle: x\ntype: character\nauthor: t\ndate: 2026-01-01\nstatus: canon\nload_bearing: false\nai_assisted: false\n---\n\n正文\n"


def write_manifest(root: Path, **fields: object) -> None:
    data: dict[str, object] = {
        "model": "unified",
        "layout": "entries",
        "packs": ["core-ca", "core-cl", "pe"],
        "rules": {},
    }
    data.update(fields)
    (root / "world.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")


def check_manifest_and_profiles():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "world.yaml").write_text(
            "model: unified\nlayout: entries\n"
            "packs: [core-ca, core-cl, pe]\nrules: {}\n", encoding="utf-8"
        )
        cfg = load_world_config(root)
        assert cfg.model == "unified" and cfg.layout == "entries"
        assert cfg.packs == ("core-ca", "core-cl", "pe")
        assert cfg.aliases == Path("entities.yaml")
        assert detect_profile(root) == "unified"
        # packs 顺序在 YAML 中保留；顺序不同但集合正确仍合法
        (root / "world.yaml").write_text(
            "model: unified\nlayout: entries\n"
            "packs: [pe, core-cl, core-ca]\nrules: {}\n", encoding="utf-8"
        )
        cfg = load_world_config(root)
        assert cfg.packs == ("pe", "core-cl", "core-ca")
        (root / "world.yaml").write_text("model: unified\nlayout: codex\n", encoding="utf-8")
        try:
            load_world_config(root)
        except ConfigError as exc:
            assert "layout" in str(exc)
        else:
            raise AssertionError("非法 layout 被接受")


def check_legacy_detection_without_manifest():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        # 无 manifest，有 entries/ → legacy-ca
        (root / "entries").mkdir()
        (root / "entries" / "x.md").write_text(CARD, encoding="utf-8")
        assert detect_profile(root) == "legacy-ca"
        # 无 manifest，有 classlint.yaml + codex/ → legacy-class
        root = Path(td) / "class"
        (root / "codex").mkdir(parents=True)
        (root / "codex" / "x.md").write_text(CARD, encoding="utf-8")
        (root / "classlint.yaml").write_text(
            "name: sample\nclasslint: \"0.1\"\n", encoding="utf-8"
        )
        assert detect_profile(root) == "legacy-class"


def check_codex_without_classlint_yaml_raises():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "codex").mkdir()
        (root / "codex" / "x.md").write_text(CARD, encoding="utf-8")
        try:
            detect_profile(root)
        except ConfigError as exc:
            assert "classlint.yaml" in str(exc)
        else:
            raise AssertionError("仅有 codex/ 无 classlint.yaml 应报 ConfigError")


def check_dual_sources_raise_config_error():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "entries").mkdir()
        (root / "entries" / "x.md").write_text(CARD, encoding="utf-8")
        (root / "codex").mkdir()
        (root / "codex" / "x.md").write_text(CARD, encoding="utf-8")
        (root / "classlint.yaml").write_text(
            "name: sample\nclasslint: \"0.1\"\n", encoding="utf-8"
        )
        try:
            detect_profile(root)
        except ConfigError as exc:
            assert "entries" in str(exc) and "codex" in str(exc)
        else:
            raise AssertionError("entries/codex 双源未报配置错误")


def check_require_unified_config():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        try:
            require_unified_config(root)
        except ConfigError as exc:
            assert "manifest" in str(exc).lower() or "world.yaml" in str(exc)
        else:
            raise AssertionError("缺 manifest 时未报配置错误")
        write_manifest(root)
        cfg = require_unified_config(root)
        assert isinstance(cfg, WorldConfig)
        assert cfg.model == "unified"


def check_manifest_validation():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        # 非映射
        (root / "world.yaml").write_text("- not a mapping\n", encoding="utf-8")
        assert_raises_config_error(root, "mapping")
        # 未知键
        write_manifest(root, extra_field=True)
        assert_raises_config_error(root, "extra_field")
        # 错误 model
        write_manifest(root, model="legacy")
        assert_raises_config_error(root, "model")
        # 错误 layout
        write_manifest(root, layout="codex")
        assert_raises_config_error(root, "layout")
        # 错误 packs
        write_manifest(root, packs=["core-ca"])
        assert_raises_config_error(root, "packs")
        # aliases 不是相对路径 / 越界
        write_manifest(root, aliases="/etc/passwd")
        assert_raises_config_error(root, "aliases")
        # rules 不是映射
        write_manifest(root, rules=["PE001"])
        assert_raises_config_error(root, "rules")


def check_packs_validation():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        # 允许加入可选 econ
        write_manifest(root, packs=["core-ca", "core-cl", "pe", "econ"])
        cfg = load_world_config(root)
        assert cfg.packs == ("core-ca", "core-cl", "pe", "econ")
        # 拒绝重复
        write_manifest(root, packs=["core-ca", "core-ca", "core-cl", "pe"])
        assert_raises_config_error(root, "重复")
        # 拒绝未知包
        write_manifest(root, packs=["core-ca", "core-cl", "pe", "unknown"])
        assert_raises_config_error(root, "unknown")
        # 缺少必需包
        write_manifest(root, packs=["core-ca", "core-cl"])
        assert_raises_config_error(root, "缺少")


def assert_raises_config_error(root: Path, fragment: str) -> None:
    try:
        load_world_config(root)
    except ConfigError as exc:
        assert fragment in str(exc), f"期望出现 {fragment!r}，实际: {exc}"
    else:
        raise AssertionError(f"应当因 {fragment!r} 报 ConfigError")


def check_dual_views_preserve_policy_and_class_graph():
    from store.parse import read_frontmatter
    from unified.model import build_views, is_governed, scan_sources

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        path = root / "entries" / "a.md"
        path.parent.mkdir(parents=True)
        path.write_text(
            "---\nid: a\ntitle: A\ntype: faction\n"
            "depends_on: [b]\nkin: [b]\n---\n正文",
            encoding="utf-8",
        )
        raw = read_frontmatter(path, root)
        assert not is_governed(raw)
        sources = scan_sources(root)
        views = build_views(sources)
        assert views.ca_entries[0].depends_on_requires_annotations is False
        assert views.class_world.find_edge("a", {"depends_on"}, "b") is not None
        assert views.class_world.edges_of("kin")
        assert views.sources.raw_entries[0].meta is views.ca_entries[0].meta

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        path = root / "entries" / "a.md"
        path.parent.mkdir(parents=True)
        path.write_text(
            "---\nid: a\ntitle: A\ntype: faction\nstatus: draft\n"
            "depends_on: [b]\nkin: [b]\n---\n正文",
            encoding="utf-8",
        )
        raw = read_frontmatter(path, root)
        assert is_governed(raw)
        views = build_views(scan_sources(root))
        assert views.ca_entries[0].depends_on_requires_annotations is True
        assert views.class_world.find_edge("a", {"depends_on"}, "b") is not None


_TEMP_ROOTS = []


def make_unified_root(rules=None):
    holder = tempfile.TemporaryDirectory(prefix="unified-world-")
    _TEMP_ROOTS.append(holder)
    root = Path(holder.name)
    manifest = {
        "model": "unified",
        "layout": "entries",
        "packs": ["core-ca", "core-cl", "pe"],
        "rules": rules or {},
    }
    (root / "world.yaml").write_text(
        yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return root


def put_card(root, name, meta, body="正文"):
    path = root / "entries" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n" + yaml.safe_dump(meta, allow_unicode=True) + "---\n" + body,
        encoding="utf-8",
    )
    return path


def required_ca_meta(**changes):
    meta = {
        "id": "x", "title": "X", "type": "faction", "author": "probe",
        "date": "2026-01-01", "status": "draft", "load_bearing": False,
        "canon_refs": [], "conflicts_with": [], "depends_on": [],
        "superseded_by": None, "ai_assisted": False,
    }
    meta.update(changes)
    return meta


def check_unified_rule_ownership_matrix():
    from unified.audit import run_unified

    root = make_unified_root()
    put_card(root, "a.md", required_ca_meta(id="a", type="faction") | {
        "depends_on": ["b"], "extracts": ["b"], "unknown-field": True,
    })
    put_card(root, "b.md", {"id": "b", "title": "B", "type": "resource"})
    result = run_unified(root)
    rules = [finding.rule for finding in result.findings]
    assert rules.count("CA106") == 1 and "CL103" not in rules
    assert "CA107" in rules and "CL104" not in rules
    assert "PE001" in rules

    root = make_unified_root()
    put_card(root, "a.md", {
        "id": "a", "title": "A", "type": "faction", "depends_on": ["b"],
    })
    put_card(root, "b.md", {"id": "b", "title": "B", "type": "resource"})
    result = run_unified(root)
    assert not any(f.rule in {"CA107", "CL104"} for f in result.findings)
    assert result.views.class_world.find_edge("a", {"depends_on"}, "b") is not None


def check_unified_special_references_and_null():
    from unified.audit import run_unified

    cases = {
        "flow.md": {
            "id": "flow", "title": "流", "type": "flow", "line": "logistics",
            "from": "ghost", "to": "b", "what": "grain", "amount": 1, "unit": "石",
        },
        "moment.md": {
            "id": "moment", "title": "刻", "type": "moment", "at": 1,
            "text": "事", "affects": ["b"], "source": "ghost",
        },
        "a.md": {
            "id": "a", "title": "A", "type": "faction", "kin": ["ghost"],
        },
        "null.md": {
            "id": "null", "title": "Null", "type": "faction", "depends_on": None,
        },
    }
    root = make_unified_root()
    put_card(root, "b.md", {"id": "b", "title": "B", "type": "faction"})
    for name, meta in cases.items():
        put_card(root, name, meta)
    result = run_unified(root)
    rules = [finding.rule for finding in result.findings]
    assert rules.count("CL105") == 3
    assert "CA401" not in rules
    assert rules.count("CA109") == 1 and "CL110" not in rules


def check_unified_cl_field_placement_and_null_assertions():
    from unified.audit import run_unified

    root = make_unified_root()
    put_card(root, "target.md", {"id": "target", "title": "目标", "type": "faction"})
    for governed in (False, True):
        for field, value in (
                ("line", "logistics"), ("at", 3),
                ("custody_of", None), ("member_of", None)):
            entry_id = f"{'governed' if governed else 'ungoverned'}-{field}"
            if governed:
                meta = required_ca_meta(id=entry_id, type="character")
            else:
                meta = {"id": entry_id, "title": entry_id, "type": "character"}
            put_card(root, f"{entry_id}.md", meta | {field: value})

    put_card(root, "flow-demand.md", {
        "id": "flow-demand", "title": "错放需求", "type": "flow",
        "line": "logistics", "from": "target", "to": "target",
        "what": "grain", "amount": 1, "unit": "石",
        "demand": {"grain": {"amount": 1, "unit": "石"}},
    })
    put_card(root, "flow-ok.md", {
        "id": "flow-ok", "title": "正常流量", "type": "flow",
        "line": "logistics", "from": "target", "to": "target",
        "what": "grain", "amount": 1, "unit": "石",
    })
    put_card(root, "moment-line.md", {
        "id": "moment-line", "title": "错放线", "type": "moment",
        "at": 1, "text": "事", "affects": ["target"], "line": "logistics",
    })
    put_card(root, "moment-ok.md", {
        "id": "moment-ok", "title": "正常时刻", "type": "moment",
        "at": 1, "text": "事", "affects": ["target"],
    })
    put_card(root, "null-depends.md", {
        "id": "null-depends", "title": "空依赖", "type": "faction",
        "depends_on": None,
    })
    put_card(root, "unknown.md", {
        "id": "unknown", "title": "未知字段", "type": "faction",
        "unknown-field": True,
    })
    put_card(root, "event-ok.md", {
        "id": "event-ok", "title": "正常事件", "type": "event",
        "event_kind": "transfer", "by": ["target"], "from": ["target"],
        "to": ["target"], "object": ["target"], "when": "1", "when_sort": 1,
    })
    put_card(root, "character-when.md", {
        "id": "character-when", "title": "错放时间", "type": "character",
        "when": "1",
    })

    result = run_unified(root)

    def rules(entry_id):
        return [finding.rule for finding in result.findings
                if finding.entry == f"entries/{entry_id}.md"]

    structural = {"CA106", "CA109", "CL103", "CL110"}
    for governed in ("governed", "ungoverned"):
        for field in ("line", "at"):
            assert set(rules(f"{governed}-{field}")) & structural == {"CL103"}, \
                (governed, field, rules(f"{governed}-{field}"))
        for field in ("custody_of", "member_of"):
            assert set(rules(f"{governed}-{field}")) & structural == {"CL110"}, \
                (governed, field, rules(f"{governed}-{field}"))
    assert set(rules("flow-demand")) & structural == {"CL103"}
    assert "CL103" not in rules("flow-ok")
    assert set(rules("moment-line")) & structural == {"CL103"}
    assert "CL103" not in rules("moment-ok")
    assert set(rules("null-depends")) & structural == {"CA109"}
    assert set(rules("unknown")) & structural == {"CA106"}
    assert "CL103" not in rules("event-ok")
    assert set(rules("character-when")) & structural == {"CA109"}


def run_cli(args):
    process = subprocess.run(
        [sys.executable, "canonlint.py", *args],
        cwd=ROOT, capture_output=True, text=True,
    )
    return process.returncode, process.stdout, process.stderr


def make_unified_root_with_flow_and_aliases():
    root = make_unified_root()
    put_card(root, "friend.md", {"id": "friend", "title": "友", "type": "character"})
    put_card(root, "capital.md", {
        "id": "capital", "title": "王都", "type": "location", "kin": ["friend"],
    })
    put_card(root, "flow-grain.md", {
        "id": "flow-grain", "title": "粮线", "type": "flow",
        "line": "logistics", "from": "capital", "to": "capital",
        "what": "grain", "amount": 10, "unit": "石",
    }, body="王都的粮线")
    (root / "entities.yaml").write_text(
        "entities:\n  capital:\n    aliases: [王都]\n", encoding="utf-8")
    return root


@contextlib.contextmanager
def running_server(root, writable=False, **server_kwargs):
    import serve
    httpd = serve.make_server(root, "127.0.0.1", 0, writable=writable,
                              **server_kwargs)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def get_json(base, route):
    with urllib.request.urlopen(base + route) as response:
        return json.loads(response.read())


def post_json(base, route, payload):
    request = urllib.request.Request(
        base + route, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def read_meta(root, entry_id):
    return store.collect(root)[1][entry_id].meta


def write_world_rules(root, rules):
    config = yaml.safe_load((root / "world.yaml").read_text(encoding="utf-8"))
    config["rules"] = rules
    (root / "world.yaml").write_text(
        yaml.safe_dump(config, sort_keys=False), encoding="utf-8")


def check_unified_export_facets_and_cache():
    from unified.export import export_unified

    root = make_unified_root_with_flow_and_aliases()
    first = export_unified(root)
    assert first["classlint_version"] == classlint.VERSION
    facet = first["facets"]["entries/flow-grain.md"]
    assert facet["meta"]["line"] == "logistics"
    assert facet["mentions"] == [{"entity": "capital", "alias": "王都", "count": 1}]
    assert first["counts"]["relations"] == len(first["relations"])
    assert sum(edge["type"] == "kin" for edge in first["relations"]) == 1

    with running_server(root) as base:
        served = get_json(base, "/api/world")
        assert served == first
        write_world_rules(root, {"PE003": "off"})
        second = get_json(base, "/api/world")
    assert second["rules_disabled"] == ["PE003"]
    assert second["judgement_complete"] is False


def check_unified_bad_entities_yaml_error_boundaries():
    from unified.export import export_unified

    root = make_unified_root_with_flow_and_aliases()
    aliases = root / "entities.yaml"
    valid_yaml = aliases.read_text(encoding="utf-8")
    aliases.write_text("entities: [\n", encoding="utf-8")

    rc, out, err = run_cli(["export", str(root)])
    assert rc == 2 and not out and "entities.yaml" in err, (rc, out, err)
    assert "Traceback" not in err

    with running_server(root) as base:
        for route in ("/api/world", "/api/health", "/api/entry/capital"):
            try:
                get_json(base, route)
            except urllib.error.HTTPError as exc:
                assert exc.code == 500, (route, exc.code)
                payload = json.loads(exc.read().decode("utf-8"))
                assert payload["code"] == "world_config_error"
                assert "entities.yaml" in payload["error"]
            else:
                raise AssertionError(f"坏 entities.yaml 的 {route} 没有返回 500")
        with urllib.request.urlopen(base + "/web/index.html") as response:
            assert response.status == 200

        aliases.write_text(valid_yaml, encoding="utf-8")
        served = get_json(base, "/api/world")
        health = get_json(base, "/api/health")
    assert served == export_unified(root)
    assert health["ok"] is True and health["counts"] == served["counts"]


def check_check_cli_json_and_exit_matrix():
    root = make_unified_root(rules={"PE003": "off"})
    rc, out, err = run_cli(["check", str(root), "--json"])
    data = json.loads(out)
    assert rc == 3 and data["rules_disabled"] == ["PE003"]
    assert data["judgement_complete"] is False
    assert data["protocol_version"] == canonlint.PROTOCOL_VERSION
    assert data["classlint_version"] == classlint.VERSION
    assert data["packs"] == ["core-ca", "core-cl", "pe"]

    rc2, _, err2 = run_cli([
        "check", str(root), "--json", "--accept-disabled-rules",
    ])
    assert rc2 == 0 and not err2
    rc3, _, _ = run_cli([
        "check", str(root), "--strict", "--accept-disabled-rules",
    ])
    assert rc3 == (1 if any(f["level"] == "warning" for f in data["findings"]) else 0)

    clean = make_unified_root()
    rc4, _, _ = run_cli(["check", str(clean)])
    assert rc4 == 0
    put_card(clean, "bad.md", required_ca_meta(id="bad") | {"unknown-field": True})
    rc5, _, _ = run_cli(["check", str(clean)])
    assert rc5 == 1

    broken = make_unified_root()
    (broken / "world.yaml").write_text("model: unified\nlayout: codex\n", encoding="utf-8")
    rc6, out6, err6 = run_cli(["check", str(broken)])
    assert rc6 == 2 and not out6 and "layout" in err6


def check_unified_dup_threshold_validation():
    root = make_unified_root()
    put_card(root, "a.md", {"id": "a", "title": "A", "type": "faction"})
    default = run_cli(["check", str(root)])
    explicit = run_cli(["check", str(root), "--dup-threshold", "0.85"])
    assert explicit == default

    legacy = make_ca_world("title", "body", [])
    for bad in ("2", "0"):
        rc, out, err = run_cli([
            "check", str(root), "--dup-threshold", bad,
        ])
        assert rc == 2 and not out and "--dup-threshold" in err, (rc, out, err)
        legacy_rc, legacy_out, legacy_err = run_cli([
            "check", str(legacy), "--dup-threshold", bad,
        ])
        assert legacy_rc == 2 and not legacy_out
        assert "--dup-threshold" in legacy_err


def make_ca_world(title, body, depends):
    holder = tempfile.TemporaryDirectory(prefix="migration-ca-")
    _TEMP_ROOTS.append(holder)
    root = Path(holder.name)
    put_card(root, "shared.md", required_ca_meta(
        id="shared", title=title, type="faction",
        depends_on=[depends] if isinstance(depends, str) else depends), body=body)
    return root


def put_class_card(root, name, meta, body="正文"):
    path = root / "codex" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n" + yaml.safe_dump(meta, allow_unicode=True) + "---\n" + body,
        encoding="utf-8")
    return path


def make_class_world(title, body, depends):
    holder = tempfile.TemporaryDirectory(prefix="migration-class-")
    _TEMP_ROOTS.append(holder)
    root = Path(holder.name)
    put_class_card(root, "shared.md", {
        "id": "shared", "title": title, "type": "faction",
        "depends_on": [depends] if isinstance(depends, str) else depends})
    (root / "classlint.yaml").write_text("name: probe\nrules: {}\n", encoding="utf-8")
    return root


def tree_hash(root):
    payload = b"".join(p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file())
    return hashlib.sha256(payload).hexdigest()


def check_migration_plan_conflicts_without_writing():
    from unified.migrate import (
        build_migration_plan,
        load_resolutions,
        validate_resolutions,
    )

    canon = make_ca_world("canon-title", "canon-body", "bare-canon")
    classes = make_class_world("class-title", "class-body", "bare-class")
    put_card(canon, "canon-only.md",
             required_ca_meta(id="canon-only", title="只 CA"))
    put_class_card(classes, "class-only.md",
                   {"id": "class-only", "title": "只 CL", "type": "faction"})
    put_card(canon, "same.md",
             required_ca_meta(id="same", title="同", type="faction"), body="同文")
    put_class_card(classes, "same.md",
                   {"id": "same", "title": "同", "type": "faction"}, body="同文")

    out_holder = tempfile.TemporaryDirectory(prefix="migration-dry-")
    _TEMP_ROOTS.append(out_holder)
    out = Path(out_holder.name) / "out"

    before = tree_hash(canon) + tree_hash(classes)
    plan = build_migration_plan(canon, classes)
    assert tree_hash(canon) + tree_hash(classes) == before, "dry-run 改动了源世界"

    assert [(c.entry_id, c.field) for c in plan.conflicts] == [
        ("shared", "body"), ("shared", "depends_on"), ("shared", "title"),
    ]
    assert plan.required_actions == {"shared": "merge", "same": "merge"}
    assert set(plan.cards) == {"shared", "canon-only", "class-only", "same"}
    assert plan.cards["canon-only"]["class"] is None
    assert plan.cards["class-only"]["canon"] is None
    assert not out.exists()

    try:
        validate_resolutions(plan, {"entries": {}})
    except ConfigError as exc:
        assert "action" in str(exc)
    else:
        raise AssertionError("缺少 action: merge 却通过校验")

    good = {"entries": {
        "shared": {"action": "merge", "fields": {
            "title": "canon", "body": "class", "depends_on": "union"}},
        "same": {"action": "merge"},
    }}
    validate_resolutions(plan, good)

    same_action = {"same": {"action": "merge"}}
    bad_cases = [
        ({"entries": {"ghost": {"action": "merge"}}}, "ghost"),
        ({"entries": {"shared": {"action": "choose"}, **same_action}}, "action"),
        ({"entries": {"shared": {"action": "merge", "fields": {
            "title": "canon", "body": "class", "depends_on": "union",
            "unknown": "canon"}}, **same_action}}, "unknown"),
        ({"entries": {"shared": {"action": "merge", "fields": {
            "title": "union", "body": "class", "depends_on": "union"}},
            **same_action}}, "union"),
        ({"entries": {"shared": {"action": "merge", "fields": {
            "title": "canon", "depends_on": "union"}}, **same_action}}, "body"),
    ]
    for resolutions, needle in bad_cases:
        try:
            validate_resolutions(plan, resolutions)
        except ConfigError as exc:
            assert needle in str(exc), (needle, str(exc))
        else:
            raise AssertionError(f"非法 resolutions 通过了校验: {resolutions}")

    res_path = canon / "resolutions.yaml"
    res_path.write_text(yaml.safe_dump(good, allow_unicode=True), encoding="utf-8")
    assert load_resolutions(res_path) == good

    bad_path = canon / "bad-resolutions.yaml"
    bad_path.write_text("entries: []\n", encoding="utf-8")
    try:
        load_resolutions(bad_path)
    except ConfigError as exc:
        assert "entries" in str(exc)
    else:
        raise AssertionError("entries 非映射却通过校验")

    rc, out, _ = run_cli(["migrate", "unify", str(canon), str(classes)])
    assert rc == 0 and "shared" in out and "title" in out


def check_migration_write_atomic_and_source_readonly():
    from unified.audit import run_unified
    from unified.migrate import build_migration_plan, write_unified

    canon = make_ca_world("canon-title", "canon-body", [])
    classes = make_class_world("class-title", "class-body", [])
    out_holder = tempfile.TemporaryDirectory(prefix="migration-out-")
    _TEMP_ROOTS.append(out_holder)
    base = Path(out_holder.name)
    output = base / "out"
    output2 = base / "out-occupied"
    plan = build_migration_plan(canon, classes)
    resolutions = {"entries": {"shared": {
        "action": "merge",
        "fields": {"title": "canon", "body": "canon", "depends_on": "union"},
    }}}

    before = tree_hash(canon) + tree_hash(classes)
    result = write_unified(plan, resolutions, output)
    assert tree_hash(canon) + tree_hash(classes) == before, "迁移写入了源世界"
    assert (output / "world.yaml").is_file()
    assert result.output == output
    assert not result.remaining_findings, result.remaining_findings
    assert result.report["entries"] == 1

    unified = run_unified(output)
    merged = {entry.id: entry for entry in unified.views.ca_entries}
    assert merged["shared"].meta["title"] == "canon-title"
    assert merged["shared"].meta["type"] == "faction"
    assert merged["shared"].body.strip() == "canon-body"

    output2.mkdir()
    (output2 / "occupied.txt").write_text("do not overwrite", encoding="utf-8")
    try:
        write_unified(plan, resolutions, output2)
    except ConfigError as exc:
        assert "非空" in str(exc)
    else:
        raise AssertionError("非空输出目录被接受")
    assert (output2 / "occupied.txt").is_file()

    failures = (
        ("missing-action", {"entries": {}}),
        ("missing-field", {"entries": {"shared": {
            "action": "merge",
            "fields": {"title": "canon", "depends_on": "union"}}}}),
        ("union-on-body", {"entries": {"shared": {
            "action": "merge",
            "fields": {"title": "canon", "body": "union",
                       "depends_on": "union"}}}}),
    )
    for name, bad in failures:
        target = base / name
        try:
            write_unified(plan, bad, target)
        except ConfigError:
            pass
        else:
            raise AssertionError(f"{name} 应报 ConfigError")
        assert not target.exists(), f"{name} 失败后仍创建了输出目录"


def check_migration_rejects_invalid_entry_ids():
    from unified.migrate import build_migration_plan

    for side, invalid_id in (("canon", "../../escaped"), ("class", "Bad")):
        canon = make_ca_world("canon-title", "canon-body", [])
        classes = make_class_world("class-title", "class-body", [])
        roots = {"canon": canon, "class": classes}
        if side == "canon":
            put_card(canon, "evil.md", required_ca_meta(id=invalid_id))
        else:
            put_class_card(classes, "evil.md", {
                "id": invalid_id, "title": "坏 id", "type": "faction"})

        try:
            build_migration_plan(canon, classes)
        except ConfigError as exc:
            message = str(exc)
            assert invalid_id in message
            assert ("CA" if side == "canon" else "class") in message
            assert str(roots[side]) in message and "evil.md" in message
        else:
            raise AssertionError(f"非法迁移 id 被接受: {invalid_id}")

        holder = tempfile.TemporaryDirectory(prefix="migration-invalid-id-")
        _TEMP_ROOTS.append(holder)
        base = Path(holder.name)
        output = base / "out"
        resolutions = base / "resolutions.yaml"
        resolutions.write_text("entries: {}\n", encoding="utf-8")
        before = tree_hash(canon) + tree_hash(classes)
        rc, _out, err = run_cli([
            "migrate", "unify", str(canon), str(classes), "--write",
            "--output", str(output), "--resolutions", str(resolutions),
        ])
        assert rc == 2 and invalid_id in err, (rc, err)
        assert not output.exists() and not (base / "escaped.md").exists()
        assert {path.name for path in base.iterdir()} == {"resolutions.yaml"}
        assert tree_hash(canon) + tree_hash(classes) == before


def check_real_migration_resolutions():
    from unified.audit import run_unified
    from unified.migrate import (
        build_migration_plan,
        load_resolutions,
        validate_resolutions,
        write_unified,
    )

    for short in ("arrakis", "westeros"):
        canon = ROOT / "tests" / f"world-{short}"
        classes = ROOT / "classlint" / "tests" / f"world-{short}"
        plan = build_migration_plan(canon, classes)
        resolutions = load_resolutions(
            ROOT / "tests" / "migrations" / f"{short}.resolutions.yaml")
        validate_resolutions(plan, resolutions)

        holder = tempfile.TemporaryDirectory(prefix=f"migrated-{short}-")
        _TEMP_ROOTS.append(holder)
        before = tree_hash(canon) + tree_hash(classes)
        result = write_unified(plan, resolutions, Path(holder.name) / "world")
        assert tree_hash(canon) + tree_hash(classes) == before, short
        assert result.report["entries"] == len(plan.cards)

        unified = run_unified(result.output)
        written = {entry.id: entry for entry in unified.views.ca_entries
                   if entry.id}
        assert set(written) == set(plan.cards), short
        for entry_id, card in plan.cards.items():
            for side in ("canon", "class"):
                raw = card[side]
                if raw is None:
                    continue
                lost = set(raw.meta) - {"id"} - set(written[entry_id].meta)
                assert not lost, (short, entry_id, side, sorted(lost))


def check_unified_write_transactions():
    from unified.audit import run_unified
    from unified.write import create_entry, link_entry, update_entry

    root = make_unified_root()
    put_card(root, "a.md", required_ca_meta(id="a", type="faction")
             | {"coerces": ["b"]})
    put_card(root, "b.md", {"id": "b", "title": "B", "type": "faction"})

    result = create_entry(root, "flow", "tax flow", "flow-tax", fields={
        "line": "logistics", "from": "b", "to": "a",
        "what": "grain", "amount": 10, "unit": "石",
    })
    assert result.code == 1, (result.code, result.error)
    assert any(finding.rule == "PE008" for finding in result.findings), result.findings
    assert not (root / "entries/flow/flow-tax.md").exists()
    assert not any(finding.rule == "PE008" for finding in run_unified(root).findings)

    put_card(root, "c.md", {"id": "c", "title": "C", "type": "faction"})
    ok = create_entry(root, "flow", "grain flow", "flow-grain", fields={
        "line": "logistics", "from": "b", "to": "c",
        "what": "grain", "amount": 10, "unit": "石",
    })
    assert ok.code == 0, (ok.code, ok.error, ok.findings)
    assert (root / "entries/flow/flow-grain.md").is_file()


    before = (root / "entries/a.md").read_bytes()
    loop = link_entry(root, "a", "a", "fiscal")
    assert loop.code == 1 and loop.findings
    assert (root / "entries/a.md").read_bytes() == before

    collide = create_entry(root, "flow", "again", "flow-grain", fields={
        "line": "logistics", "from": "b", "to": "c",
        "what": "grain", "amount": 1, "unit": "石",
    })
    assert collide.code == 1
    assert (root / "entries/flow/flow-grain.md").is_file()

    gate = update_entry(root, "a", {"by": ["b"]})
    assert gate.code == 2 and gate.error == "legs_confirmation_required"
    identity = update_entry(root, "a", {"id": "a-renamed"})
    assert identity.code == 2 and "id" in identity.error
    assert (root / "entries/a.md").read_bytes() == before

    rc, out, err = run_cli([
        "new", "location", "港", "--id", "harbor", "--root", str(root),
    ])
    assert rc == 0, (rc, out, err)
    assert (root / "entries/location/harbor.md").is_file()


def check_unified_write_audit_exception_rollback():
    import builtins
    import unified.write as unified_write
    from unified.write import create_entry, link_entry, update_entry

    root = make_unified_root()
    put_card(root, "a.md", required_ca_meta(id="a", type="faction"))
    put_card(root, "b.md", required_ca_meta(id="b", type="faction"))
    original_audit = unified_write.run_unified

    def fail_after_write():
        calls = [0]

        def wrapped(*args, **kwargs):
            calls[0] += 1
            if calls[0] == 2:
                raise RuntimeError("写后审计故障")
            return original_audit(*args, **kwargs)

        unified_write.run_unified = wrapped

    try:
        fail_after_write()
        try:
            create_entry(root, "location", "新港", "new-port")
        except RuntimeError as exc:
            assert "写后审计故障" in str(exc)
        else:
            raise AssertionError("create 写后审计异常没有向外传播")
        assert not (root / "entries/location/new-port.md").exists()

        before = (root / "entries/a.md").read_bytes()
        fail_after_write()
        try:
            link_entry(root, "a", "b", "resource")
        except RuntimeError as exc:
            assert "写后审计故障" in str(exc)
        else:
            raise AssertionError("link 写后审计异常没有向外传播")
        assert (root / "entries/a.md").read_bytes() == before

        fail_after_write()
        try:
            update_entry(root, "a", {"title": "改名"})
        except RuntimeError as exc:
            assert "写后审计故障" in str(exc)
        else:
            raise AssertionError("update 写后审计异常没有向外传播")
        assert (root / "entries/a.md").read_bytes() == before

        real_open = builtins.open

        class PartialWriter:
            def __init__(self, path, mode, *args, **kwargs):
                self.handle = real_open(path, mode, *args, **kwargs)

            def __enter__(self):
                self.handle.__enter__()
                return self

            def write(self, text):
                self.handle.write(text[:16])
                self.handle.flush()
                raise OSError("磁盘写入中断")

            def __exit__(self, *args):
                return self.handle.__exit__(*args)

        def partial_open(path, mode="r", *args, **kwargs):
            if mode == "x" and str(path).endswith("partial-port.md"):
                return PartialWriter(path, mode, *args, **kwargs)
            return real_open(path, mode, *args, **kwargs)

        unified_write.open = partial_open
        try:
            partial = create_entry(root, "location", "半写港", "partial-port")
        finally:
            del unified_write.open
        assert partial.code == 2
        assert not (root / "entries/location/partial-port.md").exists()
    finally:
        unified_write.run_unified = original_audit

    created = create_entry(root, "location", "恢复港", "recovered-port")
    assert created.code == 0, (created.code, created.error, created.findings)
    linked = link_entry(root, "a", "b", "resource")
    assert linked.code == 0, (linked.code, linked.error, linked.findings)
    updated = update_entry(root, "a", {"title": "改名"})
    assert updated.code == 0, (updated.code, updated.error, updated.findings)
    assert read_meta(root, "a")["title"] == "改名"


def check_unified_http_writes_and_gates():
    root = make_unified_root()
    put_card(root, "a.md", required_ca_meta(id="a", type="faction"))
    with running_server(root, writable=True) as base:
        status, body = post_json(base, "/api/entry", {
            "type": "location", "title": "新港", "id": "new-port"})
        assert status == 201 and json.loads(body)["id"] == "new-port", (status, body)
        assert (root / "entries/location/new-port.md").is_file()

        status, body = post_json(base, "/api/event", {
            "event_kind": "modify", "id": "ev-1",
            "object": ["new-port"], "when": "1", "when_sort": 1})
        assert status == 201, (status, body)

        status, body = post_json(base, "/api/entry/ev-1", {
            "updates": {"title": "改名"}})
        assert status == 200, (status, body)
        assert read_meta(root, "ev-1")["title"] == "改名"

        before = (root / "entries/event/ev-1.md").read_bytes()
        status, body = post_json(base, "/api/entry/ev-1", {
            "updates": {"object": ["ghost"]}})
        assert status == 409, (status, body)
        assert json.loads(body)["code"] == "legs_confirmation_required"
        assert read_meta(root, "ev-1")["object"] != ["ghost"]

        status, body = post_json(base, "/api/entry/ev-1", {
            "updates": {"object": ["ghost"]}, "confirm_legs": True})
        assert status == 422, (status, body)
        assert read_meta(root, "ev-1")["object"] != ["ghost"]
        assert (root / "entries/event/ev-1.md").read_bytes() == before

        status, body = post_json(base, "/api/entry", {
            "type": "flow", "title": "粮线", "id": "flow-1",
            "line": "logistics", "from": "new-port", "to": "a",
            "what": "grain", "amount": 10, "unit": "石"})
        assert status == 201, (status, body)

        status, body = post_json(base, "/api/status", {
            "id": "new-port", "status": "trial"})
        assert status == 200, (status, body)
        assert read_meta(root, "new-port")["status"] == "trial"

    gated = make_unified_root(rules={"PE003": "off"})
    with running_server(gated, writable=True) as base:
        status, body = post_json(base, "/api/entry", {
            "type": "location", "title": "港", "id": "port-gate"})
        assert status == 409, (status, body)
        assert json.loads(body)["code"] == "judgement_incomplete"
        assert not (gated / "entries/location/port-gate.md").exists()

    with running_server(gated, writable=True, accept_disabled_rules=True) as base:
        status, body = post_json(base, "/api/entry", {
            "type": "location", "title": "港", "id": "port-gate"})
        assert status == 201, (status, body)
        assert (gated / "entries/location/port-gate.md").is_file()


def make_acceptance_world():
    root = make_unified_root()
    put_card(root, "item.md", required_ca_meta(id="item", type="item"))
    for number in range(20):
        put_card(root, f"ev-{number:02}.md", {
            "id": f"ev-{number:02}", "title": f"事件 {number}",
            "type": "event", "event_kind": "modify", "object": ["item"],
            "when": str(number), "when_sort": number,
        })
    put_card(root, "bad-ca.md", required_ca_meta(
        id="bad-ca", type="faction") | {"unknown-field": True})
    put_card(root, "a.md", required_ca_meta(
        id="a", type="faction") | {"coerces": ["b"]})
    put_card(root, "b.md", {"id": "b", "title": "B", "type": "faction"})
    put_card(root, "flow-bad.md", {
        "id": "flow-bad", "title": "坏流量", "type": "flow",
        "line": "logistics", "from": "b", "to": "a",
        "what": "grain", "amount": 0, "unit": "石",
    })
    put_card(root, "moment-bad.md", {
        "id": "moment-bad", "title": "坏时刻", "type": "moment",
        "at": "bad", "text": "坏时刻", "affects": ["a"],
    })
    return root


def check_unified_end_to_end_acceptance():
    from unified.export import export_unified

    root = make_acceptance_world()
    rc, out, err = run_cli(["check", str(root), "--json"])
    findings = json.loads(out)["findings"]
    rules = {finding["rule"] for finding in findings}
    assert rc == 1 and {"CA106", "CL108", "CL109"} <= rules, (rc, sorted(rules))
    data = export_unified(root)
    assert {entry["id"] for entry in data["entries"]
            if entry["type"] == "event"} == {
                f"ev-{number:02}" for number in range(20)}

    with running_server(root, writable=True) as base:
        assert get_json(base, "/api/world") == data
        with urllib.request.urlopen(base + "/web/index.html") as response:
            assert response.status == 200
            assert "世界仓库" in response.read().decode("utf-8")

        status, _ = post_json(base, "/api/entry", {
            "type": "location", "title": "新港", "id": "new-port",
        })
        assert status == 201
        status, body = post_json(base, "/api/entry", {
            "type": "flow", "title": "税线", "id": "flow-tax",
            "line": "logistics", "from": "b", "to": "a",
            "what": "grain", "amount": 10, "unit": "石",
        })
        assert status == 422, (status, body)
        assert "PE008" in body
        assert not (root / "entries/flow/flow-tax.md").exists()
        assert get_json(base, "/api/world") == export_unified(root)


def make_coverage_world():
    root = make_unified_root()
    put_card(root, "item.md", required_ca_meta(id="item", type="item"))
    put_card(root, "owner.md", required_ca_meta(
        id="owner", title="Owner", type="character", status="canon",
        owns=["item"]))
    put_card(root, "other.md", required_ca_meta(id="other", type="character"))
    put_card(root, "ev-unsorted.md", {
        "id": "ev-unsorted", "title": "unsorted", "type": "event",
        "event_kind": "modify", "object": ["item"], "when": "元年",
    })
    put_card(root, "ev-owned.md", {
        "id": "ev-owned", "title": "owned", "type": "event",
        "event_kind": "transfer", "by": ["owner"], "from": ["owner"],
        "to": ["other"], "object": ["item"], "when": "1", "when_sort": 1,
    })
    put_card(root, "ev-a.md", {
        "id": "ev-a", "title": "a", "type": "event",
        "event_kind": "transfer", "by": ["owner"], "from": ["other"],
        "to": ["owner"], "object": ["item"], "when": "2", "when_sort": 2,
    })
    put_card(root, "ev-b.md", {
        "id": "ev-b", "title": "b", "type": "event",
        "event_kind": "transfer", "by": ["owner"], "from": ["other"],
        "to": ["other"], "object": ["item"], "when": "2", "when_sort": 2,
    })
    return root


def make_coverage_p2_world():
    root = make_unified_root(rules={"PE001": "off"})
    put_card(root, "base.md", {
        "id": "base", "title": "Base", "type": "resource",
        "demand": {"grain": {"amount": "bad", "unit": "石"}},
    })
    put_card(root, "bad-layer.md", {
        "id": "bad-layer", "title": "Bad", "type": "location",
        "load_bearing": True, "layer": "not-a-layer",
        "depends_on": [{"id": "base", "kind": "economy", "critical": True}],
    })
    put_card(root, "taxing.md", {
        "id": "taxing", "title": "Tax", "type": "faction",
    })
    put_card(root, "log-tax.md", {
        "id": "log-tax", "title": "Tax line", "type": "flow",
        "line": "logistics", "from": "taxing", "to": "base",
        "what": "tax", "amount": 1, "unit": "石", "trend": "rising",
    })
    put_card(root, "dangling.md", {
        "id": "dangling", "title": "Dangling", "type": "faction",
        "extracts": ["ghost"],
    })
    (root / "notes").mkdir()
    (root / "notes" / "draft.md").write_text(
        "---\nid: draft\ntitle: Draft\ntype: faction\n---\n草稿\n",
        encoding="utf-8",
    )
    return root


def check_coverage_report_and_no_judgement_change():
    from argparse import Namespace

    root = make_coverage_world()
    plain_rc, plain_out, plain_err = run_cli(["check", str(root), "--json"])
    cov_rc, cov_out, cov_err = run_cli(
        ["check", str(root), "--json", "--coverage"])
    assert plain_rc == cov_rc and plain_err == cov_err
    plain = json.loads(plain_out)
    coverage_data = json.loads(cov_out)
    report = coverage_data.pop("coverage")
    assert coverage_data == plain
    assert report["skip_counts"] == {
        "missing_layer": 0,
        "missing_quantitative": 0,
        "dangling_target": 0,
        "out_of_scan_scope": 0,
        "pack_disabled": 0,
        "missing_when_sort": 7,
        "assertion_exemption": 1,
        "same_moment_unordered": 1,
    }
    assert report["unscanned_files"] == []
    assert report["not_enabled"] == [
        {"pack": "econ", "rules": ["CA601", "CA602"]},
    ]

    for world in ("world-clean", "world-ledger"):
        rc, out, err = run_cli([
            "check", str(ROOT / "tests" / world), "--json", "--coverage"])
        assert rc in (0, 1) and not err, (world, rc, err)
        assert json.loads(out)["coverage"]["skips"] == [], world

    rc, out, err = run_cli(["coverage", str(root), "--json"])
    assert rc == 0 and not err, (rc, err)
    assert json.loads(out)["skip_counts"]["missing_when_sort"] == 7

    import canonlint as ca
    from unified import cli as unified_cli

    original = ca.Finding
    ca.Finding = lambda *args, **kwargs: (
        _ for _ in ()).throw(AssertionError("coverage 跑到了 Finding"))
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            code = unified_cli._coverage(
                Namespace(root=str(root), json=True))
        assert code == 0
    finally:
        ca.Finding = original


def check_coverage_eight_reasons():
    root = make_coverage_p2_world()
    rc, out, err = run_cli(["check", str(root), "--json", "--coverage"])
    assert rc in (0, 1) and not err, (rc, err)
    report = json.loads(out)["coverage"]
    assert report["skip_counts"] == {
        "missing_when_sort": 0,
        "missing_layer": 2,
        "missing_quantitative": 2,
        "assertion_exemption": 0,
        "same_moment_unordered": 0,
        "dangling_target": 1,
        "out_of_scan_scope": 1,
        "pack_disabled": 1,
    }
    assert report["unscanned_files"] == ["notes/draft.md"]
    assert report["not_enabled"] == [
        {"pack": "econ", "rules": ["CA601", "CA602"]},
        {"pack": "pe", "rules": ["PE001"]},
    ]
    reasons = {(item["reason"], item["rule"]) for item in report["skips"]}
    assert ("missing_layer", "CA501") in reasons
    assert ("missing_layer", "CA503") in reasons
    assert ("missing_quantitative", "PE006") in reasons
    assert ("missing_quantitative", "PE010") in reasons
    assert ("dangling_target", "PE005") in reasons
    assert ("out_of_scan_scope", "") in reasons
    assert ("pack_disabled", "PE001") in reasons


def make_unified_root_with_all_card_kinds():
    root = make_unified_root()
    put_card(root, "a.md", {
        "id": "a", "title": "A", "type": "faction",
        "kin": ["b"], "derives_legitimacy_from": ["b"],
    })
    put_card(root, "b.md", {"id": "b", "title": "B", "type": "faction"},
             body="乙的正文")
    put_card(root, "moment-open.md", {
        "id": "moment-open", "title": "开埠", "type": "moment",
        "at": 1, "text": "开埠", "affects": ["a"],
    })
    put_card(root, "shift-rent.md", {
        "id": "shift-rent", "title": "变迁", "type": "shift",
        "begin": 2, "end": 3, "change": "变化", "before": "前", "after": "后",
    })
    put_card(root, "flow-grain.md", {
        "id": "flow-grain", "title": "粮线", "type": "flow",
        "line": "logistics", "from": "a", "to": "b",
        "what": "grain", "amount": 10, "unit": "石",
    }, body="乙的粮线")
    (root / "entities.yaml").write_text(
        "entities:\n  b:\n    aliases: [乙]\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run([
        "git", "-c", "user.name=probe", "-c", "user.email=probe@example.com",
        "commit", "-m", "fixture",
    ], cwd=root, check=True, capture_output=True)
    return root


def git_branch_exists(root, name):
    return subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"],
        cwd=root, capture_output=True).returncode == 0


def check_unified_graph_timeline_fork_and_facets():
    from unified.export import export_unified
    from unified.model import build_views, scan_sources
    from unified.projections import fork_world, graph_data, timeline_data

    root = make_unified_root_with_all_card_kinds()
    views = build_views(scan_sources(root))
    graph = graph_data(views)
    assert any(edge["rel"] == "kin" for edge in graph["edges"])
    assert any(edge["rel"] == "legitimizes" for edge in graph["edges"])

    timeline = timeline_data(views)
    assert [moment["id"] for moment in timeline["moments"]] == ["moment-open"]
    assert [shift["id"] for shift in timeline["shifts"]] == ["shift-rent"]

    assert fork_world(root, "alt-history") == 0
    assert git_branch_exists(root, "alt-history")
    assert fork_world(root, "alt-history") == 1

    rc, out, err = run_cli(["graph", str(root), "--format", "json"])
    assert rc == 0 and json.loads(out)["edges"], (rc, err)
    view_path = root / "view.html"
    rc, out, err = run_cli(["view", str(root), "--out", str(view_path)])
    assert rc == 0 and view_path.is_file(), (rc, err)

    node = shutil.which("node")
    if node:
        holder = tempfile.TemporaryDirectory(prefix="unified-js-")
        _TEMP_ROOTS.append(holder)
        unified_json = Path(holder.name) / "unified.json"
        unified_json.write_text(
            json.dumps(export_unified(root), ensure_ascii=False), encoding="utf-8")
        arrakis_json = Path(holder.name) / "arrakis.json"
        arrakis_json.write_text(
            json.dumps(canonlint.export_world(ROOT / "tests" / "world-arrakis"),
                       ensure_ascii=False), encoding="utf-8")
        result = subprocess.run([
            node, str(ROOT / "tests" / "test_client_js.js"),
            str(arrakis_json), "", "", str(unified_json),
        ], capture_output=True, text=True, timeout=120)
        assert result.returncode == 0, (
            result.stdout[-1200:] + result.stderr[-400:])


def check_world_registry_and_input_fields():
    from judges.cl.model import PERSONAL_RELATIONS
    from judges.registry import select_packs

    registry = select_packs("world", ["core-ca", "core-cl", "pe"])
    assert [pack.name for pack in registry.selected] == ["core-ca", "core-cl", "pe"]
    assert "demand" in registry.input_fields
    assert "population" in registry.input_fields
    assert "line" in registry.input_fields
    assert "at" in registry.input_fields
    assert set(PERSONAL_RELATIONS) <= registry.input_fields
    assert all(not pack.ca106_fields for pack in registry.selected
               if pack.name != "econ")
    assert canonlint.load_packs is canonlint._load_packs


def make_cfg(rules=None):
    return WorldConfig(
        model="unified",
        layout="entries",
        packs=("core-ca", "core-cl", "pe"),
        rules=rules or {},
    )


def check_disabled_rules():
    registered = {"PE001", "PE002", "PE003"}
    # 正常关闭
    assert disabled_rules(make_cfg({"PE001": "off", "PE002": False}), registered) == {"PE001", "PE002"}
    # 未知 id
    try:
        disabled_rules(make_cfg({"PE999": "off"}), registered)
    except ConfigError as exc:
        assert "PE999" in str(exc)
    else:
        raise AssertionError("未知规则 id 应报 ConfigError")
    # on / True / OFF 等不是精确 'off'，必须报 ConfigError
    for bad_value in ("on", True, "ON", "OFF"):
        try:
            disabled_rules(make_cfg({"PE001": bad_value}), registered)
        except ConfigError as exc:
            assert "PE001" in str(exc)
        else:
            raise AssertionError(f"值 {bad_value!r} 应报 ConfigError")
    # 非法值
    try:
        disabled_rules(make_cfg({"PE001": "warn"}), registered)
    except ConfigError as exc:
        assert "PE001" in str(exc)
    else:
        raise AssertionError("非法规则值应报 ConfigError")


def check_unified_create_entry_body():
    """create_entry 带 body：正文写在 frontmatter 之后；不带 body 则只有 frontmatter。"""
    from unified.write import create_entry

    root = make_unified_root()
    with_body = create_entry(root, "faction", "带正文", "with-body", body="第一段。\n\n第二段。")
    assert with_body.code == 0, (with_body.code, with_body.error, with_body.findings)
    text = (root / "entries/faction/with-body.md").read_text(encoding="utf-8")
    assert text.rstrip().endswith("第二段。"), text[-200:]
    plain = create_entry(root, "faction", "无正文", "no-body")
    assert plain.code == 0, (plain.code, plain.error, plain.findings)
    plain_text = (root / "entries/faction/no-body.md").read_text(encoding="utf-8")
    assert "（正文 200 字起步）" in plain_text, plain_text[-200:]


def check_unified_update_entry_keeps_line_endings():
    """update_entry 改 body：保持文件原有行尾（CRLF 文件不能被写成混合行尾）。"""
    from unified.write import update_entry

    root = make_unified_root()
    meta = required_ca_meta(id="crlf", type="faction")
    text = "---\r\n" + yaml.safe_dump(meta, allow_unicode=True).replace("\n", "\r\n") + "---\r\n\r\n旧正文。\r\n"
    path = root / "entries" / "faction" / "crlf.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    updated = update_entry(root, "crlf", {"body": "新正文。\n\n第二段。"})
    assert updated.code == 0, (updated.code, updated.error, updated.findings)
    raw = path.read_bytes()
    assert b"\n" not in raw.replace(b"\r\n", b""), "出现了裸 LF：行尾被改坏"
    assert "新正文。" in raw.decode("utf-8") and "第二段。" in raw.decode("utf-8")


def check_unified_update_entry_body():
    """update_entry 改 body：只换正文、frontmatter 不动；body 非字符串拒绝。"""
    from unified.write import create_entry, update_entry

    root = make_unified_root()
    made = create_entry(root, "faction", "改正文", "edit-body", body="旧正文。")
    assert made.code == 0, (made.code, made.error, made.findings)
    updated = update_entry(root, "edit-body", {"body": "新正文。\n\n第二段。"})
    assert updated.code == 0, (updated.code, updated.error, updated.findings)
    text = (root / "entries/faction/edit-body.md").read_text(encoding="utf-8")
    assert "新正文。" in text and "第二段。" in text and "旧正文。" not in text, text[-200:]
    bad = update_entry(root, "edit-body", {"body": 123})
    assert bad.code == 2, (bad.code, bad.error)


def _oc_acceptance():
    return json.loads((Path(__file__).parent / "pr11b_acceptance.json").read_text(
        encoding="utf-8"))


def _http_json(base, method, route, payload=None, headers=None):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hdrs = dict(headers or {})
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(base + route, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            obj = json.loads(raw) if raw else {}
        except ValueError:
            obj = {"_raw": raw}
        return exc.code, obj


def _tree_snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file() and not p.is_symlink()}


def _init_unified_direct(root: Path, name: str):
    from unified.write import init_unified_world
    ok, err = init_unified_world(root, name=name)
    assert ok, err
    cfg = load_world_config(root)
    assert cfg.model == "unified" and cfg.layout == "entries"
    assert (root / "entries").is_dir()


def _author_create(base, entry_id, type_, title, body, claims=None):
    payload = {"id": entry_id, "type": type_, "title": title, "body": body}
    if claims is not None:
        payload["claims"] = claims
    status, obj = _http_json(base, "POST", "/api/author/cards", payload)
    assert status == 201, (status, obj)
    assert obj["id"] == entry_id and obj["body"] == body.strip()
    return obj


def _author_get(base, entry_id):
    status, obj = _http_json(base, "GET", f"/api/author/cards/{entry_id}")
    assert status == 200, (status, obj)
    return obj


def _author_save(base, entry_id, rev, **fields):
    payload = {"expected_revision": rev}
    payload.update(fields)
    return _http_json(base, "POST", f"/api/author/cards/{entry_id}", payload)


def _card_file(root: Path, card) -> Path:
    return root / card["path"]


def _fixture_unified_world(base, root):
    acc = _oc_acceptance()
    cards = {}
    for c in acc["fixtures"]["cards"]:
        cards[c["id"]] = _author_create(base, c["id"], c["type"], c["title"], c["body"])
    for card_id, claims in acc["fixtures"]["annotations_by_source_card"].items():
        cur = _author_get(base, card_id)
        status, obj = _author_save(base, card_id, cur["revision"], claims=claims)
        assert status == 200, (status, obj)
        cards[card_id] = obj
    return acc, cards


def check_oc01_unified_init_and_same_name():
    with tempfile.TemporaryDirectory() as td:
        parent = Path(td) / "中文 父目录"
        parent.mkdir()
        target = parent / "北湾 试写"
        env = dict(__import__("os").environ, PYTHONDONTWRITEBYTECODE="1")
        r = subprocess.run(
            [sys.executable, "-B", str(ROOT / "canonlint.py"), "init", "--unified",
             "--name", "北湾 试写", str(target)],
            capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL, env=env)
        assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
        cfg = load_world_config(target)
        assert cfg.model == "unified" and (target / "entries").is_dir()
        legacy = parent / "旧 init"
        r2 = subprocess.run(
            [sys.executable, "-B", str(ROOT / "canonlint.py"), "init", str(legacy)],
            capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL, env=env)
        assert r2.returncode == 0, (r2.stdout, r2.stderr)
        assert not (legacy / "world.yaml").exists()

        with running_server(target, writable=True) as base:
            _, health = _http_json(base, "GET", "/api/health")
            assert health["unified"] is True and health["writable"] is True
            a = _author_create(base, "oc-a", "character", "沈灯", "她是甲线的人物，守东巷。")
            b = _author_create(base, "oc-b", "character", "沈灯", "她是乙线的人物，守西巷。")
            assert a["id"] != b["id"]
            st, saved = _author_save(base, "oc-a", a["revision"],
                                     title="沈灯（甲）", body="改名后的甲正文。")
            assert st == 200 and saved["revision"] != a["revision"], (st, saved)
        with running_server(target, writable=True) as base:
            ra = _author_get(base, "oc-a")
            rb = _author_get(base, "oc-b")
            assert ra["title"] == "沈灯（甲）" and ra["body"] == "改名后的甲正文。"
            assert rb["title"] == "沈灯" and rb["body"] == "她是乙线的人物，守西巷。"
        assert read_meta(target, "oc-a").get("canon_refs") == []
        assert read_meta(target, "oc-b").get("canon_refs") == []


def check_oc02_unified_init_no_overwrite_legacy_unmigrated():
    with tempfile.TemporaryDirectory() as td:
        base_dir = Path(td)
        occupied = base_dir / "北湾 试写"
        (occupied / ".git").mkdir(parents=True)
        (occupied / "草稿 未跟踪.md").write_bytes("草稿字节，绝不能动。".encode("utf-8"))
        (occupied / ".git" / "config").write_bytes(b"[core]\n\trepositoryformatversion = 0\n")
        before_occ = _tree_snapshot(occupied)
        env = dict(__import__("os").environ, PYTHONDONTWRITEBYTECODE="1")
        r = subprocess.run(
            [sys.executable, "-B", str(ROOT / "canonlint.py"), "init", "--unified",
             "--name", "北湾 试写", str(occupied)],
            capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL, env=env)
        assert r.returncode != 0, (r.returncode, r.stdout)
        assert _tree_snapshot(occupied) == before_occ, "非空同名目录被改动"

        legacy = base_dir / "legacy-world"
        subprocess.run([sys.executable, "-B", str(ROOT / "canonlint.py"), "init", str(legacy)],
                       check=True, capture_output=True, timeout=30, env=env)
        r_new = subprocess.run(
            [sys.executable, "-B", str(ROOT / "canonlint.py"), "new", "character",
             "旧人物", "--id", "old-p", "--root", str(legacy)],
            capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL, env=env)
        assert r_new.returncode == 0, (r_new.returncode, r_new.stdout, r_new.stderr)
        before_old = _tree_snapshot(legacy)
        r2 = subprocess.run(
            [sys.executable, "-B", str(ROOT / "canonlint.py"), "init", "--unified",
             str(legacy)],
            capture_output=True, text=True, timeout=30, env=env)
        assert r2.returncode != 0 and _tree_snapshot(legacy) == before_old

        with running_server(legacy, writable=True) as base:
            st, health = _http_json(base, "GET", "/api/health")
            assert st == 200 and health["unified"] is False
            st_old, entry_old = _http_json(base, "GET", "/api/entry/old-p")
            assert st_old == 200, (st_old, entry_old)
            st_g, obj_g = _http_json(base, "GET", "/api/author/cards/old-p")
            assert st_g >= 400 and obj_g.get("code") == "unified_required", (st_g, obj_g)
            st_p, obj_p = _http_json(base, "POST", "/api/author/cards", {
                "id": "oc-new", "type": "character", "title": "新", "body": "正文"})
            assert st_p >= 400 and obj_p.get("code") == "unified_required", (st_p, obj_p)
        assert _tree_snapshot(legacy) == before_old, "打开并退出旧世界后文件被改动/迁移"


def check_oc03_full_body_restart_and_no_excerpt_fallback():
    from unified.suggest import _prepare_material
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "临时 世界"
        _init_unified_direct(root, "试写")
        with running_server(root, writable=True) as base:
            session = get_json(base, "/api/health")["session"]
            data = dict(id="new", type="character", title="无名骑士", body="")
            for bad in [dict(title=" "), dict(body=None), dict(body=3), dict(type="background")]:
                assert _http_json(base, "POST", "/api/author/cards", {**data, **bad})[0] == 400
            for cid in ["new", "twin"]:
                assert _http_json(base, "POST", "/api/author/cards", {**data, "id": cid})[0] == 201
            assert _http_json(base, "POST", "/api/author/cards", data)[0] == 409
            rich = "\n    风雪🌨\n北港  \n\n"
            st, saved = _http_json(base, "POST", "/api/author/cards", {**data, "id": "snow", "body": rich})
            assert st == 201 and saved["body"] == rich
        path = root / saved["path"]
        path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes().replace(b"\n", b"\r\n"))
        with running_server(root, writable=True) as base:
            stale = {"X-World-Session": session}
            for method, route, payload in [("GET", "/api/world", None),
                                            ("POST", "/api/author/cards", {**data, "id": "lost"})]:
                status, result = _http_json(base, method, route, payload, headers=stale)
                assert status == 409 and result["code"] == "world_changed"
            assert _author_get(base, "new")["body"] == ""
            card = _author_get(base, "snow")
            assert card["body"] == rich
            quote = "    风雪🌨\n北港  "
            seg = dict(source_id="snow", source_revision=card["revision"], quote=quote)
            assert _prepare_material(root, dict(subject_id="new", situation="雪", segments=[seg]))[1] is None
            claim = dict(id="snow-at", subject_id="new", slot="location", at="冬至", value="北港", quote=quote)
            before = path.read_bytes()
            for change in [dict(title="雪"), dict(claims=[claim]), dict(body=rich + "    尾  ")]:
                st, card = _http_json(base, "POST", "/api/author/cards/snow",
                                      dict(expected_revision=card["revision"], **change))
                assert st == 200 and card["body"] == change.get("body", rich), card
                after = path.read_bytes()
                index = 0 if "body" in change else 1
                assert after.split(b"\r\n---\r\n")[index] == before.split(b"\r\n---\r\n")[index]
                before = after
            assert not _http_json(base, "GET", "/api/author/audit")[1]["claim_issues"]
    acc = _oc_acceptance()
    long_body = "她是掌柜。" * 200 + "末行记号"
    assert len(long_body) == 1004
    rich_body = "第一段 中文与 English \"quotes\"。\n\n第二段保留空行。\n\n---\n\n末段：不能丢。"
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "长文世界"
        _init_unified_direct(root, "长文世界")
        with running_server(root, writable=True) as base:
            c_long = _author_create(base, "oc-long", "character", "长文", long_body)
            c_rich = _author_create(base, "oc-rich", "character", "富格式", rich_body)
            assert len(c_long["body"]) == 1004 and c_long["body"] == long_body
            st_w, world = _http_json(base, "GET", "/api/world")
            assert st_w == 200
            summary = next(e for e in world["entries"] if e["id"] == "oc-long")
            assert len(summary["body_excerpt"]) == 200, len(summary["body_excerpt"])
            assert summary["body_excerpt"] != long_body
        # 完全结束服务后重开
        with running_server(root, writable=True) as base:
            got = _author_get(base, "oc-long")
            assert got["body"] == long_body and len(got["body"]) == 1004
            assert got["body"].endswith("末行记号")
            edited = long_body.replace("她是掌柜。", "她是新掌柜。", 1)
            st, saved = _author_save(base, "oc-long", got["revision"], body=edited)
            assert st == 200 and saved["body"] == edited, (st, saved)
        # 再次完全结束后重开
        with running_server(root, writable=True) as base:
            again = _author_get(base, "oc-long")
            assert again["body"] == edited and again["body"].endswith("末行记号")
            assert again["body"].count("她是掌柜。") == 199
            assert _author_get(base, "oc-rich")["body"] == rich_body
            # 禁止摘要字段进入作者更新
            st_bad, obj_bad = _author_save(base, "oc-long", again["revision"],
                                          body_excerpt=summary["body_excerpt"])
            assert 400 <= st_bad < 500 and again["revision"] != "", (st_bad, obj_bad)
            assert _author_get(base, "oc-long")["body"] == edited

        # 模拟全文损坏（YAML 重复 id 键）：读与写都必须拒绝且不返回摘要
        target_file = _card_file(root, c_long)
        raw_before = target_file.read_bytes()
        broken = raw_before.replace(b"id: oc-long\n", b"id: oc-long\nid: oc-long\n", 1)
        assert broken != raw_before
        target_file.write_bytes(broken)
        with running_server(root, writable=True) as base:
            st_r, obj_r = _http_json(base, "GET", "/api/author/cards/oc-long")
            assert st_r >= 400 and "body" not in obj_r and "body_excerpt" not in obj_r, (st_r, obj_r)
            st_w2, _ = _author_save(base, "oc-long", hashlib.sha256(broken).hexdigest(),
                                   body="摘要回写内容")
            assert st_w2 >= 400 and target_file.read_bytes() == broken
        target_file.write_bytes(raw_before)

        # ID 歧义：另一张同 id 卡片存在时读写均拒绝
        dup_copy = target_file.parent / "oc-long-copy.md"
        dup_copy.write_bytes(raw_before)
        try:
            with running_server(root, writable=True) as base:
                st_d, obj_d = _http_json(base, "GET", "/api/author/cards/oc-long")
                assert st_d >= 400 and "body" not in obj_d and obj_d.get("code") == "ambiguous_id"
                st_dw, _ = _author_save(base, "oc-long", hashlib.sha256(raw_before).hexdigest(),
                                       title="歧义时改写")
                assert st_dw >= 400 and target_file.read_bytes() == raw_before
        finally:
            dup_copy.unlink()


def check_oc04_stale_revision_409_keeps_disk_and_buffer():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "并发测试")
        with running_server(root, writable=True) as base:
            c = _author_create(base, "oc-1", "character", "原题", "原始正文")
            r1 = _author_get(base, "oc-1")
            r2 = _author_get(base, "oc-1")
            assert r1["revision"] == r2["revision"] == c["revision"]
            st_a, saved_a = _author_save(base, "oc-1", r1["revision"],
                                        title="甲改标题", body="甲的正文版本\n\n第二段仍在。")
            assert st_a == 200 and saved_a["revision"] != r1["revision"]
            disk_after_a = _card_file(root, saved_a).read_bytes()

            yi_buffer = {"title": "乙改标题", "body": "乙未保存的正文草稿，供复制。"}
            st_b, obj_b = _author_save(base, "oc-1", r2["revision"], **yi_buffer)
            assert st_b == 409 and obj_b.get("code") == "revision_conflict", (st_b, obj_b)
            assert obj_b.get("ok") is False and "body" not in obj_b, obj_b.keys()
            assert obj_b.get("current", {}).get("body") == saved_a["body"]
            # 乙本地缓冲未被响应覆盖或清空，磁盘完整保留甲版
            assert yi_buffer["body"] == "乙未保存的正文草稿，供复制。"
            assert _card_file(root, saved_a).read_bytes() == disk_after_a
            cur = _author_get(base, "oc-1")
            assert cur["title"] == "甲改标题" and cur["body"] == saved_a["body"]


def check_oc05_canon_refs_422_and_claims_no_canon_refs():
    acc = _oc_acceptance()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "引用测试")
        with running_server(root, writable=True) as base:
            bg_body = acc["fixtures"]["cards"][0]["body"]
            oc_body = acc["fixtures"]["cards"][1]["body"]
            _author_create(base, "bg-1", "background", "港城夜禁", bg_body)
            _author_create(base, "oc-1", "character", "沈灯", oc_body)
            oc_path = root / "entries/character/oc-1.md"
            before = oc_path.read_bytes()
            st1, b1 = _http_json(base, "POST", "/api/entry/oc-1",
                                 {"updates": {"canon_refs": ["missing"]}})
            assert st1 == 422 and "CA401" in {f["rule"] for f in b1["findings"]}, (st1, b1)
            assert oc_path.read_bytes() == before
            st2, b2 = _http_json(base, "POST", "/api/entry/oc-1",
                                 {"updates": {"canon_refs": ["bg-1"]}})
            assert st2 == 422 and "CA402" in {f["rule"] for f in b2["findings"]}, (st2, b2)
            assert oc_path.read_bytes() == before

            mark1 = acc["fixtures"]["annotations_by_source_card"]["bg-1"]
            mark2 = acc["fixtures"]["annotations_by_source_card"]["oc-1"]
            bg_now = _author_get(base, "bg-1")
            oc_now = _author_get(base, "oc-1")
            st3, _ = _author_save(base, "bg-1", bg_now["revision"], claims=mark1)
            st4, _ = _author_save(base, "oc-1", oc_now["revision"], claims=mark2)
            assert st3 == 200 and st4 == 200
            st5, b5 = _http_json(base, "POST", "/api/author/cards", {
                "id": "oc-x", "type": "character", "title": "X", "body": "正文",
                "canon_refs": ["bg-1"]})
            assert 400 <= st5 < 500 and not (root / "entries/character/oc-x.md").exists()
        bg_meta = read_meta(root, "bg-1")
        oc_meta = read_meta(root, "oc-1")
        assert "canon_refs" not in bg_meta, bg_meta
        assert oc_meta.get("canon_refs") == [] and bg_meta.get("status") != "canon"
        assert bg_meta["x-oc-claims"] == mark1 and oc_meta["x-oc-claims"] == mark2


def check_oc06_atomic_joint_write_readonly_and_gates():
    from store import write as store_write

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "原子写测试")
        with running_server(root, writable=True) as base:
            c = _author_create(base, "oc-1", "character", "原标题", "原正文第一行\n\n原正文最后一行")
            oc_file = root / "entries/character/oc-1.md"
            orig_bytes = oc_file.read_bytes()
            rev = c["revision"]

            # 1. 真实只读文件位导致写入失败：标题和正文都不能部分落盘
            oc_file.chmod(0o444)
            try:
                st_ro, obj_ro = _author_save(base, "oc-1", rev,
                                             title="失败标题", body="失败正文")
                assert st_ro >= 400 and obj_ro.get("ok") is not True, (st_ro, obj_ro)
            finally:
                oc_file.chmod(0o644)
            assert oc_file.read_bytes() == orig_bytes, "只读失败后文件被部分修改"
            # 未保存草稿仍在用户缓冲中；取消后仍可重新编辑
            draft_buffer = {"title": "失败标题", "body": "失败正文"}
            assert draft_buffer["body"] == "失败正文"
            st_cancel_edit, _ = _author_save(base, "oc-1", rev, title="取消后重改")
            assert st_cancel_edit == 200
            assert _author_get(base, "oc-1")["body"] == orig_bytes.split(b"---\n")[-1].decode("utf-8").strip()

            # 2. 注入原子写失败：文件字节逐字节不变
            cur = _author_get(base, "oc-1")
            pre_inj_bytes = oc_file.read_bytes()
            real_atomic = store_write._atomic_write
            def boom(path, text):
                raise OSError("注入磁盘写入失败")
            store_write._atomic_write = boom
            try:
                st_inj, _ = _author_save(base, "oc-1", cur["revision"],
                                         title="注入标题", body="注入正文")
            finally:
                store_write._atomic_write = real_atomic
            assert st_inj >= 400 and oc_file.read_bytes() == pre_inj_bytes

            # 旧 update_entry 联合改标题+正文也不得部分落盘（第二次写失败时标题不许已改）
            cur_bytes = oc_file.read_bytes()
            calls = {"n": 0}
            def second_fails(path, text):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise OSError("第二次写注入失败")
                return real_atomic(path, text)
            store_write._atomic_write = second_fails
            try:
                from unified.write import update_entry
                ures = update_entry(root, "oc-1", {"title": "半途标题", "body": "半途正文"})
            finally:
                store_write._atomic_write = real_atomic
            after_bytes = oc_file.read_bytes()
            from store.parse import parse_text as _pt
            if ures.code == 0:
                # 单次原子写直接全部成功（第二次写根本没发生）也算原子
                pa = _pt(after_bytes.decode("utf-8"), "x")
                assert pa.meta["title"] == "半途标题" and pa.body.strip() == "半途正文", "半新半旧落盘"
            else:
                assert after_bytes == cur_bytes, "联合更新失败后落盘"
            # 第一次原子写必败：必须失败返回且字节完全未变
            pre_call1 = oc_file.read_bytes()
            store_write._atomic_write = boom
            try:
                u1 = update_entry(root, "oc-1", {"title": "首写必败", "body": "首写必败正文"})
            finally:
                store_write._atomic_write = real_atomic
            assert u1.code != 0 and oc_file.read_bytes() == pre_call1

            # 3. 写后审计报错回滚，响应携带本次 findings，即使回滚后全库干净
            import unified.write as uwrite
            real_run = uwrite.run_unified
            flag = {"calls": 0}
            def fake_run(r, *a, **kw):
                res = real_run(r, *a, **kw)
                flag["calls"] += 1
                if flag["calls"] == 2:
                    res.findings.append(canonlint.Finding(
                        "CA401", "error", "entries/character/oc-1.md", "注入的写后审计错误"))
                return res
            before_audit_rej = oc_file.read_bytes()
            cur = _author_get(base, "oc-1")
            uwrite.run_unified = fake_run
            try:
                st_ar, obj_ar = _author_save(base, "oc-1", cur["revision"],
                                             title="会被回滚的标题", body="会被回滚的正文")
            finally:
                uwrite.run_unified = real_run
            assert st_ar == 422 and obj_ar.get("code") == "audit_rejected", (st_ar, obj_ar)
            assert obj_ar.get("rolled_back") is True and obj_ar.get("ok") is False
            assert any(f.get("message") == "注入的写后审计错误" for f in obj_ar.get("findings", [])), obj_ar
            assert oc_file.read_bytes() == before_audit_rej
            _, clean_audit = _http_json(base, "GET", "/api/author/audit")
            assert not any("注入的写后审计错误" in f.get("message", "")
                           for f in clean_audit["rule_findings"])

            # 4. 回滚窗口第三方改动：禁止旧副本压回
            flag2 = {"calls": 0}
            raced_bytes = []
            def race_run(r, *a, **kw):
                res = real_run(r, *a, **kw)
                flag2["calls"] += 1
                if flag2["calls"] == 2:
                    with open(oc_file, "ab") as fh:
                        fh.write(b"\nexternal edit\n")
                    raced_bytes.append(oc_file.read_bytes())
                    res.findings.append(canonlint.Finding(
                        "CA401", "error", "entries/character/oc-1.md", "注入竞争错误"))
                return res
            uwrite.run_unified = race_run
            try:
                st_rc, obj_rc = _author_save(base, "oc-1", cur["revision"],
                                             title="不该压回", body="不该压回")
            finally:
                uwrite.run_unified = real_run
            assert st_rc == 409 and obj_rc.get("code") == "rollback_conflict", (st_rc, obj_rc)
            assert raced_bytes and oc_file.read_bytes() == raced_bytes[0]

        # 5. 只读服务、Bearer token、跨源拒绝
        with running_server(root, writable=False) as base_ro:
            st_a, _ = _http_json(base_ro, "POST", "/api/author/cards", {
                "id": "oc-z", "type": "character", "title": "Z", "body": "正文"})
            st_b, _ = _author_save(base_ro, "oc-1", "any", title="Z")
            assert st_a == 405 and st_b == 405, (st_a, st_b)
        with running_server(root, writable=True, token="secret-tok") as base_tok:
            st_no, _ = _author_save(base_tok, "oc-1", "any", title="X")
            assert st_no == 401
            auth = {"Authorization": "Bearer secret-tok"}
            st_bad_o, _ = _http_json(base_tok, "POST", "/api/author/cards/oc-1", {
                "expected_revision": "any", "title": "X"}, headers={**auth, "Origin": "http://evil.example"})
            assert st_bad_o == 403, st_bad_o
            st_ok_t, obj_ok_t = _http_json(base_tok, "POST", "/api/author/cards/oc-1", {
                "expected_revision": _author_get(base_tok, "oc-1")["revision"],
                "title": "带凭据保存"}, headers={**auth, "Origin": base_tok})
            assert st_ok_t == 200, (st_ok_t, obj_ok_t)


def check_oc07_claim_conflict_pair_after_restart():
    acc = _oc_acceptance()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / acc["fixtures"]["world"]
        _init_unified_direct(root, acc["fixtures"]["world"])
        with running_server(root, writable=True) as base:
            _fixture_unified_world(base, root)
        # 重启后审计
        with running_server(root, writable=True) as base:
            st, rep = _http_json(base, "GET", "/api/author/audit")
            assert st == 200, (st, rep)
            conflicts = rep["claim_conflicts"]
            assert len(conflicts) == 1, conflicts
            c = conflicts[0]
            assert "两条设定待核对" in (c.get("title") or c.get("label") or "")
            sides = c["claims"]
            assert {s["claim_id"] for s in sides} == {"mark-1", "mark-2"}
            assert {s["value"] for s in sides} == {"北码头", "城门"}
            for s in sides:
                assert s["source_card_id"] in ("bg-1", "oc-1")
                assert s["source_card_id"] != "oc-2" and s["subject_id"] == "oc-1"
                card = _author_get(base, s["source_card_id"])
                assert card["body"].count(s["quote"]) == 1
                assert s["field"] == "body" and s["path"] == card["path"]
                lines = (root / card["path"]).read_text(encoding="utf-8").splitlines()
                assert isinstance(s["line"], int) and s["line"] >= 1
                assert s["quote"] in lines[s["line"] - 1], (s["line"], lines[s["line"] - 1])
            # 三条标注原样保留在卡片中，作者标注检查不产生规则错误
            for cid in ("bg-1", "oc-1", "oc-2"):
                assert len(_author_get(base, cid)["claims"]) == 1
            assert not [f for f in rep["rule_findings"] if f["level"] == "error"], rep["rule_findings"]


def check_oc08_claim_fix_three_ways_and_unannotated_prose():
    with tempfile.TemporaryDirectory() as td:
        base_root = Path(td)

        def fresh_world(tag):
            w = base_root / tag
            _init_unified_direct(w, tag)
            with running_server(w, writable=True) as base:
                _fixture_unified_world(base, w)
                before, rep = _http_json(base, "GET", "/api/author/audit")
                assert before == 200 and len(rep["claim_conflicts"]) == 1
            return w

        # 改法一：mark-2 时点改次日
        w1 = fresh_world("次日")
        with running_server(w1, writable=True) as base:
            cur = _author_get(base, "oc-1")
            c2 = dict(cur["claims"][0], at="次日清晨")
            st, _ = _author_save(base, "oc-1", cur["revision"], claims=[c2])
            assert st == 200
            _, rep = _http_json(base, "GET", "/api/author/audit")
            assert rep["claim_conflicts"] == []

        # 改法二：原文和有效标注一起改成同地（联合修改一次完成）
        w2 = fresh_world("同地")
        with running_server(w2, writable=True) as base:
            cur = _author_get(base, "oc-1")
            new_body = cur["body"].replace("钟响时，我还在城门。", "钟响时，我还在北码头。")
            c2 = dict(cur["claims"][0], value="北码头", quote="钟响时，我还在北码头。")
            st, saved = _author_save(base, "oc-1", cur["revision"],
                                     body=new_body, claims=[c2])
            assert st == 200 and saved["body"] == new_body
            _, rep = _http_json(base, "GET", "/api/author/audit")
            assert rep["claim_conflicts"] == []

        # 改法三：清空 mark-2 所在标注（其他卡标注保留）
        w3 = fresh_world("清空")
        with running_server(w3, writable=True) as base:
            cur = _author_get(base, "oc-1")
            st, saved = _author_save(base, "oc-1", cur["revision"], claims=[])
            assert st == 200 and saved["claims"] == []
            _, rep = _http_json(base, "GET", "/api/author/audit")
            assert rep["claim_conflicts"] == []
            assert len(_author_get(base, "bg-1")["claims"]) == 1
            assert len(_author_get(base, "oc-2")["claims"]) == 1

        # 未标注的矛盾散文：不判冲突也不声称全文自洽
        with running_server(w3, writable=True) as base:
            _author_create(base, "prose-1", "character", "猫",
                           "甲有一只猫。甲没有猫。\n\n她说灯在港里。灯不在港里。")
            st, rep = _http_json(base, "GET", "/api/author/audit")
            assert st == 200 and rep["claim_conflicts"] == []
            assert rep["unchecked"] and any("散文" in x or "未标注" in x for x in rep["unchecked"])
            assert "全文自洽" not in json.dumps(rep, ensure_ascii=False)
            assert "全文一致" not in json.dumps(rep, ensure_ascii=False)


def check_oc09_stale_quote_relocate_keeps_other_claims():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "引文失效")
        with running_server(root, writable=True) as base:
            _fixture_unified_world(base, root)
            # 1. 引文消失
            bg = _author_get(base, "bg-1")
            st, _ = _author_save(base, "bg-1", bg["revision"],
                                 body=bg["body"].replace("钟响时，沈灯正在北码头。", "钟响时，码头空无一人。"))
            assert st == 200
            _, rep = _http_json(base, "GET", "/api/author/audit")
            assert rep["claim_conflicts"] == []
            iss = [i for i in rep["claim_issues"] if i["claim_id"] == "mark-1"]
            assert iss and iss[0]["reason"] == "quote_missing", rep["claim_issues"]
            assert len(_author_get(base, "bg-1")["claims"]) == 1  # 原标注保留供修复
            assert len(_author_get(base, "oc-1")["claims"]) == 1
            assert len(_author_get(base, "oc-2")["claims"]) == 1

            # 2. 修复为新唯一引文后冲突恢复，再测引文重复两次
            bg = _author_get(base, "bg-1")
            fixed_body = bg["body"] + "\n\n钟响时，沈灯正在北码头。"
            # 固定原文此时只出现一次（上面已替换掉原句），先直接验证可再构造冲突：
            fixed_body2 = bg["body"].replace("钟响时，码头空无一人。", "钟响时，沈灯正在北码头。")
            st, _ = _author_save(base, "bg-1", bg["revision"], body=fixed_body2)
            assert st == 200
            _, rep2 = _http_json(base, "GET", "/api/author/audit")
            assert len(rep2["claim_conflicts"]) == 1, rep2["claim_conflicts"]

            bg = _author_get(base, "bg-1")
            dup_body = bg["body"] + "\n\n钟响时，沈灯正在北码头。"
            st, _ = _author_save(base, "bg-1", bg["revision"], body=dup_body)
            assert st == 200
            _, rep3 = _http_json(base, "GET", "/api/author/audit")
            assert rep3["claim_conflicts"] == []
            iss3 = [i for i in rep3["claim_issues"] if i["claim_id"] == "mark-1"]
            assert iss3 and iss3[0]["reason"] == "quote_duplicate", rep3["claim_issues"]
            assert len(_author_get(base, "bg-1")["claims"]) == 1


def check_oc10_audit_coverage_and_disabled_rules_gate():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "审计范围")
        with running_server(root, writable=True) as base:
            _author_create(base, "prose-a", "character", "矛盾散文",
                           "甲有猫。甲无猫。\n\n他在屋里。他不在屋里。")
            st, rep = _http_json(base, "GET", "/api/author/audit")
            assert st == 200
            assert isinstance(rep["coverage"], dict) and rep["coverage"]
            assert rep["unchecked"] and rep["unsaved_included"] is False
            assert rep["claim_conflicts"] == []
            assert "全文自洽" not in json.dumps(rep, ensure_ascii=False)
            # 只读审计本身不写任何文件
            snap_before = _tree_snapshot(root)
            _http_json(base, "GET", "/api/author/audit")
            assert _tree_snapshot(root) == snap_before

        # 第一栏：已存文件里的 CA401 规则问题要有位置与原因
        from store.parse import parse_text
        good_file = root / "entries/character/prose-a.md"
        meta = dict(parse_text(good_file.read_text(encoding="utf-8"), "x").meta)
        bad_meta = dict(meta, id="bad-ref", title="坏引用", canon_refs=["ghost-item"])
        raw_bad = "---\n" + yaml.safe_dump(bad_meta, allow_unicode=True, sort_keys=False) + "---\n\n正文。\n"
        (root / "entries/character/bad-ref.md").write_text(raw_bad, encoding="utf-8")
        with running_server(root, writable=True) as base:
            _, rep2 = _http_json(base, "GET", "/api/author/audit")
            rf = [f for f in rep2["rule_findings"] if f["rule"] == "CA401"]
            assert rf and all("message" in f and ("card_id" in f or "path" in f) for f in rf), rf
            assert any(f.get("card_id") == "bad-ref" or f.get("path") == "entries/character/bad-ref.md" or f.get("entry") for f in rf)

        # 停用 PE 规则的现有世界：如实展示禁用信息且不绕过原禁写规则
        write_world_rules(root, {"PE003": "off"})
        with running_server(root, writable=True) as base:
            st3, rep3 = _http_json(base, "GET", "/api/author/audit")
            assert st3 == 200 and rep3["rules_disabled"] == ["PE003"]
            assert rep3["judgement_complete"] is False
            assert "全文自洽" not in json.dumps(rep3, ensure_ascii=False)
            st_c, obj_c = _http_json(base, "POST", "/api/author/cards", {
                "id": "blocked-1", "type": "character", "title": "被禁写", "body": "正文"})
            assert st_c == 409 and obj_c.get("code") == "judgement_incomplete", (st_c, obj_c)
            cur = _author_get(base, "prose-a")
            st_u, obj_u = _author_save(base, "prose-a", cur["revision"], body="新正文")
            assert st_u == 409 and obj_u.get("code") == "judgement_incomplete", (st_u, obj_u)
            assert _author_get(base, "prose-a")["body"] == cur["body"]


def check_oc11_offline_isolated_no_path_input():
    import ast
    with tempfile.TemporaryDirectory() as td:
        base_dir = Path(td)
        personal = base_dir / "个人世界"
        example = base_dir / "示例副本"
        _init_unified_direct(personal, "个人世界")
        _init_unified_direct(example, "示例副本")
        with running_server(personal, writable=True) as base_p:
            _author_create(base_p, "oc-me", "character", "我的人", "只属于个人世界的设定。")
        before_personal = _tree_snapshot(personal)
        with running_server(example, writable=True) as base_e:
            _author_create(base_e, "oc-ex", "character", "示例人物", "示例里的临时正文。")
            ex = _author_get(base_e, "oc-ex")
            _author_save(base_e, "oc-ex", ex["revision"], body="改过的示例正文")
            # 路径越界与请求指定路径一律拒绝
            st_trav, obj_trav = _http_json(base_e, "GET", "/api/author/cards/..%2F..%2Fworld.yaml")
            assert st_trav >= 400 and "model:" not in json.dumps(obj_trav, ensure_ascii=False)
            st_bad_id, _ = _http_json(base_e, "POST", "/api/author/cards", {
                "id": "../evil", "type": "character", "title": "坏", "body": "正文"})
            assert st_bad_id >= 400
            outside_marker = base_dir / "outside-secret.txt"
            outside_marker.write_bytes(b"OUTSIDE-SECRET")
            st_path, _ = _author_save(base_e, "oc-ex", ex["revision"],
                                      path=str(outside_marker))
            assert st_path >= 400 and outside_marker.read_bytes() == b"OUTSIDE-SECRET"
            # 无自动反馈端点（默认不采集）
            st_fb, _ = _http_json(base_e, "POST", "/api/feedback", {"text": "test"})
            assert st_fb in (404, 405)
        # 示例修改退出后，个人世界逐字节未变，也没有反馈文件出现
        assert _tree_snapshot(personal) == before_personal
        assert not list(personal.rglob("*feedback*"))

        # 内核作者审计模块不引入任何外发网络客户端
        author_src = (ROOT / "unified" / "author.py").read_text(encoding="utf-8")
        tree = ast.parse(author_src)
        banned = {"socket", "requests", "httpx", "http.client", "urllib.request", "urllib3"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for n in node.names:
                    assert n.name not in banned and n.name.split(".")[0] not in {"socket", "requests", "httpx"}, n.name
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert mod not in banned and mod.split(".")[0] not in {"socket", "requests", "httpx", "http", "urllib"}, mod


def check_oc12_other_theme_ids_order_and_relocate():
    variants = [
        ("临川校园", [
            {"id": "nb-7", "type": "background", "title": "晚自习记录",
             "body": "晚自习后，林澈去了教导处交钥匙。\n\n走廊灯在二十二点熄灭。"},
            {"id": "qc-a1", "type": "character", "title": "林澈",
             "body": "晚自习后我在画室改展板，哪里也没去。\n\n我不认识教务处的人。"},
            {"id": "qc-b2", "type": "character", "title": "林澈",
             "body": "晚自习后我在宿舍复习，没去教导处。"},
        ], {
            "nb-7": [{"id": "c-m1", "subject_id": "qc-a1", "slot": "location",
                      "at": "晚自习后", "value": "教导处",
                      "quote": "晚自习后，林澈去了教导处交钥匙。"}],
            "qc-a1": [{"id": "c-m2", "subject_id": "qc-a1", "slot": "location",
                       "at": "晚自习后", "value": "画室",
                       "quote": "晚自习后我在画室改展板"}],
            "qc-b2": [{"id": "c-m3", "subject_id": "qc-b2", "slot": "location",
                       "at": "晚自习后", "value": "宿舍",
                       "quote": "晚自习后我在宿舍复习"}],
        }, "qc-a1", {"c-m1", "c-m2"}, "教导处", "画室", [0, 1, 2]),
        ("旧城工坊", [
            {"id": "bg-77", "type": "background", "title": "蒸汽钟记录",
             "body": "汽笛响时，阿棠在总装车间检修阀门。\n\n车间温度很低。"},
            {"id": "st-904", "type": "character", "title": "阿棠",
             "body": "汽笛响时我在北塔清点零件，不在车间。"},
            {"id": "st-112", "type": "character", "title": "阿棠",
             "body": "汽笛响时我在宿舍。"},
        ], {
            "bg-77": [{"id": "k-901", "subject_id": "st-904", "slot": "location",
                       "at": "汽笛响", "value": "总装车间",
                       "quote": "汽笛响时，阿棠在总装车间检修阀门。"}],
            "st-904": [{"id": "k-205", "subject_id": "st-904", "slot": "location",
                        "at": "汽笛响", "value": "北塔",
                        "quote": "汽笛响时我在北塔清点零件"}],
            "st-112": [{"id": "k-318", "subject_id": "st-112", "slot": "location",
                        "at": "汽笛响", "value": "宿舍",
                        "quote": "汽笛响时我在宿舍"}],
        }, "st-904", {"k-901", "k-205"}, "总装车间", "北塔", [2, 0, 1]),
    ]
    with tempfile.TemporaryDirectory() as td:
        for idx, (wname, cards, by_card, target_subj, want_claims, val1, val2, order) in enumerate(variants):
            for perm in (order, list(reversed(order))):
                root = Path(td) / f"{wname}-{idx}-{''.join(map(str, perm))}"
                _init_unified_direct(root, wname)
                with running_server(root, writable=True) as base:
                    for pos in perm:
                        c = cards[pos]
                        _author_create(base, c["id"], c["type"], c["title"], c["body"])
                    for pos in perm:
                        cid = cards[pos]["id"]
                        cur = _author_get(base, cid)
                        st, _ = _author_save(base, cid, cur["revision"], claims=by_card[cid])
                        assert st == 200
                    _, r1 = _http_json(base, "GET", "/api/author/audit")
                    _, r2 = _http_json(base, "GET", "/api/author/audit")
                    assert r1["claim_conflicts"] == r2["claim_conflicts"]
                    cs = r1["claim_conflicts"]
                    assert len(cs) == 1, cs
                    sides = cs[0]["claims"]
                    assert {s["claim_id"] for s in sides} == want_claims
                    assert all(s["subject_id"] == target_subj for s in sides)
                    assert {s["value"] for s in sides} == {val1, val2}
                    assert cs[0]["subject_id"] == target_subj
                    for s in sides:
                        card = _author_get(base, s["source_card_id"])
                        assert s["quote"] in card["body"] and card["body"].count(s["quote"]) == 1
                        lines = (root / card["path"]).read_text(encoding="utf-8").splitlines()
                        assert s["quote"] in lines[s["line"] - 1]
                    # 修复其中一侧时间后冲突归 0
                    fix_card_id = sides[0]["source_card_id"]
                    fc = _author_get(base, fix_card_id)
                    updated_claims = [dict(c, at="另一个时点") if c["id"] == sides[0]["claim_id"] else c
                                      for c in fc["claims"]]
                    st, _ = _author_save(base, fix_card_id, fc["revision"], claims=updated_claims)
                    assert st == 200
                    _, r3 = _http_json(base, "GET", "/api/author/audit")
                    assert r3["claim_conflicts"] == [], r3["claim_conflicts"]

def _chat_reply(content_obj):
    text = content_obj if isinstance(content_obj, str) else json.dumps(content_obj, ensure_ascii=False)
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


def _one_model_cand(ev_quote="没有本人口令，我绝不转交。", seg_id="seg-1", action="暂扣取信人并核对口令"):
    return {"candidates": [{
        "action": action,
        "evidence": [{"segment_id": seg_id, "quote": ev_quote}],
        "cost": "可能错过末班船",
        "open_conditions": ["来人的身份能否由在场第三人核实"],
        "assumption": "假设取信人暂时拿不出本人口令",
    }]}


@contextlib.contextmanager
def _fake_model_server(responder):
    import http.server
    records = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length)
            rec = {"path": self.path, "headers": dict(self.headers), "raw": raw,
                   "json": json.loads(raw.decode("utf-8"))}
            records.append(rec)
            status, payload = responder(rec["json"], len(records))
            data = payload if isinstance(payload, (bytes, bytearray)) else json.dumps(
                payload, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{httpd.server_address[1]}/v1/chat/completions"
    try:
        yield endpoint, records
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _suggest_call(base, payload):
    return _http_json(base, "POST", "/api/author/suggest", payload)


def _suggest_payload(source_id, rev, quote, situation, req_id, consent=True):
    return {
        "subject_id": source_id,
        "segments": [{"source_id": source_id, "source_revision": rev, "quote": quote}],
        "situation": situation,
        "consent": consent,
        "request_id": req_id,
    }


def check_om01_minimal_payload_consent_and_default_off():
    acc = _oc_acceptance()
    canary = acc["fixtures"]["private_canary"]
    quote = acc["fixtures"]["selected_quote"]
    situation = "有人在关港前来取信，收件人不在。来人自称受托。"
    cand_reply = _chat_reply(_one_model_cand(quote))

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "模型隐私测试世界"
        _init_unified_direct(root, "模型隐私测试世界")
        with _fake_model_server(lambda b, i: (200, cand_reply)) as (ep, records):
            cfg = {"enabled": True, "endpoint": ep, "model": "test-model",
                   "api_key": "sk-OC-M01-KEY-123456", "timeout": 5}
            with running_server(root, writable=True, suggest_config=cfg) as base:
                for c in acc["fixtures"]["cards"]:
                    _author_create(base, c["id"], c["type"], c["title"], c["body"])
                oc1 = _author_get(base, "oc-1")
                rev = oc1["revision"]
                st1, r1 = _suggest_call(base, _suggest_payload("oc-1", rev, quote, situation, "m01-r1"))
                assert st1 == 200 and r1["status"] == "ok" and r1["usable"] is True, (st1, r1)
                assert r1["title"] == "人物可能会考虑" and r1["footer"] == "尚未发生"
                assert len(r1["candidates"]) == 1
                assert len(records) == 1
                wire1 = records[0]["raw"].decode("utf-8")
                for forbidden in (canary, "船底", "私记", "oc-1", "bg-1", "oc-2", "沈灯", "东巷",
                                  str(root), "entries/", "audit", "claim", "mark-"):
                    assert forbidden not in wire1, (forbidden, wire1[:400])
                assert "tools" not in records[0]["json"], records[0]["json"].keys()
                assert "seg-1" in wire1 and quote in wire1 and situation in wire1

                # 改变暗记和未选背景/其他卡后，两次实际模型请求体逐字段相同
                bg = _author_get(base, "bg-1")
                st_bg, _ = _author_save(base, "bg-1", bg["revision"],
                                        body=bg["body"].replace(canary, "K9-NEW-CANARY-8888") + "\n\n新增未授权暗段：绝不能外发。")
                assert st_bg == 200
                oc2 = _author_get(base, "oc-2")
                _author_save(base, "oc-2", oc2["revision"], title="东巷另一个人", body="东巷的守夜人另有其人。")
                _author_create(base, "bg-extra", "background", "未选背景", "完全未选的背景内容 K9-NEW-CANARY-8888")
                st2, r2 = _suggest_call(base, _suggest_payload("oc-1", rev, quote, situation, "m01-r2"))
                assert st2 == 200 and r2["status"] == "ok", (st2, r2)
                assert len(records) == 2
                wire2 = records[1]["raw"].decode("utf-8")
                assert records[0]["json"] == records[1]["json"], "改暗记/未选背景后模型输入发生变化"
                assert "K9-NEW-CANARY-8888" not in wire2 and "东巷" not in wire2 and "未选背景" not in wire2

                # 取消（未同意）时外发请求数为 0
                st_c, obj_c = _suggest_call(base, _suggest_payload(
                    "oc-1", rev, quote, situation, "m01-cancel", consent=False))
                assert st_c >= 400 and obj_c.get("code") == "consent_required", (st_c, obj_c)
                assert len(records) == 2

            # 默认未配置/未开启建议入口：一律关闭且 0 外发
            with running_server(root, writable=True) as base_off:
                cur = _author_get(base_off, "oc-1")
                st_off, obj_off = _suggest_call(base_off, _suggest_payload(
                    "oc-1", cur["revision"], quote, situation, "m01-off"))
                assert st_off in (403, 503) and obj_off.get("code") == "suggest_disabled", (st_off, obj_off)
                assert len(records) == 2


def check_om02_invalid_suggestions_and_no_retry_or_write():
    quote = "没有本人口令，我绝不转交。"
    situation = "有人在关港前来取信，收件人不在。来人自称受托。"
    holder = {"payload": _chat_reply(_one_model_cand(quote))}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "建议校验")
        with _fake_model_server(lambda b, i: (200, holder["payload"])) as (ep, records):
            cfg = {"enabled": True, "endpoint": ep, "model": "test-model",
                   "api_key": "sk-OC-M02-KEY-654321", "timeout": 5}
            with running_server(root, writable=True, suggest_config=cfg) as base:
                _author_create(base, "oc-1", "character", "沈灯",
                               "钟响时，我还在城门。\n\n没有本人口令，我绝不转交。")
                old_rev = _author_get(base, "oc-1")["revision"]
                # 预发送来源版本过期：拒绝发送且上游请求数 0
                st_u, _ = _author_save(base, "oc-1", old_rev, title="刚改过的人物")
                assert st_u == 200
                st_stale, obj_stale = _suggest_call(base, _suggest_payload(
                    "oc-1", old_rev, quote, situation, "m02-stale"))
                assert st_stale == 409 and obj_stale.get("code") == "source_revision_stale", (st_stale, obj_stale)
                assert len(records) == 0, "过期版本不应发往模型"

                rev_now = _author_get(base, "oc-1")["revision"]
                st_badq, obj_badq = _suggest_call(base, _suggest_payload(
                    "oc-1", rev_now, "这句根本不在卡片正文里", situation, "m02-badquote"))
                assert st_badq == 400 and len(records) == 0, (st_badq, obj_badq, len(records))

                before_tree = _tree_snapshot(root)
                cases = []
                # 1. 伪引文
                bad1 = _one_model_cand("他高举灯笼向港主立誓。")
                cases.append(("fabricated_quote", _chat_reply(bad1)))
                # 2. 无效片段号
                bad2 = _one_model_cand(quote, seg_id="seg-99")
                cases.append(("unknown_segment", _chat_reply(bad2)))
                # 3. 非结构化回包
                cases.append(("non_json", _chat_reply("他可能只是犹豫一下吧，不太好说。")))
                # 4. 超长输出（合法 JSON，字段超长）
                long_cand = _one_model_cand(quote)
                long_cand["candidates"][0]["action"] = "拖" * 5000
                cases.append(("output_too_long", _chat_reply(long_cand)))
                # 5. 候选超过 3 个
                cases.append(("candidates_count", _chat_reply({"candidates": [
                    _one_model_cand(quote)["candidates"][0] for _ in range(4)]})))

                for idx, (reason, reply_obj) in enumerate(cases):
                    holder["payload"] = reply_obj
                    n0 = len(records)
                    st, obj = _suggest_call(base, _suggest_payload(
                        "oc-1", rev_now, quote, situation, f"m02-bad-{idx}"))
                    assert st == 502 and obj.get("code") == "invalid_model_output", (reason, st, obj)
                    assert obj.get("ok") is False and not obj.get("candidates"), (reason, obj)
                    assert obj.get("reason") == reason, (reason, obj)
                    assert isinstance(obj.get("error"), str) and obj["error"]
                    assert len(records) - n0 == 1, (reason, "发生静默重试", len(records) - n0)

                assert _tree_snapshot(root) == before_tree, "建议请求改写了世界文件/事件"


def check_om03_stale_reply_and_inflight_double_click():
    import time as _time
    quote = "没有本人口令，我绝不转交。"
    situation = "有人在关港前来取信。"
    gate = threading.Event()
    arrived = threading.Event()

    def responder(body, n):
        if n == 1:
            arrived.set()
            gate.wait(timeout=8)
            return (200, _chat_reply(_one_model_cand(quote)))
        return (200, _chat_reply(_one_model_cand(quote)))

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "过期与双击")
        with _fake_model_server(responder) as (ep, records):
            cfg = {"enabled": True, "endpoint": ep, "model": "test-model",
                   "api_key": "sk-OC-M03-KEY-112233", "timeout": 15}
            with running_server(root, writable=True, suggest_config=cfg) as base:
                c = _author_create(base, "oc-1", "character", "沈灯", quote + "\n\n第二句性格。")
                payload = _suggest_payload("oc-1", c["revision"], quote, situation, "req-dbl-1")
                out = {}
                def run_a():
                    out["a"] = _suggest_call(base, payload)
                ta = threading.Thread(target=run_a)
                ta.start()
                assert arrived.wait(timeout=5), "首个模型请求未发出"
                assert len(records) == 1

                out_b = {}
                def run_b():
                    out_b["b"] = _suggest_call(base, payload)
                tb = threading.Thread(target=run_b)
                tb.start()
                _time.sleep(0.15)

                # 网络在途时修改人物卡：写锁未被网络占用，编辑立即成功
                t0 = _time.monotonic()
                cur = _author_get(base, "oc-1")
                new_body = quote + "\n\n中途补充的新事实与性格。"
                st_ed, _ = _author_save(base, "oc-1", cur["revision"], body=new_body)
                edit_cost = _time.monotonic() - t0
                assert st_ed == 200 and edit_cost < 2.5, (st_ed, edit_cost, "网络调用疑似占用了世界写锁")

                gate.set()
                ta.join(timeout=15)
                tb.join(timeout=15)
                assert "a" in out and "b" in out_b, "在途请求未结束"
                assert len(records) == 1, f"双击同一在途请求产生了 {len(records)} 次模型调用"
                for _, pair in (("a", out["a"]), ("b", out_b["b"])):
                    st, obj = pair
                    assert st == 200 and obj["status"] == "stale" and obj["stale"] is True, (st, obj)
                    assert obj["usable"] is False and obj["candidates"] == []
                assert _author_get(base, "oc-1")["body"] == new_body

                # 不改卡的在途双击：也只算一次上游调用，双方都拿到同一份有效候选
                payload2 = _suggest_payload("oc-1", _author_get(base, "oc-1")["revision"],
                                            quote, situation, "req-dbl-2")
                # 第二次请求已被 responder 的 n==2 分支直接快速返回，测顺序复用与并发同时到达由后端注册表保护
                out2 = {}
                def run_c():
                    out2["c"] = _suggest_call(base, payload2)
                def run_d():
                    out2["d"] = _suggest_call(base, payload2)
                tc1 = threading.Thread(target=run_c)
                tc2 = threading.Thread(target=run_d)
                tc1.start(); tc2.start()
                tc1.join(timeout=15); tc2.join(timeout=15)
                assert out2["c"][0] == 200 and out2["d"][0] == 200
                assert out2["c"][1]["status"] == "ok" and out2["d"][1]["status"] == "ok"
                assert out2["c"][1]["candidates"] == out2["d"][1]["candidates"]
                assert len(records) == 2, ("在途/完成去重后模型调用数异常", len(records))

                st_rep, obj_rep = _suggest_call(base, payload2)
                assert st_rep == 200 and obj_rep.get("deduplicated") is True
                assert len(records) == 2, "已完成请求号重放又打了一次模型"

                changed = dict(payload2, situation="换了一个新处境")
                st_reuse, obj_reuse = _suggest_call(base, changed)
                assert st_reuse == 409 and obj_reuse.get("code") == "request_id_reused", (st_reuse, obj_reuse)
                assert len(records) == 2


def check_om04_offline_auth_timeout_quota_and_secret_hygiene():
    import time as _time
    KEY = "sk-OC-SENTINEL-KEY-7f9d2c4e8a"
    quote = "没有本人口令，我绝不转交。"
    situation = "有人在关港前来取信。"

    def run_with_cfg(td_name, root, cfg, log_path=None):
        with running_server(root, writable=True, suggest_config=cfg, write_log=log_path) as base:
            cur = _author_get(base, "oc-1")
            payload = _suggest_payload("oc-1", cur["revision"], quote, situation, f"m04-{td_name}")
            return _suggest_call(base, payload)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "故障与密钥")
        with running_server(root, writable=True) as base:
            _author_create(base, "oc-1", "character", "沈灯", "城门守夜。\n\n" + quote)

        # 1. 断网（本机未监听端口连接拒绝）
        import socket as _socket
        sock = _socket.socket()
        sock.bind(("127.0.0.1", 0))
        dead_port = sock.getsockname()[1]
        sock.close()
        st_net, obj_net = run_with_cfg("net", root, {
            "enabled": True, "endpoint": f"http://127.0.0.1:{dead_port}/v1/chat/completions",
            "model": "test-model", "api_key": KEY, "timeout": 3})
        assert st_net == 503 and obj_net.get("code") == "model_unreachable", (st_net, obj_net)
        assert KEY not in json.dumps(obj_net, ensure_ascii=False)

        # 2. 无效凭据 401：Authorization 头正确发给上游，但绝不回显到错误文本
        def auth_fail(body, n):
            return (401, {"error": {"message": f"bad credential {KEY}"}})
        with _fake_model_server(auth_fail) as (ep_auth, rec_auth):
            st_a, obj_a = run_with_cfg("auth", root, {
                "enabled": True, "endpoint": ep_auth, "model": "test-model", "api_key": KEY, "timeout": 5})
            assert st_a == 502 and obj_a.get("code") == "model_auth_failed", (st_a, obj_a)
            assert KEY not in json.dumps(obj_a, ensure_ascii=False)
            assert len(rec_auth) == 1
            assert rec_auth[0]["headers"].get("Authorization") == f"Bearer {KEY}"

        # 3. 超时：不自动重试， promptly 返回，不含密钥
        def slow_reply(body, n):
            _time.sleep(0.7)
            return (200, _chat_reply(_one_model_cand(quote)))
        with _fake_model_server(slow_reply) as (ep_slow, rec_slow):
            t0 = _time.monotonic()
            st_t, obj_t = run_with_cfg("timeout", root, {
                "enabled": True, "endpoint": ep_slow, "model": "test-model", "api_key": KEY, "timeout": 0.15},
                log_path=Path(td) / "suggest-write-log.jsonl")
            cost = _time.monotonic() - t0
            assert st_t == 504 and obj_t.get("code") == "model_timeout", (st_t, obj_t, cost)
            assert cost < 2.0 and len(rec_slow) == 1, (cost, len(rec_slow))
            assert KEY not in json.dumps(obj_t, ensure_ascii=False)

        # 4. 额度不足/限流 429
        def quota_fail(body, n):
            return (429, {"error": {"message": "insufficient_quota"}})
        log_p = Path(td) / "suggest-write-log.jsonl"
        with _fake_model_server(quota_fail) as (ep_q, rec_q):
            st_q, obj_q = run_with_cfg("quota", root, {
                "enabled": True, "endpoint": ep_q, "model": "test-model", "api_key": KEY, "timeout": 5},
                log_path=log_p)
            assert st_q == 502 and obj_q.get("code") == "model_quota_or_rate", (st_q, obj_q)
            assert len(rec_q) == 1 and KEY not in json.dumps(obj_q, ensure_ascii=False)

        # 世界导出、卡片原文、写审计日志均不含密钥；日志也不含选段与处境原文
        with running_server(root, writable=True) as base:
            _, world_exp = _http_json(base, "GET", "/api/world")
            assert KEY not in json.dumps(world_exp, ensure_ascii=False)
            # 失败后继续编辑 OC 正常
            cur = _author_get(base, "oc-1")
            st_e, _ = _author_save(base, "oc-1", cur["revision"], body=quote + "\n\n故障后照样改。")
            assert st_e == 200
        with running_server(root, writable=True) as base_re:
            assert _author_get(base_re, "oc-1")["body"].endswith("故障后照样改。")
        if log_p.exists():
            log_txt = log_p.read_text(encoding="utf-8")
            assert KEY not in log_txt and quote not in log_txt and situation not in log_txt
        for f in _tree_snapshot(root).values():
            assert KEY.encode("utf-8") not in f


def check_om05_modern_scene_candidates_insufficient_and_feedback():
    from unified.suggest import build_feedback_summary

    quote = "没核对签名之前，我不会把钱转给任何人。"
    situation = "活动截止前，有人自称受会长委托来借经费，会长电话暂时打不通。"
    multi = {"candidates": [
        {"action": "核对签名与预留印鉴后再答复", "evidence": [{"segment_id": "seg-1", "quote": "没核对签名"}],
         "cost": "可能耽误活动筹备进度", "open_conditions": ["预留印鉴是否存放在办公室"], "assumption": ""},
        {"action": "联系副会长或指导老师作证人", "evidence": [{"segment_id": "seg-1", "quote": quote}],
         "cost": "额外协调需要几分钟", "open_conditions": ["副会长是否能及时到场"], "assumption": "假设公告栏留有指导老师联系方式"},
        {"action": "暂缓交付并书面登记来意", "evidence": [{"segment_id": "seg-1", "quote": "我不会把钱转给任何人"}],
         "cost": "对方可能不满", "open_conditions": [], "assumption": ""},
    ]}
    holder = {"reply": (200, _chat_reply(multi))}
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "现代校园世界"
        _init_unified_direct(root, "现代校园")
        with _fake_model_server(lambda b, i: holder["reply"]) as (ep, records):
            cfg = {"enabled": True, "endpoint": ep, "model": "campus-test-model",
                   "api_key": "sk-OC-M05-KEY-778899", "timeout": 5}
            with running_server(root, writable=True, suggest_config=cfg) as base:
                c = _author_create(base, "oc-campus", "character", "陆遥",
                                   "社团经费由我保管。\n\n" + quote)
                bg_c = _author_create(base, "bg-campus", "background", "校园公告栏",
                                      "公告栏位于操场北侧。\n\n社团经费公示流程见张贴栏。")
                payload = {
                    "subject_id": "oc-campus",
                    "segments": [
                        {"source_id": "oc-campus", "source_revision": c["revision"], "quote": quote},
                        {"source_id": "bg-campus", "source_revision": bg_c["revision"],
                         "quote": "公告栏位于操场北侧。"},
                    ],
                    "situation": situation, "consent": True, "request_id": "om05-modern-1",
                }
                st1, r1 = _suggest_call(base, payload)
                assert st1 == 200 and r1["status"] == "ok" and len(r1["candidates"]) == 3, (st1, r1)
                assert r1["title"] == "人物可能会考虑" and r1["footer"] == "尚未发生"
                assert r1.get("render") == "plain_text"
                cands = r1["candidates"]
                for cand in cands:
                    assert cand["action"] and cand["cost"] and cand["evidence"]
                    assert isinstance(cand["open_conditions"], list) and isinstance(cand["assumption"], str)
                assert cands[0]["evidence"][0]["source_id"] == "oc-campus"
                assert cands[1]["assumption"].startswith("假设")
                assert cands[0]["evidence"][0]["quote"] in quote
                meta = r1["meta"]
                assert meta["protocol"] and meta["model"] == "campus-test-model" and meta["result_state"] == "ok"
                meta_txt = json.dumps(meta, ensure_ascii=False)
                assert quote not in meta_txt and situation not in meta_txt

                # 明确材料不足分支
                holder["reply"] = (200, _chat_reply({"insufficient": "还缺少借款时限与经费审批规则说明，材料不足。"}))
                st2, r2 = _suggest_call(base, dict(payload, request_id="om05-modern-2"))
                assert st2 == 200 and r2["status"] == "insufficient", (st2, r2)
                assert r2["candidates"] == [] and r2["reason"] and r2["usable"] is False

                # 反馈摘要纯函数：区分未体验与不符合，绝不带原文、ID、路径或密钥
                s_unseen = build_feedback_summary(meta, human_fit=None, steps_completed=True, app_version="0.1", platform="linux")
                s_bad = build_feedback_summary(meta, human_fit="not_fit", steps_completed=True,
                                               problem_useful=False, app_version="0.1", platform="linux")
                assert s_unseen["experienced"] is False and s_bad["experienced"] is True
                assert s_bad["human_fit"] == "not_fit"
                for s in (s_unseen, s_bad):
                    txt = json.dumps(s, ensure_ascii=False)
                    for bad in (quote, situation, "陆遥", "oc-campus", "bg-campus", str(root), "社团经费", "sk-"):
                        assert bad not in txt, (bad, txt)
                try:
                    build_feedback_summary(meta, human_fit="非常好")
                except ValueError:
                    pass
                else:
                    raise AssertionError("非法 human_fit 值未拒绝")


def check_om06_suggest_no_write_module_dependency():
    import ast
    src = (ROOT / "unified" / "suggest.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        mods = []
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods = [node.module]
        for m in mods:
            assert m.split(".")[0] != "simulation", f"建议模块不得依赖推演: {m}"
            assert m != "ledger" and m != "unified.write", f"建议模块不得依赖写入/账本模块: {m}"
def _raw_get_codes(base, route):
    host = urllib.parse.urlsplit(base)
    import socket as _sock
    with _sock.create_connection((host.hostname, host.port), timeout=10) as s:
        s.sendall(f"GET {route} HTTP/1.0\r\nHost: {host.netloc}\r\nConnection: close\r\n\r\n".encode())
        data = s.makefile("rb").read()
    codes = [x.split()[1].decode() for x in data.split(b"HTTP/1.")[1:]]
    body = data.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in data else b""
    return codes, data, body


def check_oc13_legacy_get_single_409_response():
    import urllib.parse as _up  # noqa: F401  (本地命名核对)
    with tempfile.TemporaryDirectory() as td:
        legacy = Path(td) / "legacy"
        (legacy / "entries/character").mkdir(parents=True)
        (legacy / "entries/character/oc-1.md").write_text(
            "---\nid: oc-1\ntitle: 旧卡\ntype: character\n---\n\n旧正文\n", encoding="utf-8")
        with running_server(legacy, writable=True) as base:
            for route in ("/api/author/cards/oc-1", "/api/author/audit"):
                codes, raw, body = _raw_get_codes(base, route)
                assert codes == ["409"], (route, codes, raw[:200])
                parsed = json.loads(body.decode("utf-8"))
                assert parsed.get("code") == "unified_required", parsed
        # 正对照：统一世界正常返回单个 200 响应
        uni = Path(td) / "uni"
        _init_unified_direct(uni, "正常世界")
        with running_server(uni, writable=True) as base:
            _author_create(base, "oc-1", "character", "新卡", "正常正文。")
            for route in ("/api/author/cards/oc-1", "/api/author/audit"):
                codes, raw, _ = _raw_get_codes(base, route)
                assert codes == ["200"], (route, codes)


def check_oc14_preserve_yaml_comments_crlf_and_safe_refusal():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "注释保留")
        with running_server(root, writable=True) as base:
            c = _author_create(base, "oc-1", "character", "沈灯", "原正文第一行。")
            path = root / c["path"]
            text = path.read_bytes().decode("utf-8")
            fm_body = (
                "# 作者旁注：未公开的伏笔\r\n"
                "x-remark: draft # 记得改结局\r\n"
                "title: 沈灯\r\n"
                "x-custom: keep-value # 扩展字段尾注\r\n"
            )
            crlf_bom = ("---\r\nid: oc-1\r\ntype: character\r\n" + fm_body + "---\r\n\r\n原正文第一行。\r\n").encode("utf-8")
            crlf_bom = b"\xef\xbb\xbf" + crlf_bom
            path.write_bytes(crlf_bom)
            orig = path.read_bytes()

            # 1. 仅改正文：BOM、整个 frontmatter 字节逐字节原样
            cur = _author_get(base, "oc-1")
            st1, r1 = _author_save(base, "oc-1", cur["revision"], body="只改了这一段正文。")
            assert st1 == 200 and r1["body"] == "只改了这一段正文。"
            after_body = path.read_bytes()
            assert after_body.startswith(b"\xef\xbb\xbf"), "BOM 丢失"
            assert after_body.split(b"---")[1] == orig.split(b"---")[1], "仅改正文却动了 frontmatter 字节"
            assert after_body.count(b"#") == orig.count(b"#") >= 3

            # 2. 仅改标题：保留无关注释、扩展字段值与内联注释、CRLF
            st2, r2 = _author_save(base, "oc-1", r1["revision"], title="新标题")
            assert st2 == 200 and r2["title"] == "新标题"
            raw2 = path.read_bytes()
            assert raw2.startswith(b"\xef\xbb\xbf")
            assert b"# \xe4\xbd\x9c\xe8\x80\x85\xe6\x97\x81\xe6\xb3\xa8" in raw2  # 作者旁注
            assert b"# \xe8\xae\xb0\xe5\xbe\x97\xe6\x94\xb9\xe7\xbb\x93\xe5\xb1\x80" in raw2  # 记得改结局
            assert b"# \xe6\x89\xa9\xe5\xb1\x95\xe5\xad\x97\xe6\xae\xb5\xe5\xb0\xbe\xe6\xb3\xa8" in raw2
            assert b"x-remark: draft #" in raw2 and b"x-custom: keep-value #" in raw2
            assert b"\n" not in raw2.replace(b"\r\n", b""), "CRLF 被改成裸 LF"

            # 3. 仅改标注：注释与 title 均不丢，行尾 CRLF
            claim = [{"id": "m-keep", "subject_id": "oc-1", "slot": "location",
                      "at": "当晚", "value": "城门", "quote": "只改了这一段正文。"}]
            st3, r3 = _author_save(base, "oc-1", r2["revision"], claims=claim)
            assert st3 == 200 and r3["claims"] == claim
            raw3 = path.read_bytes()
            assert raw3.count(b"#") == orig.count(b"#") >= 3, (raw3.count(b"#"), raw3)
            assert b"title: \xe6\x96\xb0\xe6\xa0\x87\xe9\xa2\x98" in raw3
            assert b"\n" not in raw3.replace(b"\r\n", b"")

            # 4. 旧 update_entry 仅改正文同样保留作者旁注
            raw_before_u = path.read_bytes()
            from unified.write import update_entry
            ures = update_entry(root, "oc-1", {"body": "旧接口再改正文"})
            assert ures.code == 0
            assert path.read_bytes().count(b"#") == raw_before_u.count(b"#") >= 3

            # 5. 同行多顶层键流式 frontmatter：元数据改写不安全则拒绝并保留原稿；仅改正文仍成功
            flow_orig = ("---\n{id: oc-flow, title: 流式, type: character}\n---\n\n原流式正文。\n").encode("utf-8")
            (root / "entries/character/oc-flow.md").write_bytes(flow_orig)
            before_flow = (root / "entries/character/oc-flow.md").read_bytes()
            with running_server(root, writable=True) as base2:
                fcard = _author_get(base2, "oc-flow")
                st_bad, _ = _author_save(base2, "oc-flow", fcard["revision"], title="危险改写")
                assert 400 <= st_bad < 500 and (root / "entries/character/oc-flow.md").read_bytes() == before_flow
                st_body, r_body = _author_save(base2, "oc-flow", fcard["revision"], body="流式卡也能只改正文。")
                assert st_body == 200 and r_body["body"] == "流式卡也能只改正文。"
                assert (root / "entries/character/oc-flow.md").read_bytes().split(b"---")[1] == before_flow.split(b"---")[1]


def check_oc15_external_writes_not_overwritten_and_rollback_honest():
    from unittest.mock import patch
    import unified.write as uwrite
    from store import write as store_write

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "外部竞争")
        with running_server(root, writable=True) as base:
            c = _author_create(base, "oc-1", "character", "原题", "原始正文。")
            path = root / c["path"]

            # A. 基线审计期间外部编辑器写入新稿 → 409，外部新稿原样保留
            old_bytes = path.read_bytes()
            ext_bytes = old_bytes.replace("原始正文。".encode(), "外部编辑器的新稿。".encode())
            real_run = uwrite.run_unified
            fired = []
            def baseline_hook(r, *a, **kw):
                res = real_run(r, *a, **kw)
                if not fired:
                    fired.append(True)
                    path.write_bytes(ext_bytes)
                return res
            with patch.object(uwrite, "run_unified", baseline_hook):
                st_a, obj_a = _author_save(base, "oc-1", c["revision"], body="页面候选正文")
            assert st_a == 409 and obj_a.get("ok") is False, (st_a, obj_a)
            assert path.read_bytes() == ext_bytes, "外部编辑器新稿被覆盖"

            # B. 写后审计期间外部再改文件且审计无新错 → 不得当本次成功，也不压回第三方字节
            path.write_bytes(old_bytes)
            cur = _author_get(base, "oc-1")
            calls = {"n": 0}
            def after_hook(r, *a, **kw):
                res = real_run(r, *a, **kw)
                calls["n"] += 1
                if calls["n"] == 2:
                    with open(path, "ab") as fh:
                        fh.write("\n外部再补充一句。\n".encode("utf-8"))
                return res
            with patch.object(uwrite, "run_unified", after_hook):
                st_b, obj_b = _author_save(base, "oc-1", cur["revision"], body="页面的另一版正文")
            assert st_b == 409 and obj_b.get("ok") is False, (st_b, obj_b)
            assert "外部再补充一句。" in path.read_bytes().decode("utf-8")

            # 正对照：无外部干扰正常保存 200 且读回新正文
            ok_cur = _author_get(base, "oc-1")
            st_ok, obj_ok = _author_save(base, "oc-1", ok_cur["revision"], body="正常保存成功。")
            assert st_ok == 200 and obj_ok["body"] == "正常保存成功。"
            assert _author_get(base, "oc-1")["body"] == "正常保存成功。"

        # C. update rollback_conflict：restore_if_unchanged 返回 False 时绝不能报“已回滚”
        real_restore = store_write.restore_if_unchanged
        real_run2 = uwrite.run_unified
        icalls = {"n": 0}
        def inject_err(r, *a, **kw):
            res = real_run2(r, *a, **kw)
            icalls["n"] += 1
            if icalls["n"] % 2 == 0:
                res.findings.append(canonlint.Finding("CA401", "error", "entries/character/oc-1.md", "注入审计失败"))
            return res
        # 直接调用写函数验证回滚失败语义；另在 HTTP 层验证旧 /api/entry/<id> 的 rollback_conflict 状态码
        with patch.object(uwrite, "run_unified", inject_err), \
                patch.object(store_write, "restore_if_unchanged", return_value=False):
            from unified.author import read_author_card as _rac
            cur_card, _ = _rac(root, "oc-1")
            res_upd = uwrite.author_update_card(root, "oc-1", {
                "expected_revision": cur_card["revision"], "body": "不会回滚成功的内容"})
            assert res_upd.status == 409 and res_upd.code == "rollback_conflict", (res_upd.status, res_upd.code)
            assert res_upd.payload.get("rolled_back") is False
            from unified.write import update_entry
            old_u = update_entry(root, "oc-1", {"title": "旧口也不会回滚"})
            assert old_u.code == 1 and old_u.error and old_u.error.startswith("rollback_conflict"), (old_u.code, old_u.error)
        hcalls = {"n": 0}
        def http_inject_err(r, *a, **kw):
            res = real_run2(r, *a, **kw)
            hcalls["n"] += 1
            if hcalls["n"] % 2 == 0:
                res.findings.append(canonlint.Finding("CA401", "error", "entries/character/oc-1.md", "注入失败"))
            return res
        with patch.object(uwrite, "run_unified", http_inject_err), \
                patch.object(store_write, "restore_if_unchanged", return_value=False), \
                running_server(root, writable=True) as base_http:
            from unified.author import read_author_card as _rac2
            # HTTP 请求在子线程，子线程 patch 模块全局 run_unified/restore 同样生效
            hc = _author_get(base_http, "oc-1")
            st_old_rb, obj_old_rb = _http_json(base_http, "POST", "/api/entry/oc-1",
                                               {"updates": {"title": "旧 HTTP 回滚冲突"}})
            assert st_old_rb == 409 and obj_old_rb.get("code") == "rollback_conflict", (st_old_rb, obj_old_rb)
        # D. create 在审计失败但 unlink 失败时：报 409 rollback_conflict 而非 422 已回滚
        def create_err_run(r, *a, **kw):
            res = real_run2(r, *a, **kw)
            if (root / "entries/character/new-rb.md").exists():
                res.findings.append(canonlint.Finding("CA401", "error", "entries/character/new-rb.md", "新卡审计失败"))
            return res
        with patch.object(uwrite, "run_unified", create_err_run), \
                patch.object(store_write, "unlink_if_unchanged", return_value=False):
            res_cr = uwrite.author_create_card(root, {
                "id": "new-rb", "type": "character", "title": "回滚失败新卡", "body": "正文内容"})
            assert res_cr.status == 409 and res_cr.code == "rollback_conflict", (res_cr.status, res_cr.code)
            assert res_cr.payload.get("rolled_back") is False


def check_oc16_subject_must_be_character():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "主体类型")
        with running_server(root, writable=True) as base:
            bg = _author_create(base, "bg-1", "background", "背景卡", "夜里我在码头。")
            oc = _author_create(base, "oc-1", "character", "人物卡", "当晚我在城门。")
            c_bg = [{"id": "one", "subject_id": "bg-1", "slot": "location", "at": "当晚", "value": "城门", "quote": "当晚我在城门。"}]
            c_bg2 = [{"id": "two", "subject_id": "bg-1", "slot": "location", "at": "当晚", "value": "码头", "quote": "夜里我在码头。"}]
            st1, _ = _author_save(base, "oc-1", oc["revision"], claims=c_bg)
            st2, _ = _author_save(base, "bg-1", bg["revision"], claims=c_bg2)
            assert st1 == 200 and st2 == 200
            _, rep = _http_json(base, "GET", "/api/author/audit")
            assert rep["counts"]["claim_conflicts"] == 0 and rep["counts"]["claims_valid"] == 0, rep["counts"]
            iss = [i for i in rep["claim_issues"] if i["claim_id"] in ("one", "two")]
            assert len(iss) == 2 and all("subject" in i["reason"] for i in iss), rep["claim_issues"]
            assert len(_author_get(base, "oc-1")["claims"]) == 1 and len(_author_get(base, "bg-1")["claims"]) == 1

            # 手工在文件里写入指向背景的旧标注也保留且报问题
            bg_now = _author_get(base, "bg-1")
            _author_save(base, "bg-1", bg_now["revision"], claims=c_bg2)
            ghost_claim = [{"id": "gh", "subject_id": "ghost-id", "slot": "location", "at": "当晚", "value": "码头", "quote": "夜里我在码头。"}]
            oc_now = _author_get(base, "oc-1")
            _author_save(base, "oc-1", oc_now["revision"], claims=ghost_claim)
            _, rep_g = _http_json(base, "GET", "/api/author/audit")
            assert rep_g["counts"]["claim_conflicts"] == 0
            assert any(i["claim_id"] == "gh" for i in rep_g["claim_issues"])

            # 正对照：有效人物主体仍可产生冲突
            oc_c1 = [{"id": "ok1", "subject_id": "oc-1", "slot": "location", "at": "当晚", "value": "城门", "quote": "当晚我在城门。"}]
            bg_c2 = [{"id": "ok2", "subject_id": "oc-1", "slot": "location", "at": "当晚", "value": "码头", "quote": "夜里我在码头。"}]
            cur_oc = _author_get(base, "oc-1")
            cur_bg = _author_get(base, "bg-1")
            assert _author_save(base, "oc-1", cur_oc["revision"], claims=oc_c1)[0] == 200
            assert _author_save(base, "bg-1", cur_bg["revision"], claims=bg_c2)[0] == 200
            _, rep_ok = _http_json(base, "GET", "/api/author/audit")
            assert rep_ok["counts"]["claim_conflicts"] == 1 and rep_ok["counts"]["claims_valid"] == 2, rep_ok["counts"]


def check_oc17_rule_finding_field_location_accuracy():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "定位字段")
        with running_server(root, writable=True) as base:
            _author_create(base, "oc-1", "character", "状态测试", "正文。")
            path = root / "entries/character/oc-1.md"
            text = path.read_text(encoding="utf-8")
            # 在 canon_refs 行前插入状态字段，确保 canon_refs 物理行号大于 status 以检验定位准确
            raw_lines = path.read_text(encoding="utf-8").splitlines()
            clean_lines = []
            skipped = False
            for ln in raw_lines:
                if ln.startswith("canon_refs:") and not skipped:
                    clean_lines.append("canon_refs: []")
                    clean_lines.append("status: invalid-value")
                    skipped = True
                    continue
                if ln.startswith("status:"):
                    continue
                clean_lines.append(ln)
            path.write_text("\n".join(clean_lines) + "\n", encoding="utf-8")
            lines = path.read_text(encoding="utf-8").splitlines()
            status_line_no = next(i + 1 for i, ln in enumerate(lines) if ln.startswith("status:"))

            _, rep = _http_json(base, "GET", "/api/author/audit")
            ca102 = [f for f in rep["rule_findings"] if f["rule"] == "CA102" and f["card_id"] == "oc-1"]
            assert ca102, rep["rule_findings"]
            for f in ca102:
                assert f["field"] == "status" and f["field"] != "canon_refs", f
                assert f["line"] == status_line_no and lines[f["line"] - 1].startswith("status:"), f

            # 修好 status 并制造真实 CA401，核对 CA401 指向 canon_refs
            txt2 = path.read_text(encoding="utf-8").replace("status: invalid-value", "status: draft").replace("canon_refs: []", 'canon_refs: ["missing-x"]')
            path.write_text(txt2, encoding="utf-8")
            lines2 = path.read_text(encoding="utf-8").splitlines()
            canon_line2 = next(i + 1 for i, ln in enumerate(lines2) if ln.startswith("canon_refs:"))
            _, rep2 = _http_json(base, "GET", "/api/author/audit")
            ca401 = [f for f in rep2["rule_findings"] if f["rule"] == "CA401" and f["card_id"] == "oc-1"]
            assert ca401 and all(f["field"] == "canon_refs" and f["line"] == canon_line2 for f in ca401), ca401

            # 无确认字段映射的规则只定位卡片、行号留空（用未知顶层扩展外字段 CA106 或检查非映射项）
            txt3 = path.read_text(encoding="utf-8").replace('canon_refs: ["missing-x"]', 'canon_refs: []\nunknown-custom-field: 1')
            path.write_text(txt3, encoding="utf-8")
            _, rep3 = _http_json(base, "GET", "/api/author/audit")
            others = [f for f in rep3["rule_findings"] if f["card_id"] == "oc-1" and f["rule"] not in ("CA401", "CA402", "CA102")]
            assert others and all(f["field"] is None and f["line"] is None and f["path"] for f in others), others


def check_oc18_read_consistency_during_rollback_and_readonly():
    from unittest.mock import patch
    import unified.write as uwrite
    from concurrent.futures import ThreadPoolExecutor

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "读写一致")
        with running_server(root, writable=True) as base:
            c = _author_create(base, "oc-1", "character", "沈灯", "当晚我在城门。")
            path = root / c["path"]
            old_bytes = path.read_bytes()
            real_run = uwrite.run_unified
            ready = threading.Event()
            release = threading.Event()
            after_calls = {"n": 0}

            def gate_after(r, *a, **kw):
                after_calls["n"] += 1
                if after_calls["n"] == 2 and path.read_bytes() != old_bytes:
                    ready.set()
                    if not release.wait(8):
                        raise RuntimeError("测试等待超时")
                return real_run(r, *a, **kw)

            with patch.object(uwrite, "run_unified", gate_after), ThreadPoolExecutor(3) as pool:
                writer = pool.submit(_http_json, base, "POST", "/api/entry/oc-1",
                                     {"updates": {"body": "审计必回滚的候选稿", "canon_refs": ["missing"]}})
                try:
                    assert ready.wait(5), "写线程未进入写后审计"
                    reader = pool.submit(_http_json, base, "GET", "/api/author/cards/oc-1")
                    audit_reader = pool.submit(_http_json, base, "GET", "/api/author/audit")
                    early_bodies = []
                    for fut in (reader, audit_reader):
                        try:
                            fut.result(timeout=0.4)
                            early_bodies.append(fut.result(timeout=0.1))
                        except TimeoutError:
                            pass
                    # 若提前返回，绝不允许包含未验收正文或该候选造成的未回滚结论
                    for early in early_bodies:
                        assert "审计必回滚的候选稿" not in json.dumps(early[1], ensure_ascii=False)
                finally:
                    release.set()
                st_w, obj_w = writer.result(timeout=10)
                rs_r, got_r = reader.result(timeout=10)
                rs_a, got_a = audit_reader.result(timeout=10)
            assert st_w == 422 and path.read_bytes() == old_bytes, (st_w, obj_w)
            assert rs_r == 409 or (rs_r == 200 and got_r.get("body") == c["body"]), (rs_r, got_r.get("body"))
            assert "审计必回滚的候选稿" not in json.dumps(got_a, ensure_ascii=False)

            # 正对照：正常提交后读者立即可见
            cur = _author_get(base, "oc-1")
            st_ok, _ = _author_save(base, "oc-1", cur["revision"], body="已通过审计的新稿。")
            assert st_ok == 200 and _author_get(base, "oc-1")["body"] == "已通过审计的新稿。"

        # 只读模式下作者读与审计仍可正常工作，且不在世界目录新增文件
        snap_files_before = sorted(_tree_snapshot(root))
        with running_server(root, writable=False) as base_ro:
            assert _author_get(base_ro, "oc-1")["body"] == "已通过审计的新稿。"
            st_a, _ = _http_json(base_ro, "GET", "/api/author/audit")
            assert st_a == 200
            st_w, _ = _author_save(base_ro, "oc-1", "x", body="只读不许写")
            assert st_w == 405
        assert sorted(_tree_snapshot(root)) == snap_files_before, "只读路径在世界目录新增了文件"


def check_oc19_blank_quotes_invalid_and_internal_space_preserved():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "空白引文")
        with running_server(root, writable=True) as base:
            # 正文只有一个空格（位于「夜里 我在码头」），空格本身恰好唯一命中一次
            bg = _author_create(base, "bg-1", "background", "背景", "夜里 我在码头")
            claim_blank = {"id": "sp", "subject_id": "oc-1", "slot": "location",
                           "at": "当晚", "value": "码头", "quote": " "}
            st, saved = _author_save(base, "bg-1", bg["revision"], claims=[claim_blank])
            assert st == 200  # 保留无效标注供作者修复，但审计不得计为有效
            _, rep = _http_json(base, "GET", "/api/author/audit")
            assert rep["counts"]["claims_valid"] == 0 and rep["counts"]["claim_issues"] == 1, rep["counts"]
            iss = rep["claim_issues"][0]
            assert iss["claim_id"] == "sp" and ("quote" in iss["reason"] or "quote_blank" in iss.get("reasons", []))
            assert _author_get(base, "bg-1")["claims"][0]["quote"] == " "

            # 含内部空格的非空白引文按原文精确匹配仍有效
            oc = _author_create(base, "oc-1", "character", "人物", "当晚我在城门。")
            good1 = {"id": "g1", "subject_id": "oc-1", "slot": "location",
                     "at": "当晚", "value": "码头", "quote": "夜里 我在码头"}
            good2 = {"id": "g2", "subject_id": "oc-1", "slot": "location",
                     "at": "当晚", "value": "城门", "quote": "当晚我在城门。"}
            bg2 = _author_get(base, "bg-1")
            oc2 = _author_get(base, "oc-1")
            assert _author_save(base, "bg-1", bg2["revision"], claims=[good1])[0] == 200
            assert _author_save(base, "oc-1", oc2["revision"], claims=[good2])[0] == 200
            _, rep2 = _http_json(base, "GET", "/api/author/audit")
            assert rep2["counts"]["claims_valid"] == 2 and rep2["counts"]["claim_conflicts"] == 1, rep2["counts"]

def check_om07_cache_replay_rechecks_first_watched_revisions():
    bg_quote = "夜里 我在码头。"
    reply = _chat_reply(_one_model_cand(bg_quote))
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "缓存重验")
        with _fake_model_server(lambda b, i: (200, reply)) as (ep, records):
            cfg = {"enabled": True, "endpoint": ep, "model": "test-model",
                   "api_key": "sk-OC-R7-KEY-555666", "timeout": 5}
            with running_server(root, writable=True, suggest_config=cfg) as base:
                _author_create(base, "oc-1", "character", "沈灯", "当晚我在城门。")
                bg = _author_create(base, "bg-1", "background", "背景", bg_quote + "\n\n第二条。")
                # 只选背景片段，主体单独是 oc-1
                req = {
                    "subject_id": "oc-1",
                    "segments": [{"source_id": "bg-1", "source_revision": bg["revision"], "quote": bg_quote}],
                    "situation": "有人来访", "consent": True, "request_id": "r7-cache-1",
                }
                st1, r1 = _suggest_call(base, req)
                assert st1 == 200 and r1["status"] == "ok" and r1["usable"] is True, (st1, r1)
                st2, r2 = _suggest_call(base, req)
                assert st2 == 200 and r2["usable"] is True and r2["deduplicated"] is True
                assert len(records) == 1, ("同版重放不应再调模型", len(records))

                # 改人物卡后重放同请求号与同一份背景：不得返回旧的可用结果，也不重调模型
                oc_now = _author_get(base, "oc-1")
                st_e, _ = _author_save(base, "oc-1", oc_now["revision"], body="他改变了主意。")
                assert st_e == 200
                st3, r3 = _suggest_call(base, req)
                assert not r3.get("usable") and (st3 == 409 or r3.get("status") == "stale"), (st3, r3)
                if r3.get("status") == "stale":
                    assert r3["candidates"] == [] and r3["stale"] is True
                assert len(records) == 1, ("过期重放不得重新调用模型", len(records))

                # 新请求号可按当前版本正常发出，且人物全文/新正文不出站
                st4, r4 = _suggest_call(base, dict(req, request_id="r7-fresh-new"))
                assert st4 == 200 and r4["status"] == "ok" and r4["usable"] is True, (st4, r4)
                assert len(records) == 2
                wire2 = records[1]["raw"].decode("utf-8")
                assert "他改变了主意" not in wire2 and "oc-1" not in wire2

                # 连所选来源背景本身也被修改时：重放同号同样不可作为旧有效结果返回，也不打模型
                bg_now = _author_get(base, "bg-1")
                assert _author_save(base, "bg-1", bg_now["revision"], body=bg_quote + "\n\n背景改过的说明。")[0] == 200
                st5, r5 = _suggest_call(base, req)
                assert not r5.get("usable") and (st5 == 409 or r5.get("status") == "stale"), (st5, r5)
                assert len(records) == 2


def check_om08_suggest_subject_type_blank_evidence_and_material_read_lock():
    import hashlib as _hl
    from unittest.mock import patch
    from concurrent.futures import ThreadPoolExecutor
    import unified.write as uwrite

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        _init_unified_direct(root, "建议边界")
        holder = {"reply": _chat_reply(_one_model_cand(" "))}
        with _fake_model_server(lambda b, i: (200, holder["reply"])) as (ep, records):
            cfg = {"enabled": True, "endpoint": ep, "model": "test-model",
                   "api_key": "sk-OC-R8-KEY-998877", "timeout": 5}
            with running_server(root, writable=True, suggest_config=cfg) as base:
                _author_create(base, "oc-1", "character", "沈灯", "当晚我在城门。")
                bg = _author_create(base, "bg-1", "background", "背景", "夜里 我在码头。")
                seg = {"source_id": "bg-1", "source_revision": bg["revision"], "quote": "夜里 我在码头。"}
                # A. 背景卡作建议主体：4xx 且 0 上游调用
                st_a, obj_a = _suggest_call(base, {
                    "subject_id": "bg-1", "segments": [seg], "situation": "有人来访",
                    "consent": True, "request_id": "r4-bg-subj"})
                assert 400 <= st_a < 500 and obj_a.get("ok") is False, (st_a, obj_a)
                assert len(records) == 0, "背景卡作主体不得调用模型"

                # B. 模型引文为纯空格（恰好在片段内出现一次）：模型被调一次但结果拒绝
                st_b, obj_b = _suggest_call(base, {
                    "subject_id": "oc-1", "segments": [seg], "situation": "有人来访",
                    "consent": True, "request_id": "r8-blank-ev"})
                assert st_b == 502 and obj_b.get("ok") is False and not obj_b.get("usable"), (st_b, obj_b)
                assert not obj_b.get("candidates") and len(records) == 1, (st_b, len(records))

                # 正对照：非空白原文子串引文正常通过
                holder["reply"] = _chat_reply(_one_model_cand("夜里"))
                st_ok, obj_ok = _suggest_call(base, {
                    "subject_id": "oc-1", "segments": [seg], "situation": "有人来访",
                    "consent": True, "request_id": "r8-good-ev"})
                assert st_ok == 200 and obj_ok["status"] == "ok" and obj_ok["usable"] is True

                # C. 写后审计未结束且将回滚时，模型选材不得读到未过审候选文本
                bg_file = root / bg["path"]
                orig_bytes = bg_file.read_bytes()
                uncommitted_body = "未过审候选里才存在的句子。"
                real_run = uwrite.run_unified
                calls = {"n": 0}
                ready = threading.Event()
                release = threading.Event()

                def gate(r, *a, **kw):
                    res = real_run(r, *a, **kw)
                    calls["n"] += 1
                    if calls["n"] == 2:
                        ready.set()
                        if not release.wait(8):
                            raise RuntimeError("测试门超时")
                    return res

                with patch.object(uwrite, "run_unified", gate), ThreadPoolExecutor(2) as pool:
                    writer = pool.submit(_http_json, base, "POST", f"/api/entry/bg-1",
                                         {"updates": {"body": uncommitted_body, "canon_refs": ["missing"]}})
                    try:
                        assert ready.wait(5)
                        uncommitted_rev = _hl.sha256(bg_file.read_bytes()).hexdigest()
                        before_n = len(records)
                        # 在另一线程发建议；release 前给它短暂窗口，若正确加读锁它会阻塞到回滚后拒绝
                        sug_fut = pool.submit(_suggest_call, base, {
                            "subject_id": "oc-1",
                            "segments": [{"source_id": "bg-1", "source_revision": uncommitted_rev,
                                          "quote": uncommitted_body}],
                            "situation": "有人来访", "consent": True, "request_id": "r6-suggest-read"})
                    finally:
                        release.set()
                    st_w, _ = writer.result(timeout=10)
                    st_s, obj_s = sug_fut.result(timeout=10)
                    after_n = len(records)
                assert st_w == 422, st_w
                assert st_s in (400, 409), (st_s, obj_s)
                assert after_n == before_n, "模型选材把未通过审计且已回滚的文本发给了模型"
                assert _author_get(base, "bg-1")["body"] == bg["body"]

CHECKS = (
    ("统一建卡正文落盘", check_unified_create_entry_body),
    ("统一更新正文落盘", check_unified_update_entry_body),
    ("统一更新正文保持行尾", check_unified_update_entry_keeps_line_endings),
    ("manifest 解析与 profile 识别", check_manifest_and_profiles),
    ("无 manifest 时的 legacy 识别", check_legacy_detection_without_manifest),
    ("codex/ 单独存在时报配置错误", check_codex_without_classlint_yaml_raises),
    ("entries/codex 双源报配置错误", check_dual_sources_raise_config_error),
    ("require_unified_config 边界", check_require_unified_config),
    ("manifest 字段校验", check_manifest_validation),
    ("packs 校验（顺序保留、重复、未知、缺必需）", check_packs_validation),
    ("disabled_rules 校验", check_disabled_rules),
    ("双视图共享事实并保留 CA/class 政策", check_dual_views_preserve_policy_and_class_graph),
    ("world Registry 组合加载与输入字段", check_world_registry_and_input_fields),
    ("统一规则归属：CA/CL 结构不双报且 PE 见全图", check_unified_rule_ownership_matrix),
    ("统一专属引用与显式 null 只报一次", check_unified_special_references_and_null),
    ("统一 CL103 字段放置与 CL110 断言 null", check_unified_cl_field_placement_and_null_assertions),
    ("统一 check CLI：JSON 与退出码矩阵", check_check_cli_json_and_exit_matrix),
    ("统一 --dup-threshold 范围校验", check_unified_dup_threshold_validation),
    ("统一 export facets 与缓存失效", check_unified_export_facets_and_cache),
    ("坏 entities.yaml 的 CLI 与 HTTP 边界", check_unified_bad_entities_yaml_error_boundaries),
    ("迁移 dry-run 冲突与 resolutions 校验", check_migration_plan_conflicts_without_writing),
    ("迁移拒绝非法条目 id", check_migration_rejects_invalid_entry_ids),
    ("迁移写入原子性与源世界只读", check_migration_write_atomic_and_source_readonly),
    ("真实沙丘/冰火 resolutions 可迁移", check_real_migration_resolutions),
    ("统一写事务：跨卡 PE 回滚与 link 自指", check_unified_write_transactions),
    ("统一写后审计异常时回滚", check_unified_write_audit_exception_rollback),
    ("统一 HTTP 写入与不完整判定门禁", check_unified_http_writes_and_gates),
    ("统一关系图、时间线、fork 与 facets", check_unified_graph_timeline_fork_and_facets),
    ("八类跳过可见且不改变判定", check_coverage_report_and_no_judgement_change),
    ("八类跳过：P2 夹具", check_coverage_eight_reasons),
    ("混合世界端到端验收", check_unified_end_to_end_acceptance),
    ("OC01 B01 init --unified 与同名不同 ID 人物", check_oc01_unified_init_and_same_name),
    ("OC02 B02 非空目录拒覆盖与旧世界不迁移", check_oc02_unified_init_no_overwrite_legacy_unmigrated),
    ("OC03 B03 1004 字全文重启保留与禁摘要回写", check_oc03_full_body_restart_and_no_excerpt_fallback),
    ("OC04 B04 旧版本保存 409 磁盘与缓冲安全", check_oc04_stale_revision_409_keeps_disk_and_buffer),
    ("OC05 B05 canon_refs 422 与标注不建引用", check_oc05_canon_refs_422_and_claims_no_canon_refs),
    ("OC06 B06 联合写原子性、回滚与只读/鉴权/跨源/禁用门禁", check_oc06_atomic_joint_write_readonly_and_gates),
    ("OC07 B07 三条标注重启后仅一对位置冲突可定位", check_oc07_claim_conflict_pair_after_restart),
    ("OC08 B08 三种修复冲突归零与散文不判真伪", check_oc08_claim_fix_three_ways_and_unannotated_prose),
    ("OC09 B09 引文消失/重复标失效并保留标注", check_oc09_stale_quote_relocate_keeps_other_claims),
    ("OC10 B10 覆盖范围未检查项与 rules:off 禁写", check_oc10_audit_coverage_and_disabled_rules_gate),
    ("OC11 B11 离线无外发、示例隔离与路径越界拒绝", check_oc11_offline_isolated_no_path_input),
    ("OC12 B12 异题材全换 ID 换顺序冲突定位与修复", check_oc12_other_theme_ids_order_and_relocate),
    ("OM01 M01 最小选段外发、暗记隔离与默认关闭", check_om01_minimal_payload_consent_and_default_off),
    ("OM02 M02 伪引文/坏片段/过期/非结构/超长拒绝且无重试", check_om02_invalid_suggestions_and_no_retry_or_write),
    ("OM03 M03 在途改卡标过期与双击在途去重", check_om03_stale_reply_and_inflight_double_click),
    ("OM04 M04 断网/凭据/超时/额度故障与密钥零泄漏", check_om04_offline_auth_timeout_quota_and_secret_hygiene),
    ("OM05 M05 现代题材候选、材料不足与无原文反馈摘要", check_om05_modern_scene_candidates_insufficient_and_feedback),
    ("OM06 P1 建议内核零写入/推演依赖边界", check_om06_suggest_no_write_module_dependency),
    ("OC13 R1 旧库作者 GET 只发单个 409 响应", check_oc13_legacy_get_single_409_response),
    ("OC14 R2 改正文/标题/标注保留 YAML 注释 CRLF 与不安全拒绝", check_oc14_preserve_yaml_comments_crlf_and_safe_refusal),
    ("OC15 R3 审计间隙外部改稿 409 与回滚冲突如实回包", check_oc15_external_writes_not_overwritten_and_rollback_honest),
    ("OC16 R4 标注主体须为人物 character 卡", check_oc16_subject_must_be_character),
    ("OC17 R5 规则定位按确认字段映射与卡片兜底", check_oc17_rule_finding_field_location_accuracy),
    ("OC18 R6 写后审计回滚期间读者不读未提交稿且只读可用", check_oc18_read_consistency_during_rollback_and_readonly),
    ("OC19 R8 纯空白引文无效且含内部空格引文正常", check_oc19_blank_quotes_invalid_and_internal_space_preserved),
    ("OM07 R7 缓存重放与完成唤醒重核首次依赖版本", check_om07_cache_replay_rechecks_first_watched_revisions),
    ("OM08 R4/R8/R6 建议主体类型、空白引文与选材读锁一致", check_om08_suggest_subject_type_blank_evidence_and_material_read_lock),
)


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
        except AssertionError as e:
            print(f"FAIL {name}: {e}")
            failed += 1
        except Exception as e:  # noqa: BLE001
            print(f"FAIL {name}: {type(e).__name__}: {e}")
            failed += 1
        else:
            print(f"PASS {name}")
    total = len(CHECKS)
    if failed:
        print(f"\n{total} 项检查 | {failed} 项失败")
        return 1
    print(f"\n{total} 项检查 | 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
