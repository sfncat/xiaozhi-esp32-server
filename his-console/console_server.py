#!/usr/bin/env python3
"""HIS 管理控制台：只读看板 + dry-run 试跑，标准库实现。

启动前必须设置（走 unit Environment= 或 600 权限的 env 文件）：
  HIS_CONSOLE_PASSWORD_HASH   python3 console_server.py --hash-password 生成
  HIS_CONSOLE_SESSION_SECRET  随机长字符串
可选（接入管理页用）：
  XIAOZHI_MANAGER_SECRET      小智 manager-api.secret，用于查 shared-mcp 目录
"""

import argparse
import getpass
import json
import os
import sys
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import adapters
import auth

ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"
ALLOWED_STATIC = {"index.html", "app.js", "style.css"}


def _env_ready():
    missing = [name for name in (auth.PASSWORD_ENV, auth.SECRET_ENV) if not os.environ.get(name)]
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
    server_version = "his-console/1"

    def log_message(self, fmt, *args):
        sys.stderr.write("[his-console] %s - %s\n" % (self.address_string(), fmt % args))

    # ------------------------------------------------------------------ helpers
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
        if _env_ready():
            _send_json(self, 503, {"error": "未配置登录环境变量", "missing": _env_ready()})
            return None
        user = self._session_user()
        if not user:
            _send_json(self, 401, {"error": "未登录"})
            return None
        return user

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
        if name not in ALLOWED_STATIC:
            _send_json(self, 404, {"error": "页面不存在"})
            return
        path = STATIC_DIR / name
        if not path.is_file():
            _send_json(self, 404, {"error": "页面不存在"})
            return
        content_type = {
            "index.html": "text/html; charset=utf-8",
            "app.js": "text/javascript; charset=utf-8",
            "style.css": "text/css; charset=utf-8",
        }[name]
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    # --------------------------------------------------------------------- GET
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/":
            self._serve_static("index.html")
            return
        if path.startswith("/static/"):
            self._serve_static(path[len("/static/"):])
            return
        if path == "/api/session":
            missing = _env_ready()
            _send_json(self, 200, {
                "authenticated": bool(not missing and self._session_user()),
                "user": self._session_user() if not missing else None,
                "env_ready": not missing,
                "missing": missing,
            })
            return
        if not path.startswith("/api/"):
            _send_json(self, 404, {"error": "页面不存在"})
            return
        if not self._require_auth():
            return
        cfg = self.server.cfg
        try:
            if path == "/api/overview":
                subs = adapters.get_subscriptions(cfg)
                pushes = adapters.get_pushers(cfg)
                access = adapters.get_access(cfg)
                _send_json(self, 200, {
                    "subscriptions": subs,
                    "pushers": pushes,
                    "port_summary": {
                        "total": len(access["ports"]),
                        "open": sum(1 for p in access["ports"] if p["open"]),
                    },
                    "plugin_count": access["plugins"]["count"],
                    "events_total": sum(s.get("event_count") or 0 for s in subs),
                    "scope": "只读 + dry-run；不建统一事件库",
                })
                return
            if path == "/api/subscriptions":
                _send_json(self, 200, {"items": adapters.get_subscriptions(cfg)})
                return
            if path == "/api/pushes":
                _send_json(self, 200, {"items": adapters.get_pushers(cfg)})
                return
            if path == "/api/access":
                _send_json(self, 200, adapters.get_access(cfg))
                return
            if path == "/api/audit":
                params = dict(
                    part.split("=", 1) for part in parsed.query.split("&") if "=" in part
                )
                try:
                    limit = int(params.get("limit", "40"))
                except ValueError:
                    limit = 40
                _send_json(self, 200, {"items": adapters.get_audit(cfg, limit=min(limit, 200))})
                return
            _send_json(self, 404, {"error": "接口不存在"})
        except Exception as exc:  # noqa: BLE001
            _send_json(self, 500, {"error": adapters.redact(exc, cfg)})

    # -------------------------------------------------------------------- POST
    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        cfg = self.server.cfg

        if path == "/api/login":
            missing = _env_ready()
            if missing:
                _send_json(self, 503, {"error": "未配置登录环境变量", "missing": missing})
                return
            body = self._read_json()
            password = body.get("password")
            if not isinstance(password, str) or not auth.verify_password(
                password, os.environ[auth.PASSWORD_ENV]
            ):
                _send_json(self, 401, {"error": "口令错误"})
                return
            hours = int(cfg.get("session_hours", 8))
            token = auth.sign_session(os.environ[auth.SECRET_ENV], "admin", hours)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            morsel = auth.SESSION_COOKIE
            self.send_header(
                "Set-Cookie",
                "{}={}; Path=/; HttpOnly; SameSite=Lax; Max-Age={}".format(
                    morsel, token, hours * 3600
                ),
            )
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True}).encode("utf-8"))
            return

        if not self._require_auth():
            return
        try:
            if path == "/api/logout":
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header(
                    "Set-Cookie",
                    "{}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0".format(auth.SESSION_COOKIE),
                )
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
                return
            if path.startswith("/api/subscriptions/") and path.endswith("/preview"):
                sid = path.split("/")[3]
                _send_json(self, 200, adapters.preview_subscription(cfg, sid))
                return
            if path.startswith("/api/pushes/") and path.endswith("/preview"):
                pid = path.split("/")[3]
                _send_json(self, 200, adapters.preview_pusher(cfg, pid))
                return
            _send_json(self, 404, {"error": "接口不存在"})
        except Exception as exc:  # noqa: BLE001
            _send_json(self, 500, {"error": adapters.redact(exc, cfg)})


def main(argv=None):
    parser = argparse.ArgumentParser(description="HIS 管理控制台（只读 + dry-run）")
    parser.add_argument("--config", default=str(ROOT / "config.json"), help="运行配置路径（不入库）")
    parser.add_argument("--hash-password", action="store_true", help="交互生成口令 hash 后退出")
    args = parser.parse_args(argv)

    if args.hash_password:
        password = getpass.getpass("新口令: ")
        confirm = getpass.getpass("再输一次: ")
        if not password or password != confirm:
            print("口令为空或两次不一致", file=sys.stderr)
            return 2
        print(auth.hash_password(password))
        return 0

    missing = _env_ready()
    if missing:
        print("缺少环境变量: " + ", ".join(missing), file=sys.stderr)
        return 2

    cfg = adapters.load_config(args.config)
    bind = cfg.get("bind", "127.0.0.1")
    port = int(cfg.get("port", 10067))
    server = ThreadingHTTPServer((bind, port), ConsoleHandler)
    server.cfg = cfg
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
