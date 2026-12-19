"""管理同步端点测试（评审 P0-4 / 方案 §4.3）：鉴权、开关、来源白名单、串行锁。

不联网、不碰生产：`server.sync_source` 用假函数替换。
"""
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HUB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HUB_DIR))

import server as hub_server  # noqa: E402

SYNC_TOKEN = "test-sync-token"


def make_cfg(enabled=True, allowed=None, sources=None):
    srcs = sources or {
        "src_a": {"connector": "http_json", "enabled": True, "path": "http://a"},
        "src_b": {"connector": "http_json", "enabled": True, "path": "http://b"},
        "src_off": {"connector": "http_json", "enabled": False, "path": "http://c"},
    }
    gate = {"enabled": enabled, "token_env": "TEST_SYNC_TOKEN"}
    if allowed is not None:
        gate["allowed_sources"] = allowed
    return {"db_path": ":memory:", "sources": srcs, "admin_sync": gate}


class _Harness(unittest.TestCase):
    def start(self, cfg, fake_sync):
        patcher = mock.patch.object(hub_server, "sync_source", fake_sync)
        patcher.start()
        self.addCleanup(patcher.stop)
        handler = hub_server.make_handler(cfg, None)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(self.httpd.server_close)
        self.port = self.httpd.server_address[1]
        th = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        th.start()
        self.addCleanup(self.httpd.shutdown)
        self.env = mock.patch.dict(os.environ, {"TEST_SYNC_TOKEN": SYNC_TOKEN})
        self.env.start()
        self.addCleanup(self.env.stop)

    def post(self, body=None, token=SYNC_TOKEN):
        data = json.dumps(body if body is not None else {}).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/info/admin/sync" % self.port, data=data, method="POST")
        if token:
            req.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")


class AdminSyncEndpointTests(_Harness):
    def test_disabled_returns_403(self):
        self.start(make_cfg(enabled=False), mock.Mock())
        st, body = self.post()
        self.assertEqual(st, 403)
        self.assertIn("ADMIN_SYNC_DISABLED", body)

    def test_missing_or_wrong_token_rejected(self):
        self.start(make_cfg(), mock.Mock())
        self.assertEqual(self.post(token=None)[0], 401)
        self.assertEqual(self.post(token="wrong")[0], 401)

    def test_all_enabled_sources_synced_under_lock(self):
        calls = []

        def fake(store, cfg, sid, now=None):
            calls.append((sid, hub_server._SYNC_LOCK.locked()))
            return {"ok": True, "source": sid}

        self.start(make_cfg(allowed=[]), fake)
        st, body = self.post()
        self.assertEqual(st, 200, body)
        self.assertEqual([c[0] for c in calls], ["src_a", "src_b"])
        self.assertTrue(all(c[1] for c in calls), "手动同步必须在 _SYNC_LOCK 内执行")

    def test_allowed_sources_filter(self):
        calls = []

        def fake(store, cfg, sid, now=None):
            calls.append(sid)
            return {"ok": True, "source": sid}

        self.start(make_cfg(allowed=["src_a"]), fake)
        st, body = self.post()
        self.assertEqual(st, 200, body)
        self.assertEqual(calls, ["src_a"], "未白名单的 src_b 不得同步")

    def test_explicit_source_outside_allowlist_rejected(self):
        self.start(make_cfg(allowed=["src_a"]), mock.Mock(return_value={"ok": True}))
        st, body = self.post({"sources": ["src_b"]})
        self.assertEqual(st, 502)
        self.assertIn("SOURCE_NOT_ALLOWED", body)

    def test_unknown_and_disabled_sources_reported(self):
        self.start(make_cfg(allowed=[]),
                   mock.Mock(return_value={"ok": True, "source": "src_a"}))
        st, body = self.post({"sources": ["src_a", "nope", "src_off"]})
        self.assertEqual(st, 502)
        payload = json.loads(body)
        errors = {r.get("source"): r.get("error") for r in payload["results"]}
        self.assertEqual(errors["nope"], "UNKNOWN_SOURCE")
        self.assertEqual(errors["src_off"], "SOURCE_DISABLED")

    def test_sync_exception_isolated_and_reported(self):
        def fake(store, cfg, sid, now=None):
            raise RuntimeError("boom")
        self.start(make_cfg(allowed=[]), fake)
        st, body = self.post({"sources": ["src_a"]})
        self.assertEqual(st, 502)
        self.assertIn("INTERNAL", body)

    def test_malformed_body_is_400(self):
        self.start(make_cfg(), mock.Mock())
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/info/admin/sync" % self.port,
            data=b"not-json", method="POST")
        req.add_header("Authorization", "Bearer " + SYNC_TOKEN)
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 400)


class AdminSyncConfigTests(unittest.TestCase):
    def setUp(self):
        import json
        import tempfile
        self.tmp = tempfile.mkdtemp()
        self.raw = json.loads((HUB_DIR / "config.example.json").read_text(encoding="utf-8"))

    def _errors(self, raw):
        import info_hub
        try:
            info_hub.validate_config(raw, base_dir=self.tmp)
            return []
        except Exception as exc:  # noqa: BLE001
            return str(exc).split("；")

    def test_example_is_valid(self):
        self.assertEqual(self._errors(self.raw), [])

    def test_enabled_with_token_and_allowlist_is_valid(self):
        self.raw["admin_sync"] = {"enabled": True, "token_env": "HIS_INFO_SYNC_TOKEN",
                                  "allowed_sources": ["expo_sample"]}
        self.assertEqual(self._errors(self.raw), [])

    def test_enabled_requires_token_env(self):
        self.raw["admin_sync"] = {"enabled": True}
        self.assertTrue(any("token_env" in e for e in self._errors(self.raw)))

    def test_unknown_key_rejected(self):
        self.raw["admin_sync"] = {"enabled": False, "nope": 1}
        self.assertTrue(any("admin_sync" in e for e in self._errors(self.raw)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
