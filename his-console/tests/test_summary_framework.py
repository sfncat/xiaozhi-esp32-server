"""A2 只读摘要框架 + API 响应约束（评审 P0-6）离线用例。

覆盖：data 默认不外露 / data_fields 白名单投影 / section 行数与文本上限 /
整体响应字节上限 / audit_log 摘要（不返回原文）/ 新鲜度指标 / 总览聚合。
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import adapters
import kinds
import schema


def _cfg(resources, console=None):
    merged = {"title": "T", "allow_actions": ["probe", "preview", "dry-run"],
              "allow_write": False}
    merged.update(console or {})
    return {"console": merged,
            "groups": [{"id": "g1", "name": "G1"}],
            "resources": resources}


def _json_file(tmp, name, payload):
    path = Path(tmp) / name
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return str(path)


class DataProjectionTests(unittest.TestCase):
    def test_view_payload_strips_raw_data_by_default(self):
        """json_file 的整份原文不得出现在 /api/view 响应里（P0-6）。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = _json_file(tmp, "snapshot.json", {"token": "SUPER-SECRET-VALUE", "nested": {"x": 1}})
            cfg = _cfg([{"id": "f", "name": "F", "group": "g1", "kind": "json_file",
                         "spec": {"path": path}}])
            payload = schema.view_payload(cfg, {"cfg": cfg})
        text = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("SUPER-SECRET-VALUE", text)
        self.assertEqual(payload["resources"][0]["data"], {})

    def test_data_fields_whitelist_projection(self):
        """声明 data_fields 才放行对应字段，且只放行声明的。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = _json_file(tmp, "snapshot.json", {"token": "SECRET", "nested": {"x": 1, "y": 2}})
            cfg = _cfg([{"id": "f", "name": "F", "group": "g1", "kind": "json_file",
                         "spec": {"path": path}, "data_fields": ["nested.x"]}])
            self.assertEqual(schema.validate(cfg), [], "data_fields 应是合法资源字段")
            payload = schema.view_payload(cfg, {"cfg": cfg})
        data = payload["resources"][0]["data"]
        self.assertEqual(data, {"nested.x": 1})
        self.assertNotIn("SECRET", json.dumps(payload, ensure_ascii=False))

    def test_build_view_keeps_data_for_field_extraction(self):
        """内部 build_view 仍保留 data，供 fields 路径取词（出参才裁剪）。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = _json_file(tmp, "snapshot.json", {"status": "ok"})
            cfg = _cfg([{"id": "f", "name": "F", "group": "g1", "kind": "json_file",
                         "spec": {"path": path},
                         "fields": [{"label": "状态", "path": "data.status"}]}])
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["data"]["status"], "ok")
        self.assertEqual(view["metrics"][0]["value"], "ok")


class ResponseCapTests(unittest.TestCase):
    def test_section_row_cap_marks_truncated(self):
        view = {"sections": [{"type": "table", "columns": ["a"], "rows": [[i] for i in range(300)]}]}
        schema.cap_view(view, {"max_section_rows": 50, "max_section_text": 100})
        self.assertEqual(len(view["sections"][0]["rows"]), 50)
        self.assertTrue(view["truncated"])

    def test_section_text_cap(self):
        view = {"sections": [{"type": "log", "text": "x" * 500}]}
        schema.cap_view(view, {"max_section_rows": 50, "max_section_text": 100})
        self.assertLessEqual(len(view["sections"][0]["text"]), 115)
        self.assertTrue(view["truncated"])

    def test_max_view_bytes_drops_sections_then_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _json_file(tmp, "snapshot.json", {"blob": "y" * 5000})
            cfg = _cfg([{"id": "f", "name": "F", "group": "g1", "kind": "json_file",
                         "spec": {"path": path}}],
                       {"max_view_bytes": 300})
            payload = schema.view_payload(cfg, {"cfg": cfg})
        self.assertTrue(payload.get("truncated"))
        # 5000 字节的 data 默认已被清掉；超预算后 sections 也为空。
        self.assertEqual(payload["resources"][0]["sections"], [])
        self.assertLessEqual(len(json.dumps(payload, ensure_ascii=False).encode()), 4000)


class AuditLogKindTests(unittest.TestCase):
    def test_summary_without_raw_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = Path(tmp) / "audit.log"
            audit.write_text("\n".join([
                json.dumps({"ts": "2026-12-18T10:00:00", "action": "poll",
                            "result": "ok", "ok": True}, ensure_ascii=False),
                json.dumps({"ts": "2026-12-18T10:01:00", "action": "poll",
                            "result": "fail", "ok": False}, ensure_ascii=False),
                "裸文本一行，不是 JSON",
            ]), encoding="utf-8")
            cfg = _cfg([{"id": "a", "name": "A", "group": "g1", "kind": "audit_log",
                         "spec": {"paths": [str(audit)], "lines": 50}}])
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        metrics = {m["label"]: m["value"] for m in view["metrics"]}
        self.assertEqual(metrics["条目数"], 3)
        self.assertEqual(metrics["失败数"], 1)
        self.assertEqual(metrics["最近动作"], "poll")
        self.assertEqual(view["state"], "warn")
        # 行文本（含裸文本）不得整行回传；只出现提取出的动作名。
        self.assertNotIn("裸文本一行", json.dumps(view, ensure_ascii=False))

    def test_missing_files_is_muted(self):
        cfg = _cfg([{"id": "a", "name": "A", "group": "g1", "kind": "audit_log",
                     "spec": {"paths": ["/tmp/definitely-missing-audit.log"]}}])
        view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["state"], "muted")

    def test_redacts_known_secret_in_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = Path(tmp) / "audit.log"
            audit.write_text("token=SUPER-SECRET-VALUE action=oops\n", encoding="utf-8")
            cfg = _cfg([{"id": "a", "name": "A", "group": "g1", "kind": "audit_log",
                         "spec": {"paths": [str(audit)]}}],
                       {"secret_envs": ["HIS_TEST_SECRET"]})
            with mock.patch.dict(os.environ, {"HIS_TEST_SECRET": "SUPER-SECRET-VALUE"}):
                view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertNotIn("SUPER-SECRET-VALUE", json.dumps(view, ensure_ascii=False))


class FreshnessTests(unittest.TestCase):
    def test_freshness_from_data_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _json_file(tmp, "snapshot.json", {"age_s": 7200})
            cfg = _cfg([{"id": "f", "name": "F", "group": "g1", "kind": "json_file",
                         "spec": {"path": path, "freshness_path": "data.age_s"}}])
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        metric = [m for m in view["metrics"] if m["label"] == "新鲜度"][0]
        self.assertEqual(metric["value"], "2h")
        self.assertEqual(metric["tone"], "warn")
        self.assertEqual(view["freshness_age_s"], 7200)

    def test_freshness_from_mtime_and_stale_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _json_file(tmp, "snapshot.json", {"v": 1})
            old = time.time() - 200000
            os.utime(path, (old, old))
            cfg = _cfg([{"id": "f", "name": "F", "group": "g1", "kind": "json_file",
                         "spec": {"path": path, "freshness_source": "mtime"}}],
                       {"stale_after_s": 86400})
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
            payload = schema.view_payload(cfg, {"cfg": cfg})
        self.assertEqual(view["freshness_age_s"] > 86400, True)
        self.assertEqual(payload["summary"]["stale"], 1)
        self.assertEqual(payload["summary"]["max_age_s"], view["freshness_age_s"])


class SummaryAggregationTests(unittest.TestCase):
    def test_config_errors_counted(self):
        cfg = _cfg([{"id": "bad", "name": "Bad", "group": "nope", "kind": "tcp_port",
                     "spec": {}}])
        payload = schema.view_payload(cfg, {"cfg": cfg})
        self.assertGreaterEqual(payload["summary"]["config_errors"], 1)

    def test_muted_counted(self):
        cfg = _cfg([{"id": "m", "name": "M", "group": "g1", "kind": "mcp_settings",
                     "spec": {"path": "/tmp/definitely-missing-mcp.json"}}])
        payload = schema.view_payload(cfg, {"cfg": cfg})
        self.assertEqual(payload["summary"]["muted"], 1)

    def test_example_config_validates_and_has_audit_summary(self):
        cfg = schema.load(str(Path(__file__).resolve().parent.parent / "config.example.json"))
        self.assertEqual(schema.validate(cfg), [])
        self.assertIsNotNone(kinds.get("audit_log"))
        ids = {r["id"] for r in cfg["resources"]}
        self.assertIn("audit-summary", ids)


if __name__ == "__main__":
    unittest.main()
