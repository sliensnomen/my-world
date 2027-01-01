"""P1 单次人物建议：只读、显式同意、最小材料外发、单次请求与严格回包验证。

只接一种 OpenAI 兼容 chat completions 协议（POST JSON，`choices[0].message.content`）。
本模块绝不调用写入接口、事件账本或推演模块，绝不持世界写锁进行网络调用。
模型只看到临时片段编号 `seg-1..` 与处境，看不到卡片 ID、标题、路径、未选卡或审计结果。
"""
from __future__ import annotations

import hashlib
import json
import socket
import threading
import urllib.error
import urllib.request
from pathlib import Path

from store import write as store_write
from unified.author import read_author_card

PROTOCOL_NAME = "openai-chat-completions"
DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_TOKENS = 1200
MAX_TOKENS_CAP = 4096
MAX_SEGMENTS = 8
MAX_SEGMENT_CHARS = 2000
MAX_SITUATION_CHARS = 2000
MAX_TOTAL_INPUT_CHARS = 10000
MAX_HTTP_RESPONSE_BYTES = 262144
MAX_CONTENT_CHARS = 32000
MAX_FIELD_CHARS = 4000
MAX_OPEN_CONDITIONS = 8
MAX_CONDITION_CHARS = 1000
MAX_REGISTRY_ENTRIES = 512

SYSTEM_PROMPT = (
    "你帮助作者推演人物在特定处境下可能会考虑的做法。你只能依据本次给出的处境文字和编号原文片段，"
    "不能假设你认识其他设定或后台资料。只输出一个 JSON 对象，不要输出 Markdown 代码围栏，二选一：\n"
    '1. {"candidates": [...]}，给 1 到 3 个候选。每个候选必须有：'
    '"action"（做法字符串）、'
    '"evidence"（数组，1 到 4 项，每项 {"segment_id": 片段编号如 seg-1, "quote": 该片段里的原文连续子串}）、'
    '"cost"（代价字符串）、'
    '"open_conditions"（字符串数组，列出尚待确认的条件）、'
    '"assumption"（推测性假设字符串；没有额外假设填空字符串）。\n'
    '2. {"insufficient": "材料不足的具体原因"}，当你认为现有片段不足以提出有依据的做法时返回。\n'
    "片段编号只能是输入里给出的编号，quote 必须逐字取自对应片段，不得编造。"
)

FEEDBACK_HUMAN_FIT = (None, "fits", "partial", "not_fit")


def build_feedback_summary(meta: dict, *, human_fit: str | None,
                           steps_completed: bool | None = None,
                           problem_useful: bool | None = None,
                           app_version: str = "unknown",
                           platform: str = "unknown") -> dict:
    """只导出协议、模型、结果状态、版本/平台与体验标记；不接收也不返回任何原文。"""
    if human_fit not in FEEDBACK_HUMAN_FIT:
        raise ValueError(f"human_fit 只能是 {FEEDBACK_HUMAN_FIT}，收到 {human_fit!r}")
    meta = meta if isinstance(meta, dict) else {}
    return {
        "app_version": str(app_version)[:40],
        "platform": str(platform)[:40],
        "protocol": str(meta.get("protocol") or "")[:80],
        "model": str(meta.get("model") or "")[:120],
        "result_state": str(meta.get("result_state") or "")[:40],
        "human_fit": human_fit,
        "experienced": human_fit is not None,
        "steps_completed": bool(steps_completed) if steps_completed is not None else None,
        "problem_useful": bool(problem_useful) if problem_useful is not None else None,
    }


def _err(status: int, code: str, error: str, **extra) -> tuple[int, dict]:
    obj = {"ok": False, "code": code, "error": error}
    obj.update(extra)
    return status, obj


def _invalid_output(reason: str, message: str) -> tuple[int, dict]:
    return _err(502, "invalid_model_output", message, reason=reason)


def _validate_request_shape(data) -> tuple[int, dict] | None:
    if not isinstance(data, dict):
        return _err(400, "invalid_field", "请求体必须是 JSON 对象")
    required = {"subject_id", "segments", "situation", "consent", "request_id"}
    extra = sorted(set(data) - required)
    if extra:
        return _err(400, "invalid_field", f"建议请求不接受额外字段 {extra}（不接收路径、全库或审计结果）")
    missing = sorted(required - set(data))
    if missing:
        return _err(400, "invalid_field", f"建议请求缺少字段 {missing}")
    if data.get("consent") is not True:
        return _err(400, "consent_required", "未取得当次明确同意（consent=true），未发送任何模型请求")
    request_id = data.get("request_id")
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128 or "\x00" in request_id:
        return _err(400, "invalid_request_id", "request_id 必须是 1 到 128 字符的非空字符串")
    subject_id = data.get("subject_id")
    if not isinstance(subject_id, str) or not subject_id:
        return _err(400, "invalid_subject", "subject_id 必须是非空字符串")
    situation = data.get("situation")
    if not isinstance(situation, str) or not situation.strip():
        return _err(400, "invalid_situation", "situation（处境）必须是非空字符串")
    if len(situation) > MAX_SITUATION_CHARS:
        return _err(400, "input_too_large", f"处境文字超过 {MAX_SITUATION_CHARS} 字，请精简处境")
    segs = data.get("segments")
    if not isinstance(segs, list) or not (1 <= len(segs) <= MAX_SEGMENTS):
        return _err(400, "invalid_segments", f"segments 必须是 1 到 {MAX_SEGMENTS} 个已选片段的数组")
    seg_keys = {"source_id", "source_revision", "quote"}
    for i, seg in enumerate(segs):
        if not isinstance(seg, dict) or set(seg) != seg_keys:
            return _err(400, "invalid_segments",
                        f"segments[{i}] 必须且只能包含 source_id、source_revision、quote 三个字段")
        if not isinstance(seg["source_id"], str) or not seg["source_id"]:
            return _err(400, "invalid_segments", f"segments[{i}].source_id 非法")
        if not isinstance(seg["source_revision"], str) or not seg["source_revision"]:
            return _err(400, "invalid_segments", f"segments[{i}].source_revision 非法")
        q = seg["quote"]
        if not isinstance(q, str) or not q.strip():
            return _err(400, "invalid_segments", f"segments[{i}].quote 必须是非空选段")
        if len(q) > MAX_SEGMENT_CHARS:
            return _err(400, "input_too_large", f"第 {i + 1} 段选段超过 {MAX_SEGMENT_CHARS} 字，请缩小选段")
    total = sum(len(s["quote"]) for s in segs) + len(situation)
    if total > MAX_TOTAL_INPUT_CHARS:
        return _err(400, "input_too_large", f"本轮选段与处境合计超过 {MAX_TOTAL_INPUT_CHARS} 字，请缩小选段")
    return None


def _prepare_material(root: Path, data: dict):
    """选材在短本地世界事务读段内一次读完并核对；返回前已释放锁，绝不跨网络持锁。"""
    with store_write.world_transaction(Path(root)):
        return _prepare_material_locked(root, data)


def _prepare_material_locked(root: Path, data: dict):
    subject_id = data["subject_id"]
    subj_card, subj_err = read_author_card(root, subject_id)
    if subj_card is None:
        status, obj = subj_err
        return None, _err(status, obj.get("code", "card_unreadable"), obj.get("error", "人物卡不可读"))
    if subj_card["type"] != "character":
        return None, _err(400, "subject_not_character",
                          f"建议主体必须是人物（character）卡，`{subject_id}` 当前类型为 {subj_card['type']!r}；未发送任何模型请求")

    watched = {subject_id: subj_card["revision"]}
    temp_segments = []
    temp_map: dict[str, str] = {}
    seg_source: dict[str, str] = {}
    for i, seg in enumerate(data["segments"]):
        src_id = seg["source_id"]
        card, err = read_author_card(root, src_id)
        if card is None:
            status, obj = err
            return None, _err(status, obj.get("code", "card_unreadable"), obj.get("error", "来源卡不可读"))
        if card["revision"] != seg["source_revision"]:
            return None, _err(
                409, "source_revision_stale",
                f"来源卡 `{src_id}` 的版本已变化（source_revision 过期），请重新读取确认片段后再发送")
        quote = seg["quote"]
        if quote not in card["body"]:
            return None, _err(400, "segment_not_in_source",
                              f"选段片段不在来源卡 `{src_id}` 的当前正文中，拒绝发送未经确认的片段")
        seg_id = f"seg-{i + 1}"
        temp_segments.append({"segment_id": seg_id, "text": quote})
        temp_map[seg_id] = quote
        seg_source[seg_id] = src_id
        watched[src_id] = card["revision"]

    user_payload = {"situation": data["situation"], "segments": temp_segments}
    user_content = json.dumps(user_payload, ensure_ascii=False, sort_keys=True)
    return {
        "user_content": user_content,
        "temp_map": temp_map,
        "seg_source": seg_source,
        "watched": watched,
    }, None


def _call_model(cfg: dict, user_content: str):
    max_tokens = cfg.get("max_output_tokens", DEFAULT_MAX_TOKENS)
    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool):
        max_tokens = DEFAULT_MAX_TOKENS
    max_tokens = max(1, min(max_tokens, MAX_TOKENS_CAP))
    timeout = float(cfg.get("timeout") or DEFAULT_TIMEOUT)
    body = {
        "model": cfg["model"],
        "max_tokens": max_tokens,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
    }
    req_headers = {"Content-Type": "application/json"}
    api_key = cfg.get("api_key")
    if isinstance(api_key, str) and api_key:
        req_headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(cfg["endpoint"], data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers=req_headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_HTTP_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            exc.close()
        except Exception:
            pass
        if code in (401, 403):
            return _err(502, "model_auth_failed", "模型服务鉴权失败（会话凭据无效或已过期），请更新会话凭据后重试"), None
        if code in (402, 429):
            return _err(502, "model_quota_or_rate", "模型额度不足或触发限流，请检查额度或稍后手动重试（未自动重试）"), None
        return _err(502, "model_upstream_error", f"模型服务返回 HTTP {code}，本次未自动重试"), None
    except (socket.timeout, TimeoutError):
        return _err(504, "model_timeout", "模型请求超时，本次未自动重试。可缩小选段后手动重试"), None
    except urllib.error.URLError as exc:
        if isinstance(getattr(exc, "reason", None), (socket.timeout, TimeoutError)):
            return _err(504, "model_timeout", "模型请求超时，本次未自动重试。可缩小选段后手动重试"), None
        return _err(503, "model_unreachable", "无法连接模型服务（可能断网或服务地址不可达），卡片编辑与保存不受影响"), None
    except (ConnectionError, OSError):
        return _err(503, "model_unreachable", "连接模型服务失败（可能断网或服务不可达），卡片编辑不受影响"), None
    except Exception:
        return _err(503, "model_unreachable", "模型请求未完成（网络或服务异常），本次未自动重试"), None

    if len(raw) > MAX_HTTP_RESPONSE_BYTES:
        return _invalid_output("output_too_long", "模型回包字节数超过上限，已拒绝"), None
    try:
        envelope = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return _invalid_output("non_json", "模型服务返回不是合法 JSON"), None
    try:
        content = envelope["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return _invalid_output("candidate_schema", "模型服务回包缺少 choices[0].message.content"), None
    if not isinstance(content, str):
        return _invalid_output("candidate_schema", "模型输出 content 不是字符串"), None
    return None, content


def _validate_candidates(content: str, prep: dict):
    if len(content) > MAX_CONTENT_CHARS:
        return _invalid_output("output_too_long", f"模型输出超过 {MAX_CONTENT_CHARS} 字上限")
    try:
        parsed = json.loads(content.strip())
    except ValueError:
        return _invalid_output("non_json", "模型输出不是约定的 JSON 结构，不能作为有效建议")
    if not isinstance(parsed, dict):
        return _invalid_output("non_json", "模型输出 JSON 不是对象")

    if "candidates" not in parsed:
        ins = parsed.get("insufficient")
        if isinstance(ins, str) and ins.strip() and len(ins) <= MAX_FIELD_CHARS:
            return {"kind": "insufficient", "reason": ins.strip(), "candidates": []}
        return _invalid_output("candidate_schema", "模型输出既非候选列表也非明确的材料不足说明")

    raw_cands = parsed["candidates"]
    if not isinstance(raw_cands, list) or not (1 <= len(raw_cands) <= 3):
        return _invalid_output("candidates_count", "模型候选数量必须在 1 到 3 个之间（或明确返回材料不足）")

    temp_map = prep["temp_map"]
    seg_source = prep["seg_source"]
    out_cands = []
    for c in raw_cands:
        if not isinstance(c, dict):
            return _invalid_output("candidate_schema", "候选项必须是 JSON 对象")
        need = ("action", "evidence", "cost", "open_conditions", "assumption")
        if any(k not in c for k in need):
            return _invalid_output("candidate_schema", "候选缺少 action/evidence/cost/open_conditions/assumption 字段")
        action, cost, assumption = c["action"], c["cost"], c["assumption"]
        oc = c["open_conditions"]
        if (not isinstance(action, str) or not action.strip() or not isinstance(cost, str)
                or not cost.strip() or not isinstance(assumption, str) or not isinstance(oc, list)):
            return _invalid_output("candidate_schema", "候选字段类型不符：做法与代价为非空字符串，假设为字符串，待确认项为字符串数组")
        if not all(isinstance(x, str) for x in oc):
            return _invalid_output("candidate_schema", "open_conditions 数组元素必须都是字符串")
        if (len(action) > MAX_FIELD_CHARS or len(cost) > MAX_FIELD_CHARS
                or len(assumption) > MAX_FIELD_CHARS or len(oc) > MAX_OPEN_CONDITIONS
                or any(len(x) > MAX_CONDITION_CHARS for x in oc)):
            return _invalid_output("output_too_long", "候选字段文字超出长度上限，请缩小范围后重试")

        evs = c["evidence"]
        if not isinstance(evs, list) or not (1 <= len(evs) <= 4):
            return _invalid_output("candidate_schema", "每个候选至少需要一条、至多四条依据引文")
        ev_out = []
        for ev in evs:
            if not isinstance(ev, dict) or not isinstance(ev.get("segment_id"), str) or not isinstance(ev.get("quote"), str):
                return _invalid_output("candidate_schema", "引文条目须含字符串 segment_id 与 quote")
            seg_id = ev["segment_id"]
            q = ev["quote"]
            if seg_id not in temp_map:
                return _invalid_output("unknown_segment",
                                       f"模型引用了本次未提供的片段编号 `{seg_id}`，已拒绝整条建议")
            if not q or not q.strip() or q not in temp_map[seg_id]:
                return _invalid_output("fabricated_quote",
                                       "模型给出的引文为空、仅含空白字符或不是对应已选片段中的原文子串，已拒绝整条建议")
            ev_out.append({"segment_id": seg_id, "quote": q, "source_id": seg_source[seg_id]})
        out_cands.append({
            "action": action, "cost": cost, "assumption": assumption,
            "open_conditions": list(oc), "evidence": ev_out,
        })
    return {"kind": "ok", "reason": None, "candidates": out_cands}


def _is_stale(root: Path, watched: dict) -> bool:
    """返回前本地短读锁重验首次依赖版本；网络等待期间从不调用也不持锁。"""
    with store_write.world_transaction(Path(root)):
        for src_id, old_rev in watched.items():
            card, err = read_author_card(root, src_id)
            if card is None or err is not None or card["revision"] != old_rev:
                return True
        return False


def _envelope_base(request_id: str, model: str, deduplicated: bool) -> dict:
    return {
        "title": "人物可能会考虑",
        "footer": "尚未发生",
        "label": "尚未发生",
        "render": "plain_text",
        "request_id": request_id,
        "deduplicated": deduplicated,
        "event_written": False,
        "world_written": False,
        "card_modified": False,
        "notes": [
            "引文匹配只证明出处确实来自已选片段，是否贴合人设需作者本人评价",
            "以上只是人物可能会考虑的方向，尚未发生：不会写入事件、推进时钟或修改卡片",
        ],
        "_model": model,
    }


def _owner_suggest(root: Path, data: dict, cfg: dict, prep: dict, model: str) -> tuple[int, dict]:
    request_id = data["request_id"]
    call_err, content = _call_model(cfg, prep["user_content"])
    if call_err is not None:
        return call_err

    checked = _validate_candidates(content, prep)
    base = _envelope_base(request_id, model, False)
    model_for_meta = base.pop("_model")
    base["meta"] = {"protocol": PROTOCOL_NAME, "model": model_for_meta, "result_state": None}

    if isinstance(checked, tuple):
        # 格式/引文无效也先看来源是否已变化？按原校验原因返回，不展示无效候选。
        return checked

    if _is_stale(root, prep["watched"]):
        obj = {**base, "status": "stale", "ok": False, "stale": True, "usable": False,
               "candidates": [], "reason": None,
               "notice": "建议返回期间人物或所选来源资料已被修改，旧回应已标为过期并丢弃，不影响当前卡片。"}
        obj["meta"]["result_state"] = "stale"
        return 200, obj

    if checked["kind"] == "insufficient":
        obj = {**base, "status": "insufficient", "ok": True, "stale": False, "usable": False,
               "candidates": [], "reason": checked["reason"],
               "notice": "模型判断现有已选材料不足，未强行编造候选。"}
        obj["meta"]["result_state"] = "insufficient"
        return 200, obj

    obj = {**base, "status": "ok", "ok": True, "stale": False, "usable": True,
           "candidates": checked["candidates"], "reason": None}
    obj["meta"]["result_state"] = "ok"
    obj["meta"]["candidate_count"] = len(checked["candidates"])
    return 200, obj


def _replay_from_cache(root: Path, entry: dict, request_id: str) -> tuple[int, dict]:
    """同版缓存/唤醒返回前重核首次请求实际依赖的全部卡片版本（含未选段的人物卡）。"""
    status = entry["status"]
    resp = entry["response"]
    if status == 200 and resp.get("status") in ("ok", "insufficient"):
        if _is_stale(root, entry["watched"]):
            stale_obj = {
                "title": resp.get("title", "人物可能会考虑"),
                "footer": resp.get("footer", "尚未发生"),
                "label": resp.get("label", "尚未发生"),
                "render": resp.get("render", "plain_text"),
                "notes": list(resp.get("notes") or []),
                "request_id": request_id,
                "deduplicated": True,
                "status": "stale",
                "ok": False,
                "stale": True,
                "usable": False,
                "candidates": [],
                "reason": None,
                "notice": "自首次请求以来人物或所选来源资料已被修改，缓存结果已过期不可使用；请用新请求号重新发起。",
                "event_written": False,
                "world_written": False,
                "card_modified": False,
                "meta": {**dict(resp.get("meta") or {}), "result_state": "stale"},
            }
            return 200, stale_obj
    out = dict(resp)
    out["deduplicated"] = True
    return status, out


def handle_author_suggest(root: Path, data, cfg: dict | None, registry_lock: threading.Lock,
                          registry: dict) -> tuple[int, dict]:
    root = Path(root)
    cfg = cfg or {}
    if cfg.get("enabled") is not True:
        return _err(403, "suggest_disabled",
                    "人物建议入口未开启（默认关闭）；人物卡编辑与离线审计不依赖本功能")
    if not cfg.get("endpoint") or not cfg.get("model"):
        return _err(503, "suggest_not_configured",
                    "人物建议已开启但未配置服务端点或模型名，本次未发送请求；基础编辑功能不受影响")

    shape_err = _validate_request_shape(data)
    if shape_err is not None:
        return shape_err

    prep, prep_err = _prepare_material(root, data)
    if prep_err is not None:
        return prep_err

    fp_obj = {k: data[k] for k in ("subject_id", "segments", "situation", "consent")}
    fp = hashlib.sha256(json.dumps(fp_obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    request_id = data["request_id"]
    timeout = float(cfg.get("timeout") or DEFAULT_TIMEOUT)

    with registry_lock:
        if len(registry) >= MAX_REGISTRY_ENTRIES:
            done_keys = [k for k, v in registry.items() if v.get("state") == "done"]
            for k in done_keys[:max(1, len(done_keys) // 4)]:
                registry.pop(k, None)
        existing = registry.get(request_id)
        if existing is not None:
            if existing["fp"] != fp:
                return _err(409, "request_id_reused",
                            "同一 request_id 已用于另一份材料；一次明确点击请使用一个独立的新请求号")
            entry = existing
            event = entry["event"]
            owner = False
        else:
            entry = {"state": "in_flight", "fp": fp, "event": threading.Event(),
                     "status": None, "response": None, "watched": dict(prep["watched"])}
            registry[request_id] = entry
            event = entry["event"]
            owner = True

    if not owner:
        if not event.wait(timeout=timeout + 20.0):
            return _err(504, "model_timeout", "等待同一在途建议完成超时，未重复发起模型调用")
        return _replay_from_cache(root, entry, request_id)

    fallback = _err(500, "suggest_internal_error", "建议处理内部异常，未写入世界或卡片；本次未自动重试")
    status, obj = fallback
    try:
        status, obj = _owner_suggest(root, data, cfg, prep, cfg["model"])
    except Exception:
        status, obj = fallback
    finally:
        with registry_lock:
            entry["status"] = status
            entry["response"] = obj
            entry["state"] = "done"
        event.set()
    return status, obj
