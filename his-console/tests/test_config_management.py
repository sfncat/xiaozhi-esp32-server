"""C2 受管配置：版本 / 发布（备份→写→校验→失败恢复）/ 回滚 / 参数绑定。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import adapters
import kinds
import schema


def _cfg(tmp, check_ok=True, allow_write=False, path=None):
    path = path or str(Path(tmp) / "component-config.json")
    Path(path).write_text(json.dumps({"ttl_s": 15.0, "timeout_s": 3.0, "other": "keep"},
                                     ensure_ascii=False), encoding="utf-8")
    resource = {
        "id": "cfg", "name": "受管配置", "group": "g1", "kind": "config_management",
        "spec": {
            "path": path,
            "fields": [{"key": "ttl_s", "label": "TTL"}, {"key": "timeout_s", "label": "超时"}],
            "check_command": ["python3", "-c", "import sys;sys.exit(0 if %s else 1)" % (
                "1" if check_ok else "0")],
            "backup_keep": 5,
        },
        "actions": ["status", "publish", "rollback"],
    }
    return {"console": {"title": "T", "allow_actions": ["status", "publish", "rollback"],
                        "allow_write": allow_write},
            "groups": [{"id": "g1", "name": "G1"}], "resources": [resource]}


class ConfigManagementTests(unittest.TestCase):
    def test_status_shows_version_and_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(tmp)
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
            labels = {m["label"]: m["value"] for m in view["metrics"]}
            self.assertEqual(labels["字段"], '{"ttl_s": 15.0, "timeout_s": 3.0}')
            self.assertEqual(view["state"], "ok")

    def test_publish_merges_and_backs_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "component-config.json")
            cfg = _cfg(tmp, path=path)
            result = kinds.get("config_management").action(
                cfg["resources"][0], "publish", {"cfg": cfg, "params": {"ttl_s": 30.0}})
            self.assertTrue(result["ok"])
            self.assertTrue(result["changed"])
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertEqual(data["ttl_s"], 30.0)
            self.assertEqual(data["other"], "keep", "未给出的字段必须保留")
            backups = list(Path(tmp).glob("hisc-config-backups/*.bak"))
            self.assertEqual(len(backups), 1, "必须留一份旧版本备份")

    def test_publish_same_value_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(tmp)
            result = kinds.get("config_management").action(
                cfg["resources"][0], "publish", {"cfg": cfg, "params": {"ttl_s": 15.0}})
            self.assertTrue(result["ok"])
            self.assertFalse(result["changed"])

    def test_publish_check_failure_restores_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "component-config.json")
            cfg = _cfg(tmp, check_ok=False, path=path)
            result = kinds.get("config_management").action(
                cfg["resources"][0], "publish", {"cfg": cfg, "params": {"ttl_s": 30.0}})
            self.assertFalse(result["ok"])
            self.assertTrue(result["restored"])
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertEqual(data["ttl_s"], 15.0, "校验失败必须恢复旧版本")

    def test_publish_restarts_and_health_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "component-config.json")
            cfg = _cfg(tmp, path=path)
            cfg["resources"][0]["spec"]["restart_unit"] = "x.service"
            cfg["resources"][0]["spec"]["health_url"] = "http://127.0.0.1:9/health"
            with mock.patch.object(kinds.get("config_management"), "_restart",
                                   return_value=(True, "active")) as rst, \
                 mock.patch.object(kinds.get("config_management"), "_healthy",
                                   return_value=(True, "")) as hl:
                result = kinds.get("config_management").action(
                    cfg["resources"][0], "publish", {"cfg": cfg, "params": {"ttl_s": 30.0}})
            self.assertTrue(result["ok"])
            rst.assert_called_once()
            hl.assert_called_once()

    def test_publish_health_failure_restores_and_restarts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "component-config.json")
            cfg = _cfg(tmp, path=path)
            cfg["resources"][0]["spec"]["restart_unit"] = "x.service"
            with mock.patch.object(kinds.get("config_management"), "_restart",
                                   return_value=(True, "active")) as rst, \
                 mock.patch.object(kinds.get("config_management"), "_healthy",
                                   return_value=(False, "503")):
                result = kinds.get("config_management").action(
                    cfg["resources"][0], "publish", {"cfg": cfg, "params": {"ttl_s": 30.0}})
            self.assertFalse(result["ok"])
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertEqual(data["ttl_s"], 15.0, "健康未恢复必须回到旧版本")
            self.assertGreaterEqual(rst.call_count, 2, "恢复后应再重启一次")

    def test_rollback_restores_latest_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "component-config.json")
            cfg = _cfg(tmp, path=path)
            kind = kinds.get("config_management")
            kind.action(cfg["resources"][0], "publish", {"cfg": cfg, "params": {"ttl_s": 30.0}})
            result = kind.action(cfg["resources"][0], "rollback", {"cfg": cfg})
            self.assertTrue(result["ok"])
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertEqual(data["ttl_s"], 15.0)

    def test_write_actions_not_exposed_without_allow_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(tmp)
            ids = [a["id"] for a in schema.allowed_actions(cfg, cfg["resources"][0])]
            self.assertEqual(ids, ["status"], "allow_write=false 时只剩只读 status")

    def test_action_marked_needs_params(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(tmp)
            meta = {a["id"]: a for a in schema.allowed_actions(cfg, cfg["resources"][0])}
            self.assertFalse(meta["status"]["params"])

    def test_example_has_pilot_and_validates(self):
        cfg = schema.load(str(Path(__file__).resolve().parent.parent / "config.example.json"))
        self.assertEqual(schema.validate(cfg), [])
        self.assertIsNotNone(kinds.get("config_management"))
        self.assertTrue(any(r.get("kind") == "config_management" for r in cfg["resources"]))


class ConfirmationParamsBindingTests(unittest.TestCase):
    def test_changed_params_after_prepare_is_rejected(self):
        import operations
        store = operations.ConfirmationStore(ttl_s=60)
        token = store.issue("sess", "r", "publish", "摘要", "digest-A")
        reused, error = store.consume(token, "sess", "r", "publish", "digest-B")
        self.assertIsNone(reused)
        self.assertIn("参数", error)
        # 相同 digest 正常消费
        reused, error = store.consume(token, "sess", "r", "publish", "digest-A")
        self.assertIsNone(error)


if __name__ == "__main__":
    unittest.main()
