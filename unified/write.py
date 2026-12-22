"""统一世界的写事务：store 负责原子写，unified 负责全量审计与回滚。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

from judges.ca.vocab import KIND_INITIAL_SET
from store import write as store_write
from store.model import EVENT_FIELDS, Entry
from store.parse import FRONTMATTER_RE, ID_RE, parse_text

from unified.audit import run_unified
from unified.model import scan_sources

CA_TYPES = ("character", "event", "faction", "item", "location")


@dataclass
class WriteResult:
    code: int
    entry_id: str | None
    findings: list
    error: str | None = None


def _finding_key(finding) -> tuple:
    return (finding.rule, finding.level, finding.entry, finding.message)


def _new_findings(before, after) -> list:
    seen = {_finding_key(finding) for finding in before}
    return [finding for finding in after if _finding_key(finding) not in seen]


def _errors(findings) -> list:
    return [finding for finding in findings if finding.level == "error"]


def create_entry(root: Path, type_: str | None, title: str | None,
                 entry_id: str | None, *, fields: dict | None = None,
                 author: str | None = None, load_bearing: bool = False,
                 layer: str | None = None, body: str | None = None) -> WriteResult:
    """建卡：任意合法 type；CA 五类默认治理字段，其余类型只写 id/title/type。"""
    root = Path(root)
    if not isinstance(type_, str) or not ID_RE.match(type_):
        return WriteResult(2, entry_id, [],
                           f"type={type_!r} 非法（须匹配 ^[a-z0-9-]+$）")
    if not isinstance(title, str) or not title:
        return WriteResult(2, entry_id, [], "缺少标题")
    if entry_id is None:
        entry_id = store_write.slugify(title)
    if not isinstance(entry_id, str) or not ID_RE.match(entry_id):
        return WriteResult(2, entry_id, [],
                           f"id={entry_id!r} 非法（小写字母/数字/连字符）")

    rel = Path("entries") / type_ / f"{entry_id}.md"
    path = root / rel
    with store_write.world_transaction(root):
        if os.path.lexists(path):
            return WriteResult(1, entry_id, [], f"{rel} 已存在，拒绝覆盖")
        baseline = run_unified(root)

        meta: dict = {"id": entry_id, "title": title, "type": type_}
        if type_ in CA_TYPES:
            meta.update({
                "author": author or "anonymous",
                "date": date.today().isoformat(),
                "status": "draft",
                "load_bearing": bool(load_bearing),
                "canon_refs": [],
                "conflicts_with": [],
                "depends_on": [],
                "superseded_by": None,
                "ai_assisted": False,
            })
            if load_bearing:
                meta["layer"] = layer
        if fields:
            meta.update(fields)
        meta["id"], meta["title"], meta["type"] = entry_id, title, type_
        text = ("---\n"
                + yaml.safe_dump(meta, allow_unicode=True, sort_keys=False)
                + "---\n")
        if isinstance(body, str) and body.strip():
            text += "\n" + body.strip() + "\n"
        else:
            # 与旧格式建卡一致：不传正文就留占位提示
            text += "\n（正文 200 字起步）\n"

        written = text.encode("utf-8")
        created = False
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "x", encoding="utf-8", newline="") as handle:
                created = True
                handle.write(text)
        except FileExistsError:
            return WriteResult(1, entry_id, [], f"{rel} 已存在，拒绝覆盖")
        except OSError as exc:
            if created:
                try:
                    path.unlink()
                except OSError:
                    pass
            return WriteResult(2, entry_id, [], f"建卡失败：{exc}")

        try:
            after = run_unified(root)
        except BaseException:
            if store_write.unlink_if_unchanged(path, written):
                try:
                    path.parent.rmdir()
                except OSError:
                    pass
            raise
        new = _new_findings(baseline.findings, after.findings)
        if _errors(new):
            if not store_write.unlink_if_unchanged(path, written):
                return WriteResult(
                    1, entry_id, new,
                    "rollback_conflict: 新卡已被第三方修改，未删除")
            try:
                path.parent.rmdir()
            except OSError:
                pass
            return WriteResult(1, entry_id, new)
    return WriteResult(0, entry_id, new)


def _insert_dependency(entry, dst: str, kind: str,
                       critical: bool) -> tuple[bytes | None, str | None]:
    """按 store 的结构插入纪律改一张卡的 depends_on；返回（写出的字节, 错误）。"""
    text, bom, nl = store_write._read_file(entry.path)
    match = FRONTMATTER_RE.match(text)
    if match is None:
        return None, "该条目没有可解析的 frontmatter，请手动编辑"
    before = parse_text(text, entry.rel)
    if before.duplicate_keys:
        return None, ("这张卡的 frontmatter 有重复字段 "
                      f"{sorted(set(before.duplicate_keys))}：先修掉重复再连线")
    view = before.as_entry(Entry)
    if any(relation.target == dst and relation.attrs.get("kind") == kind
           for relation in view.edges_of("depends_on")):
        return None, "edge-exists"

    dep = {"id": dst, "kind": kind, "critical": bool(critical)}
    old_meta = dict(before.meta)
    want_meta = dict(old_meta)
    want_meta["depends_on"] = list(old_meta.get("depends_on") or []) + [dict(dep)]

    new_fm = store_write._insert_dep(match.group(1), dep, nl)
    if new_fm is not None:
        candidate = store_write._splice(text, match, new_fm)
        if not store_write._verify(candidate, entry.rel, want_meta, dep):
            new_fm = None
    if new_fm is None:
        new_fm = store_write._dump_meta(want_meta, nl).rstrip("\r\n")
        candidate = store_write._splice(text, match, new_fm)
        if not store_write._verify(candidate, entry.rel, want_meta, dep):
            return None, "写入自检失败（重排后的内容与预期不一致），拒绝写入磁盘"
    return (bom + candidate).encode("utf-8"), None


def _replace_fields(root: Path, entry, updates: dict) -> tuple[bytes | None, str | None]:
    """整块重写 frontmatter：事件腿/列表等非标量字段走这里（会重排键序）。"""
    text, bom, nl = store_write._read_file(entry.path)
    match = FRONTMATTER_RE.match(text)
    if match is None:
        return None, "该条目没有可解析的 frontmatter，请手动编辑"
    before = parse_text(text, entry.rel)
    if before.duplicate_keys:
        return None, ("这张卡的 frontmatter 有重复字段 "
                      f"{sorted(set(before.duplicate_keys))}：先修掉重复再改")
    transition_error = store_write._status_transition_error(
        root, before.meta, updates)
    if transition_error:
        return None, transition_error
    want = dict(before.meta)
    want.update(updates)
    if want == before.meta:
        return b"", None
    new_fm = store_write._dump_meta(want, nl).rstrip("\r\n")
    candidate = store_write._splice(text, match, new_fm)
    if parse_text(candidate, entry.rel).meta != want:
        return None, "写入自检失败（改后的内容与预期不一致），拒绝写入磁盘"
    return (bom + candidate).encode("utf-8"), None


def link_entry(root: Path, src: str, dst: str, kind: str,
               critical: bool = False) -> WriteResult:
    """给 src 追加 depends_on 边；写后审计新增 error 就恢复源卡原字节。"""
    root = Path(root)
    if kind not in KIND_INITIAL_SET and not str(kind).startswith("x-"):
        return WriteResult(2, src, [],
                           f"kind={kind!r} 须在 {sorted(KIND_INITIAL_SET)} 内或带 x- 前缀")
    with store_write.world_transaction(root):
        index = scan_sources(root).index
        for entry_id in (src, dst):
            if entry_id not in index:
                return WriteResult(1, src, [], f"条目 `{entry_id}` 不存在")
        entry = index[src]
        baseline = run_unified(root)
        old = entry.path.read_bytes()
        written, problem = _insert_dependency(entry, dst, kind, critical)
        if problem == "edge-exists":
            return WriteResult(0, src, [], None)
        if problem is not None:
            return WriteResult(2, src, [], problem)
        try:
            store_write._atomic_write(entry.path, written.decode("utf-8"))
        except OSError as exc:
            return WriteResult(2, src, [], f"写入失败：{exc}")

        try:
            after = run_unified(root)
        except BaseException:
            store_write.restore_if_unchanged(entry.path, written, old)
            raise
        new = _new_findings(baseline.findings, after.findings)
        if _errors(new):
            if not store_write.restore_if_unchanged(entry.path, written, old):
                return WriteResult(
                    1, src, new,
                    "rollback_conflict: 源卡已被第三方修改，未恢复")
            return WriteResult(1, src, new)
    return WriteResult(0, src, new)


def update_entry(root: Path, entry_id: str, updates: dict,
                 confirm_legs: bool = False) -> WriteResult:
    """标量字段走 store.set_fields；事件腿字段必须显式 confirm_legs；body 改 frontmatter 之后的正文。"""
    root = Path(root)
    if "id" in updates and updates["id"] != entry_id:
        return WriteResult(2, entry_id, [], "id 不可改（身份由文件名与索引共同固定）")
    updates = dict(updates)
    body_given = "body" in updates
    new_body = updates.pop("body") if body_given else None
    if body_given and new_body is not None and not isinstance(new_body, str):
        return WriteResult(2, entry_id, [], "body 必须是字符串")
    legs = sorted(set(updates) & set(EVENT_FIELDS))
    if legs and not confirm_legs:
        return WriteResult(2, entry_id, [], "legs_confirmation_required")
    with store_write.world_transaction(root):
        index = scan_sources(root).index
        entry = index.get(entry_id)
        if entry is None:
            return WriteResult(1, entry_id, [], f"条目 `{entry_id}` 不存在")
        baseline = run_unified(root)
        old = entry.path.read_bytes()
        if updates:
            scalar = all(value is None or isinstance(value, (str, bool, int, float))
                         for value in updates.values())
            if scalar:
                code, message = store_write.set_fields(root, entry_id, updates)
                if code:
                    return WriteResult(code, entry_id, [], message)
            else:
                written, problem = _replace_fields(root, entry, updates)
                if problem is not None:
                    return WriteResult(2, entry_id, [], problem)
                if written:
                    try:
                        store_write._atomic_write(entry.path, written.decode("utf-8"))
                    except OSError as exc:
                        return WriteResult(2, entry_id, [], f"写入失败：{exc}")
        if body_given:
            try:
                text, bom, nl = store_write._read_file(entry.path)
                match = FRONTMATTER_RE.match(text)
                if match is None:
                    return WriteResult(2, entry_id, [], "该条目没有可解析的 frontmatter，请手动编辑")
                before_meta = parse_text(text, entry.rel).meta
                body_text = (new_body or "").strip().replace("\r\n", "\n").replace("\n", nl)
                candidate = text[:match.end()] + ((nl + body_text + nl) if body_text else nl)
                parsed = parse_text(candidate, entry.rel)
                if parsed.meta != before_meta or parsed.body.strip() != body_text:
                    return WriteResult(2, entry_id, [], "写入自检失败（改后的内容与预期不一致），拒绝写入磁盘")
                store_write._atomic_write(entry.path, bom + candidate)
            except OSError as exc:
                return WriteResult(2, entry_id, [], f"写入失败：{exc}")

        written = entry.path.read_bytes()
        try:
            after = run_unified(root)
        except BaseException:
            store_write.restore_if_unchanged(entry.path, written, old)
            raise
        new = _new_findings(baseline.findings, after.findings)
        if _errors(new):
            if not store_write.restore_if_unchanged(entry.path, written, old):
                return WriteResult(
                    1, entry_id, new,
                    "rollback_conflict: 源卡已被第三方修改，未恢复")
            return WriteResult(1, entry_id, new)
    return WriteResult(0, entry_id, new)
