#!/usr/bin/env python3
"""HIS 管理控制台：配置驱动的只读看板 + dry-run 试跑（标准库实现）。

页面结构、分组、卡片全部来自 config.json 的 groups / resources；
新增业务只加配置。服务端只做三件事：校验配置、按 kind 产视图、跑白名单动作。

启动前必须设置（走 unit Environment= 或 600 权限 env 文件）：
  HIS_CONSOLE_PASSWORD_HASH   python3 console_server.py --hash-password 生成
  HIS_CONSOLE_SESSION_SECRET  随机长字符串
"""

import argparse
import getpass
import json
import os
import sys
import tempfile
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import adapters
import auth
import kinds
import schema

ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"
STATIC_TYPES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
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
    def _session_user(self):
        jar = cookies.SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            return None
        morsel = jar.get(auth.SESSION_COOKIE)
        return auth.verify_session(
            os.environ.get(auth.SECRET_ENV, ""), morsel.value if morsel else ""
        )

    def _require_auth(self):
        missing = _env_ready(self.server)
        if missing:
            _send_json(self, 503, {"error": "未配置登录环境变量", "missing": missing})
            return None
        if not self._session_user():
            _send_json(self, 401, {"error": "未登录"})
            return None
        return True

    def _audit(self, action, detail, result, ok=True):
        """持久审计（时间 + 来源/经手 + 动作/参数 + 结果；失败也记，不含口令/hash）。"""
        path = getattr(self.server, "audit_log", None)
        if not path:
            return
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
        except OSError:
            pass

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
            if path == "/api/view":
                params = parse_qs(parsed.query)
                group = (params.get("group") or [None])[0]
                refresh = (params.get("refresh") or ["0"])[0] in ("1", "true")
                _send_json(self, 200, self.server.view_payload(group, refresh))
                return
            if path == "/api/kinds":
                _send_json(self, 200, {"kinds": kinds.describe()})
                return
            _send_json(self, 404, {"error": "接口不存在"})
        except Exception as exc:  # noqa: BLE001
            _send_json(self, 500, {"error": adapters.redact(exc, cfg)})

    # ------------------------------------------------------------------ POST
    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        cfg = self.server.cfg

        if path == "/api/login":
            missing = _env_ready(self.server)
            if missing:
                _send_json(self, 503, {"error": "未配置登录环境变量", "missing": missing})
                return
            password = self._read_json().get("password")
            if not isinstance(password, str) or not auth.verify_password(
                password, _password_hash(self.server)
            ):
                _send_json(self, 401, {"error": "口令错误"})
                return
            hours = int((cfg.get("console") or {}).get("session_hours", 8))
            token = auth.sign_session(os.environ[auth.SECRET_ENV], "admin", hours)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", "2")
            self.send_header(
                "Set-Cookie",
                "{}={}; Path=/; HttpOnly; SameSite=Lax; Max-Age={}".format(
                    auth.SESSION_COOKIE, token, hours * 3600
                ),
            )
            self.end_headers()
            self.wfile.write(b"{}")
            return

        if not self._require_auth():
            return
        try:
            if path == "/api/logout":
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", "11")
                self.send_header(
                    "Set-Cookie",
                    "{}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0".format(auth.SESSION_COOKIE),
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
                    _send_json(self, 500, {"error": "口令保存失败：" + adapters.redact(exc, cfg)})
                    return
                self._audit("password.change", {"file": str(target)}, "ok", ok=True)
                _send_json(self, 200, {"ok": True})
                return
            if path.startswith("/api/action/"):
                parts = [p for p in path[len("/api/action/"):].split("/") if p]
                if len(parts) != 2:
                    _send_json(self, 404, {"error": "动作路径应为 /api/action/<resource>/<action>"})
                    return
                _send_json(self, 200, self.server.run_action(parts[0], parts[1]))
                return
            _send_json(self, 404, {"error": "接口不存在"})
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

    def ctx(self):
        return {"cfg": self.cfg, "console": self.cfg.get("console") or {},
                "now": adapters.now_iso(), "clock": adapters.clock()}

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

    def run_action(self, resource_id, action_id):
        resource = schema.find(self.cfg, resource_id)
        if resource is None:
            return {"ok": False, "error": "资源不存在"}
        allowed = {item["id"] for item in schema.allowed_actions(self.cfg, resource)}
        if action_id not in allowed:
            return {"ok": False, "error": "动作未在白名单内（{}）".format(action_id)}
        kind = kinds.get(resource.get("kind"))
        if kind is None:
            return {"ok": False, "error": "未知 kind"}
        started = time.monotonic()
        try:
            result = kind.action(resource, action_id, self.ctx())
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "error": adapters.redact(exc, self.cfg)}
        result.setdefault("ok", False)
        result["resource"] = resource_id
        result["action"] = action_id
        result["duration_ms"] = int((time.monotonic() - started) * 1000)
        if result.get("output"):
            result["output"] = adapters.redact(result["output"], self.cfg)
        if result.get("error"):
            result["error"] = adapters.redact(result["error"], self.cfg)
        self.cache.clear()  # 动作之后下次拉取重新算
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="HIS 管理控制台（配置驱动，只读 + dry-run）")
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
