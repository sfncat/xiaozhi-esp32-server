"""受控写闸门测试（2026-12-20 写控制收进 IH；需求单 15 修订）。

不联网、不碰生产：后端执行器用本机假 HTTP 服务替身（记录收到的 Authorization/body，
返回预置状态码）；IH 只做门，验证 双重授权（scope=write 令牌 ∧ 消费方 allow_write）、
透传语义、fail-closed 分支与审计。令牌一律走管理接口签发（明文只出现一次）。
"""
import copy
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HUB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HUB_DIR))

import admin as admin_mod  # noqa: E402
import info_hub  # noqa: E402
import server as hub_server  # noqa: E402
import tokens as tokens_mod  # noqa: E402

EXAMPLE = json.loads((HUB_DIR / "config.example.json").read_text(encoding="utf-8"))
ADMIN_TOKEN = "test-admin-token-value-0f9e8d7c"
HB_ENV_TOKEN = "test-hb-token-value-1a2b3c"
BACKEND_TOKEN = "test-backend-token-4d5e6f"
RECORD_ID = "0123456789abcdef0123456789abcdef"

BASE_ENV = {
    "HIS_INFO_HB_TOKEN": HB_ENV_TOKEN,
    "HIS_INFO_VOICE_TOKEN": "test-voice-token",
    "HIS_INFO_CONSOLE_TOKEN": "test-console-token",
    admin_mod.ADMIN_TOKEN_ENV: ADMIN_TOKEN,
    "HIS_TODO_WRITE_TOKEN": BACKEND_TOKEN,
}


def make_cfg(tmp, mutate=None):
    raw = copy.deepcopy(EXAMPLE)
    raw["db_path"] = str(Path(tmp) / "info.db")
    for s in raw["sources"].values():
        if s.get("path"):
            s["path"] = str(HUB_DIR / s["path"])
    if mutate:
        mutate(raw)
    return info_hub.validate_config(raw, str(tmp))


class _FakeBackend(BaseHTTPRequestHandler):
    """write_server 替身：记录最后一次请求，返回预置状态码 + body。"""

    last = {}
    response = (200, {"ok": True, "id": RECORD_ID, "rev": 41, "seq": 1042,
                      "outcome": "written"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        _FakeBackend.last = {
            "path": self.path,
            "auth": self.headers.get("Authorization", ""),
            "content_type": self.headers.get("Content-Type", ""),
            "body": self.rfile.read(length),
        }
        status, obj = _FakeBackend.response
        payload = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # 静音
        pass


def _start_fake_backend():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FakeBackend)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    return httpd, httpd.server_address[1]


class _Harness(unittest.TestCase):
    """主服务（含写闸门）+ 管理接口，同库同 ctx；另起假后端。"""

    def start(self, cfg):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(_rmd, self.tmp)
        self.store = info_hub.InfoStore(cfg["db_path"])
        self.token_store = tokens_mod.TokenStore(cfg["db_path"])
        _FakeBackend.last = {}
        _FakeBackend.response = (200, {"ok": True, "id": RECORD_ID, "rev": 41,
                                       "seq": 1042, "outcome": "written"})
        self.backend_httpd, self.backend_port = _start_fake_backend()
        self.addCleanup(self.backend_httpd.shutdown)
        self.addCleanup(self.backend_httpd.server_close)
        cfg = copy.deepcopy(cfg)
        # 闸门鉴权/审计/透传测试走旧形态：去掉 executor，指向假 HTTP 后端。
        # 内化执行器（executor=todo_done）的行为由 test_todo_write.py 单独覆盖。
        route = cfg["write"]["routes"]["todo/done"]
        route.pop("executor", None)
        route["backend_url"] = "http://127.0.0.1:%d/api/todo/done" % self.backend_port
        route["backend_token_env"] = "HIS_TODO_WRITE_TOKEN"
        self.cfg = cfg
        self.admin_ctx = admin_mod.build_admin_ctx(
            cfg, self.store, {"enabled": False}, {"enabled": False}, self.token_store)
        main_handler = hub_server.make_handler(cfg, self.store, {"enabled": False},
                                               {"enabled": False},
                                               token_store=self.token_store)
        admin_handler = admin_mod.make_admin_handler(self.admin_ctx)
        self.main_httpd = ThreadingHTTPServer(("127.0.0.1", 0), main_handler)
        self.admin_httpd = ThreadingHTTPServer(("127.0.0.1", 0), admin_handler)
        for httpd in (self.main_httpd, self.admin_httpd):
            th = threading.Thread(target=httpd.serve_forever, daemon=True)
            th.start()
            self.addCleanup(httpd.shutdown)
            self.addCleanup(httpd.server_close)
        self.main_port = self.main_httpd.server_address[1]
        self.admin_port = self.admin_httpd.server_address[1]
        env = mock.patch.dict(os.environ, BASE_ENV)
        env.start()
        self.addCleanup(env.stop)

    def issue_token(self, subject_type="consumer", subject_id="hb",
                    scope="write", label=""):
        st, body = self.admin_post("/api/admin/tokens", {
            "subject_type": subject_type, "subject_id": subject_id,
            "label": label, "scope": scope})
        assert st == 200, body
        return body["token"]["token"]

    def admin_post(self, path, body, token=ADMIN_TOKEN):
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.admin_port, path),
            data=json.dumps(body).encode("utf-8"), method="POST")
        req.add_header("Authorization", "Bearer " + token)
        return _open(req)

    def admin_delete(self, path, token=ADMIN_TOKEN):
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.admin_port, path), method="DELETE")
        req.add_header("Authorization", "Bearer " + token)
        return _open(req)

    def main_post(self, path, body, token):
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.main_port, path),
            data=json.dumps(body).encode("utf-8"), method="POST")
        if token:
            req.add_header("Authorization", "Bearer " + token)
        return _open(req)

    def main_get(self, path, token):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.main_port, path))
        if token:
            req.add_header("Authorization", "Bearer " + token)
        return _open(req)

    def write_done(self, token, rid=RECORD_ID, path="/api/write/todo/done"):
        return self.main_post(path, {"id": rid}, token)

    def audit_lines(self):
        if not self.audit_path.exists():
            return []
        return [json.loads(x) for x in
                self.audit_path.read_text(encoding="utf-8").splitlines()]


def _open(req):
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, raw


def _rmd(path):
    import shutil
    shutil.rmtree(path, ignore_errors=True)


class WriteGateTests(_Harness):
    def setUp(self):
        self.tmp_root = tempfile.mkdtemp()
        self.addCleanup(_rmd, self.tmp_root)
        cfg = make_cfg(self.tmp_root)
        cfg["write"]["audit_log"] = str(
            Path(self.tmp_root) / "write-audit.log")
        self.audit_path = Path(self.tmp_root) / "write-audit.log"
        self.start(cfg)
        self.write_token = self.issue_token(scope="write", label="hb 写")

    def test_no_token_401(self):
        st, body = self.write_done(None)
        self.assertEqual(st, 401)
        self.assertEqual(body["error"]["code"], "UNAUTHORIZED")

    def test_garbage_token_401(self):
        st, _ = self.write_done("iht_not-a-real-token")
        self.assertEqual(st, 401)

    def test_env_read_token_cannot_write_401(self):
        # env 消费方令牌永远只读：不在写路径认定（fail-closed，不给 403 泄露「有资格」信号）
        st, _ = self.write_done(HB_ENV_TOKEN)
        self.assertEqual(st, 401)

    def test_read_scope_token_cannot_write_403(self):
        read_token = self.issue_token(scope="read", label="hb 读")
        st, body = self.write_done(read_token)
        self.assertEqual(st, 403)
        self.assertEqual(body["error"]["code"], "FORBIDDEN")

    def test_write_token_without_allow_write_403(self):
        tok = self.issue_token(subject_id="voice", scope="write")
        st, body = self.write_done(tok)
        self.assertEqual(st, 403)
        self.assertEqual(body["error"]["code"], "ROUTE_NOT_ALLOWED")

    def test_unknown_route_404(self):
        st, body = self.write_done(self.write_token,
                                   path="/api/write/other/action")
        self.assertEqual(st, 404)
        self.assertEqual(body["error"]["code"], "UNKNOWN_ROUTE")

    def test_write_disabled_503(self):
        with mock.patch.dict(os.environ, {}):
            cfg = make_cfg(self.tmp_root, mutate=lambda r: r["write"].update({"enabled": False}))
        cfg["write"]["audit_log"] = str(self.audit_path)
        self.start(cfg)
        tok = self.issue_token(scope="write")
        st, body = self.write_done(tok)
        self.assertEqual(st, 503)
        self.assertEqual(body["error"]["code"], "WRITE_DISABLED")

    def test_backend_token_missing_503_fail_closed(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("HIS_TODO_WRITE_TOKEN", None)
            st, body = self.write_done(self.write_token)
        self.assertEqual(st, 503)
        self.assertEqual(body["error"]["code"], "WRITE_BACKEND_UNCONFIGURED")
        self.assertEqual(_FakeBackend.last, {})

    def test_happy_path_passthrough(self):
        st, body = self.write_done(self.write_token)
        self.assertEqual(st, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["outcome"], "written")
        self.assertEqual(_FakeBackend.last["auth"], "Bearer " + BACKEND_TOKEN)
        self.assertEqual(json.loads(_FakeBackend.last["body"]), {"id": RECORD_ID})
        lines = self.audit_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["actor"], "hb")
        self.assertEqual(lines[0]["action"], "write.todo/done")
        self.assertEqual(lines[0]["result"], "ok")
        self.assertEqual(lines[0]["detail"]["backend_status"], 200)

    def test_backend_409_passthrough(self):
        _FakeBackend.response = (409, {"error": "conflict", "id": RECORD_ID,
                                       "serverRev": 41})
        try:
            st, body = self.write_done(self.write_token)
        finally:
            _FakeBackend.response = (200, {"ok": True, "id": RECORD_ID, "rev": 41,
                                           "seq": 1042, "outcome": "written"})
        self.assertEqual(st, 409)
        self.assertEqual(body["error"], "conflict")
        # 409 也入审计（fail 侧），事后可查
        self.assertEqual(self.audit_lines()[-1]["result"], "fail")

    def test_body_size_cap_400(self):
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/write/todo/done" % self.main_port,
            data=json.dumps({"id": RECORD_ID, "pad": "x" * 8192}).encode("utf-8"),
            method="POST")
        req.add_header("Authorization", "Bearer " + self.write_token)
        st, body = _open(req)
        self.assertEqual(st, 400)

    def test_revoked_write_token_401(self):
        st, body = self.admin_post("/api/admin/tokens", {
            "subject_type": "consumer", "subject_id": "hb",
            "label": "待吊销", "scope": "write"})
        tok = body["token"]["token"]
        tid = body["token"]["id"]
        st, _ = self.admin_delete("/api/admin/tokens/%d" % tid)
        self.assertEqual(st, 200)
        st, _ = self.write_done(tok)
        self.assertEqual(st, 401)

    def test_write_token_can_read_same_consumer(self):
        # 文档化行为：write scope 令牌兼有同消费方读权（读仍受该消费方白名单收窄）；
        # 要纯只读就签 read 令牌
        st, _ = self.main_get("/api/info/kinds", self.write_token)
        self.assertEqual(st, 200)

    def test_admin_issue_source_write_scope_400(self):
        st, body = self.admin_post("/api/admin/tokens", {
            "subject_type": "source", "subject_id": "expo_sample", "scope": "write"})
        self.assertEqual(st, 400)

    def test_admin_issue_bad_scope_400(self):
        st, body = self.admin_post("/api/admin/tokens", {
            "subject_type": "consumer", "subject_id": "hb", "scope": "root"})
        self.assertEqual(st, 400)

    def test_consumers_endpoint_reports_scope_and_allow_write(self):
        st, body = self.admin_get("/api/admin/consumers")
        self.assertEqual(st, 200)
        hb = next(c for c in body["consumers"] if c["name"] == "hb")
        self.assertEqual(hb["allow_write"], ["todo/done"])
        rows = [t for t in hb["issued_tokens"] if t["label"] == "hb 写"]
        self.assertEqual(rows[0]["scope"], "write")

    def admin_get(self, path, token=ADMIN_TOKEN):
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.admin_port, path))
        req.add_header("Authorization", "Bearer " + token)
        return _open(req)


class StoreScopeTests(unittest.TestCase):
    def test_issue_lookup_roundtrip_with_scope(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(_rmd, tmp)
        ts = tokens_mod.TokenStore(str(Path(tmp) / "info.db"))
        tid, plaintext = ts.issue("consumer", "hb", scope="write")
        hit = ts.lookup(plaintext)
        self.assertEqual(hit["scope"], "write")
        self.assertEqual(hit["subject_id"], "hb")
        tid2, plaintext2 = ts.issue("consumer", "hb")
        hit2 = ts.lookup(plaintext2)
        self.assertEqual(hit2["scope"], "read")
        listed = ts.list()
        self.assertEqual(sorted(t["scope"] for t in listed), ["read", "write"])

    def test_old_db_without_scope_column_migrates(self):
        # 1.4.0 前的库没有 scope 列：打开即补列，存量令牌按 read 处理
        tmp = tempfile.mkdtemp()
        self.addCleanup(_rmd, tmp)
        db = str(Path(tmp) / "info.db")
        conn = sqlite3.connect(db)
        with conn:
            conn.execute("""
                CREATE TABLE api_tokens (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  label TEXT NOT NULL DEFAULT '',
                  subject_type TEXT NOT NULL,
                  subject_id TEXT NOT NULL,
                  token_hash TEXT NOT NULL,
                  token_prefix TEXT NOT NULL DEFAULT '',
                  created_at TEXT NOT NULL,
                  revoked_at TEXT,
                  last_used_at TEXT
                )""")
        conn.close()
        ts = tokens_mod.TokenStore(db)
        tid, plaintext = ts.issue("consumer", "hb", scope="write")
        hit = ts.lookup(plaintext)
        self.assertEqual(hit["scope"], "write")


class ConfigValidationTests(unittest.TestCase):
    def _base(self, tmp):
        raw = copy.deepcopy(EXAMPLE)
        raw["db_path"] = str(Path(tmp) / "info.db")
        for s in raw["sources"].values():
            if s.get("path"):
                s["path"] = str(HUB_DIR / s["path"])
        return raw

    def test_example_config_passes(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(_rmd, tmp)
        make_cfg(tmp)  # 不抛即通过

    def test_allow_write_unknown_route_rejected(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(_rmd, tmp)
        raw = self._base(tmp)
        raw["write"]["routes"] = {}
        with self.assertRaises(info_hub.ConfigError):
            info_hub.validate_config(raw, tmp)

    def test_allow_write_without_write_block_rejected(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(_rmd, tmp)
        raw = self._base(tmp)
        raw.pop("write")
        with self.assertRaises(info_hub.ConfigError):
            info_hub.validate_config(raw, tmp)

    def test_route_bad_name_rejected(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(_rmd, tmp)
        raw = self._base(tmp)
        raw["write"]["routes"]["TODO/done"] = raw["write"]["routes"].pop("todo/done")
        with self.assertRaises(info_hub.ConfigError):
            info_hub.validate_config(raw, tmp)

    def test_route_missing_backend_token_env_rejected(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(_rmd, tmp)
        raw = self._base(tmp)
        # 切回旧透传形态（example 现为内化形态，无 backend_token_env 字段）
        raw["write"]["routes"]["todo/done"] = {
            "description": "旧透传缺令牌",
            "backend_url": "http://127.0.0.1:10101/api/todo/done",
            "max_body_bytes": 4096,
        }
        with self.assertRaises(info_hub.ConfigError):
            info_hub.validate_config(raw, tmp)

    def test_internal_executor_missing_ds_token_env_rejected(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(_rmd, tmp)
        raw = self._base(tmp)
        del raw["write"]["routes"]["todo/done"]["ds_token_env"]
        with self.assertRaises(info_hub.ConfigError):
            info_hub.validate_config(raw, tmp)

    def test_internal_executor_missing_control_file_rejected(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(_rmd, tmp)
        raw = self._base(tmp)
        del raw["write"]["routes"]["todo/done"]["control_file"]
        with self.assertRaises(info_hub.ConfigError):
            info_hub.validate_config(raw, tmp)

    def test_unknown_executor_rejected(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(_rmd, tmp)
        raw = self._base(tmp)
        raw["write"]["routes"]["todo/done"]["executor"] = "http"
        with self.assertRaises(info_hub.ConfigError):
            info_hub.validate_config(raw, tmp)

    def test_example_config_internal_executor_fields(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(_rmd, tmp)
        cfg = make_cfg(tmp)
        route = cfg["write"]["routes"]["todo/done"]
        self.assertEqual(route["executor"], "todo_done")
        self.assertEqual(route["ds_token_env"], "HIS_DAILYSTACK_WRITE_TOKEN")


if __name__ == "__main__":
    unittest.main()
