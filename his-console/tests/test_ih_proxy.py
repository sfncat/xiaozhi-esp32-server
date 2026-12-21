"""IH 只读转调层测试（重构阶段 1 / R1.2）。

起一个 IH 管理接口桩服务（同进程 ThreadingHTTPServer），验证：
- 未登录 401；登录后转调成功；
- 响应里永远不出现 IH 管理令牌值（含敏感字段的测试数据完整核对）；
- 白名单外 404；未配置地址 / 令牌 503；IH 不可达 502；IH 错误状态码透传。
"""
import auth as auth_mod
import console_server
import ih
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ADMIN_TOKEN = "unit-admin-token-abcdef123456"
PASSWORD = "unit-pass-1234"


class _StubIH(BaseHTTPRequestHandler):
    """IH 管理接口桩：校验 Bearer，回一份含敏感字段形状的数据。"""

    seen_auth = []

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        _StubIH.seen_auth.append(self.headers.get("Authorization", ""))
        if self.path.startswith("/api/admin/secretless"):
            body = {"ok": True, "data": "should-never-be-proxied"}
            return self._send(404, body)
        auth = self.headers.get("Authorization", "")
        if auth != "Bearer " + ADMIN_TOKEN:
            return self._send(401, {"ok": False, "error": {"code": "UNAUTHORIZED",
                                                           "message": "bad token"}})
        if self.path.startswith("/api/admin/summary"):
            # 故意带上「像令牌」的字段形状，验证代理不会把任何令牌值带给浏览器
            return self._send(200, {
                "ok": True,
                "items": {"total": 3, "active": 3,
                          "status": {"active": 3, "tombstone": 0, "expired": 0, "cancelled": 0}},
                "kind_counts": [{"kind": "exhibition", "display_name": "展览",
                                 "active": 2, "total": 2}],
                "sources": [{"id": "expo_sample", "kind": "exhibition", "connector": "http_json",
                             "enabled": True, "state": "ok", "counts": {"active": 2, "total": 2}}],
                "consumers": {"count": 2, "admin": 1},
                "deliveries_today": {"sent": 1, "failed": 0, "dedup": 0},
                "problems": [],
            })
        if self.path.startswith("/api/admin/items"):
            return self._send(200, {"ok": True, "items": [], "total": 0,
                                    "limit": 50, "offset": 0, "kind_counts": []})
        return self._send(404, {"ok": False, "error": {"code": "NOT_FOUND", "message": "x"}})

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _start_stub():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _StubIH)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


class ProxyGetUnitTests(unittest.TestCase):
    def test_unknown_name_404(self):
        status, body, _ = ih.proxy_get({"ih_admin_base": "http://127.0.0.1:1"}, "nope")
        self.assertEqual(status, 404)

    def test_missing_base_503(self):
        status, body, _ = ih.proxy_get({}, "summary")
        self.assertEqual(status, 503)
        self.assertIn("ih_admin_base", body.decode("utf-8"))

    def test_missing_token_503(self):
        with mock.patch.dict(os.environ, {ih.IH_TOKEN_ENV: ""}):
            status, body, _ = ih.proxy_get({"ih_admin_base": "http://127.0.0.1:1"}, "summary")
            self.assertEqual(status, 503)

    def test_unreachable_502(self):
        with mock.patch.dict(os.environ, {ih.IH_TOKEN_ENV: "x"}):
            status, body, _ = ih.proxy_get({"ih_admin_base": "http://127.0.0.1:1"}, "summary")
            self.assertEqual(status, 502)

    def test_error_status_passthrough(self):
        httpd, _thread = _start_stub()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = "http://127.0.0.1:%d" % httpd.server_address[1]
        with mock.patch.dict(os.environ, {ih.IH_TOKEN_ENV: "wrong-token"}):
            status, body, _ = ih.proxy_get({"ih_admin_base": base}, "summary")
        self.assertEqual(status, 401)
        self.assertIn("UNAUTHORIZED", body.decode("utf-8"))

    def test_query_string_forwarded(self):
        captured = {}

        class _Resp:
            status = 200
            headers = {"Content-Type": "application/json"}
            def read(self):
                return b'{"ok":true}'
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["auth"] = req.headers.get("Authorization")
            return _Resp()

        with mock.patch.dict(os.environ, {ih.IH_TOKEN_ENV: "tk"}):
            with mock.patch.object(ih.urllib.request, "urlopen", fake_urlopen):
                status, body, _ = ih.proxy_get(
                    {"ih_admin_base": "http://127.0.0.1:10099"}, "items",
                    query="kind=exhibition&limit=10")
        self.assertEqual(status, 200)
        self.assertTrue(captured["url"].startswith("http://127.0.0.1:10099/api/admin/items?"))
        self.assertIn("kind=exhibition", captured["url"])
        self.assertEqual(captured["auth"], "Bearer tk")


class IhProxyEndpointTests(unittest.TestCase):
    """端到端：真起 HISC + IH 桩，走登录 → /api/ih/summary。"""

    def _http(self, port, method, path, body=None, cookie=None):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        try:
            conn.request(method, path, body=payload, headers=headers)
            response = conn.getresponse()
            data = response.read().decode("utf-8")
            return response.status, data, response.getheader("Set-Cookie")
        finally:
            conn.close()

    def test_endpoint_flow(self):
        stub, _thread = _start_stub()
        self.addCleanup(stub.server_close)
        self.addCleanup(stub.shutdown)
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "console": {
                    "title": "T",
                    "allow_actions": ["probe"],
                    "allow_write": False,
                    "secret_envs": [ih.IH_TOKEN_ENV],
                    "ih_admin_base": "http://127.0.0.1:%d" % stub.server_address[1],
                },
                "groups": [{"id": "g1", "name": "G1"}],
                "resources": [],
            }
            server = console_server.ConsoleServer(
                ("127.0.0.1", 0), console_server.ConsoleHandler, cfg,
                config_path=str(Path(tmp) / "config.json"))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            env = {
                auth_mod.PASSWORD_ENV: auth_mod.hash_password(PASSWORD, iterations=1000),
                auth_mod.SECRET_ENV: "unit-session-secret",
                ih.IH_TOKEN_ENV: ADMIN_TOKEN,
            }
            _StubIH.seen_auth = []
            with mock.patch.dict(os.environ, env):
                thread.start()
                self.addCleanup(thread.join)
                self.addCleanup(server.shutdown)
                self.addCleanup(server.server_close)
                port = server.server_address[1]

                # 未登录 → 401（HISC 会话门槛，而非 IH 的 401）
                status, body, _ = self._http(port, "GET", "/api/ih/summary")
                self.assertEqual(status, 401)

                # 登录后转调成功
                status, _, cookie = self._http(port, "POST", "/api/login", {"password": PASSWORD})
                self.assertEqual(status, 200)
                cookie = cookie.split(";", 1)[0]
                status, body, _ = self._http(port, "GET", "/api/ih/summary", cookie=cookie)
                self.assertEqual(status, 200, body)
                data = json.loads(body)
                self.assertEqual(data["consumers"]["count"], 2)

                # 白名单外 → 404（不允许任意路径转发）
                status, body, _ = self._http(port, "GET", "/api/ih/secretless", cookie=cookie)
                self.assertEqual(status, 404)
                self.assertIn("白名单", body)

                # 带查询串转发
                status, body, _ = self._http(port, "GET", "/api/ih/items?limit=5", cookie=cookie)
                self.assertEqual(status, 200)

                # **完整响应不得含 IH 管理令牌值**
                self.assertNotIn(ADMIN_TOKEN, body)
                status, body, _ = self._http(port, "GET", "/api/ih/summary", cookie=cookie)
                self.assertNotIn(ADMIN_TOKEN, body)

                # IH 桩收到了且只收到了 Bearer 令牌（由服务端持有）
                self.assertTrue(_StubIH.seen_auth)
                self.assertTrue(all(a == "Bearer " + ADMIN_TOKEN for a in _StubIH.seen_auth))

    def test_endpoint_without_ih_base_503(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "console": {"title": "T", "allow_actions": ["probe"], "allow_write": False,
                            "ih_admin_base": ""},
                "groups": [{"id": "g1", "name": "G1"}],
                "resources": [],
            }
            server = console_server.ConsoleServer(
                ("127.0.0.1", 0), console_server.ConsoleHandler, cfg,
                config_path=str(Path(tmp) / "config.json"))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            env = {
                auth_mod.PASSWORD_ENV: auth_mod.hash_password(PASSWORD, iterations=1000),
                auth_mod.SECRET_ENV: "unit-session-secret",
                ih.IH_TOKEN_ENV: ADMIN_TOKEN,
            }
            with mock.patch.dict(os.environ, env):
                thread.start()
                self.addCleanup(thread.join)
                self.addCleanup(server.shutdown)
                self.addCleanup(server.server_close)
                port = server.server_address[1]
                status, _, cookie = self._http(port, "POST", "/api/login", {"password": PASSWORD})
                cookie = cookie.split(";", 1)[0]
                status, body, _ = self._http(port, "GET", "/api/ih/summary", cookie=cookie)
                self.assertEqual(status, 503)
                self.assertIn("ih_admin_base", body)


class IhWhitelistTests(unittest.TestCase):
    def test_whitelist_matches_ih_admin_read_paths(self):
        """HISC 白名单与 IH 只读端点表保持同一张表（防止单边漂移）。"""
        import sys
        hub_dir = Path(__file__).resolve().parents[2] / "info-hub"
        sys.path.insert(0, str(hub_dir))
        try:
            import admin as ih_admin
            ih_names = {p.rsplit("/", 1)[1] for p in ih_admin.ADMIN_READ_PATHS}
            self.assertEqual(set(ih.IH_PROXY_PATHS.keys()), ih_names)
        finally:
            sys.path.pop(0)


# --------------------------------------------------------- 令牌签发/吊销转调（R2.4 提前）--

ISSUED_PLAINTEXT = "unit-issued-plaintext-token-never-in-audit"


class _TokenStubIH(BaseHTTPRequestHandler):
    """IH 管理接口桩（令牌路径）：POST 签发 / DELETE 吊销；subject_id=bad → 400。"""

    def log_message(self, fmt, *args):
        pass

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.headers.get("Authorization", "") != "Bearer " + ADMIN_TOKEN:
            return self._send(401, {"ok": False, "error": {"code": "UNAUTHORIZED",
                                                           "message": "bad token"}})
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        if payload.get("subject_id") == "bad":
            return self._send(400, {"ok": False, "error": {"code": "BAD_SUBJECT",
                                                           "message": "未知消费方: bad"}})
        self._send(200, {
            "ok": True,
            "token": {"id": 42, "token": ISSUED_PLAINTEXT, "prefix": ISSUED_PLAINTEXT[:10],
                      "subject_type": payload.get("subject_type"),
                      "subject_id": payload.get("subject_id"),
                      "scope": payload.get("scope"), "created_at": "now",
                      "note": "明文只显示这一次，请立即保存"},
        })

    def do_DELETE(self):
        if self.headers.get("Authorization", "") != "Bearer " + ADMIN_TOKEN:
            return self._send(401, {"ok": False, "error": {"code": "UNAUTHORIZED",
                                                           "message": "bad token"}})
        token_id = self.path.rsplit("/", 1)[1]
        if token_id == "77":
            return self._send(200, {"ok": True, "revoked": None,
                                    "note": "该令牌已是吊销状态"})
        self._send(200, {"ok": True, "revoked": True, "note": None})

    def do_PATCH(self):
        if self.headers.get("Authorization", "") != "Bearer " + ADMIN_TOKEN:
            return self._send(401, {"ok": False, "error": {"code": "UNAUTHORIZED",
                                                           "message": "bad token"}})
        if self.path.startswith("/api/admin/sources/"):
            sid = self.path.rsplit("/", 1)[1]
            if sid == "nope":
                return self._send(404, {"ok": False, "error": {"code": "NOT_FOUND",
                                                               "message": "未知信息源: nope"}})
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            name = payload.get("display_name", "")
            changes = ({"display_name": {"from": "旧名", "to": name or sid}}
                       if name != "旧名" else {})
            return self._send(200, {
                "ok": True,
                "source": {"id": sid, "display_name": name or sid, "custom": bool(name)},
                "changes": changes, "note": "已保存并立即生效"})
        token_id = self.path.rsplit("/", 1)[1]
        if token_id == "99":
            return self._send(404, {"ok": False, "error": {"code": "NOT_FOUND",
                                                           "message": "令牌不存在或已吊销: 99"}})
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        scope = payload.get("scope") or "read"
        label = payload.get("label") or ""
        changes = {}
        if scope != "read":
            changes["scope"] = {"from": "read", "to": scope}
        if label != "旧备注":
            changes["label"] = {"from": "旧备注", "to": label}
        self._send(200, {"ok": True, "changes": changes,
                         "token": {"id": int(token_id), "label": label, "scope": scope,
                                   "subject_type": "consumer", "subject_id": "hb",
                                   "token_prefix": ISSUED_PLAINTEXT[:10],
                                   "created_at": "now", "revoked_at": None,
                                   "last_used_at": None}})


def _start_token_stub():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _TokenStubIH)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


class SourceRenameProxyUnitTests(unittest.TestCase):
    """信息源显示名称转调的本层校验：非法参数一律 400 且不打到 IH。"""

    DEAD = {"ih_admin_base": "http://127.0.0.1:1"}

    def _update(self, sid, payload):
        with mock.patch.dict(os.environ, {ih.IH_TOKEN_ENV: "tk"}):
            return ih.proxy_source_update(self.DEAD, sid, payload)

    def test_bad_source_id_400(self):
        self.assertEqual(self._update("Bad-ID", {"display_name": "x"})[0], 400)
        self.assertEqual(self._update("", {"display_name": "x"})[0], 400)
        self.assertEqual(self._update("1abc", {"display_name": "x"})[0], 400)

    def test_bad_body_400(self):
        self.assertEqual(self._update("expo_sample", "x")[0], 400)
        self.assertEqual(self._update("expo_sample", {"name": "x"})[0], 400)
        self.assertEqual(self._update("expo_sample", {})[0], 400)
        self.assertEqual(self._update("expo_sample", {"display_name": 1})[0], 400)
        self.assertEqual(self._update("expo_sample", {"display_name": "x" * 41})[0], 400)
        self.assertEqual(self._update("expo_sample", {"display_name": "a\nb"})[0], 400)


class TokenProxyUnitTests(unittest.TestCase):
    """本层白名单校验：非法参数一律 400 且不打到 IH（base 指死端口，通了就说明漏拦）。"""

    DEAD = {"ih_admin_base": "http://127.0.0.1:1"}

    def _issue(self, payload):
        with mock.patch.dict(os.environ, {ih.IH_TOKEN_ENV: "tk"}):
            return ih.proxy_token_issue(self.DEAD, payload)

    def test_not_a_dict_400(self):
        self.assertEqual(self._issue("x")[0], 400)

    def test_bad_subject_type_400(self):
        self.assertEqual(self._issue({"subject_type": "admin", "subject_id": "hb"})[0], 400)

    def test_bad_scope_400(self):
        self.assertEqual(self._issue({"subject_type": "consumer", "subject_id": "hb",
                                      "scope": "root"})[0], 400)

    def test_blank_or_long_subject_400(self):
        self.assertEqual(self._issue({"subject_type": "consumer", "subject_id": "  "})[0], 400)
        self.assertEqual(self._issue({"subject_type": "consumer", "subject_id": "x" * 65})[0], 400)

    def test_long_label_400(self):
        self.assertEqual(self._issue({"subject_type": "consumer", "subject_id": "hb",
                                      "label": "x" * 101})[0], 400)

    def test_revoke_bad_id_400(self):
        with mock.patch.dict(os.environ, {ih.IH_TOKEN_ENV: "tk"}):
            self.assertEqual(ih.proxy_token_revoke(self.DEAD, "abc")[0], 400)
            self.assertEqual(ih.proxy_token_revoke(self.DEAD, "0")[0], 400)
            self.assertEqual(ih.proxy_token_revoke(self.DEAD, "-1")[0], 400)

    def test_update_rejects_subject_rebind_without_network(self):
        with mock.patch.dict(os.environ, {ih.IH_TOKEN_ENV: "tk"}):
            st, body, _ = ih.proxy_token_update(self.DEAD, "42", {"subject_id": "voice"})
        self.assertEqual(st, 400)
        self.assertIn("吊销后重签", body.decode("utf-8"))

    def test_update_requires_label_or_scope(self):
        with mock.patch.dict(os.environ, {ih.IH_TOKEN_ENV: "tk"}):
            self.assertEqual(ih.proxy_token_update(self.DEAD, "42", {})[0], 400)
            self.assertEqual(ih.proxy_token_update(self.DEAD, "42", None)[0], 400)

    def test_update_bad_scope_or_label_400(self):
        with mock.patch.dict(os.environ, {ih.IH_TOKEN_ENV: "tk"}):
            self.assertEqual(ih.proxy_token_update(
                self.DEAD, "42", {"scope": "root"})[0], 400)
            self.assertEqual(ih.proxy_token_update(
                self.DEAD, "42", {"label": "x" * 101})[0], 400)
            self.assertEqual(ih.proxy_token_update(self.DEAD, "abc", {"scope": "read"})[0], 400)


class TokenProxyEndpointTests(unittest.TestCase):
    """端到端：HISC + 令牌桩，登录 → 签发（响应含明文、审计不含）/ 吊销 / 401 / 透传。"""

    def _http(self, port, method, path, body=None, cookie=None):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        try:
            conn.request(method, path, body=payload, headers=headers)
            response = conn.getresponse()
            data = response.read().decode("utf-8")
            return response.status, data, response.getheader("Set-Cookie")
        finally:
            conn.close()

    def _boot(self, tmp, stub):
        cfg = {
            "console": {
                "title": "T", "allow_actions": [], "allow_write": False,
                "secret_envs": [ih.IH_TOKEN_ENV],
                "ih_admin_base": "http://127.0.0.1:%d" % stub.server_address[1],
            },
            "groups": [{"id": "g1", "name": "G1"}],
            "resources": [],
        }
        server = console_server.ConsoleServer(
            ("127.0.0.1", 0), console_server.ConsoleHandler, cfg,
            config_path=str(Path(tmp) / "config.json"))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        env = {
            auth_mod.PASSWORD_ENV: auth_mod.hash_password(PASSWORD, iterations=1000),
            auth_mod.SECRET_ENV: "unit-session-secret",
            ih.IH_TOKEN_ENV: ADMIN_TOKEN,
        }
        return server, thread, env

    def _start(self, server, thread, env):
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)  # patch 必须活到整个用例结束，否则服务线程读不到 env
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        return server.server_address[1]

    def test_issue_and_revoke_flow(self):
        stub, _t = _start_token_stub()
        self.addCleanup(stub.shutdown)
        self.addCleanup(stub.server_close)
        with tempfile.TemporaryDirectory() as tmp:
            server, thread, env = self._boot(tmp, stub)
            port = self._start(server, thread, env)
            audit_file = Path(tmp) / "state" / "console-audit.log"

            # 未登录：401（HISC 会话门槛）
            self.assertEqual(self._http(port, "POST", "/api/ih/tokens",
                                        {"subject_type": "consumer"})[0], 401)
            self.assertEqual(self._http(port, "DELETE", "/api/ih/tokens/42")[0], 401)

            status, _, cookie = self._http(port, "POST", "/api/login", {"password": PASSWORD})
            cookie = cookie.split(";", 1)[0]

            # 本层白名单拦截：非法 scope → 400，且不打到 IH
            status, body, _ = self._http(port, "POST", "/api/ih/tokens",
                                         {"subject_type": "consumer", "subject_id": "hb",
                                          "scope": "root"}, cookie=cookie)
            self.assertEqual(status, 400)
            self.assertIn("scope", body)

            # IH 400 透传（桩对 subject_id=bad 回 BAD_SUBJECT）
            status, body, _ = self._http(port, "POST", "/api/ih/tokens",
                                         {"subject_type": "consumer", "subject_id": "bad"},
                                         cookie=cookie)
            self.assertEqual(status, 400)
            self.assertIn("BAD_SUBJECT", body)

            # 正常签发：响应含明文（页面显示一次）
            status, body, _ = self._http(port, "POST", "/api/ih/tokens",
                                         {"subject_type": "consumer", "subject_id": "hb",
                                          "scope": "write", "label": "hb 待办写回"},
                                         cookie=cookie)
            self.assertEqual(status, 200)
            self.assertIn(ISSUED_PLAINTEXT, body)

            # 审计：有 ih.token.issue，但明文绝不落审计
            audit_text = audit_file.read_text(encoding="utf-8")
            self.assertIn("ih.token.issue", audit_text)
            self.assertIn('"scope": "write"', audit_text)
            self.assertNotIn(ISSUED_PLAINTEXT, audit_text)
            self.assertNotIn(ADMIN_TOKEN, audit_text)

            # 吊销 + 幂等吊销（note 提示已吊销）
            status, body, _ = self._http(port, "DELETE", "/api/ih/tokens/42", cookie=cookie)
            self.assertEqual(status, 200)
            self.assertIn('"revoked": true', body)
            status, body, _ = self._http(port, "DELETE", "/api/ih/tokens/77", cookie=cookie)
            self.assertEqual(status, 200)
            audit_text = audit_file.read_text(encoding="utf-8")
            self.assertIn("ih.token.revoke", audit_text)
            self.assertIn('"already": true', audit_text)

            # 修改（PATCH）：label + scope；响应带 changes；审计记 changes 不记明文（无明文）
            status, _, _ = self._http(port, "PATCH", "/api/ih/tokens/42",
                                      {"scope": "root"}, cookie=cookie)
            self.assertEqual(status, 400)
            status, body, _ = self._http(port, "PATCH", "/api/ih/tokens/42",
                                         {"scope": "write", "label": "hb 待办写回"},
                                         cookie=cookie)
            self.assertEqual(status, 200, body)
            self.assertIn('"scope"', body)
            audit_text = audit_file.read_text(encoding="utf-8")
            self.assertIn("ih.token.update", audit_text)
            self.assertNotIn(ADMIN_TOKEN, audit_text)
            self.assertNotIn(ISSUED_PLAINTEXT, audit_text)
            # IH 404 透传
            status, body, _ = self._http(port, "PATCH", "/api/ih/tokens/99",
                                         {"label": "x"}, cookie=cookie)
            self.assertEqual(status, 404)
            # 未登录 PATCH → 401
            self.assertEqual(self._http(port, "PATCH", "/api/ih/tokens/42",
                                        {"label": "x"})[0], 401)

    def test_source_rename_flow(self):
        stub, _t = _start_token_stub()
        self.addCleanup(stub.shutdown)
        self.addCleanup(stub.server_close)
        with tempfile.TemporaryDirectory() as tmp:
            server, thread, env = self._boot(tmp, stub)
            port = self._start(server, thread, env)
            audit_file = Path(tmp) / "state" / "console-audit.log"

            # 未登录 → 401
            self.assertEqual(self._http(port, "PATCH", "/api/ih/sources/expo_sample",
                                        {"display_name": "x"})[0], 401)

            status, _, cookie = self._http(port, "POST", "/api/login", {"password": PASSWORD})
            self.assertEqual(status, 200)
            cookie = cookie.split(";", 1)[0]

            # 本层校验：未知键 / 非法 ID → 400
            status, body, _ = self._http(port, "PATCH", "/api/ih/sources/expo_sample",
                                         {"name": "x"}, cookie=cookie)
            self.assertEqual(status, 400)
            status, body, _ = self._http(port, "PATCH", "/api/ih/sources/Bad-ID",
                                         {"display_name": "x"}, cookie=cookie)
            self.assertEqual(status, 400)

            # 正常改名：响应含新名称与 changes；审计记动作与来源 ID，不含管理令牌
            status, body, _ = self._http(port, "PATCH", "/api/ih/sources/expo_sample",
                                         {"display_name": " 飞书展览 "}, cookie=cookie)
            self.assertEqual(status, 200, body)
            data = json.loads(body)
            self.assertEqual(data["source"]["display_name"], "飞书展览")
            self.assertEqual(data["changes"]["display_name"]["to"], "飞书展览")
            audit_text = audit_file.read_text(encoding="utf-8")
            self.assertIn("ih.source.rename", audit_text)
            self.assertIn('"source": "expo_sample"', audit_text)
            self.assertIn("飞书展览", audit_text)
            self.assertNotIn(ADMIN_TOKEN, audit_text)

            # IH 404 原样透传
            status, body, _ = self._http(port, "PATCH", "/api/ih/sources/nope",
                                         {"display_name": "x"}, cookie=cookie)
            self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
