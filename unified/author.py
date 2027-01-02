"""作者试写内核：全文读取、字节版本摘要与设定标注对照审计（全部只读，离线）。

本模块不写盘、不发起网络请求、不修改 `canon_refs`、不把标注写入世界事实。
标注存放约定：API 字段名 `claims` ↔ 来源卡 frontmatter 扩展字段 `x-oc-claims`。
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from store import write as store_write
from store.parse import FRONTMATTER_RE, ID_RE, parse_text

from unified.audit import run_unified

CLAIMS_META_KEY = "x-oc-claims"
CLAIM_SLOTS = ("location",)
CARD_KEYS = ("id", "type", "title", "body", "revision", "claims", "path")


def card_revision(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def decode_text(data: bytes) -> tuple[str, str]:
    bom = "\ufeff" if data.startswith(b"\xef\xbb\xbf") else ""
    raw = data[3:] if bom else data
    return raw.decode("utf-8"), bom


def author_body(raw: str) -> str:
    """编辑视图只去掉约定的一对排版换行，保留缩进和额外空行。"""
    return raw.replace("\r\n", "\n").replace("\r", "\n").removeprefix("\n").removesuffix("\n")


def card_from_bytes(data: bytes, rel: str) -> dict:
    text, _ = decode_text(data)
    parsed = parse_text(text, rel)
    meta = parsed.meta if isinstance(parsed.meta, dict) else {}
    claims = meta.get(CLAIMS_META_KEY)
    if not isinstance(claims, list):
        claims = []
    return {
        "id": meta.get("id"),
        "type": meta.get("type"),
        "title": meta.get("title"),
        "body": author_body(parsed.body),
        "revision": card_revision(data),
        "claims": claims,
        "path": rel,
    }


def locate_card_entry(root: Path, entry_id: str):
    """返回 (raw_entry, (http_status, error_obj))。歧义、损坏一律拒绝且不返回正文。"""
    root = Path(root)
    if not isinstance(entry_id, str) or not ID_RE.fullmatch(entry_id):
        return None, (400, {
            "ok": False, "code": "invalid_id",
            "error": f"id={entry_id!r} 非法（须为小写字母、数字或连字符，不接受路径）",
        })
    from unified.model import scan_sources

    sources = scan_sources(root)
    matches = [e for e in sources.raw_entries if e.id == entry_id]
    if not matches:
        broken = [e for e in sources.raw_entries
                  if e.parse_error and Path(e.rel).stem == entry_id]
        if broken:
            return None, (409, {
                "ok": False, "code": "card_unreadable",
                "error": f"卡片 `{entry_id}` 原文解析失败，禁止编辑：{broken[0].parse_error}",
                "path": broken[0].rel,
            })
        return None, (404, {
            "ok": False, "code": "card_not_found",
            "error": f"条目 `{entry_id}` 不存在",
        })
    if len(matches) > 1:
        return None, (409, {
            "ok": False, "code": "ambiguous_id",
            "error": f"id `{entry_id}` 同时对应多张卡（{len(matches)} 张），有歧义，拒绝定位与编辑",
            "paths": sorted(e.rel for e in matches),
        })
    entry = matches[0]
    if entry.parse_error or entry.duplicate_keys:
        detail = entry.parse_error or f"frontmatter 重复字段 {sorted(set(entry.duplicate_keys))}"
        return None, (409, {
            "ok": False, "code": "card_unreadable",
            "error": f"卡片 `{entry_id}` 原文损坏或有重复键，禁止编辑：{detail}",
            "path": entry.rel,
        })
    return entry, None


def read_author_card(root: Path, entry_id: str):
    """在短世界事务读段内定位并读取：与写后审计/回滚互斥，不写盘、不占用 wgp_write_lock。"""
    with store_write.world_transaction(Path(root)):
        entry, err = locate_card_entry(root, entry_id)
        if err is not None:
            return None, err
        try:
            data = entry.path.read_bytes()
        except OSError as exc:
            return None, (409, {
                "ok": False, "code": "card_unreadable",
                "error": f"读取卡片失败：{exc}", "path": entry.rel,
            })
        card = card_from_bytes(data, entry.rel)
        if card["id"] != entry_id:
            return None, (409, {
                "ok": False, "code": "write_conflict",
                "error": "读取期间卡片身份发生变化，请重试", "path": entry.rel,
            })
        return card, None


def validate_claims(claims) -> str | None:
    if not isinstance(claims, list):
        return "claims 必须是数组"
    seen_ids = set()
    required = ("id", "subject_id", "slot", "at", "value", "quote")
    for i, item in enumerate(claims):
        if not isinstance(item, dict):
            return f"claims[{i}] 必须是 JSON 对象"
        extra = sorted(set(item) - set(required))
        if extra:
            return f"claims[{i}] 含不支持的字段：{extra}"
        for key in required:
            if key not in item or not isinstance(item[key], str):
                return f"claims[{i}].{key} 必须是字符串"
        cid = item["id"].strip()
        if not cid or "\x00" in cid or "\n" in cid:
            return f"claims[{i}].id 必须是非空单行字符串"
        if cid in seen_ids:
            return f"同一张卡内标注 id `{cid}` 重复"
        seen_ids.add(cid)
        if item["slot"] not in CLAIM_SLOTS:
            return f"claims[{i}].slot={item['slot']!r} 不支持（首版仅支持 location）"
    return None


def _claim_line_and_count(text: str, rel_body: str, quote: str) -> tuple[int, int]:
    disp = rel_body
    count = 0
    if quote.strip() and quote in disp:
        count = sum(1 for _ in re.finditer("(?=" + re.escape(quote) + ")", disp))
    line = 1
    if count == 1 and disp:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        m = FRONTMATTER_RE.match(text)
        body_start = m.end() if m else 0
        base_off = body_start + int(text.startswith("\n", body_start))
        rel_off = disp.find(quote)
        if base_off >= 0 and rel_off >= 0:
            line = 1 + text.count("\n", 0, base_off + rel_off)
    return line, count


def analyze_claims(sources) -> tuple[list[dict], list[dict], dict]:
    """对照已保存卡片上的 `x-oc-claims`。失效/缺值标注只进 issues，不参与冲突。"""
    from collections import Counter

    id_counts = Counter(e.id for e in sources.raw_entries if e.id and not e.parse_error)
    unique_card_ids = {eid for eid, n in id_counts.items() if n == 1}
    character_ids = {
        e.id for e in sources.raw_entries
        if e.id and not e.parse_error and not e.duplicate_keys
        and isinstance(e.meta, dict) and e.meta.get("type") == "character"
        and id_counts[e.id] == 1
    }
    valid_records: list[dict] = []
    issues: list[dict] = []
    total = 0

    for e in sorted(sources.raw_entries, key=lambda x: x.rel):
        raw_claims = e.meta.get(CLAIMS_META_KEY) if isinstance(e.meta, dict) else None
        if not isinstance(raw_claims, list) or not raw_claims:
            continue
        try:
            text, _ = decode_text(e.path.read_bytes())
        except (OSError, UnicodeDecodeError):
            continue
        parsed = parse_text(text, e.rel)
        body = author_body(parsed.body)
        for idx, claim in enumerate(raw_claims):
            total += 1
            if not isinstance(claim, dict):
                issues.append({
                    "claim_id": f"#{idx + 1}", "source_card_id": e.id, "card_id": e.id,
                    "path": e.rel, "field": CLAIMS_META_KEY, "line": None,
                    "reason": "invalid_shape", "reasons": ["invalid_shape"],
                    "message": "标注不是对象，无法判断", "claim": claim,
                })
                continue
            cid = claim.get("id") if isinstance(claim.get("id"), str) else f"#{idx + 1}"
            slot = claim.get("slot")
            subject_id = claim.get("subject_id") if isinstance(claim.get("subject_id"), str) else ""
            at = claim.get("at") if isinstance(claim.get("at"), str) else ""
            value = claim.get("value") if isinstance(claim.get("value"), str) else ""
            quote = claim.get("quote") if isinstance(claim.get("quote"), str) else ""

            reasons: list[tuple[str, str, str]] = []
            if slot != "location":
                reasons.append(("unsupported_slot", CLAIMS_META_KEY,
                                f"属性 slot={slot!r} 非首版 location，无法判断"))
            if not subject_id.strip():
                reasons.append(("missing_subject", CLAIMS_META_KEY, "未指定对照人物（缺 subject_id），无法判断"))
            elif subject_id not in character_ids:
                if subject_id in unique_card_ids:
                    reasons.append(("subject_not_character", CLAIMS_META_KEY,
                                    f"subject_id `{subject_id}` 不是人物（character）卡，不能充当人物主体"))
                else:
                    reasons.append(("unknown_subject", CLAIMS_META_KEY,
                                    f"subject_id `{subject_id}` 未指向唯一已保存人物卡，无法判断"))
            if not at.strip():
                reasons.append(("missing_at", CLAIMS_META_KEY, "未填写明确时点（at 为空），无法判断"))
            if not value.strip():
                reasons.append(("missing_value", CLAIMS_META_KEY, "缺少地点值（value 为空），无法判断"))

            line, qcount = _claim_line_and_count(text, body, quote)
            if not quote:
                reasons.append(("quote_missing", "body", "未填写引文，无法定位，需重新选择"))
            elif not quote.strip():
                reasons.append(("quote_blank", "body", "引文仅含空白字符，不能作为设定依据，需重新选择原文"))
            elif qcount == 0:
                reasons.append(("quote_missing", "body", "引文在本卡正文中已找不到，需重新定位（原标注保留）"))
            elif qcount > 1:
                reasons.append(("quote_duplicate", "body",
                                f"引文在本卡正文中出现 {qcount} 次（不唯一），需重新选择唯一片段（原标注保留）"))

            if reasons:
                issues.append({
                    "claim_id": cid, "source_card_id": e.id, "card_id": e.id,
                    "path": e.rel, "field": reasons[0][1], "line": line if reasons[0][1] == "body" else None,
                    "reason": reasons[0][0], "reasons": [r[0] for r in reasons],
                    "message": "；".join(r[2] for r in reasons), "claim": claim,
                })
            else:
                side = {
                    "claim_id": cid, "id": cid, "source_card_id": e.id, "card_id": e.id,
                    "path": e.rel, "field": "body", "line": line, "quote": quote,
                    "value": value, "at": at, "subject_id": subject_id, "slot": "location",
                }
                valid_records.append(side)

    valid_records.sort(key=lambda r: (r["subject_id"], r["at"], r["value"],
                                      r["source_card_id"], r["claim_id"]))
    conflicts: list[dict] = []
    for i, a in enumerate(valid_records):
        for b in valid_records[i + 1:]:
            if a["subject_id"] != b["subject_id"] or a["at"] != b["at"]:
                continue
            if a["value"] == b["value"]:
                continue
            conflicts.append({
                "title": "两条设定待核对",
                "subject_id": a["subject_id"],
                "at": a["at"],
                "slot": "location",
                "values": sorted({a["value"], b["value"]}),
                "claims": [dict(a), dict(b)],
                "source_card_ids": sorted({a["source_card_id"], b["source_card_id"]}),
                "edit_cards": sorted({a["source_card_id"], b["source_card_id"]}),
            })
    conflicts.sort(key=lambda c: (
        c["subject_id"], c["at"], tuple(sorted(s["claim_id"] for s in c["claims"]))))

    issues.sort(key=lambda x: (x["source_card_id"], str(x["claim_id"])))
    stats = {"total_claims": total, "valid_claims": len(valid_records)}
    return conflicts, issues, stats


RULE_FIELD_MAP = {"CA401": "canon_refs", "CA402": "canon_refs", "CA102": "status"}


def _serialize_rule_finding(f, sources) -> dict:
    card_id = None
    path = f.entry
    for e in sources.raw_entries:
        if e.rel == f.entry:
            card_id = e.id if not e.parse_error else None
            path = e.rel
            break
        if e.id and e.id == f.entry and card_id is None:
            card_id = e.id
            path = e.rel
    field = None
    line = None
    mapped_field = RULE_FIELD_MAP.get(f.rule)
    if card_id is not None and mapped_field is not None:
        field = mapped_field
        try:
            raw_text, _ = decode_text(Path(sources.root, path).read_bytes())
            m = FRONTMATTER_RE.match(raw_text)
            if m is not None:
                for idx, fm_line in enumerate(m.group(1).splitlines()):
                    if fm_line.lstrip().startswith(mapped_field + ":"):
                        line = 2 + idx
                        break
        except OSError:
            pass
    return {
        "source": "rule", "rule": f.rule, "level": f.level, "entry": f.entry,
        "card_id": card_id, "path": path, "field": field, "line": line,
        "message": f.message,
        "edit": {"card_id": card_id, "path": path, "field": field, "line": line},
    }


def build_author_audit(root: Path, *, include_claims: bool = True, world_result=None) -> dict:
    """审计已存文件的一致性视图：整段短世界事务内读取，返回前释放，不写盘。"""
    with store_write.world_transaction(Path(root)):
        return _build_author_audit_locked(
            root, include_claims=include_claims, world_result=world_result)


def _build_author_audit_locked(root: Path, *, include_claims: bool, world_result) -> dict:
    root = Path(root)
    result = world_result if world_result is not None else run_unified(root)
    sources = result.views.sources

    if include_claims:
        conflicts, issues, stats = analyze_claims(sources)
        claim_check_state = "enabled"
    else:
        conflicts, issues = [], []
        stats = {"total_claims": 0, "valid_claims": 0}
        claim_check_state = "disabled"
        for e in sources.raw_entries:
            raw_c = e.meta.get(CLAIMS_META_KEY) if isinstance(e.meta, dict) else None
            if isinstance(raw_c, list):
                stats["total_claims"] += len(raw_c)

    rule_findings = [_serialize_rule_finding(f, sources) for f in result.findings]
    rules_disabled = sorted(result.disabled)
    judgement_complete = not rules_disabled

    unchecked = [
        "未标注的正文散文：不会自动判断其中陈述是否为真",
        "比喻、人物自己的猜想、暗示与不可靠自述：不会自动升格为冲突或事实",
        "作者编辑器里尚未保存的修改：本次只审计磁盘上已保存的文件",
    ]
    if rules_disabled:
        unchecked.append(f"已停用的规则（{', '.join(rules_disabled)}）：本次未覆盖，不能视为判定完整")
    if not include_claims:
        unchecked.append("作者标注检查当前已停用：未对照 x-oc-claims，不能据此认为无设定冲突")

    return {
        "ok": True,
        "unified": True,
        "scope": "saved_only",
        "unsaved_included": False,
        "rule_findings": rule_findings,
        "claim_conflicts": conflicts,
        "claim_issues": issues,
        "counts": {
            "rule_errors": sum(1 for f in result.findings if f.level == "error"),
            "rule_warnings": sum(1 for f in result.findings if f.level == "warning"),
            "rule_infos": sum(1 for f in result.findings if f.level == "info"),
            "claim_conflicts": len(conflicts),
            "claim_issues": len(issues),
            "claims_total": stats["total_claims"],
            "claims_valid": stats["valid_claims"],
        },
        "coverage": {
            "rule_engine": "run_unified",
            "rules_disabled": rules_disabled,
            "author_claim_check": claim_check_state,
            "claim_slot": "location" if include_claims else None,
            "claims_total": stats["total_claims"],
            "claims_valid": stats["valid_claims"] if include_claims else 0,
            "basis": "saved_files_only",
        },
        "unchecked": unchecked,
        "rules_disabled": rules_disabled,
        "judgement_complete": judgement_complete,
        "notice": ("仅审计磁盘已保存版本，未保存草稿不在本次范围内；"
                   "未标注散文不判定真伪，作者标注只是设定对照，不写入世界事实。"),
    }
