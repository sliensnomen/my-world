#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WGP HTTP 接口：把世界数据交给前端；默认只读，`--writable` 才开写。

    python3 serve.py [世界目录] [--host 127.0.0.1] [--port 8000] [--pack econ]
                     [--writable [--token T] [--write-log PATH]]

路由
    GET /                  一页说明（不是界面）
    GET /api/health        存活 + 版本号
    GET /api/world         整个世界（与 `canonlint export` 同一份数据）
    GET /api/entry/<id>    单个条目 + 跟它相关的边（进的和出的）
    GET /api/raw/<path>    世界目录里的原始文件（只读，给"看原文"用）
    GET /web/...           ./web 目录下的静态文件（前端可以放这儿，同源，省掉 CORS）
    GET /api/git/...        世界仓库的 Git 状态/历史/分支/diff（只读）
    POST /api/entry        写一张卡（仅 --writable；写完即审，红则回滚）
    POST /api/event        记一笔账（仅 --writable；同上）
    POST /api/status       升格/降级（仅 --writable；同上）
    POST /api/git/commit   提交选中文件（仅 --writable；本地 commit，不 push）
    POST /api/git/branch   建分支并切过去（仅 --writable）
    POST /api/git/checkout 切分支（仅 --writable）

规矩
    · 默认只读：任何非 GET/HEAD 一律 405；`--writable` 只开写卡、记账、升格
      和网页 Git 的 commit/branch/checkout。
    · 写请求只收同源页面发来的 `application/json`：跨源写（含表单式 simple POST）
      一律拒绝。默认只靠「同源」；`--token` 再加一道 Bearer 凭据，`--write-log`
      把每次写的结果记成 JSONL（只记结果，不记 token/请求体）。
    · 每次请求重新读盘：Markdown 是唯一真相，改完文件刷新页面就是新数据。
    · 读不写盘、不留时间戳 —— 同一份数据两次请求字节一致。
"""
from __future__ import annotations

import argparse
import hmac
import html
import json
import os
import sys
import threading
import secrets
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import canonlint  # noqa: E402  （同一个目录里的参考实现）
import gitweb  # noqa: E402  （网页的 Git 读/写服务）

from store.contract import contract_status as _contract_status  # noqa: E402


def contract_headers(status: dict | None = None) -> dict:
    """兼容模式下的响应头：让 HTTP 客户端一眼看出这不是完整契约审计（#12）。"""
    st = status if status is not None else _contract_status()
    if not st.get("degraded"):
        return {}
    headers = {"X-WGP-Compat": "builtin",
               "X-WGP-Contract-Source": str(st.get("source") or "builtin")}
    if st.get("version"):
        headers["X-WGP-Contract-Version"] = str(st["version"])
    if st.get("fingerprint"):
        headers["X-WGP-Contract-Fingerprint"] = str(st["fingerprint"])
    return headers

WEB_DIR = HERE / "web"
_LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})


def _loopback_netloc_ok(netloc: str) -> bool:
    """netloc（Host 头或 Origin.netloc）是否为无 userinfo、合法端口的回环地址。"""
    if not netloc or "@" in netloc:
        return False
    try:
        u = urlparse("//" + netloc)
        _ = u.port
        hname = (u.hostname or "").lower()
    except ValueError:
        return False
    return u.path == "" and hname in _LOOPBACK_HOSTNAMES


ROUTES = ["/", "/api/health", "/api/world", "/api/timeline", "/api/entry/<id>",
          "/api/raw/<path>", "/api/git/status", "/api/git/log",
          "/api/git/diff", "/api/git/branches", "/api/author/cards",
          "/api/author/cards/<id>", "/api/author/audit", "/api/author/suggest", "/web/..."]
_MAX_BODY = 1 << 20  # 写请求体上限：一张卡的 frontmatter 再大也用不到 1 MiB

_CTYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
}


def _world_signature(root: Path) -> tuple:
    """世界目录的内容指纹：每个文件 (相对路径, size, mtime_ns)。O(文件数) 的 stat。

    只 stat 不读——写入端（CLI 或本进程写接口）都会改 mtime/size，缓存随即失效。
    """
    rows = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or ".git" in p.parts:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        rows.append((str(p.relative_to(root)), st.st_size, st.st_mtime_ns))
    return tuple(rows)


def _inside(target: Path, base: Path) -> bool:
    """target 是不是就在 base 里面（防 ../ 穿越）。"""
    return target == base or base in target.parents


def _header_value(value: str, *, as_path: bool = False) -> str:
    """把要放进响应头的字符串变回 ASCII。

    HTTP 头字段是 latin-1（RFC 9110 的 field-value 更窄：不许裸 CR/LF）。文件名是
    UTF-8 的，直接塞进去 `send_header` 会抛 UnicodeEncodeError —— 异常发生在已经写了
    状态行之后，于是客户端收到 **0 字节**，看起来像「接口挂了」。带 CR/LF 的文件名
    更糟：那是响应头注入。所以：路径类按百分号编码（可逆，前端 decodeURIComponent
    就能还原），其它值一律剔除 CR/LF 与控制字符。
    """
    if as_path:
        return quote(value, safe="/")
    return "".join(ch for ch in value
                   if ch >= " " and ch != "\x7f" and ord(ch) < 0x100)


class Handler(BaseHTTPRequestHandler):
    server_version = "wgp-serve/" + canonlint.PROTOCOL_VERSION
    protocol_version = "HTTP/1.1"

    # ---- 基础设施 -------------------------------------------------------

    def log_message(self, fmt, *args):  # 默认那行日志太吵，压成一行
        if not getattr(self.server, "quiet", False):
            sys.stderr.write("  %s\n" % (fmt % args))

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        if code == 405:
            self.send_header("Allow", "GET, HEAD, OPTIONS")
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        headers = contract_headers()
        if extra:
            headers.update(extra)
        for k, v in headers.items():
            self.send_header(k, v if k != "X-WGP-Path" else _header_value(v, as_path=True))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj, extra: dict | None = None) -> None:
        # backslashreplace 是最后一道保险：任何漏出去的代理字符都变成 `\udcff` 字面量，
        # 而不是让整个响应变成 0 字节（`export_world` 已经清洗过一层）。
        body = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8", "backslashreplace")
        self._send(code, body, "application/json; charset=utf-8", extra)

    def _export(self) -> dict:
        """整份导出；按键（全目录 stat 指纹）缓存，任何文件改动都会让它失效。

        #15：完整审计是 O(条目数 + 查重候选)，1000 条目级要数秒。接口的多条路由都
        要同一份数据（/api/world、/api/health、/api/entry），冷启动付一次，
        热路径只花一次目录 stat 的钱。
        """
        root = self.server.wgp_root
        unified = (root / "world.yaml").is_file()
        if unified:
            from unified.export import config_fingerprint, export_unified

            # world.yaml 的内容也进缓存键：Pack 与 rules 改了，旧导出必须失效。
            sig = (_world_signature(root), config_fingerprint(root))
        else:
            sig = _world_signature(root)
        cached = getattr(self.server, "wgp_export_cache", None)
        if cached and cached[0] == sig:
            return cached[1]
        if unified:
            data = export_unified(root)
        else:
            data = canonlint.export_world(root, self.server.wgp_packs,
                                          (), self.server.wgp_extra_known)
        with self.server.wgp_cache_lock:
            self.server.wgp_export_cache = (sig, data)
        return data

    # ---- 路由 -----------------------------------------------------------

    def _check_loopback_host(self) -> bool:
        """校验 Host 头在回环白名单内；不通过时写出唯一 403 响应并返回 False。"""
        if _loopback_netloc_ok(self.headers.get("Host") or ""):
            return True
        self._json(403, {
            "code": "forbidden_host",
            "error": "Host 头必须是本机回环地址（127.0.0.1 / localhost / [::1]，可带端口）；"
                     "拒绝非回环 Host 以防 DNS 重绑定",
        })
        return False

    def _same_world_session(self):
        session = self.headers.get("X-World-Session")
        if session is None or session == self.server.world_session:
            return True
        self._json(409, {"code": "world_changed",
                         "error": "服务已重启或世界已切换，请复制草稿后重新打开世界"})
        return False

    def do_GET(self):  # noqa: N802 （http.server 的命名）
        from unified.config import ConfigError as UnifiedConfigError

        if not self._check_loopback_host() or not self._same_world_session():
            return
        try:
            return self._do_GET()
        except UnifiedConfigError as exc:
            return self._json(500, {
                "code": "world_config_error",
                "error": str(exc),
            })

    def _do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path in ("/", "/index.html"):
            return self._index()
        if path == "/api/health":
            from unified.config import load_world_config
            data = self._export()
            root = self.server.wgp_root
            display = load_world_config(root).name if self._is_unified() else root.name
            return self._json(200, {
                "ok": True,
                "world": self.server.wgp_root.name,
                "display_name": display or root.name,
                "session": self.server.world_session,
                "protocol_version": data["protocol_version"],
                "contract_version": data["contract_version"],
                "counts": data["counts"],
                "writable": bool(getattr(self.server, "wgp_writable", False)),
                "unified": self._is_unified(),
                "required_legs": {k: list(v)
                                  for k, v in canonlint.ledger.REQUIRED_LEGS.items()},
            })
        if path == "/api/world":
            return self._json(200, self._export())
        if path == "/api/timeline":
            # 时间轴是导出条目的只读投影：不新增判定，也不改 /api/world 的字段合同。
            return self._json(200, canonlint.timeline_from_export(
                self._export()["entries"]))
        if path == "/api/author/audit":
            return self._author_audit()
        if path == "/api/author/cards":
            return self._json(405, {"code": "method_not_allowed",
                                    "error": "列表请用 /api/world；编辑请 GET /api/author/cards/<id>"})
        if path.startswith("/api/author/cards/"):
            return self._author_get_card(path[len("/api/author/cards/"):])
        if path.startswith("/api/git/"):
            return self._git_get(path)
        if path.startswith("/api/entry/"):
            return self._entry(path[len("/api/entry/"):])
        if path.startswith("/api/raw/"):
            return self._raw(path[len("/api/raw/"):])
        if path == "/web" or path.startswith("/web/"):
            return self._static(path)
        return self._json(404, {"error": f"没有这个路由: {path}", "routes": ROUTES})

    def _author_require_unified(self) -> bool:
        """返回 True 表示已拒绝并写出唯一响应，调用方必须立即结束处理。"""
        if self._is_unified():
            return False
        self._json(409, {
            "ok": False, "code": "unified_required", "unified": False,
            "error": "作者接口仅用于统一世界；旧格式世界不自动迁移、不写标记。请沿用原有 "
                     "/api/entry/<id> 编辑入口，或新建统一世界副本",
            "legacy_edit_endpoint": "/api/entry/<id>",
        })
        return True

    def _author_get_card(self, entry_id: str):
        if self._author_require_unified():
            return None
        from unified.author import read_author_card
        card, err = read_author_card(self.server.wgp_root, entry_id)
        if card is None:
            status, obj = err
            return self._json(status, obj)
        return self._json(200, card)

    def _author_audit(self):
        if self._author_require_unified():
            return None
        from unified.author import build_author_audit
        query = parse_qs(urlparse(self.path).query)
        include_claims = (query.get("claims", ["on"])[0] != "off")
        report = build_author_audit(self.server.wgp_root, include_claims=include_claims)
        return self._json(200, report)

    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def _readonly(self):  # 写操作一律拒绝
        self._json(405, {"code": "read_only", "error": "只读接口：只能用 GET/HEAD",
                         "allow": "GET, HEAD, OPTIONS", "routes": ROUTES})

    timeout = 30  # 客户端连着不發 body 时，读请求最多等这么久（防 slowloris 占线程）

    def _token_ok(self) -> bool:
        """--token 设置后，写请求要 `Authorization: Bearer <token>`；读接口不受影响。"""
        want = getattr(self.server, "wgp_token", None)
        if not want:
            return True
        hdr = self.headers.get("Authorization") or ""
        got = hdr[7:].strip() if hdr.lower().startswith("bearer ") else ""
        return hmac.compare_digest(got, want)

    def _finish(self, action: str, code: int, obj,
                extra: dict | None = None) -> None:
        """统一出口：先写审计日志（成功/回滚/拒绝都记），再回 JSON。"""
        self._audit_write(action, code, obj)
        return self._json(code, obj, extra)

    def _audit_write(self, action: str, code: int, obj) -> None:
        """写请求一行 JSONL：时间、来源、动作、id、状态、踩到的规则。

        只记「谁在何时改了什么结果」，不记 token、不记请求体。
        """
        path = getattr(self.server, "wgp_write_log", None)
        if path is None:
            return
        rec = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "remote": self.client_address[0] if self.client_address else None,
            "action": action,
            "id": None,
            "status": code,
        }
        if isinstance(obj, dict):
            eid = obj.get("id")
            if isinstance(eid, str):
                rec["id"] = eid
        if rec["id"] is None:
            fallback = getattr(self, "_req_id", None)
            if isinstance(fallback, str):
                rec["id"] = fallback
            fs = obj.get("findings")
            if isinstance(fs, list):
                rules = sorted({f.get("rule") for f in fs
                                if isinstance(f, dict) and f.get("rule")})
                if rules:
                    rec["rules"] = rules
        line = json.dumps(rec, ensure_ascii=False)
        with self.server.wgp_log_lock:
            try:
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError as e:  # 日志写不了不影响业务，但要让人看见
                self.log_error("写审计日志失败：%s", e)

    def do_POST(self):  # noqa: N802
        """写端点（人机交互 Phase 2）：只有 `--writable` 才开；默认只读。

        纪律与 pre-commit 钩子同源：先走 store 的写入路径，再跑审计——
        有 error 就回滚刚写的文件并回 422（钩子语义延伸到 HTTP）。

        写请求必须**同源 + application/json**：`text/plain` 的 simple POST 不触发
        预检，光靠 CORS 响应头挡不住（任意网页都能替用户写卡），所以在这里挡。
        `--token` 再加一道 Bearer 凭据；`--write-log` 把每次写的结果记一行。
        """
        if not self._check_loopback_host() or not self._same_world_session():
            return
        path = unquote(urlparse(self.path).path)
        self._req_id = None  # keep-alive 会复用 handler 实例，别把上一笔的 id 记进日志
        action = {"/api/entry": "entry", "/api/event": "event",
                  "/api/status": "status", "/api/git/commit": "git_commit",
                  "/api/git/branch": "git_branch",
                  "/api/git/checkout": "git_checkout"}.get(path)
        if action is None and path.startswith("/api/entry/"):
            action = "update"
        if path == "/api/author/cards":
            action = "author_create"
        elif path.startswith("/api/author/cards/"):
            action = "author_update"
        elif path == "/api/author/suggest":
            action = "suggest"
        action = action or "unknown"
        if not getattr(self.server, "wgp_writable", False):
            return self._readonly()
        if not self._token_ok():
            return self._finish(action, 401, {
                "code": "unauthorized",
                "error": "写请求需要 Authorization: Bearer <token>（服务端 --token 设置）",
            }, extra={"WWW-Authenticate": 'Bearer realm="wgp"'})
        origin = self.headers.get("Origin")
        if origin and not self._same_origin(origin):
            return self._finish(action, 403, {
                "code": "cross_origin",
                "error": "跨源写请求被拒绝（只接受同源页面发来的请求）"})
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            return self._finish(action, 415, {
                "code": "unsupported_media_type",
                "error": "写请求的 Content-Type 必须是 application/json",
                "got": self.headers.get("Content-Type")})
        # 读 body 在锁外：慢客户端（只发头、body 一点点挤）不能把写入口锁死。
        data, err = self._read_json(action)
        if err:
            return err
        self._req_id = data.get("id") if isinstance(data.get("id"), str) else None
        if self._req_id is None and path.startswith("/api/entry/"):
            self._req_id = path[len("/api/entry/"):] or None
        if path.startswith("/api/author/cards/"):
            self._req_id = path[len("/api/author/cards/"):] or None
        if path == "/api/author/suggest":
            self._req_id = data.get("request_id") if isinstance(data.get("request_id"), str) else None
        if path.startswith("/api/git/"):
            return self._post_git(path, data, action)
        # 网络建议调用绝不进入世界写锁 / world_transaction：只在外层鉴权后只读核验并外发。
        if path == "/api/author/suggest":
            return self._post_author_suggest(data)
        if self._is_unified():
            disabled = self._export().get("rules_disabled") or []
            if disabled and not getattr(self.server, "wgp_accept_disabled_rules", False):
                return self._finish(action, 409, {
                    "code": "judgement_incomplete",
                    "error": "PE 规则被 rules: off 关闭，判定不完整，拒绝写入",
                    "rules_disabled": disabled,
                })
        try:
            # 写锁只包「写卡 + 全库审 + 回滚」这一段：审计回滚是差集删除，
            # 不串行化的话 A 的回滚会删掉 B 刚建好的卡。
            # #11：写锁（进程内）+ 世界事务锁（跨进程）必须覆盖完整的
            # 「读—改—写—审—回滚」，否则外部 CLI 能在审计窗口里插进来。
            with self.server.wgp_write_lock, canonlint.store.world_transaction(
                    self.server.wgp_root):
                if self._is_unified():
                    return self._post_unified(path, data, action)
                if path == "/api/entry":
                    return self._post_card(False, data, action)
                if path == "/api/event":
                    return self._post_card(True, data, action)
                if path == "/api/status":
                    return self._post_status(data, action)
                if path.startswith("/api/author/"):
                    return self._finish(action, 409, {
                        "ok": False, "code": "unified_required", "unified": False,
                        "error": "作者接口仅用于统一世界；旧格式世界不自动迁移，请使用原有 "
                                 "/api/entry 或 /api/entry/<id> 编辑入口",
                        "legacy_edit_endpoint": "/api/entry/<id>",
                    })
                return self._finish(action, 404, {
                    "error": f"没有这个路由: {path}", "routes": ROUTES})
        except (BrokenPipeError, ConnectionResetError):
            raise
        except Exception as e:  # noqa: BLE001 —— HTTP 边界：任何异常都变成 500，不许断连
            if not getattr(self, "_headers_buffer", None):
                self.log_error("写请求内部错误：%s: %s", type(e).__name__, e)
                return self._finish(action, 500, {
                    "error": f"服务器内部错误（{type(e).__name__}）"})
            raise

    def _git_get(self, path: str) -> None:
        query = urlparse(self.path).query
        try:
            q = parse_qs(query)
            if path == "/api/git/status":
                return self._json(200, gitweb.status(self.server.wgp_root))
            if path == "/api/git/log":
                try:
                    limit = int((q.get("limit") or ["30"])[0])
                except ValueError:
                    limit = 30
                return self._json(200, gitweb.log(self.server.wgp_root, limit))
            if path == "/api/git/branches":
                return self._json(200, gitweb.branches(self.server.wgp_root))
            if path == "/api/git/diff":
                commit = (q.get("commit") or [None])[0]
                rel = (q.get("path") or [None])[0]
                return self._json(200, gitweb.diff(self.server.wgp_root, commit, rel))
            return self._json(404, {"error": f"没有这个路由: {path}", "routes": ROUTES})
        except gitweb.GitError as exc:
            return self._json(exc.status, {"code": exc.code, "error": str(exc)})

    def _post_git(self, path: str, data: dict, action: str) -> None:
        """Git 写入口：只在 --writable 下到得了这里；不走世界事务/审计回滚。"""
        try:
            with self.server.wgp_write_lock:
                if path == "/api/git/commit":
                    paths = data["paths"] if "paths" in data else None
                    if paths is not None and not isinstance(paths, list):
                        return self._finish(action, 400, {
                            "code": "bad_paths", "error": "paths 必须是路径列表"})
                    result = gitweb.commit(self.server.wgp_root, data.get("message"), paths)
                elif path == "/api/git/branch":
                    result = gitweb.create_branch(self.server.wgp_root, data.get("name"),
                                                  bool(data.get("checkout", True)))
                elif path == "/api/git/checkout":
                    result = gitweb.checkout(self.server.wgp_root, data.get("name"))
                else:
                    return self._finish(action, 404, {
                        "error": f"没有这个路由: {path}", "routes": ROUTES})
            return self._finish(action, 200, result)
        except gitweb.GitError as exc:
            return self._finish(action, exc.status, {
                "code": exc.code, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 —— HTTP 边界：别让 Git 异常断连
            self.log_error("Git 写请求内部错误：%s: %s", type(exc).__name__, exc)
            return self._finish(action, 500, {
                "error": f"服务器内部错误（{type(exc).__name__}）"})

    def _same_origin(self, origin: str) -> bool:
        """写请求只认同源 Origin：netloc 与 Host 一致（scheme 只认 http/https）。

        没有 Origin 的请求（curl、脚本）放行——浏览器发起的跨源请求一定带 Origin，
        带上了就必须对得上；`Origin: null`（沙箱 iframe / file://）没有 netloc，拒绝。
        """
        try:
            parts = urlparse(origin)
        except ValueError:
            return False
        host = (self.headers.get("Host") or "").strip().lower()
        if not host or not parts.netloc:
            return False
        return (parts.scheme in ("http", "https")
                and _loopback_netloc_ok(parts.netloc)
                and parts.netloc.lower() == host)

    def _read_json(self, action: str):
        raw_len = self.headers.get("Content-Length")
        try:
            length = int(raw_len or 0)
        except ValueError:
            self._finish(action, 400, {
                "error": f"Content-Length 非法: {raw_len!r}"})
            return None, True
        if length < 0 or length > _MAX_BODY:
            self._finish(action, 413, {
                "error": f"请求体过大（上限 {_MAX_BODY} 字节）"})
            return None, True
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, TypeError) as e:
            self._finish(action, 400, {"error": f"JSON 解析失败: {e}"})
            return None, True
        if not isinstance(data, dict):
            self._finish(action, 400, {"error": "请求体必须是 JSON 对象"})
            return None, True
        return data, None

    def _post_status(self, data, action: str):
        """治理动作（人机交互 Phase 3）：升格（draft→trial→canon）/ 降级（archived）。

        与写卡同一条纪律：走 store 的行级写入 + 写完即审、红则回滚。
        """
        root = self.server.wgp_root
        entry_id = data.get("id")
        if not isinstance(entry_id, str) or not entry_id:
            return self._finish(action, 400, {"error": "id 必须是非空字符串"})
        updates: dict = {}
        if "status" in data:
            status = data["status"]
            if not isinstance(status, str) or status not in canonlint.VALID_STATUS:
                return self._finish(action, 400, {
                    "error": f"status={status!r} 非法，须为 "
                             f"{sorted(canonlint.VALID_STATUS)}"})
            updates["status"] = status
        if "superseded_by" in data:
            sup = data["superseded_by"]
            if sup is not None and not isinstance(sup, str):
                return self._finish(action, 400, {"error": "superseded_by 必须是字符串或 null"})
            updates["superseded_by"] = sup
        if not updates:
            return self._finish(action, 400, {"error": "必须给至少一个字段（status/superseded_by）"})
        outcome = canonlint.store.set_fields(
            root, entry_id, updates,
            audit=canonlint.write_audit(
                packs=getattr(self.server, "wgp_packs", ()),
                extra_known=self.server.wgp_extra_known))
        return self._write_outcome(action, outcome, ok_code=200)

    def _write_outcome(self, action: str, outcome, ok_code: int):
        """store 的 WriteOutcome → HTTP 响应（与 CLI 退出码同一张表）。"""
        if outcome.kind == "ok":
            return self._finish(action, ok_code, {"ok": True, "id": outcome.entry_id})
        if outcome.kind == "audit_failed":
            return self._finish(action, 422, {
                "error": outcome.message,
                "findings": [{"rule": r, "level": l, "entry": e, "message": m}
                             for r, l, e, m in outcome.findings]})
        if outcome.kind == "rollback_conflict":
            return self._finish(action, 409, {
                "error": outcome.message,
                "hint": f"请手工检查 {outcome.conflict_path}"})
        if outcome.kind == "exists":
            return self._finish(action, 409, {"error": outcome.message})
        if outcome.kind == "not_found":
            return self._finish(action, 404, {"error": outcome.message})
        return self._finish(action, 400, {"error": outcome.message})

    def _post_card(self, event: bool, data, action: str):
        root = self.server.wgp_root
        legs = ("when", "when_sort", "by", "to", "object", "from", "result",
                "owns", "custody_of", "member_of")
        entry_id = data.get("id")
        if entry_id is not None and not isinstance(entry_id, str):
            return self._finish(action, 400, {"error": "id 必须是字符串"})
        author = data.get("author")
        if author is not None and not isinstance(author, str):
            return self._finish(action, 400, {"error": "author 必须是字符串"})
        card_body = data.get("body")
        if card_body is not None and not isinstance(card_body, str):
            return self._finish(action, 400, {"error": "body 必须是字符串"})
        if event:
            kind = data.get("event_kind")
            experimental = isinstance(kind, str) and kind.startswith("x-") and len(kind) > 2
            if not isinstance(kind, str) or (
                    kind not in canonlint.ledger.EVENT_KINDS and not experimental):
                return self._finish(action, 400, {
                    "error": f"event_kind={kind!r} 非法，须为 "
                             f"{sorted(canonlint.ledger.EVENT_KINDS)} 或 x- 开头的实验值"})
            type_ = "event"
            title = data.get("title") or f"{kind} 事件"
            if not isinstance(title, str):
                return self._finish(action, 400, {"error": "title 必须是字符串"})
            fields = {k: data[k] for k in legs if k in data}
            fields["event_kind"] = kind
        else:
            type_ = data.get("type")
            title = data.get("title")
            if not isinstance(type_, str) or not isinstance(title, str) or not type_ or not title:
                return self._finish(action, 400, {"error": "写卡必须给字符串 type 与 title"})
            fields = {k: data[k] for k in legs + ("event_kind",) if k in data}
        outcome = canonlint.store.cmd_new(
            root, type_, title, entry_id,
            author=author, fields=fields, body=card_body,
            layer_choices=canonlint.LAYERS,
            # 一次 HTTP 请求没有「问用户」这回事：stdin 可能是终端，但这里必须不问，
            # 否则服务器终端挂着 `承重墙条目？[y/N]:`，浏览器那头超时。
            interactive=False,
            audit=canonlint.write_audit(
                packs=getattr(self.server, "wgp_packs", ()),
                extra_known=self.server.wgp_extra_known))
        return self._write_outcome(action, outcome, ok_code=201)

    # ---- 统一世界写路径 -------------------------------------------------

    def _is_unified(self) -> bool:
        return (self.server.wgp_root / "world.yaml").is_file()

    def _write_http_result(self, action: str, result, ok_code: int):
        errors = [finding for finding in result.findings
                  if finding.level == "error"]
        if result.code == 1 and result.error and result.error.startswith("rollback_conflict"):
            return self._finish(action, 409, {
                "code": "rollback_conflict",
                "error": result.error,
                "rolled_back": False,
                "findings": [{"rule": f.rule, "level": f.level,
                              "entry": f.entry, "message": f.message}
                             for f in errors],
            })
        if errors:
            return self._finish(action, 422, {
                "error": "审计不通过，已回滚",
                "findings": [{"rule": f.rule, "level": f.level,
                              "entry": f.entry, "message": f.message}
                             for f in errors]})
        if result.error == "legs_confirmation_required":
            return self._finish(action, 409, {
                "code": result.error, "error": "改事件腿需要 confirm_legs=true"})
        if result.code == 2:
            return self._finish(action, 400, {
                "code": "invalid_write", "error": result.error or "参数非法"})
        if result.code == 1:
            return self._finish(action, 409, {
                "code": "write_conflict", "error": result.error or "写入冲突"})
        return self._finish(action, ok_code, {"ok": True, "id": result.entry_id})

    def _post_unified(self, path: str, data: dict, action: str):
        if path == "/api/entry":
            return self._unified_create(False, data, action)
        if path == "/api/event":
            return self._unified_create(True, data, action)
        if path == "/api/status":
            return self._unified_status(data, action)
        if path == "/api/author/cards":
            from unified.write import author_create_card
            result = author_create_card(self.server.wgp_root, data)
            return self._finish(action, result.status, result.payload)
        if path.startswith("/api/author/cards/"):
            from unified.write import author_update_card
            result = author_update_card(
                self.server.wgp_root, path[len("/api/author/cards/"):], data)
            return self._finish(action, result.status, result.payload)
        if path.startswith("/api/entry/"):
            return self._unified_update(path[len("/api/entry/"):], data, action)
        return self._finish(action, 404, {
            "error": f"没有这个路由: {path}", "routes": ROUTES})

    def _post_author_suggest(self, data: dict):
        from unified.suggest import handle_author_suggest
        if not self._is_unified():
            return self._finish("suggest", 409, {
                "ok": False, "code": "unified_required", "unified": False,
                "error": "人物建议接口仅用于统一世界作者工作区",
                "legacy_edit_endpoint": "/api/entry/<id>"})
        try:
            status, obj = handle_author_suggest(
                self.server.wgp_root, data, self.server.wgp_suggest_cfg,
                self.server.wgp_suggest_lock, self.server.wgp_suggest_registry)
        except Exception:
            return self._finish("suggest", 500, {
                "ok": False, "code": "suggest_internal_error",
                "error": "建议处理内部错误（未写入世界或卡片）"})
        return self._finish("suggest", status, obj)

    def _unified_create(self, event: bool, data: dict, action: str):
        from unified.write import create_entry

        entry_id = data.get("id")
        if entry_id is not None and not isinstance(entry_id, str):
            return self._finish(action, 400, {"error": "id 必须是字符串"})
        author = data.get("author")
        if author is not None and not isinstance(author, str):
            return self._finish(action, 400, {"error": "author 必须是字符串"})
        layer = data.get("layer") if isinstance(data.get("layer"), str) else None
        card_body = data.get("body")
        if card_body is not None and not isinstance(card_body, str):
            return self._finish(action, 400, {"error": "body 必须是字符串"})
        reserved = {"id", "title", "type", "author", "load_bearing", "layer", "body"}
        fields = {key: value for key, value in data.items() if key not in reserved}

        if event:
            kind = data.get("event_kind")
            experimental = (isinstance(kind, str) and kind.startswith("x-")
                            and len(kind) > 2)
            if not isinstance(kind, str) or (
                    kind not in canonlint.ledger.EVENT_KINDS and not experimental):
                return self._finish(action, 400, {
                    "error": f"event_kind={kind!r} 非法，须为 "
                             f"{sorted(canonlint.ledger.EVENT_KINDS)} 或 x- 开头的实验值"})
            title = data.get("title") or f"{kind} 事件"
            if not isinstance(title, str):
                return self._finish(action, 400, {"error": "title 必须是字符串"})
            type_ = "event"
            fields["event_kind"] = kind
        else:
            type_ = data.get("type")
            title = data.get("title")
            if (not isinstance(type_, str) or not type_
                    or not isinstance(title, str) or not title):
                return self._finish(action, 400, {
                    "error": "写卡必须给字符串 type 与 title"})

        result = create_entry(
            self.server.wgp_root, type_, title, entry_id,
            fields=fields or None, author=author,
            load_bearing=data.get("load_bearing") is True, layer=layer,
            body=card_body)
        return self._write_http_result(action, result, 201)

    def _unified_update(self, entry_id: str, data: dict, action: str):
        from unified.write import update_entry

        updates = data.get("updates")
        if not isinstance(updates, dict):
            return self._finish(action, 400, {"error": "updates 必须是 JSON 对象"})
        result = update_entry(self.server.wgp_root, entry_id, updates,
                              confirm_legs=data.get("confirm_legs") is True)
        return self._write_http_result(action, result, 200)

    def _unified_status(self, data: dict, action: str):
        from unified.write import update_entry

        entry_id = data.get("id")
        if not isinstance(entry_id, str) or not entry_id:
            return self._finish(action, 400, {"error": "id 必须是非空字符串"})
        updates: dict = {}
        if "status" in data:
            status = data["status"]
            if not isinstance(status, str) or status not in canonlint.VALID_STATUS:
                return self._finish(action, 400, {
                    "error": f"status={status!r} 非法，须为 "
                             f"{sorted(canonlint.VALID_STATUS)}"})
            updates["status"] = status
        if "superseded_by" in data:
            sup = data["superseded_by"]
            if sup is not None and not isinstance(sup, str):
                return self._finish(action, 400, {
                    "error": "superseded_by 必须是字符串或 null"})
            updates["superseded_by"] = sup
        if not updates:
            return self._finish(action, 400, {
                "error": "必须给至少一个字段（status/superseded_by）"})
        result = update_entry(self.server.wgp_root, entry_id, updates)
        return self._write_http_result(action, result, 200)

    def do_OPTIONS(self):  # noqa: N802
        # 同源 /web 本不需要 CORS；预检只对与当前 Host 同源的 Origin 回显 ACAO，
        # 跨源或跨端口预检一律不发 ACAO（浏览器因此不会放行跨源读取/写入）。
        if not self._check_loopback_host() or not self._same_world_session():
            return
        writable = bool(getattr(self.server, "wgp_writable", False))
        methods = "GET, HEAD, OPTIONS" + (", POST" if writable else "")
        origin = self.headers.get("Origin")
        self.send_response(204)
        self.send_header("Allow", methods)
        if origin and self._same_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", methods)
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_PUT = do_DELETE = do_PATCH = _readonly  # do_POST 在上面：--writable 时才开

    # ---- 各个出口 -------------------------------------------------------

    def _entry(self, entry_id: str) -> None:
        data = self._export()
        entry = next((e for e in data["entries"] if e["id"] == entry_id), None)
        if entry is None:
            broken = [e["path"] for e in data["entries"] if e.get("parse_error")]
            return self._json(404, {
                "error": f"没有这个条目: {entry_id}",
                "hint": "读不出来的文件没有 id，用 /api/world 里的 parse_error 条目按 path 找",
                "unparsed": broken,
            })
        edges = [r for r in data["relations"]
                 if r["source"] == entry_id or r["target"] == entry_id]
        last_change = None
        try:  # 上诉窗口要有个时间锚：git 里这张卡的最后一次提交（best-effort）
            import subprocess
            p = subprocess.run(
                ["git", "log", "-1", "--format=%cI", "--", entry["path"]],
                cwd=self.server.wgp_root, capture_output=True, text=True, timeout=5)
            last_change = p.stdout.strip() or None
        except Exception:  # noqa: BLE001 —— 没有 git 或超时都不影响主数据
            last_change = None
        return self._json(200, {
            "protocol_version": data["protocol_version"],
            "contract_version": data["contract_version"],
            "entry": entry,
            "relations": edges,
            "last_change": last_change,
        })

    def _raw(self, rel: str) -> None:
        if "\x00" in rel:
            # NUL 字节会让 `Path.resolve()` 抛 ValueError，而那是未捕获的异常：连接被直接
            # 关掉，客户端拿不到任何状态码（也就分不清「没有这个文件」与「接口挂了」）。
            # 它反正不可能是世界里的文件，当「没有这个文件」回。
            return self._json(400, {"error": "路径里不能有 NUL 字节"})
        target = (self.server.wgp_root / rel.lstrip("/")).resolve()
        if not _inside(target, self.server.wgp_root) or not target.is_file():
            return self._json(404, {"error": f"世界目录里没有这个文件: {rel}"})
        # 隐藏文件与目录（.git 及其配置、钩子、索引）是工具的东西，不是世界的内容：
        # `canonlint init` 就会在世界目录里建 .git。它们照旧躺在「世界目录内」，
        # 所以只查目录穿越挡不住——这里再挡一次「路径里有没有 . 开头的段」。
        parts = target.relative_to(self.server.wgp_root).parts
        if any(part.startswith(".") for part in parts):
            return self._json(404, {
                "error": f"{rel} 是隐藏文件/目录，不属于世界内容",
                "hint": "只有世界自己的文件（条目、yaml、资产）能从这里取", })
        ctype = _CTYPES.get(target.suffix.lower(), "text/plain; charset=utf-8")
        return self._send(200, target.read_bytes(), ctype,
                          {"X-WGP-Path": str(target.relative_to(self.server.wgp_root))})

    def _static(self, path: str) -> None:
        rel = path[len("/web/"):] if path.startswith("/web/") else ""
        if "\x00" in rel:
            return self._json(400, {"error": "路径里不能有 NUL 字节"})
        target = (WEB_DIR / (rel or "index.html")).resolve()
        hidden = any(part.startswith(".") for part in target.relative_to(WEB_DIR).parts) \
            if WEB_DIR.is_dir() and _inside(target, WEB_DIR) else False
        if hidden:
            # 与 /api/raw 同一条规矩：隐藏文件是工具的东西（.env 里可能有密钥），
            # 不属于世界内容。这条检查以前只装在 /api/raw 上，/web 直接 200。
            return self._json(404, {"error": f"web/ 里没有这个文件: {rel}",
                                    "hint": "隐藏文件不对外提供"})
        if not WEB_DIR.is_dir() or not _inside(target, WEB_DIR) or not target.is_file():
            return self._json(404, {
                "error": f"web/ 里没有这个文件: {rel or 'index.html'}",
                "hint": "把前端文件放进仓库根的 web/（与 serve.py 同级）就能用同源地址打开：/web/index.html",
            })
        return self._send(200, target.read_bytes(),
                          _CTYPES.get(target.suffix.lower(), "application/octet-stream"))

    def _index(self) -> None:
        data = self._export()
        c = data["counts"]
        rows = "".join(
            f"<tr><td><code>{r}</code></td></tr>" for r in ROUTES)
        world_name = html.escape(self.server.wgp_root.name, quote=True)
        pv = html.escape(str(data["protocol_version"]), quote=True)
        cv = html.escape(str(data["contract_version"]), quote=True)
        html_doc = f"""<!doctype html>
<html lang="zh"><meta charset="utf-8">
<title>WGP 接口</title>
<style>body{{font:15px/1.6 system-ui,sans-serif;max-width:44rem;margin:3rem auto;padding:0 1rem}}
code{{background:#f2f2f2;padding:.1em .3em;border-radius:3px}}td{{padding:.2rem 0}}</style>
<h1>WGP 接口</h1>
<p>世界：<code>{world_name}</code>（目录本身不对外显示）</p>
<p>{c['entries']} 个条目（{c['unparsed']} 个读不出来）｜{c['relations']} 条边（{c['dangling']} 条指不到人）｜
{c['errors']} 错误 / {c['warnings']} 警告</p>
<p>协议 <code>{pv}</code>，数据合同 <code>{cv}</code></p>
<table>{rows}</table>
<p>默认只读；<code>--writable</code> 时额外开放 <code>POST /api/entry</code>（写卡）、
<code>POST /api/event</code>（记账）、<code>POST /api/status</code>（升格/降级）；
统一世界另有 <code>POST /api/entry/&lt;id&gt;</code>（字段与正文更新）；
<code>POST /api/git/commit</code>、<code>/api/git/branch</code>、<code>/api/git/checkout</code> 只写本地版本库、不推送。
<code>/api/health</code> 里的 <code>unified</code> 表示这是不是统一世界。
写请求只接受同源页面的 <code>application/json</code>。</p>
<p>这不是界面 —— 界面由前端写。前端文件放进仓库根的 <code>web/</code>（与 <code>serve.py</code> 同级），然后用
<code>/web/index.html</code> 打开，和接口同源。</p>
</html>
""".encode("utf-8")
        return self._send(200, html_doc, "text/html; charset=utf-8")


def _suggest_cfg_from_env() -> dict:
    """只有显式设置 WGP_SUGGEST_ENABLE=1 才开启；凭据只从环境变量进内存。"""
    if os.environ.get("WGP_SUGGEST_ENABLE") != "1":
        return {"enabled": False}
    return {
        "enabled": True,
        "endpoint": os.environ.get("WGP_SUGGEST_ENDPOINT") or "",
        "model": os.environ.get("WGP_SUGGEST_MODEL") or "",
        "api_key": os.environ.get("WGP_SUGGEST_API_KEY") or "",
        "timeout": float(os.environ.get("WGP_SUGGEST_TIMEOUT") or "30"),
    }


def make_server(root: Path, host: str, port: int, packs=(), extra_known=frozenset(),
                quiet: bool = False, writable: bool = False,
                token: str | None = None, write_log: Path | None = None,
                accept_disabled_rules: bool = False,
                suggest_config: dict | None = None) -> ThreadingHTTPServer:
    """起一个 server（不阻塞）。端口给 0 = 让系统随便挑一个空端口。

    packs 为空时按默认选择（core-ca）加载——直接调工厂函数的调用方（测试、嵌入）
    不该被迫先学会 Pack 加载。
    """
    if not packs:
        packs, extra_known = canonlint.load_packs([])
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.world_session = secrets.token_hex(16)
    httpd.wgp_root = root.resolve()            # type: ignore[attr-defined]
    httpd.wgp_packs = tuple(packs)             # type: ignore[attr-defined]
    httpd.wgp_extra_known = extra_known        # type: ignore[attr-defined]
    httpd.quiet = quiet                        # type: ignore[attr-defined]
    httpd.wgp_writable = writable              # type: ignore[attr-defined]
    httpd.wgp_accept_disabled_rules = bool(accept_disabled_rules)  # type: ignore[attr-defined]
    # 写请求串行化：审计回滚是「写卡 → 全库审 → 红就删」，两个请求交错会互删新卡。
    httpd.wgp_write_lock = threading.Lock()    # type: ignore[attr-defined]
    httpd.wgp_cache_lock = threading.Lock()    # type: ignore[attr-defined]
    httpd.wgp_export_cache = None              # type: ignore[attr-defined]
    httpd.wgp_log_lock = threading.Lock()      # type: ignore[attr-defined]
    httpd.wgp_token = token                    # type: ignore[attr-defined]
    httpd.wgp_write_log = Path(write_log) if write_log else None  # type: ignore[attr-defined]
    # P1 建议入口默认关闭；会话临时凭据仅保存在本进程内存，退出即失，绝不写盘或进导出。
    if suggest_config is None:
        suggest_config = _suggest_cfg_from_env()
    httpd.wgp_suggest_cfg = dict(suggest_config or {})  # type: ignore[attr-defined]
    httpd.wgp_suggest_lock = threading.Lock()  # type: ignore[attr-defined]
    httpd.wgp_suggest_registry = {}  # type: ignore[attr-defined]
    httpd.daemon_threads = True
    return httpd


def serve(root: Path, host: str, port: int, packs=(), extra_known=frozenset(),
          quiet: bool = False, writable: bool = False,
          token: str | None = None, write_log: Path | None = None,
          accept_disabled_rules: bool = False) -> None:
    httpd = make_server(root, host, port, packs, extra_known, quiet, writable,
                        token=token, write_log=write_log,
                        accept_disabled_rules=accept_disabled_rules)
    real_port = httpd.server_address[1]
    shown = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    # flush=True：`--port 0` 常被管道/子进程用来读端口，缓冲着就等于没打印
    mode = "读写接口（--writable）" if writable else "只读接口"
    print(f"WGP {mode}就绪：http://{shown}:{real_port}/api/world", flush=True)
    print(f"监听：{host}:{real_port}"
          + ("（所有网卡）" if shown != host else ""), flush=True)
    print(f"世界目录：{httpd.wgp_root}（改了 Markdown 刷新页面就是新数据）", flush=True)
    if writable and token:
        print("写接口凭据：Authorization: Bearer <--token>", flush=True)
    if writable and write_log:
        print(f"写审计日志：{httpd.wgp_write_log}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n停了。")
    finally:
        httpd.server_close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=f"WGP HTTP 接口 v{canonlint.PROTOCOL_VERSION}（Python 标准库，无依赖；默认只读，--writable 开写）",
        epilog="例：python3 serve.py tests/world-arrakis --port 8000",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", nargs="?", type=Path, default=Path("."),
                    help="世界仓库目录（默认当前目录）")
    ap.add_argument("--host", default="127.0.0.1", help="默认只监听本机")
    ap.add_argument("--port", type=int, default=8000, help="0 = 随便挑一个空端口")
    ap.add_argument("--pack", action="append", default=[], choices=["econ"],
                    help="启用协议扩展包（econ = WGP-econ 数值系统，CA6xx）")
    ap.add_argument("--quiet", action="store_true", help="不打每行请求日志")
    ap.add_argument("--writable", action="store_true",
                    help="开写端点（POST /api/entry、/api/event、/api/status；写完即审，红则回滚）")
    ap.add_argument("--token", default=os.environ.get("WGP_TOKEN"),
                    help="写请求要 Bearer token（也可用环境变量 WGP_TOKEN；不设 = 不验）")
    ap.add_argument("--write-log", type=Path, default=None,
                    help="把每次写请求的结果追加成 JSONL（时间/来源/动作/id/状态/规则）")
    ap.add_argument("--accept-disabled-rules", action="store_true",
                    help="统一世界里 PE 规则被 rules: off 关闭时仍允许写（默认拒绝）")
    a = ap.parse_args(argv)

    root = a.root.resolve()
    if not root.is_dir():
        print(f"error: {root} 不是目录", file=sys.stderr)
        return 2

    try:
        packs, extra_known = canonlint.load_packs(a.pack)
    except canonlint.RegistryError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if packs is None:
        print("error: 扩展包 econ 不可用（econ.py 应与 canonlint.py 同目录）", file=sys.stderr)
        return 2

    serve(root, a.host, a.port, packs, extra_known, a.quiet, a.writable,
          token=a.token, write_log=a.write_log,
          accept_disabled_rules=a.accept_disabled_rules)
    return 0


if __name__ == "__main__":
    sys.exit(main())
