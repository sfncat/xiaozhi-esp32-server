import json
import os
import unittest
from pathlib import Path
from unittest import mock

import adapters
import kinds
import schema

HEALTH = {
    "ok": True, "name": "his-info-hub", "version": "1.0.0",
    "mode": "production", "server_time": "2026-12-17T09:00:00+08:00",
}
SOURCES = {
    "ok": True,
    "sources": [
        {"id": "expo_pilot", "kind": "exhibition", "sync_mode": "snapshot",
         "freshness": "ok", "last_success_at": "2026-12-17T09:00:00+08:00",
         "age_s": 0, "health_note": None, "counts": {"active": 2, "total": 3}},
        {"id": "engineering_news", "kind": "article", "sync_mode": "rolling_window",
         "freshness": "stale", "last_success_at": "2026-12-17T08:00:00+08:00",
         "age_s": 3600, "health_note": "quarantined 1 item(s)",
         "scope_note": "已采集范围", "counts": {"active": 2, "total": 2}},
    ],
}


def base_cfg():
    return {
        "console": {"title": "T", "allow_actions": [], "allow_write": False,
                    "secret_envs": ["HIS_INFO_CONSOLE_TOKEN"]},
        "groups": [{"id": "access", "name": "接入"}],
        "resources": [{
            "id": "info-hub", "name": "HIS InfoHub", "group": "access",
            "kind": "info_hub", "enabled": True,
            "spec": {"base_url": "http://unit-hub/", "token_env": "HIS_INFO_CONSOLE_TOKEN",
                     "timeout": 2},
        }],
    }


def _resp(url, **kw):
    if url.endswith("/health"):
        return {"ok": True, "status": 200, "latency_ms": 3,
                "body": json.dumps(HEALTH, ensure_ascii=False)}
    return {"ok": True, "status": 200, "latency_ms": 5,
            "body": json.dumps(SOURCES, ensure_ascii=False)}


class InfoHubKindTests(unittest.TestCase):
    def test_ok_and_warn_paths_use_bearer_and_hide_token(self):
        cfg = base_cfg()
        with mock.patch.dict(os.environ, {"HIS_INFO_CONSOLE_TOKEN": "super-secret-token"}), \
             mock.patch.object(adapters, "http_get", side_effect=_resp) as call:
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(call.call_count, 2)
        health_call, sources_call = call.call_args_list
        self.assertTrue(health_call.args[0].endswith("/health"))
        self.assertTrue(sources_call.args[0].endswith("/api/info/sources"))
        self.assertEqual(sources_call.kwargs["headers"]["Authorization"],
                         "Bearer super-secret-token")
        # stale 来源 → 整体 warn，但健康信息与表格完整
        self.assertEqual(view["state"], "warn")
        metrics = {m["label"]: m for m in view["metrics"]}
        self.assertEqual(metrics["版本"]["value"], "1.0.0")
        self.assertEqual(metrics["模式"]["value"], "production")
        self.assertEqual(metrics["来源数"]["value"], 2)
        self.assertEqual(metrics["正常来源"]["value"], 1)
        self.assertIn("stale=1", metrics["待关注"]["value"])
        table = [s for s in view["sections"] if s["type"] == "table"][0]
        self.assertEqual(table["columns"][0], "来源")
        self.assertEqual(table["rows"][0][0], "expo_pilot")
        self.assertIn("2/3", table["rows"][0])
        self.assertIn("quarantined", table["rows"][1][-1])
        self.assertNotIn("super-secret-token", json.dumps(view, ensure_ascii=False))

    def test_all_ok_is_ok(self):
        cfg = base_cfg()
        good = {"ok": True, "sources": [SOURCES["sources"][0]]}
        def fake(url, **kw):
            if url.endswith("/health"):
                return {"ok": True, "status": 200, "latency_ms": 2,
                        "body": json.dumps(HEALTH, ensure_ascii=False)}
            return {"ok": True, "status": 200, "latency_ms": 2,
                    "body": json.dumps(good, ensure_ascii=False)}
        with mock.patch.dict(os.environ, {"HIS_INFO_CONSOLE_TOKEN": "tok"}), \
             mock.patch.object(adapters, "http_get", side_effect=fake):
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["state"], "ok")
        self.assertIn("InfoHub 1.0.0（production）", view["detail"])

    def test_missing_token_is_muted_and_skips_sources(self):
        cfg = base_cfg()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HIS_INFO_CONSOLE_TOKEN", None)
            with mock.patch.object(adapters, "http_get", side_effect=_resp) as call:
                view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(call.call_count, 1)
        self.assertEqual(view["state"], "muted")
        self.assertIn("HIS_INFO_CONSOLE_TOKEN", view["detail"])
        metrics = {m["label"]: m for m in view["metrics"]}
        self.assertEqual(metrics["令牌"]["value"], "未配置")

    def test_health_failure_is_bad(self):
        cfg = base_cfg()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HIS_INFO_CONSOLE_TOKEN", None)
            with mock.patch.object(adapters, "http_get", return_value={
                    "ok": False, "status": 0, "latency_ms": 1, "body": "connection refused"}):
                view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["state"], "bad")
        self.assertIn("健康检查失败", view["detail"])

    def test_sources_auth_failure_is_warn_not_crash(self):
        cfg = base_cfg()
        def fake(url, **kw):
            if url.endswith("/health"):
                return {"ok": True, "status": 200, "latency_ms": 2,
                        "body": json.dumps(HEALTH, ensure_ascii=False)}
            return {"ok": False, "status": 401, "latency_ms": 2,
                    "body": "unauthorized super-secret"}
        with mock.patch.dict(os.environ, {"HIS_INFO_CONSOLE_TOKEN": "super-secret"}), \
             mock.patch.object(adapters, "http_get", side_effect=fake):
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["state"], "warn")
        self.assertIn("源列表", view["detail"])
        self.assertNotIn("super-secret", json.dumps(view, ensure_ascii=False))

    def test_example_config_validates_and_has_info_hub(self):
        cfg = schema.load(str(Path(__file__).resolve().parent.parent / "config.example.json"))
        errors = schema.validate(cfg)
        self.assertEqual(errors, [])
        self.assertIsNotNone(kinds.get("info_hub"))
        ids = {r["id"] for r in cfg["resources"]}
        self.assertIn("info-hub", ids)


if __name__ == "__main__":
    unittest.main()


class InfoHubItemsTests(unittest.TestCase):
    def _cfg(self):
        cfg = base_cfg()
        cfg["resources"][0]["id"] = "info-hub-items"
        cfg["resources"][0]["kind"] = "info_hub_items"
        cfg["resources"][0]["spec"] = {
            "base_url": "http://unit-hub", "token_env": "HIS_INFO_CONSOLE_TOKEN",
            "limit": 10, "status": "active",
        }
        return cfg

    def test_items_list_and_header(self):
        cfg = self._cfg()
        body = {"ok": True, "items": [
            {"source": "air_pilot", "kind": "air", "id": "bedroom",
             "title": "卧室空气", "summary": "CO2 543，PM2.5 8，等级 优",
             "status": "active", "updated_at": "2026-12-17T17:00:00+08:00",
             "attributes": {"co2": 543, "level": "优"}},
        ], "count": 1, "total": 1, "truncated": False}
        with mock.patch.dict(os.environ, {"HIS_INFO_CONSOLE_TOKEN": "super-secret"}), \
             mock.patch.object(adapters, "http_get", return_value={
                 "ok": True, "status": 200, "body": json.dumps(body, ensure_ascii=False),
                 "latency_ms": 3}) as call:
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        kwargs = call.call_args.kwargs
        self.assertIn("/api/info/query?", call.call_args.args[0])
        self.assertIn("limit=10", call.call_args.args[0])
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer super-secret")
        self.assertEqual(kwargs["max_text"], 120000)
        self.assertEqual(view["state"], "ok")
        metrics = {m["label"]: m["value"] for m in view["metrics"]}
        self.assertEqual(metrics["条目数"], 1)
        table = [s for s in view["sections"] if s["type"] == "table"][0]
        self.assertEqual(table["rows"][0][0], "air_pilot")
        self.assertIn("co2=543", table["rows"][0][6])
        self.assertNotIn("super-secret", json.dumps(view, ensure_ascii=False))

    def test_items_missing_token_muted_and_bad_json_warn(self):
        cfg = self._cfg()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HIS_INFO_CONSOLE_TOKEN", None)
            with mock.patch.object(adapters, "http_get") as call:
                view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["state"], "muted")
        call.assert_not_called()
        with mock.patch.dict(os.environ, {"HIS_INFO_CONSOLE_TOKEN": "tok"}), \
             mock.patch.object(adapters, "http_get", return_value={
                 "ok": True, "status": 200, "body": "not-json", "latency_ms": 1}):
            view2 = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view2["state"], "warn")
        self.assertIn("JSON", view2["detail"])

    def test_example_has_items_resource_and_validates(self):
        cfg = schema.load(str(Path(__file__).resolve().parent.parent / "config.example.json"))
        self.assertEqual(schema.validate(cfg), [])
        self.assertTrue(any(r.get("kind") == "info_hub_items" for r in cfg["resources"]))
        self.assertIsNotNone(kinds.get("info_hub_items"))


class InfoHubFactsTests(unittest.TestCase):
    def _cfg(self):
        cfg = base_cfg()
        cfg["resources"][0]["id"] = "info-hub-facts"
        cfg["resources"][0]["kind"] = "info_hub_facts"
        cfg["resources"][0]["spec"] = {
            "base_url": "http://unit-hub", "token_env": "HIS_INFO_CONSOLE_TOKEN",
            "limit": 20, "source": "netwatch",
        }
        return cfg

    def _facts_body(self):
        return {"ok": True, "facts": [
            {"id": "nw-1", "source": "netwatch", "type": "wan_redial_failed",
             "key": "netwatch:wan", "occurred_at": "2026-12-18T15:00:01+08:00",
             "ts": "2026-12-18T15:00:02+08:00",
             "payload": {"level": "P0", "title": "WAN 重拨后仍不通",
                         "node": "route50"}},
        ], "count": 1, "limit": 20, "truncated": False,
           "note": "since 为筛选条件（ts>=since），不是回放游标"}

    def test_facts_list_bearer_and_filters(self):
        cfg = self._cfg()
        with mock.patch.dict(os.environ, {"HIS_INFO_CONSOLE_TOKEN": "super-secret"}), \
             mock.patch.object(adapters, "http_get", return_value={
                 "ok": True, "status": 200, "latency_ms": 3,
                 "body": json.dumps(self._facts_body(), ensure_ascii=False)}) as call:
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        url = call.call_args.args[0]
        self.assertIn("/api/info/facts?", url)
        self.assertIn("limit=20", url)
        self.assertIn("source=netwatch", url)
        self.assertEqual(call.call_args.kwargs["headers"]["Authorization"],
                         "Bearer super-secret")
        self.assertEqual(view["state"], "ok")
        metrics = {m["label"]: m["value"] for m in view["metrics"]}
        self.assertEqual(metrics["事件数"], 1)
        self.assertEqual(metrics["筛选"], "netwatch")
        table = [s for s in view["sections"] if s["type"] == "table"][0]
        self.assertEqual(table["rows"][0][3], "wan_redial_failed")
        self.assertEqual(table["rows"][0][4], "P0")
        self.assertNotIn("super-secret", json.dumps(view, ensure_ascii=False))

    def test_facts_missing_token_muted_bad_json_warn(self):
        cfg = self._cfg()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HIS_INFO_CONSOLE_TOKEN", None)
            with mock.patch.object(adapters, "http_get") as call:
                view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["state"], "muted")
        call.assert_not_called()
        with mock.patch.dict(os.environ, {"HIS_INFO_CONSOLE_TOKEN": "tok"}), \
             mock.patch.object(adapters, "http_get", return_value={
                 "ok": True, "status": 200, "body": "not-json", "latency_ms": 1}):
            view2 = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view2["state"], "warn")
        self.assertIn("JSON", view2["detail"])

    def test_example_has_facts_resource_and_validates(self):
        cfg = schema.load(str(Path(__file__).resolve().parent.parent / "config.example.json"))
        self.assertEqual(schema.validate(cfg), [])
        self.assertTrue(any(r.get("kind") == "info_hub_facts" for r in cfg["resources"]))
        self.assertIsNotNone(kinds.get("info_hub_facts"))


class InfoHubAdminTests(unittest.TestCase):
    def _cfg(self, spec=None, token="super-secret-sync-token"):
        resource = {"id": "info-hub-sync", "name": "InfoHub 同步", "group": "access",
                    "kind": "info_hub_admin", "spec": spec or {
                        "base_url": "http://unit-hub", "token_env": "HIS_INFO_SYNC_TOKEN",
                        "sources": ["air_pilot"]}}
        if token is None:
            return {"console": {"title": "T", "allow_actions": ["sync"], "allow_write": False},
                    "groups": [{"id": "access", "name": "接入"}], "resources": [resource]}
        return {"console": {"title": "T", "allow_actions": ["sync"], "allow_write": False,
                           "secret_envs": ["HIS_INFO_SYNC_TOKEN"]},
                "groups": [{"id": "access", "name": "接入"}], "resources": [resource]}

    def test_missing_token_is_muted(self):
        cfg = self._cfg()
        os.environ.pop("HIS_INFO_SYNC_TOKEN", None)
        view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["state"], "muted")
        self.assertIn("HIS_INFO_SYNC_TOKEN", view["detail"])

    def test_action_posts_scoped_sources_and_hides_token(self):
        cfg = self._cfg()
        with mock.patch.dict(os.environ, {"HIS_INFO_SYNC_TOKEN": "super-secret-sync-token"}), \
             mock.patch.object(adapters, "http_post",
                               return_value={"ok": True, "status": 200,
                                             "body": '{"ok":true,"results":[]}',
                                             "latency_ms": 5}) as call:
            result = kinds.get("info_hub_admin").action(cfg["resources"][0], "sync", {"cfg": cfg})
        self.assertTrue(result["ok"])
        args, kwargs = call.call_args
        self.assertTrue(args[0].endswith("/api/info/admin/sync"))
        self.assertEqual(kwargs["payload"], {"sources": ["air_pilot"]})
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer super-secret-sync-token")
        self.assertNotIn("super-secret-sync-token", json.dumps(result, ensure_ascii=False))

    def test_action_without_token_fails(self):
        cfg = self._cfg()
        os.environ.pop("HIS_INFO_SYNC_TOKEN", None)
        result = kinds.get("info_hub_admin").action(cfg["resources"][0], "sync", {"cfg": cfg})
        self.assertFalse(result["ok"])

    def test_write_action_not_exposed_without_allow_write(self):
        """allow_write=false 时该动作不得出现在白名单（默认拒绝）。"""
        cfg = self._cfg()
        cfg["resources"][0]["actions"] = ["sync"]
        ids = [a["id"] for a in schema.allowed_actions(cfg, cfg["resources"][0])]
        self.assertEqual(ids, [])

    def test_example_has_sync_resource_and_validates(self):
        cfg = schema.load(str(Path(__file__).resolve().parent.parent / "config.example.json"))
        self.assertEqual(schema.validate(cfg), [])
        self.assertIsNotNone(kinds.get("info_hub_admin"))
        self.assertTrue(any(r.get("kind") == "info_hub_admin" for r in cfg["resources"]))
