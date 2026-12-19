"""D2 告警出口：全部飞书；高级别加送 HB（走唯一通知出口）。"""
import json
import os
import sys
import types
import unittest
from unittest import mock

import alerts


class _Resp:
    status = 200

    def __init__(self, body=b'{"code":0}'):
        self._body = body

    def read(self, n=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FeishuTests(unittest.TestCase):
    def test_missing_url_is_error(self):
        res = alerts.send_feishu("hi", {"console": {}})
        self.assertFalse(res["ok"])

    def test_posts_keyword_and_text(self):
        seen = {}

        def fake_urlopen(req, timeout=0):
            seen["url"] = req.full_url
            seen["body"] = req.data
            return _Resp()

        cfg = {"console": {"alert_feishu_url_env": "T_URL"}}
        with mock.patch.dict(os.environ, {"T_URL": "https://hook.example/x"}), \
             mock.patch.object(alerts.urllib.request, "urlopen", fake_urlopen):
            res = alerts.send_feishu("出事了", cfg)
        self.assertTrue(res["ok"])
        body = seen["body"].decode("utf-8")
        self.assertIn("homeinfoserver", body, "默认关键词")
        self.assertIn("出事了", body)


class HbTests(unittest.TestCase):
    def _install_fake_gateway(self):
        pkg = types.ModuleType("feishu_gateway")
        pkg.__path__ = []
        mod = types.ModuleType("feishu_gateway.notifier")
        calls = {}

        def deliver(notice, notice_cfg, gate_cfg):
            calls["notice"] = notice
            return {"ok": True, "channel": "http", "via": "local"}

        mod.deliver_or_publish = deliver
        sys.modules["feishu_gateway"] = pkg
        sys.modules["feishu_gateway.notifier"] = mod
        self.addCleanup(lambda: sys.modules.pop("feishu_gateway", None))
        self.addCleanup(lambda: sys.modules.pop("feishu_gateway.notifier", None))
        return calls

    def test_send_hb_uses_notice_config(self):
        import tempfile
        from pathlib import Path
        calls = self._install_fake_gateway()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gateway-config.json"
            path.write_text(json.dumps({"notice": {"channel": "http"},
                                        "delivery_gate": {"enabled": False}}), encoding="utf-8")
            cfg = {"console": {"alert_feishu_gateway_dir": "/nonexistent",
                               "alert_notice_config": str(path)}}
            res = alerts.send_hb(alerts.build_hb_notice("high", "服务没恢复"), cfg)
        self.assertTrue(res["ok"])
        self.assertEqual(calls["notice"]["source"], "HISC 管理台")
        self.assertEqual(calls["notice"]["level"], "red")

    def test_send_hb_unconfigured(self):
        res = alerts.send_hb({}, {"console": {}})
        self.assertFalse(res["ok"])


class AlertRoutingTests(unittest.TestCase):
    def test_high_goes_to_hb_low_does_not(self):
        cfg = {"console": {"alert_hb_level": "high"}}
        with mock.patch.object(alerts, "send_feishu", return_value={"ok": True}) as f, \
             mock.patch.object(alerts, "send_hb", return_value={"ok": True}) as h:
            alerts.alert("high", "A", cfg)
            alerts.alert("low", "B", cfg)
        self.assertEqual(f.call_count, 2, "全部送飞书")
        self.assertEqual(h.call_count, 1, "只有高级别送 HB")


if __name__ == "__main__":
    unittest.main()
