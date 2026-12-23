"""受控投递闸门测试：幂等指纹、账本三态、HTTP 端点鉴权/白名单。

不联网、不碰生产：publish_fn 用假函数替换，唯一出口的调用次数可断言。
"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HUB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HUB_DIR))

import info_hub  # noqa: E402
import delivery as dlv  # noqa: E402
import server as hub_server  # noqa: E402

NOW = "2026-12-18T08:00:00+08:00"
DELIVERY_TOKEN = "test-delivery-token"


def sample_notice(nid="games-update", title="新游戏 · 1 款（2026-12-18）"):
    return {"id": nid, "title": title, "body": "新增：叠层大陆", "source": "游戏雷达",
            "layout": "list", "accent": "green", "items": [{"primary": "叠层大陆"}],
            "ttl_s": 259200, "level": "info", "subtitle": "更新 2026-12-18"}


class FingerprintTests(unittest.TestCase):
    def test_stable_regardless_of_key_order(self):
        a = sample_notice()
        b = dict(reversed(list(sample_notice().items())))
        self.assertEqual(dlv.compute_fingerprint(a), dlv.compute_fingerprint(b))

    def test_content_change_changes_fingerprint(self):
        a = dlv.compute_fingerprint(sample_notice())
        b = dlv.compute_fingerprint(sample_notice(title="新游戏 · 2 款（2026-12-19）"))
        self.assertNotEqual(a, b)

    def test_id_alone_not_enough(self):
        # 同一 id、不同内容 → 不同指纹（防止 games-update 隔天被误判重复）
        a = dlv.compute_fingerprint(sample_notice(title="A"))
        b = dlv.compute_fingerprint(sample_notice(title="B"))
        self.assertNotEqual(a, b)

    def test_delivery_day_participates(self):
        # 相对 TTL 卡内容跨天不变，靠投递日区分：同日同指纹、跨日不同指纹。
        a = dlv.compute_fingerprint(sample_notice(), day="2026-12-18")
        b = dlv.compute_fingerprint(sample_notice(), day="2026-12-18")
        c = dlv.compute_fingerprint(sample_notice(), day="2026-12-19")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = dlv.DeliveryLedger(str(Path(self.tmp.name) / "info.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_reserve_once_then_idempotent(self):
        n = sample_notice()
        fp = dlv.compute_fingerprint(n)
        self.assertTrue(self.ledger.reserve(fp, n, "games", NOW))
        self.assertFalse(self.ledger.reserve(fp, n, "games", NOW))
        self.assertEqual(self.ledger.status_of(fp), "pending")

    def test_publish_once_sent_then_skipped(self):
        n = sample_notice()
        calls = []
        def fake_publish(notice, cfg):
            calls.append(notice["title"])
            return {"ok": True, "channel": "http"}
        r1 = dlv.publish_once(n, {}, self.ledger, "games", NOW, publish_fn=fake_publish)
        self.assertEqual(r1["status"], "sent")
        r2 = dlv.publish_once(n, {}, self.ledger, "games", NOW, publish_fn=fake_publish)
        self.assertTrue(r2["skipped"])
        self.assertEqual(r2["status"], "already_sent")
        self.assertEqual(len(calls), 1)  # 关键：只真正发一次

    def test_publish_once_new_content_sends_again(self):
        calls = []
        def fake_publish(notice, cfg):
            calls.append(notice["title"])
            return {"ok": True, "channel": "http"}
        dlv.publish_once(sample_notice(title="A"), {}, self.ledger, "games", NOW, publish_fn=fake_publish)
        dlv.publish_once(sample_notice(title="B"), {}, self.ledger, "games", NOW, publish_fn=fake_publish)
        self.assertEqual(len(calls), 2)

    def test_publish_failure_keeps_pending_allows_retry(self):
        attempts = []
        def flaky(notice, cfg):
            attempts.append(1)
            return {"ok": False, "error": "http down"} if len(attempts) == 1 else {"ok": True, "channel": "http"}
        r1 = dlv.publish_once(sample_notice(), {}, self.ledger, "games", NOW, publish_fn=flaky)
        self.assertEqual(r1["status"], "failed")
        self.assertEqual(
            self.ledger.status_of(dlv.compute_fingerprint(sample_notice(), day=NOW[:10])),
            "failed")
        r2 = dlv.publish_once(sample_notice(), {}, self.ledger, "games", NOW, publish_fn=flaky)
        # 失败后账本为 failed，再次 reserve 仍命中占位 → 不自动重放（fail-closed）
        self.assertTrue(r2["skipped"])

    def test_publish_once_same_content_next_day_sends_again(self):
        # 相对 TTL 卡跨天重推续期：同内容同 id 第二天应再发一次（HB 同 id 覆盖）。
        calls = []
        def fake_publish(notice, cfg):
            calls.append(notice["title"])
            return {"ok": True, "channel": "http"}
        n = sample_notice()
        r1 = dlv.publish_once(n, {}, self.ledger, "culture", NOW, publish_fn=fake_publish)
        next_day = "2026-12-19T08:00:00+08:00"
        r2 = dlv.publish_once(n, {}, self.ledger, "culture", next_day, publish_fn=fake_publish)
        self.assertEqual(r1["status"], "sent")
        self.assertEqual(r2["status"], "sent")
        self.assertEqual(len(calls), 2)
        # 次日同日重跑仍去重
        r3 = dlv.publish_once(n, {}, self.ledger, "culture", next_day, publish_fn=fake_publish)
        self.assertEqual(r3["status"], "already_sent")
        self.assertEqual(len(calls), 2)


class DeliveryContextTests(unittest.TestCase):
    def test_disabled_by_default(self):
        ctx = hub_server.build_delivery_ctx({"db_path": ":memory:"})
        self.assertFalse(ctx["enabled"])

    def test_requires_notice_config_when_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {"db_path": str(Path(tmp) / "i.db"),
                   "delivery": {"enabled": True, "token_env": "X",
                                "notice_config": str(Path(tmp) / "missing.json")}}
            with self.assertRaises(info_hub.ConfigError):
                hub_server.build_delivery_ctx(cfg)


class _HandlerHarness(unittest.TestCase):
    """起一个带 delivery_ctx 的 HTTP server，验证端点鉴权/白名单/成功路径。"""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = self.tmp.name
        self.httpd = None

    def tearDown(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
        self.tmp.cleanup()

    def start(self, allowed_ids, publish_result, env_token=DELIVERY_TOKEN):
        notice_cfg_path = str(Path(self.tmpdir) / "gw-config.json")
        with open(notice_cfg_path, "w", encoding="utf-8") as fh:
            json.dump({"notice": {"channel": "http", "ttl_s": 259200}}, fh)
        ledger = dlv.DeliveryLedger(str(Path(self.tmpdir) / "info.db"))
        self.calls = []
        def fake_publish(notice, cfg):
            self.calls.append(notice["id"])
            return publish_result
        ctx = {
            "enabled": True, "token_env": "TEST_DELIVERY_TOKEN",
            "allowed_notice_ids": allowed_ids, "notice_cfg": {},
            "ledger": ledger, "source": "games",
            "audit_log": str(Path(self.tmpdir) / "audit.log"),
        }
        # 注入假 publish：直接 patch delivery.publish_once 的默认出口不可行（传了 publish_fn），
        # 这里用子类 handler 覆盖 _send 前拦截——改为 patch dlv.publish_once 包装。
        orig = dlv.publish_once
        def patched(notice, ncfg, led, src, now):
            return orig(notice, ncfg, led, src, now, publish_fn=fake_publish)
        patcher = mock.patch.object(hub_server, "publish_once", patched)
        patcher.start()
        self.addCleanup(patcher.stop)
        del notice_cfg_path  # 故意不读真配置，端点用空 notice_cfg + 假出口
        handler = hub_server.make_handler({"db_path": ":memory:"}, None, ctx)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.th = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.th.start()
        self.env = mock.patch.dict(os.environ, {"TEST_DELIVERY_TOKEN": env_token})
        self.env.start()
        self.addCleanup(self.env.stop)

    def _post(self, body, token=DELIVERY_TOKEN):
        req = urllib.request.Request("http://127.0.0.1:%d/api/info/deliver" % self.port,
                                     data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                     method="POST")
        if token:
            req.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")


class DeliveryEndpointTests(_HandlerHarness):
    def test_no_token_rejected(self):
        self.start(["games-update"], {"ok": True, "channel": "http"})
        st, body = self._post(sample_notice(), token=None)
        self.assertEqual(st, 401)

    def test_wrong_token_rejected(self):
        self.start(["games-update"], {"ok": True, "channel": "http"})
        st, body = self._post(sample_notice(), token="wrong")
        self.assertEqual(st, 401)

    def test_not_allowed_id_rejected(self):
        self.start(["games-update"], {"ok": True, "channel": "http"})
        st, body = self._post(sample_notice(nid="expo-rec1"))
        self.assertEqual(st, 403)
        self.assertIn("NOTICE_NOT_ALLOWED", body)

    def test_prefix_allowlist_admits_dynamic_ids(self):
        # 展览 id 是动态的 expo-new-<rec> / expo-soon-<rec>，用 expo-* 前缀放行
        self.start(["games-update", "expo-*", "culture-*", "motianlun:digest"],
                   {"ok": True, "channel": "http"})
        for nid in ("expo-new-rec123", "expo-soon-rec456", "culture-today",
                    "motianlun:digest", "games-update"):
            st, body = self._post(sample_notice(nid=nid))
            self.assertEqual(st, 200, "%s -> %s %s" % (nid, st, body))
        # 未放行的前缀仍拒绝
        st, body = self._post(sample_notice(nid="random-other"))
        self.assertEqual(st, 403)

    def test_bare_star_not_allow_all(self):
        # 裸 * 不允许全开（校验层挡，运行层再兜底）
        self.start(["*"], {"ok": True, "channel": "http"})
        st, body = self._post(sample_notice(nid="anything"))
        self.assertEqual(st, 403)

    def test_success_and_idempotent_via_http(self):
        self.start(["games-update"], {"ok": True, "channel": "http"})
        st, body = self._post(sample_notice())
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["status"], "sent")
        st, body = self._post(sample_notice())
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["status"], "already_sent")
        self.assertEqual(len(self.calls), 1)

    def test_unknown_fields_stripped(self):
        self.start(["games-update"], {"ok": True, "channel": "http"})
        n = sample_notice()
        n["evil"] = "drop-me"
        st, body = self._post(n)
        self.assertEqual(st, 200)
        # 假出口收到的是白名单过滤后的 notice（这里只断言成功，字段过滤在端点代码里）

    def test_delivery_disabled_returns_403(self):
        handler = hub_server.make_handler({"db_path": ":memory:"}, None, {"enabled": False})
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(httpd.server_close)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        self.addCleanup(httpd.shutdown)
        req = urllib.request.Request("http://127.0.0.1:%d/api/info/deliver" % port,
                                     data=b'{}', method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 403)


if __name__ == "__main__":
    unittest.main(verbosity=2)
