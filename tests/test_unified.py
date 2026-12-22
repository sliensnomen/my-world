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
