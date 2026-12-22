#!/usr/bin/env python3
"""写路径对照（#77）：同一份数据、同一次改动，CLI 与 HTTP 的写后审计结果必须相同。

跑：python3 tests/test_write_parity.py

比三样：findings（规则号/级别/条目/消息）、退出码与 HTTP 状态码按同一张表对应、
落盘字节。legacy 世界没有连线端点，连线与改字段这两类用「同一 audit 回调的库调用」
当对照面——它们与 CLI 走的是同一个 commit_write。
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import canonlint  # noqa: E402
import serve  # noqa: E402
import store  # noqa: E402

BODY = "正文" * 120
FINDING_RE = re.compile(r"^(\S+) (error|warning|info) (\S+): (.*)$")


def card(entry_id: str, *, layer: str | None = None,
         load_bearing: bool = False, status: str = "canon",
         deps: tuple = (), canon_refs: tuple = ()) -> str:
    """一张最小合法卡。`deps` 是 ((目标 id, kind), …)，用来预置一条已有的边。"""
    meta = [f"id: {entry_id}", f"title: {entry_id}", "type: item", "author: t",
            "date: 2026-01-01", f"status: {status}",
            f"load_bearing: {'true' if load_bearing else 'false'}"]
    if layer:
        meta.append(f"layer: {layer}")
    if canon_refs:
        meta.append("canon_refs:" + "".join(f"\n  - {r}" for r in canon_refs))
    else:
        meta.append("canon_refs: []")
    meta.append("conflicts_with: []")
    if deps:
        meta.append("depends_on:")
        for target, kind in deps:
            meta.append(f"  - id: {target}")
            meta.append(f"    kind: {kind}")
            meta.append("    critical: false")
    else:
        meta.append("depends_on: []")
    meta += ["superseded_by: null", "ai_assisted: false"]
    return "---\n" + "\n".join(meta) + f"\n---\n\n{BODY}\n"


def make_world(td: Path, name: str, entries: dict[str, str]) -> Path:
    root = td / name
    (root / "entries" / "items").mkdir(parents=True)
    for eid, text in entries.items():
        (root / "entries" / "items" / f"{eid}.md").write_text(text, encoding="utf-8")
    return root


def empty_world(td: Path, name: str) -> Path:
    root = td / name
    (root / "entries").mkdir(parents=True)
    return root


def cli_side(world: Path, argv: list[str]) -> tuple[Path, int, list[tuple]]:
    """在进程内跑 CLI 的真实接线（canonlint.main），返回 (世界, 退出码, findings)。"""
    out, err = io.StringIO(), io.StringIO()
    old = sys.argv
    sys.argv = ["canonlint", *argv]
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = canonlint.main()
    finally:
        sys.argv = old
    findings = [m.groups() for line in err.getvalue().splitlines()
                if (m := FINDING_RE.match(line))]
    return world, rc, findings


def http_side(world: Path, path: str, payload: dict) -> tuple[Path, int, list[tuple]]:
    httpd = serve.make_server(world, "127.0.0.1", 0, quiet=True, writable=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    req = urllib.request.Request(
        base + path, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        try:
            with urllib.request.urlopen(req, timeout=30) as res:
                code, body = res.status, res.read()
        except urllib.error.HTTPError as e:
            code, body = e.code, e.read()
    finally:
        httpd.shutdown()
        httpd.server_close()
    data = json.loads(body or b"{}")
    findings = [(f["rule"], f["level"], f["entry"], f["message"])
                for f in data.get("findings", [])]
    return world, code, findings


def lib_side(world: Path, outcome) -> tuple[Path, int, list[tuple]]:
    return world, outcome.code, list(outcome.findings)


def tree_bytes(world: Path) -> dict[str, bytes]:
    return {p.relative_to(world).as_posix(): p.read_bytes()
            for p in sorted((world / "entries").rglob("*")) if p.is_file()}


def assert_same(case: str, left: tuple, right: tuple,
                want_left: int, want_right: int) -> None:
    """两边各自 (世界, 码, findings)：码符合预期、findings 与落盘字节完全相同。"""
    (l_world, l_code, l_findings), (r_world, r_code, r_findings) = left, right
    assert l_code == want_left, f"{case}: 左边码 {l_code}，应为 {want_left}"
    assert r_code == want_right, f"{case}: 右边码 {r_code}，应为 {want_right}"
    assert l_findings == r_findings, (
        f"{case}: findings 不一致\n左: {l_findings}\n右: {r_findings}")
    assert tree_bytes(l_world) == tree_bytes(r_world), (
        f"{case}: 落盘字节不一致\n左: {sorted(tree_bytes(l_world))}\n"
        f"右: {sorted(tree_bytes(r_world))}")


# ---- 建卡：CLI 对 HTTP ----------------------------------------------------


def check_建卡_合法():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        a, b = empty_world(td, "cli"), empty_world(td, "http")
        left = cli_side(a, ["new", "location", "灰港", "--id", "grey-harbor",
                            "--root", str(a)])
        right = http_side(b, "/api/entry",
                          {"type": "location", "title": "灰港", "id": "grey-harbor"})
        assert_same("建卡合法", left, right, 0, 201)


def check_建卡_写后红():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        a, b = empty_world(td, "cli"), empty_world(td, "http")
        left = cli_side(a, ["event", "transfer", "--by", "jia", "--root", str(a)])
        right = http_side(b, "/api/event",
                          {"event_kind": "transfer", "by": ["jia"]})
        assert_same("缺腿事件", left, right, 1, 422)
        assert any(f[0] == "CA702" for f in left[2]), left[2]


# ---- 连线：CLI 对库调用（同一个 audit 回调） ------------------------------


def _link_parity(case: str, want_code: int, entries: dict[str, str],
                 src: str, dst: str, kind: str = "resource") -> None:
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        a = make_world(td, "cli", entries)
        b = make_world(td, "lib", entries)
        left = cli_side(a, ["link", src, dst, "--kind", kind, "--root", str(a)])
        out = store.cmd_link(b, src, dst, kind, False,
                             kind_choices=canonlint.KIND_INITIAL_SET,
                             audit=canonlint.write_audit())
        assert_same(case, left, lib_side(b, out), want_code, want_code)


def check_连线_自指():
    _link_parity("自指", 1, {"jia": card("jia")}, "jia", "jia")


def check_连线_双卡成环():
    # jia 已经依赖 yi；再连 yi → jia 就成环（CA502）
    _link_parity("双卡成环", 1,
                 {"jia": card("jia", deps=(("yi", "resource"),)),
                  "yi": card("yi")},
                 "yi", "jia")


def check_连线_层级倒挂():
    # CA501：源卡承重且层级序号低于目标卡时报错（geo 序号 0 < fiscal 序号 4）
    _link_parity("层级倒挂", 1,
                 {"jia": card("jia", layer="geo", load_bearing=True),
                  "yi": card("yi", layer="fiscal", load_bearing=True)},
                 "jia", "yi")


def check_连线_合法边():
    _link_parity("合法边", 0, {"jia": card("jia"), "yi": card("yi")},
                 "jia", "yi")


def check_连线_旧错不误伤():
    """世界里本来就有 error 时，合法边照样写——只拦新增。"""
    _link_parity("旧错并存", 0,
                 {"jia": card("jia"), "yi": card("yi"),
                  "broken": card("broken", canon_refs=("nobody",))},
                 "jia", "yi")


# ---- 改字段：库调用对 HTTP ------------------------------------------------


def check_改字段_合法迁移():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        entries = {"jia": card("jia", status="draft")}
        a, b = make_world(td, "http", entries), make_world(td, "lib", entries)
        out = store.set_fields(b, "jia", {"status": "trial"},
                               audit=canonlint.write_audit())
        right = http_side(a, "/api/status", {"id": "jia", "status": "trial"})
        assert_same("draft→trial", lib_side(b, out), right, 0, 200)


def check_改字段_非法迁移():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        entries = {"jia": card("jia", status="draft")}
        a, b = make_world(td, "http", entries), make_world(td, "lib", entries)
        out = store.set_fields(b, "jia", {"status": "canon"},
                               audit=canonlint.write_audit())
        right = http_side(a, "/api/status", {"id": "jia", "status": "canon"})
        assert_same("draft→canon 跳级", lib_side(b, out), right, 2, 400)


CHECKS = (
    ("建卡：合法卡 CLI 与 HTTP 同结果", check_建卡_合法),
    ("建卡：写后红的卡 CLI 与 HTTP 同结果", check_建卡_写后红),
    ("连线：自指回滚且两边一致", check_连线_自指),
    ("连线：双卡成环回滚且两边一致", check_连线_双卡成环),
    ("连线：层级倒挂回滚且两边一致", check_连线_层级倒挂),
    ("连线：合法边两边一致", check_连线_合法边),
    ("连线：世界有旧错时合法边照样写", check_连线_旧错不误伤),
    ("改字段：合法迁移两边一致", check_改字段_合法迁移),
    ("改字段：非法迁移两边一致", check_改字段_非法迁移),
)


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
        except AssertionError as e:
            print(f"FAIL {name}: {e}")
            failed += 1
        except Exception as e:  # noqa: BLE001 —— 任何异常都是失败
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
