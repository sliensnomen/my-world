"""统一世界的写事务：store 负责原子写，unified 负责全量审计与回滚。"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

from judges.ca.vocab import KIND_INITIAL_SET
from store import write as store_write
from store.model import EVENT_FIELDS, Entry
from store.parse import FRONTMATTER_RE, ID_RE, parse_text

from unified.audit import run_unified
from unified.author import (
    author_body,
    card_from_bytes,
    locate_card_entry,
    read_author_card,
    validate_claims,
)
from unified.config import load_world_config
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
                 layer: str | None = None, body: str | None = None,
                 preserve_body: bool = False) -> WriteResult:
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
        if preserve_body and isinstance(body, str):
            text += "\n" + body.replace("\r\n", "\n").replace("\r", "\n") + "\n"
        elif isinstance(body, str) and body.strip():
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



def _decode_raw_text(old: bytes) -> tuple[str, str, str]:
    bom = "\ufeff" if old.startswith(b"\xef\xbb\xbf") else ""
    raw = old[3:] if bom else old
    text = raw.decode("utf-8")
    nl = "\r\n" if "\r\n" in text else ("\r" if "\r" in text else "\n")
    return text, bom, nl


def _splice_top_level_fields(fm_text: str, updates: dict, nl: str) -> tuple[str | None, str | None]:
    """只替换被改顶层键所占的物理行段，保留其他行、YAML 注释、BOM 与行尾风格。

    用 yaml.compose 的行列位置计算目标键块范围，并排除目标块内的尾部注释行；
    若遇到流式映射、同行多个顶层键或非字符串键等无法安全切分的形态，明确拒绝并返回原因。
    """
    raw_lines = fm_text.splitlines()
    try:
        root_node = yaml.compose(fm_text)
    except yaml.YAMLError as exc:
        return None, f"frontmatter YAML 无法安全解析：{exc}"
    if root_node is None:
        if not raw_lines or all(not ln.strip() for ln in raw_lines):
            parts = []
            for key, val in updates.items():
                parts.extend(_field_dump_lines(key, val))
            return nl.join(parts), None
        return None, "frontmatter 结构非映射，无法安全局部修改并保留注释"
    if not isinstance(root_node, yaml.MappingNode):
        return None, "frontmatter 根节点不是映射，无法安全局部修改并保留注释"

    items = []
    seen = set()
    for k_node, v_node in root_node.value:
        if not isinstance(k_node.value, str):
            return None, "frontmatter 含非字符串键，无法安全局部保留注释"
        key = k_node.value
        if key in seen:
            return None, f"frontmatter 键 `{key}` 重复，拒绝改写"
        seen.add(key)
        items.append((key, k_node, v_node))

    spans: dict[str, tuple[int, int]] = {}
    for key, k_node, v_node in items:
        if key not in updates:
            continue
        start_ln = k_node.start_mark.line
        if k_node.start_mark.column != 0 or start_ln >= len(raw_lines):
            return None, "frontmatter 键不在顶层行首（如流式映射），拒绝在不保注释的前提下改写元数据"
        end_mark = v_node.end_mark
        end_ln = end_mark.line if end_mark.column > 0 else end_mark.line - 1
        while end_ln > start_ln and (
                raw_lines[end_ln].strip() == "" or raw_lines[end_ln].lstrip().startswith("#")):
            end_ln -= 1
        if end_ln < start_ln or end_ln >= len(raw_lines):
            return None, f"无法确定字段 `{key}` 的安全行范围，拒绝改写"
        for other_key, other_k, _ in items:
            if other_key != key and start_ln <= other_k.start_mark.line <= end_ln:
                return None, f"字段 `{key}` 与其他顶层键 `{other_key}` 共用行段，拒绝局部改写以保留注释"
        spans[key] = (start_ln, end_ln)

    lines = list(raw_lines)
    present = sorted((k for k in updates if k in spans), key=lambda k: spans[k][0], reverse=True)
    for key in present:
        start_ln, end_ln = spans[key]
        lines[start_ln:end_ln + 1] = _field_dump_lines(key, updates[key])
    for key in updates:
        if key not in spans:
            lines.extend(_field_dump_lines(key, updates[key]))
    return nl.join(lines), None


def _field_dump_lines(key: str, value) -> list[str]:
    dumped = yaml.safe_dump(
        {key: value}, allow_unicode=True, sort_keys=False,
        default_flow_style=False, width=10 ** 9, line_break="\n",
    ).rstrip("\n")
    return dumped.split("\n")


def _build_candidate_text(text: str, nl: str, rel: str, before, want_meta: dict,
                          body_given: bool, new_body, meta_updates: dict | None = None,
                          *, preserve_body: bool = False) -> tuple[str | None, str | None]:
    """一次拼出完整候选文件并自检：仅改正文时头部字节原样复用，改元数据只做目标键行段最小拼接。"""
    match = FRONTMATTER_RE.match(text)
    if match is None:
        return None, "该条目没有可解析的 frontmatter，请手动编辑"
    if meta_updates is None:
        meta_updates = {k: v for k, v in want_meta.items()
                        if k not in before.meta or before.meta[k] != v}
        if set(before.meta) - set(want_meta):
            return None, "不支持删除既有元数据键的局部改写，拒绝以免破坏注释"

    body_text = None
    if body_given:
        value = new_body if preserve_body else (new_body or "").strip()
        norm_expect = value.replace("\r\n", "\n").replace("\r", "\n")
        body_text = norm_expect.replace("\n", nl)

    if not meta_updates:
        # 仅改正文：开场围栏到闭合围栏整段（含全部注释、行尾与键顺序）逐字节不动
        candidate = text[:match.end()] + ((nl + body_text + nl) if body_text else nl)
    else:
        new_fm, fm_problem = _splice_top_level_fields(match.group(1), meta_updates, nl)
        if fm_problem is not None:
            return None, fm_problem
        head = text[:match.start(1)]
        if body_given:
            mid = text[match.end(1):match.end()]
            candidate = head + new_fm + mid + ((nl + body_text + nl) if body_text else nl)
        else:
            candidate = head + new_fm + text[match.end(1):]

    parsed = parse_text(candidate, rel)
    if parsed.parse_error or parsed.duplicate_keys or parsed.meta != want_meta:
        return None, "写入自检失败（改后的内容与预期不一致），拒绝写入磁盘"
    if body_given:
        norm_got = author_body(parsed.body) if preserve_body else parsed.body.strip().replace("\r\n", "\n").replace("\r", "\n")
        if norm_got != norm_expect:
            return None, "写入自检失败（正文读回与预期不一致），拒绝写入磁盘"
    elif parsed.body != before.body:
        return None, "写入自检失败（未修改的正文发生变化），拒绝写入磁盘"
    return candidate, None


def _external_bytes_check(path: Path, old: bytes, before_stat, before_resolve) -> bool:
    """核对路径身份（解析路径、inode/设备）与原始字节是否仍为本事务读到的版本。"""
    try:
        if path.resolve() != before_resolve:
            return False
        st = path.stat()
        if (st.st_dev, st.st_ino) != (before_stat.st_dev, before_stat.st_ino):
            return False
        return path.read_bytes() == old
    except OSError:
        return False


def _write_and_audit_once(root: Path, entry, old: bytes, bom: str, candidate: str):
    """单次原子替换 + 前后差集审计 + 原字节回滚；外部改动一律按冲突拒绝而不覆盖。"""
    written_bytes = (bom + candidate).encode("utf-8")
    try:
        before_stat = entry.path.stat()
        before_resolve = entry.path.resolve()
    except OSError as exc:
        return WriteResult(2, entry.id, [], f"读取文件状态失败：{exc}")

    baseline = run_unified(root)
    # 耗时基线审计结束后、最终替换前再核对文件身份与原始字节，防审计间隙外部改稿被压回
    if not _external_bytes_check(entry.path, old, before_stat, before_resolve):
        return WriteResult(1, entry.id, [],
                           "write_conflict: 基线审计期间文件已被外部修改或替换，本次未覆盖外部新稿")

    if written_bytes == old:
        return WriteResult(0, entry.id, [])
    try:
        store_write._atomic_write(entry.path, bom + candidate)
    except OSError as exc:
        restored = True
        try:
            if entry.path.read_bytes() != old:
                restored = store_write.restore_if_unchanged(entry.path, written_bytes, old)
        except OSError:
            restored = False
        if not restored:
            return WriteResult(1, entry.id, [],
                               "rollback_conflict: 写入失败后原字节未能恢复（文件已被第三方改动），未覆盖第三方内容")
        return WriteResult(2, entry.id, [], f"写入失败：{exc}")

    try:
        after = run_unified(root)
    except BaseException:
        if store_write.restore_if_unchanged(entry.path, written_bytes, old):
            raise
        return WriteResult(1, entry.id, [],
                           "rollback_conflict: 写后审计异常且源卡已被第三方修改，回滚未覆盖第三方改动")
    new = _new_findings(baseline.findings, after.findings)
    if _errors(new):
        if not store_write.restore_if_unchanged(entry.path, written_bytes, old):
            return WriteResult(
                1, entry.id, new,
                "rollback_conflict: 源卡已被第三方修改，未恢复")
        return WriteResult(1, entry.id, new)
    try:
        disk_now = entry.path.read_bytes()
    except OSError:
        disk_now = None
    if disk_now != written_bytes:
        return WriteResult(1, entry.id, new,
                           "write_conflict: 写后审计后文件被外部改动，本次不作为已保存版本")
    return WriteResult(0, entry.id, new)


def update_entry(root: Path, entry_id: str, updates: dict,
                 confirm_legs: bool = False) -> WriteResult:
    """同一事务内一次构造完整候选文件并原子替换：字段与正文共同成功或共同失败，写后审计红则回滚。"""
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
    for key in updates:
        if not re.fullmatch(r"[a-z0-9_-]+", str(key)):
            return WriteResult(2, entry_id, [],
                               f"字段名 {key!r} 非法（字段名可带下划线，id 词法不管这个）")
    with store_write.world_transaction(root):
        index = scan_sources(root).index
        entry = index.get(entry_id)
        if entry is None:
            return WriteResult(1, entry_id, [], f"条目 `{entry_id}` 不存在")
        old = entry.path.read_bytes()
        try:
            text, bom, nl = _decode_raw_text(old)
        except UnicodeDecodeError as exc:
            return WriteResult(2, entry_id, [], f"文件编码无法解析：{exc}")
        before = parse_text(text, entry.rel)
        if before.parse_error:
            return WriteResult(2, entry_id, [], f"frontmatter 解析失败：{before.parse_error}")
        if before.duplicate_keys:
            return WriteResult(2, entry_id, [],
                               ("这张卡的 frontmatter 有重复字段 "
                                f"{sorted(set(before.duplicate_keys))}：先修掉重复再改"))
        transition_error = store_write._status_transition_error(root, before.meta, updates)
        if transition_error:
            return WriteResult(2, entry_id, [], transition_error)
        want = dict(before.meta)
        want.update(updates)
        candidate, problem = _build_candidate_text(
            text, nl, entry.rel, before, want, body_given, new_body,
            meta_updates=dict(updates))
        if problem is not None:
            return WriteResult(2, entry_id, [], problem)
        return _write_and_audit_once(root, entry, old, bom, candidate)


@dataclass
class AuthorWriteResult:
    status: int
    code: str
    payload: dict


def init_unified_world(root: Path, name: str | None = None) -> tuple[bool, str]:
    """只在不存在的目标路径创建统一世界；失败仅清理本次实际创建的文件和空目录。"""
    root = Path(root)
    if os.path.lexists(root):
        return False, f"目标目录已存在，统一新世界只建在不存在的目录上（不覆盖、不迁移）：{root}"
    world_name = (root.name if name is None else name)
    if not isinstance(world_name, str) or not world_name.strip() or "\x00" in world_name:
        return False, "世界名称必须是非空字符串"
    world_name = world_name.strip()
    manifest_text = yaml.safe_dump({
        "model": "unified",
        "layout": "entries",
        "packs": ["core-ca", "core-cl", "pe"],
        "name": world_name,
        "rules": {},
    }, allow_unicode=True, sort_keys=False)
    manifest_bytes = manifest_text.encode("utf-8")

    missing_chain: list[Path] = []
    cursor = root
    while not os.path.lexists(cursor):
        missing_chain.append(cursor)
        parent = cursor.parent
        if parent == cursor:
            break
        cursor = parent
    missing_chain.reverse()

    created_dirs: list[Path] = []
    created_file: Path | None = None
    try:
        for d in missing_chain:
            d.mkdir()
            created_dirs.append(d)
        for sub in (root / "entries", root / "entries/character", root / "entries/background"):
            if not os.path.lexists(sub):
                sub.mkdir()
                created_dirs.append(sub)
        manifest_path = root / "world.yaml"
        with open(manifest_path, "xb") as fh:
            created_file = manifest_path
            fh.write(manifest_bytes)

        cfg = load_world_config(root)
        if cfg.model != "unified" or cfg.layout != "entries":
            raise ValueError(f"清单自检未通过：model={cfg.model!r}, layout={cfg.layout!r}")
        run_unified(root)
    except BaseException as exc:
        if created_file is not None:
            try:
                if created_file.read_bytes() == manifest_bytes:
                    created_file.unlink()
            except OSError:
                pass
        for d in reversed(created_dirs):
            try:
                d.rmdir()
            except OSError:
                pass
        return False, f"初始化统一世界失败（已清理本次创建内容，未触碰原有文件）：{type(exc).__name__}: {exc}"
    return True, ""


def _write_findings_payload(findings: list) -> list[dict]:
    return [{"rule": f.rule, "level": f.level, "entry": f.entry, "message": f.message}
            for f in findings if f.level == "error"]


def _author_error(status: int, code: str, error: str, **extra) -> AuthorWriteResult:
    payload = {"ok": False, "code": code, "error": error}
    payload.update(extra)
    return AuthorWriteResult(status, code, payload)


def author_create_card(root: Path, data: dict) -> AuthorWriteResult:
    """作者新建 background/character：背景初次正文非空，人物可显式留空，claims 映射 x-oc-claims，不建 canon_refs。"""
    root = Path(root)
    if not isinstance(data, dict):
        return _author_error(400, "invalid_write", "请求体必须是 JSON 对象")
    allowed = {"id", "type", "title", "body", "claims"}
    extra = sorted(set(data) - allowed)
    if extra:
        return _author_error(400, "invalid_field",
                             f"作者建卡不接受字段 {extra}（只收 id/type/title/body/claims，不创建 canon_refs）")
    entry_id = data.get("id")
    type_ = data.get("type")
    title = data.get("title")
    body = data.get("body")
    if not isinstance(entry_id, str) or not ID_RE.fullmatch(entry_id):
        return _author_error(400, "invalid_id",
                             f"id={entry_id!r} 非法（须为小写字母、数字或连字符，不接受路径）")
    if type_ not in ("background", "character"):
        return _author_error(400, "invalid_type", f"type={type_!r} 不支持（作者建卡限 background 与 character）")
    if not isinstance(title, str) or not title.strip():
        return _author_error(400, "invalid_title", "title 必须是非空字符串")
    if not isinstance(body, str):
        return _author_error(400, "invalid_body", "body 必须是字符串")
    if type_ == "background" and not body.strip():
        return _author_error(400, "empty_body", "新建背景时正文不能为空")
    if "claims" in data:
        claim_err = validate_claims(data["claims"])
        if claim_err:
            return _author_error(400, "invalid_claims", claim_err)

    with store_write.world_transaction(root):
        sources = scan_sources(root)
        if any(e.id == entry_id for e in sources.raw_entries):
            return _author_error(409, "id_exists", f"ID `{entry_id}` 已被现有卡片使用，拒绝覆盖")
        fields = {"x-oc-claims": data["claims"]} if "claims" in data else None
        result = create_entry(root, type_, title, entry_id, fields=fields, body=body, preserve_body=True)
        if result.code == 0:
            card, err = read_author_card(root, entry_id)
            if card is None:
                return _author_error(500, "write_verify_failed",
                                     f"建卡后读回失败：{(err or (0, {}))[1].get('error')}")
            want_claims = data["claims"] if "claims" in data else []
            if card["title"] != title or card["body"] != body.replace("\r\n", "\n").replace("\r", "\n") or card["claims"] != want_claims:
                return _author_error(409, "write_conflict",
                                     "建卡后文件被外部改动，读回内容不是本次候选，未当作本次成功")
            return AuthorWriteResult(201, "created", {"ok": True, **card})
        if result.code == 1 and result.error and result.error.startswith("rollback_conflict"):
            return _author_error(409, "rollback_conflict", result.error,
                                 rolled_back=False, findings=_write_findings_payload(result.findings))
        if result.code == 1 and _errors(result.findings):
            return _author_error(
                422, "audit_rejected", "审计不通过，已回滚新建卡片",
                rolled_back=True, findings=_write_findings_payload(result.findings))
        if result.code == 1:
            code = "id_exists" if "已存在" in (result.error or "") else "write_conflict"
            return _author_error(409, code, result.error or "建卡冲突")
        return _author_error(400, "invalid_write", result.error or "建卡失败")


def author_update_card(root: Path, entry_id: str, data: dict) -> AuthorWriteResult:
    """作者改卡：事务内重读并核对字节摘要；一次原子替换 + 审计回滚；身份/类型不可改。"""
    root = Path(root)
    if not isinstance(data, dict):
        return _author_error(400, "invalid_write", "请求体必须是 JSON 对象")
    allowed = {"expected_revision", "title", "body", "claims", "id", "type"}
    extra = sorted(set(data) - allowed)
    if extra:
        return _author_error(
            400, "invalid_field",
            f"作者更新不接受字段 {extra}（只收 expected_revision 与 title/body/claims；禁止摘要字段回写）")
    expected_rev = data.get("expected_revision")
    if not isinstance(expected_rev, str) or not expected_rev:
        return _author_error(400, "revision_required",
                             "必须提供读取卡片时返回的 expected_revision")
    if "id" in data and data["id"] != entry_id:
        return _author_error(400, "immutable_field", "身份 id 不可修改")
    editable = [k for k in ("title", "body", "claims") if k in data]
    if not editable:
        return _author_error(400, "nothing_to_update",
                             "至少提供一个要修改的字段（title、body 或 claims）")
    if "title" in data and (not isinstance(data["title"], str) or not data["title"].strip()):
        return _author_error(400, "invalid_title", "title 必须是非空字符串")
    if "body" in data and not isinstance(data["body"], str):
        return _author_error(400, "invalid_body", "body 必须是字符串")
    if "claims" in data:
        claim_err = validate_claims(data["claims"])
        if claim_err:
            return _author_error(400, "invalid_claims", claim_err)

    with store_write.world_transaction(root):
        entry, locate_err = locate_card_entry(root, entry_id)
        if locate_err is not None:
            status, obj = locate_err
            obj = dict(obj)
            return AuthorWriteResult(status, obj.get("code", "card_unreadable"), obj)
        if "type" in data and data["type"] != entry.meta.get("type"):
            return _author_error(400, "immutable_field", "卡片类型 type 不可修改")
        try:
            old = entry.path.read_bytes()
            text, bom, nl = _decode_raw_text(old)
        except (OSError, UnicodeDecodeError) as exc:
            return _author_error(409, "card_unreadable", f"卡片原文无法读取：{exc}")
        cur_rev = hashlib.sha256(old).hexdigest()
        if cur_rev != expected_rev:
            current = card_from_bytes(old, entry.rel)
            return _author_error(
                409, "revision_conflict",
                "卡片已被其他修改更新（expected_revision 过期）。磁盘保留服务端当前版本，请复制你的草稿后重载或合并",
                current=current)

        before = parse_text(text, entry.rel)
        meta_updates: dict = {}
        want = dict(before.meta)
        if "title" in data:
            meta_updates["title"] = data["title"]
            want["title"] = data["title"]
        if "claims" in data:
            meta_updates["x-oc-claims"] = data["claims"]
            want["x-oc-claims"] = data["claims"]
        candidate, problem = _build_candidate_text(
            text, nl, entry.rel, before, want, "body" in data, data.get("body"),
            meta_updates=meta_updates, preserve_body=True)
        if problem is not None:
            code = "unsafe_frontmatter" if "保留注释" in problem or "行段" in problem or "顶层行首" in problem else "self_check_failed"
            return _author_error(422 if code == "unsafe_frontmatter" else 500, code, problem)

        expected_written = (bom + candidate).encode("utf-8")
        result = _write_and_audit_once(root, entry, old, bom, candidate)
        if result.code == 0:
            try:
                final_bytes = entry.path.read_bytes()
            except OSError as exc:
                return _author_error(500, "write_verify_failed", f"写后读回失败：{exc}")
            if final_bytes != expected_written:
                return _author_error(
                    409, "write_conflict",
                    "写后读回字节与本事务候选不符（存在外部写入），未当作本次保存成功且未覆盖外部内容")
            card = card_from_bytes(final_bytes, entry.rel)
            return AuthorWriteResult(200, "updated", {"ok": True, **card})
        if result.code == 1 and result.error and result.error.startswith("rollback_conflict"):
            return _author_error(409, "rollback_conflict", result.error,
                                 rolled_back=False, findings=_write_findings_payload(result.findings))
        if result.code == 1 and result.error and result.error.startswith("write_conflict"):
            return _author_error(409, "write_conflict", result.error, rolled_back=False)
        if result.code == 1 and _errors(result.findings):
            return _author_error(
                422, "audit_rejected",
                "审计不通过，已回滚本次修改（以下为本次写入触发、回滚后已从全库清除的问题）",
                rolled_back=True, findings=_write_findings_payload(result.findings))
        if result.code == 1:
            return _author_error(409, "write_conflict", result.error or "写入冲突，未覆盖现有内容")
        return _author_error(500, "write_failed", result.error or "写入失败")
