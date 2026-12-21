#!/usr/bin/env python3
"""HIS 业务管理台：配置驱动（状态 / 审计只读可见，写动作按放行登记开放；标准库实现）。

页面结构、分组、卡片全部来自 config.json 的 groups / resources；
新增业务只加配置。服务端只做三件事：校验配置、按 kind 产视图、跑白名单动作。

启动前必须设置（走 unit Environment= 或 600 权限 env 文件）：
  HIS_CONSOLE_PASSWORD_HASH   python3 console_server.py --hash-password 生成
  HIS_CONSOLE_SESSION_SECRET  随机长字符串
"""

import argparse
import getpass
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import adapters
import alerts
import auth
import ih
import kinds
import operations
import schema

ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"
# R1.3：外壳（app.js）+ 信息中心每页一个文件；加页面文件必须同步这里（白名单只放行列出的文件名）
STATIC_TYPES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "ih-overview.js": "text/javascript; charset=utf-8",
    "ih-sources.js": "text/javascript; charset=utf-8",
    "ih-data.js": "text/javascript; charset=utf-8",
    "ih-users.js": "text/javascript; charset=utf-8",
    "ih-push.js": "text/javascript; charset=utf-8",
    "ih-flow.js": "text/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "favicon.svg": "image/svg+xml",
}


PASSWORD_FILE_NAME = "console_password.json"
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 128


def _read_override_hash(path):
    if not path or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        value = data.get("hash") if isinstance(data, dict) else None
        if isinstance(value, str) and value.startswith("pbkdf2_sha256$") and len(value.split("$")) == 4:
            return value
    except (OSError, ValueError, TypeError):
        return None
    return None


def _password_hash(server=None):
    """本地改密文件优先（<config dir>/console_password.json，600），否则回退 env。"""
    override = _read_override_hash(getattr(server, "password_file", None))
    if override:
        return override
    return os.environ.get(auth.PASSWORD_ENV, "")


def _env_ready(server=None):
    missing = []
    if not _password_hash(server):
        missing.append(auth.PASSWORD_ENV)
    if not os.environ.get(auth.SECRET_ENV):
        missing.append(auth.SECRET_ENV)
    return missing


def _send_json(handler, status, payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()
    handler.wfile.write(body)


class ConsoleHandler(BaseHTTPRequestHandler):
    server_version = "his-console/2"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("[his-console] %s - %s\n" % (self.address_string(), fmt % args))

    # ------------------------------------------------------------------ 基础
    def _session_token_value(self):
        jar = cookies.SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            return ""
        morsel = jar.get(auth.SESSION_COOKIE)
        return morsel.value if morsel else ""

    def _session_user(self):
        return auth.verify_session(
            os.environ.get(auth.SECRET_ENV, ""), self._session_token_value(),
            not_before=self._session_not_before(),
        )

    def _session_not_before(self):
        """改密后写入的撤销时刻；早于它的会话一律拒绝（评审 P0-2 会话撤销）。"""
        path = getattr(self.server, "session_revoked_at", None)
        if not path:
            return None
        try:
            return int(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None

    def _want_secure_cookie(self):
        """behind TLS 反代（X-Forwarded-Proto=https）或显式配置时才发 Secure Cookie。

        直连裸 HTTP 内网不受影响（否则会把自己锁在门外）。
        """
        console = self.server.cfg.get("console") or {}
        if bool(console.get("secure_cookie")):
            return True
        return (self.headers.get("X-Forwarded-Proto") or "").strip().lower() == "https"

    def _session_cookie(self, token, hours):
        secure = "; Secure" if self._want_secure_cookie() else ""
        return "{}={}; Path=/; HttpOnly; SameSite=Lax; Max-Age={}{}".format(
            auth.SESSION_COOKIE, token, int(hours) * 3600, secure
        )

    def _maybe_redirect_https(self):
        """明文 HTTP → HTTPS 域名（D1 决策：http 直接转 https）。

        - 仅当 console.https_redirect_host 配置了域名才启用；
        - HA 反代过来的请求带 X-Forwarded-Proto=https → 放行（否则会把正常流量重定向）；
        - 直连后端 10090 的明文请求（无该头）→ 301 到 https://<host><path>，
          避免在 LAN 里明文传口令。
        """
        host = (self.server.cfg.get("console") or {}).get("https_redirect_host") or ""
        if not host:
            return False
        proto = (self.headers.get("X-Forwarded-Proto") or "").strip().lower()
        if proto == "https":
            return False
        target = "https://{}{}".format(host, self.path)
        self.send_response(301)
        self.send_header("Location", target)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        return True

    # ------------------------------------------------------------- 登录限速
    def _login_blocked(self, ip):
        window_s = float((self.server.cfg.get("console") or {}).get("login_window_s", 60))
        max_fail = int((self.server.cfg.get("console") or {}).get("login_max_failures", 5))
        with self.server.login_lock:
            now = time.monotonic()
            recent = [t for t in self.server.login_failures.get(ip, [])
                      if now - t < window_s]
            self.server.login_failures[ip] = recent
            return len(recent) >= max_fail

    def _record_login_failure(self, ip):
        with self.server.login_lock:
            self.server.login_failures.setdefault(ip, []).append(time.monotonic())

    def _clear_login_failures(self, ip):
        with self.server.login_lock:
            self.server.login_failures.pop(ip, None)

    def _require_auth(self):
        missing = _env_ready(self.server)
        if missing:
            _send_json(self, 503, {"error": "未配置登录环境变量", "missing": missing})
            return None
        if not self._session_user():
            _send_json(self, 401, {"error": "未登录"})
            return None
        return True

    def _audit_path(self):
        return getattr(self.server, "audit_log", None)

    def _audit_writable(self):
        """执行写动作前确认审计可写；不可写就拒绝开始（评审 P0-2 / 方案 §5.4）。"""
        return self.server.audit_writable()

    def _audit(self, action, detail, result, ok=True):
        """持久审计（时间 + 来源/经手 + 动作/参数 + 结果；失败也记，不含口令/hash）。

        返回是否写成功；调用方不再吞掉失败（写动作执行前会先检查可写性）。
        """
        path = self._audit_path()
        if not path:
            return False
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            record = {
                "ts": adapters.now_iso(),
                "actor": self._session_user() or "admin",
                "ip": self.client_address[0] if self.client_address else None,
                "action": action,
                "detail": detail,
                "result": result,
                "ok": bool(ok),
            }
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            return True
        except OSError:
            return False

    def _revoke_sessions(self):
        """写入撤销时刻并返回它；早于它的会话在 `_session_user` 被拒。

        取 `now + 1`：秒级粒度下，同一秒内签发的旧会话 iat 最大为 now，
        必然小于撤销点；换发的新会话用返回值作 iat，恰好不被自己拒掉。
        """
        path = getattr(self.server, "session_revoked_at", None)
        if not path:
            return None
        try:
            value = int(time.time()) + 1
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(str(value), encoding="utf-8")
            os.chmod(path, 0o600)
            return value
        except OSError:
            return None

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return {}
        if length <= 0 or length > 65536:
            return {}
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8"))
            return value if isinstance(value, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}

    def _serve_static(self, name):
        if name not in STATIC_TYPES:
            _send_json(self, 404, {"error": "页面不存在"})
            return
        path = STATIC_DIR / name
        if not path.is_file():
            _send_json(self, 404, {"error": "页面不存在"})
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", STATIC_TYPES[name])
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    # ------------------------------------------------------------------- GET
    def do_GET(self):
        if self._maybe_redirect_https():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        cfg = self.server.cfg

        if path == "/":
            self._serve_static("index.html")
            return
        if path.startswith("/static/"):
            self._serve_static(path[len("/static/"):])
            return
        if path == "/api/session":
            missing = _env_ready(self.server)
            user = None if missing else self._session_user()
            _send_json(self, 200, {
                "authenticated": bool(user),
                "user": user,
                "env_ready": not missing,
                "missing": missing,
            })
            return
        if not path.startswith("/api/"):
            _send_json(self, 404, {"error": "页面不存在"})
            return
        if not self._require_auth():
            return

        try:
            if path == "/api/schema":
                _send_json(self, 200, schema.schema_payload(cfg))
                return
            if path == "/api/ih" or path.startswith("/api/ih/"):
                # IH 信息流只读数据（R1.2）：服务端持令牌转调 IH 管理接口，
                # 白名单内的只读端点；响应体不含任何 IH 令牌。
                name = path[len("/api/ih/"):].strip("/")
                status, body, ctype = ih.proxy_get(
                    cfg.get("console") or {}, name, parsed.query)
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/view":
                params = parse_qs(parsed.query)
                group = (params.get("group") or [None])[0]
                refresh = (params.get("refresh") or ["0"])[0] in ("1", "true")
                _send_json(self, 200, self.server.view_payload(group, refresh))
                return
            if path == "/api/kinds":
                _send_json(self, 200, {"kinds": kinds.describe()})
                return
            if path == "/api/operations":
                params = parse_qs(parsed.query)
                try:
                    limit = max(1, min(int((params.get("limit") or ["50"])[0]), 500))
                except (TypeError, ValueError):
                    limit = 50
                pending = (params.get("pending") or ["0"])[0] in ("1", "true")
                store = self.server.operations
                items = store.pending(limit) if pending else store.recent(limit)
                _send_json(self, 200, {"operations": items})
                return
            _send_json(self, 404, {"error": "接口不存在"})
        except Exception as exc:  # noqa: BLE001
            _send_json(self, 500, {"error": adapters.redact(exc, cfg)})

    # ------------------------------------------------------------------ POST
    def do_POST(self):
        if self._maybe_redirect_https():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        cfg = self.server.cfg

        if path == "/api/login":
            missing = _env_ready(self.server)
            if missing:
                _send_json(self, 503, {"error": "未配置登录环境变量", "missing": missing})
                return
            ip = self.client_address[0] if self.client_address else ""
            if self._login_blocked(ip):
                _send_json(self, 429, {"error": "尝试过多，请稍后再试"})
                return
            password = self._read_json().get("password")
            if not isinstance(password, str) or not auth.verify_password(
                password, _password_hash(self.server)
            ):
                self._record_login_failure(ip)
                _send_json(self, 401, {"error": "口令错误"})
                return
            self._clear_login_failures(ip)
            hours = int((cfg.get("console") or {}).get("session_hours", 8))
            token = auth.sign_session(os.environ[auth.SECRET_ENV], "admin", hours)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", "2")
            self.send_header("Set-Cookie", self._session_cookie(token, hours))
            self.end_headers()
            self.wfile.write(b"{}")
            return

        if not self._require_auth():
            return
        try:
            if path == "/api/ih/tokens":
                # 令牌签发转调（R2.4 提前落地，2026-12-21）：登录态 + 审计可写门槛；
                # 新令牌明文只进响应（页面显示一次），审计只记 id/主体/scope，永不落明文
                if not self._audit_writable():
                    _send_json(self, 503, {"error": "审计不可写，已拒绝签发"})
                    return
                body = self._read_json()
                status, resp_body, ctype = ih.proxy_token_issue(
                    cfg.get("console") or {}, body)
                detail = {}
                try:
                    tok = (json.loads(resp_body.decode("utf-8")) or {}).get("token") or {}
                    detail = {"id": tok.get("id"), "subject_type": tok.get("subject_type"),
                              "subject_id": tok.get("subject_id"), "scope": tok.get("scope")}
                except (ValueError, UnicodeDecodeError):
                    detail = {}
                self._audit("ih.token.issue", detail,
                            "ok" if status == 200 else "failed", ok=(status == 200))
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(resp_body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(resp_body)
                return
            if path == "/api/logout":
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", "11")
                self.send_header(
                    "Set-Cookie",
                    "{}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{}".format(
                        auth.SESSION_COOKIE, "; Secure" if self._want_secure_cookie() else ""),
                )
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
                return
            if path == "/api/password":
                body = self._read_json()
                current = body.get("current_password")
                new_password = body.get("new_password")
                if (not isinstance(current, str) or not isinstance(new_password, str)
                        or not current or not new_password):
                    self._audit("password.change", {"reason": "bad_input"}, "failed", ok=False)
                    _send_json(self, 400, {"error": "当前口令和新口令都必须填写"})
                    return
                if not self._audit_writable():
                    _send_json(self, 503, {"error": "审计不可写，已拒绝执行"})
                    return
                if len(new_password) < MIN_PASSWORD_LEN or len(new_password) > MAX_PASSWORD_LEN:
                    self._audit("password.change", {"reason": "bad_length"}, "failed", ok=False)
                    _send_json(self, 400, {"error": "新口令长度需在 %d..%d 之间" % (
                        MIN_PASSWORD_LEN, MAX_PASSWORD_LEN)})
                    return
                if not auth.verify_password(current, _password_hash(self.server)):
                    self._audit("password.change", {"reason": "bad_current"}, "failed", ok=False)
                    _send_json(self, 400, {"error": "当前口令错误"})
                    return
                if new_password == current:
                    self._audit("password.change", {"reason": "same_as_current"}, "failed", ok=False)
                    _send_json(self, 400, {"error": "新口令不能与当前口令相同"})
                    return
                target = getattr(self.server, "password_file", None)
                if target is None:
                    _send_json(self, 500, {"error": "未配置文件保存位置"})
                    return
                op_id = self.server.operations.begin(
                    self._session_user() or "admin", "his-console", "password.change",
                    {"file": str(target)})
                if not op_id:
                    self._audit("password.change", {"reason": "audit_unwritable"}, "failed", ok=False)
                    _send_json(self, 503, {"error": "操作审计不可写，已拒绝执行"})
                    return
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".pcw-", suffix=".tmp")
                    try:
                        with os.fdopen(fd, "w", encoding="utf-8") as fh:
                            json.dump({"hash": auth.hash_password(new_password),
                                       "updated_at": adapters.now_iso()}, fh, ensure_ascii=False)
                            fh.flush()
                            os.fsync(fh.fileno())
                        os.chmod(tmp, 0o600)
                        os.replace(tmp, target)
                    finally:
                        if os.path.exists(tmp):
                            os.unlink(tmp)
                except OSError as exc:
                    self._audit("password.change", {"reason": "write_failed"}, "failed", ok=False)
                    self.server.operations.finish(op_id, "failed", "write_failed", ok=False)
                    _send_json(self, 500, {"error": "口令保存失败：" + adapters.redact(exc, cfg)})
                    return
                self._audit("password.change", {"file": str(target)}, "ok", ok=True)
                self.server.operations.finish(op_id, "success", "password changed", ok=True)
                # 改密后撤销所有旧会话，并给当前会话换发新令牌（否则用户会被自己登出）。
                revoked = self._revoke_sessions()
                hours = int((cfg.get("console") or {}).get("session_hours", 8))
                token = auth.sign_session(os.environ[auth.SECRET_ENV], "admin", hours,
                                          iat=revoked)
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", "2")
                self.send_header("Set-Cookie", self._session_cookie(token, hours))
                self.end_headers()
                self.wfile.write(b"{}")
                return
            if path.startswith("/api/action/"):
                parts = [p for p in path[len("/api/action/"):].split("/") if p]
                if len(parts) != 2:
                    _send_json(self, 404, {"error": "动作路径应为 /api/action/<resource>/<action>"})
                    return
                resource_id, action_id = parts
                body = self._read_json()
                resource = schema.find(cfg, resource_id)
                meta = None
                if resource is not None:
                    meta = {item["id"]: item for item in
                            schema.allowed_actions(cfg, resource)}.get(action_id)
                if meta is None:
                    _send_json(self, 200, {"ok": False,
                                           "error": "动作未在白名单内（{}）".format(action_id)})
                    return
                params = body.get("params")
                if not isinstance(params, dict):
                    params = {}
                params_digest = hashlib.sha256(
                    json.dumps(params, sort_keys=True, ensure_ascii=False).encode("utf-8")
                ).hexdigest()[:16]
                summary = schema.action_summary(cfg, resource, action_id)
                if params:
                    summary += "；参数 " + adapters.redact(
                        json.dumps(params, ensure_ascii=False, sort_keys=True), cfg)[:120]
                needs_confirm = (not meta.get("readonly", True)) or bool(meta.get("confirm"))
                session_key = operations.ConfirmationStore.session_key(self._session_token_value())
                if body.get("prepare"):
                    if not needs_confirm:
                        _send_json(self, 200, {"ok": False, "error": "该动作不需要二次确认"})
                        return
                    token = self.server.confirmations.issue(session_key, resource_id,
                                                            action_id, summary, params_digest)
                    _send_json(self, 200, {"ok": True, "confirm_token": token,
                                           "summary": summary, "params": params,
                                           "resource": resource_id, "action": action_id})
                    return
                token = body.get("confirm_token")
                if needs_confirm and not token:
                    _send_json(self, 200, {"ok": False, "error": "缺少有效确认",
                                           "require_confirm": True, "summary": summary})
                    return
                if needs_confirm:
                    reused, error = self.server.confirmations.consume(
                        token, session_key, resource_id, action_id, params_digest)
                    if error:
                        _send_json(self, 200, {"ok": False, "error": error,
                                               "require_confirm": True, "summary": summary})
                        return
                    if reused is not None:  # 重复提交：复用结果，不重复执行
                        _send_json(self, 200, reused)
                        return
                result = self.server.run_action(resource_id, action_id,
                                                actor=self._session_user() or "admin",
                                                params=params)
                if needs_confirm and token:
                    self.server.confirmations.store_result(token, result)
                _send_json(self, 200, result)
                return
            _send_json(self, 404, {"error": "接口不存在"})
        except Exception as exc:  # noqa: BLE001
            _send_json(self, 500, {"error": adapters.redact(exc, cfg)})

    def do_DELETE(self):
        """目前仅承接令牌吊销转调（/api/ih/tokens/<id>，R2.4 提前落地）。"""
        if self._maybe_redirect_https():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        cfg = self.server.cfg
        if not self._require_auth():
            return
        try:
            if path.startswith("/api/ih/tokens/"):
                # 吊销转调：IH 侧幂等（重复吊销返回 200 + note）；失败也审计
                if not self._audit_writable():
                    _send_json(self, 503, {"error": "审计不可写，已拒绝吊销"})
                    return
                raw_id = path[len("/api/ih/tokens/"):].strip("/")
                status, resp_body, ctype = ih.proxy_token_revoke(
                    cfg.get("console") or {}, raw_id)
                already = False
                try:
                    parsed_body = json.loads(resp_body.decode("utf-8"))
                    already = "已是吊销状态" in str((parsed_body or {}).get("note") or "")
                except (ValueError, UnicodeDecodeError):
                    pass
                self._audit("ih.token.revoke", {"id": raw_id, "already": already},
                            "ok" if status == 200 else "failed", ok=(status == 200))
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(resp_body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(resp_body)
                return
            _send_json(self, 405, {"error": "不支持的 DELETE 路径"})
        except Exception as exc:  # noqa: BLE001
            _send_json(self, 500, {"error": adapters.redact(exc, cfg)})

    def do_PATCH(self):
        """承接令牌修改（label/scope）与信息源显示名称修改转调（2026-12-21）。"""
        if self._maybe_redirect_https():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        cfg = self.server.cfg
        if not self._require_auth():
            return
        try:
            if path.startswith("/api/ih/tokens/"):
                # 修改转调：审计记 changes（from/to，提权可视）；无明文概念（明文不回显）
                if not self._audit_writable():
                    _send_json(self, 503, {"error": "审计不可写，已拒绝修改"})
                    return
                raw_id = path[len("/api/ih/tokens/"):].strip("/")
                body = self._read_json()
                status, resp_body, ctype = ih.proxy_token_update(
                    cfg.get("console") or {}, raw_id, body)
                detail = {"id": raw_id}
                try:
                    parsed_body = json.loads(resp_body.decode("utf-8"))
                    detail["changes"] = (parsed_body or {}).get("changes") or {}
                except (ValueError, UnicodeDecodeError):
                    pass
                self._audit("ih.token.update", detail,
                            "ok" if status == 200 else "failed", ok=(status == 200))
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(resp_body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(resp_body)
                return
            if path.startswith("/api/ih/sources/"):
                # 信息源显示名称/别名修改（2026-12-21）：IH 侧落配置文件并即时生效；
                # HISC 审计记来源 ID 与 from/to（不落整份配置）。
                if not self._audit_writable():
                    _send_json(self, 503, {"error": "审计不可写，已拒绝修改"})
                    return
                raw_sid = path[len("/api/ih/sources/"):].strip("/")
                body = self._read_json()
                status, resp_body, ctype = ih.proxy_source_update(
                    cfg.get("console") or {}, raw_sid, body)
                detail = {"source": raw_sid}
                try:
                    parsed_body = json.loads(resp_body.decode("utf-8"))
                    detail["changes"] = (parsed_body or {}).get("changes") or {}
                    if isinstance(parsed_body, dict) and parsed_body.get("error"):
                        detail["error"] = parsed_body["error"]
                except (ValueError, UnicodeDecodeError):
                    pass
                self._audit("ih.source.rename", detail,
                            "ok" if status == 200 else "failed", ok=(status == 200))
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(resp_body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(resp_body)
                return
            _send_json(self, 405, {"error": "不支持的 PATCH 路径"})
        except Exception as exc:  # noqa: BLE001
            _send_json(self, 500, {"error": adapters.redact(exc, cfg)})


class ConsoleServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, cfg, config_path=None):
        super().__init__(address, handler)
        self.cfg = cfg
        self.cache = {}
        self.cache_seconds = int((cfg.get("console") or {}).get("cache_seconds", 8))
        base_dir = Path(config_path).resolve().parent if config_path else (ROOT / "run")
        self.password_file = base_dir / PASSWORD_FILE_NAME
        self.audit_log = base_dir / "state" / "console-audit.log"
        self.session_revoked_at = base_dir / "state" / "session-revoked-at"
        # 登录限速：内存固定窗口（进程级；重启即清空，不持久化失败计数）。
        self.login_failures = {}
        self.login_lock = threading.Lock()
        # B2 操作审计：意图 / 结果成对落盘，以操作 ID 关联。
        self.operations = operations.OperationStore(base_dir / "state", cfg)
        # B3 二次确认：短期、一次性、绑定会话/对象/动作/参数摘要。
        ttl = int((cfg.get("console") or {}).get("confirmation_ttl_s", 60))
        self.confirmations = operations.ConfirmationStore(ttl_s=ttl)

    def ctx(self):
        return {"cfg": self.cfg, "console": self.cfg.get("console") or {},
                "now": adapters.now_iso(), "clock": adapters.clock()}

    def audit_writable(self):
        """写动作执行前的审计可写检查（不可写即拒绝执行）。"""
        path = self.audit_log
        if not path:
            return False
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8"):
                pass
            return True
        except OSError:
            return False

    def view_payload(self, group=None, refresh=False):
        key = group or "*"
        now = time.monotonic()
        if not refresh and self.cache_seconds > 0:
            cached = self.cache.get(key)
            if cached and now - cached[0] < self.cache_seconds:
                payload = dict(cached[1])
                payload["cached"] = True
                return payload
        payload = schema.view_payload(self.cfg, self.ctx(), group=group)
        payload["cached"] = False
        if self.cache_seconds > 0:
            self.cache[key] = (now, payload)
        return payload

    def _postprocess_action(self, result, resource, action_id, started):
        result = dict(result or {})
        result.setdefault("ok", False)
        result["resource"] = resource.get("id")
        result["action"] = action_id
        result["duration_ms"] = int((time.monotonic() - started) * 1000)
        if result.get("output"):
            result["output"] = adapters.redact(result["output"], self.cfg)
        if result.get("error"):
            result["error"] = adapters.redact(result["error"], self.cfg)
        self.cache.clear()  # 动作之后下次拉取重新算
        return result

    def run_action(self, resource_id, action_id, actor=None, params=None):
        resource = schema.find(self.cfg, resource_id)
        if resource is None:
            return {"ok": False, "error": "资源不存在"}
        # 停用资源一律拒绝（评审 P0-2：执行入口要复核，不只在展示层过滤）。
        if resource.get("enabled") is False:
            return {"ok": False, "error": "资源已停用"}
        allowed = {item["id"]: item for item in schema.allowed_actions(self.cfg, resource)}
        meta = allowed.get(action_id)
        if meta is None:
            return {"ok": False, "error": "动作未在白名单内（{}）".format(action_id)}
        kind = kinds.get(resource.get("kind"))
        if kind is None:
            return {"ok": False, "error": "未知 kind"}
        started = time.monotonic()
        ctx = self.ctx()
        ctx["params"] = params or {}
        if meta.get("readonly", True):
            # 只读 / 纯预览：直接执行，不写操作审计（AGENTS.md：只读 status/probe 不写）。
            try:
                result = kind.action(resource, action_id, ctx)
            except Exception as exc:  # noqa: BLE001
                result = {"ok": False, "error": adapters.redact(exc, self.cfg)}
            return self._postprocess_action(result, resource, action_id, started)
        # 写动作：先过审计闸门，再用操作 ID 串联意图与结果（评审 P0-2 / 方案 §5.4）。
        if not self.audit_writable():
            self._alert("high", "审计不可写，已拒绝执行：%s/%s" % (resource_id, action_id))
            return {"ok": False, "error": "审计不可写，已拒绝执行"}
        op_id = self.operations.begin(actor or "admin", resource_id, action_id,
                                      params or {})
        if not op_id:
            self._alert("high", "操作审计不可写，已拒绝执行：%s/%s" % (resource_id, action_id))
            return {"ok": False, "error": "操作审计不可写，已拒绝执行"}
        try:
            result = kind.action(resource, action_id, ctx)
        except Exception as exc:  # noqa: BLE001 - 执行后失联 / 异常：标记 unknown，不自动重放
            message = adapters.redact(exc, self.cfg)
            self.operations.finish(op_id, "unknown", message, ok=False)
            self._alert("high", "动作结果未知（执行异常）：%s/%s op_id=%s %s" % (
                resource_id, action_id, op_id, message[:120]))
            return {"ok": False, "error": message, "op_id": op_id, "status": "unknown"}
        result = self._postprocess_action(result, resource, action_id, started)
        # 「结果未知」单独标记（如重启后健康未恢复），不谎报成功、不自动重放。
        if result.get("unknown"):
            status = "unknown"
        else:
            status = "success" if result.get("ok") else "failed"
        summary = str(result.get("error") or result.get("notice") or "")[:300]
        self.operations.finish(op_id, status, summary, ok=bool(result.get("ok")))
        if status == "unknown":
            self._alert("high", "动作结果未知：%s/%s op_id=%s %s" % (
                resource_id, action_id, op_id, summary[:120]))
        result["op_id"] = op_id
        result["status"] = status
        return result

    def _alert(self, level, text):
        """告警出口（尽力而为；失败只写 stderr，不影响主流程）。"""
        try:
            alerts.alert(level, text, self.cfg)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("[his-console] alert failed: %s\n" % exc)


def main(argv=None):
    parser = argparse.ArgumentParser(description="HIS 业务管理台（配置驱动）")
    parser.add_argument("--config", default=str(ROOT / "config.json"), help="运行配置路径（不入库）")
    parser.add_argument("--bind", default=None, help="覆盖 console.bind（本地调试用，可不写配置）")
    parser.add_argument("--port", type=int, default=None, help="覆盖 console.port（本地调试用，可不写配置）")
    parser.add_argument("--hash-password", action="store_true", help="交互生成口令 hash 后退出")
    parser.add_argument("--check-config", action="store_true", help="只校验配置后退出")
    args = parser.parse_args(argv)

    kinds.load_all()

    if args.hash_password:
        password = getpass.getpass("新口令: ")
        confirm = getpass.getpass("再输一次: ")
        if not password or password != confirm:
            print("口令为空或两次不一致", file=sys.stderr)
            return 2
        print(auth.hash_password(password))
        return 0

    if args.check_config:
        try:
            cfg = schema.load(args.config)
        except (OSError, ValueError) as exc:
            print("配置读取失败: {}".format(exc), file=sys.stderr)
            return 2
        errors = schema.validate(cfg)
        for item in errors:
            print("[{}] {}".format(item["scope"], item["message"]))
        print("资源 {} 条 / 分组 {} 个 / 问题 {} 条".format(
            len(cfg.get("resources") or []), len(cfg.get("groups") or []), len(errors)))
        return 1 if errors else 0

    missing = _env_ready()
    if missing:
        print("缺少环境变量: " + ", ".join(missing), file=sys.stderr)
        return 2

    cfg = schema.load(args.config)
    console_cfg = cfg.setdefault("console", {})
    if args.bind:
        console_cfg["bind"] = args.bind
    if args.port:
        console_cfg["port"] = args.port
    server = ConsoleServer(
        ((cfg.get("console") or {}).get("bind", "127.0.0.1"),
         int((cfg.get("console") or {}).get("port", 10070))),
        ConsoleHandler,
        cfg,
        config_path=args.config,
    )
    bind, port = server.server_address[:2]
    print("his-console listening on {}:{}".format(bind, port), file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
