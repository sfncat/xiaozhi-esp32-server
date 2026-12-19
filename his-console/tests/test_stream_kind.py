import json
import os
import tempfile
import unittest

import schema

EVENTS = [
    {"seq": 1, "kind": "schedule", "op": "upsert", "record_id": "r1",
     "received_at": "2026-12-19T10:00:00+0800",
     "payload": {"title": "买牛奶", "date": "2026-12-19", "status": "待完成",
                 "item_kind": "todo", "list": "生活"}},
    {"seq": 2, "kind": "shopping", "op": "upsert", "record_id": "r2",
     "received_at": "2026-12-19T10:05:00+0800",
     "payload": {"name": "鸡蛋", "quantity": "1盒"}},
    {"seq": 3, "kind": "schedule", "op": "delete", "record_id": "r3",
     "deleted": True, "received_at": "2026-12-19T10:06:00+0800"},
]

AUDIT = [
    {"ts": "2026-12-19T10:01:00+0800", "actor": "motianlun", "action": "notice.publish",
     "detail": {"id": "expo-1", "channel": "http"}, "result": "ok"},
    {"ts": "2026-12-19T10:02:00+0800", "actor": "his-feishu", "action": "notice.publish",
     "detail": {"id": "expo-2", "channel": "http"}, "result": "fail",
     "reason": "timeout token=supersecrettoken"},
]

# 2026-12-19T10:02:00+08:00 的 epoch 秒（与 audit/outbox 同时段，避免跨年被字符串排序误判）
OUTBOX_TS = 1797645720
OUTBOX = [
    {"ts": OUTBOX_TS, "id": "expo-2",
     "payload": {"title": "演出", "token": "supersecrettoken"}, "error": "timeout"},
]


def _write(path, rows):
    with open(path, "w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _cfg(paths, **spec_over):
    spec = {
        "sources": [
            {"path": paths["events"], "direction": "receive",
             "label": "DailyStack", "parser": "ds_event"},
            {"path": paths["audit"], "direction": "send",
             "label": "通知出口", "target": "HB", "parser": "notice_audit"},
            {"path": paths["outbox"], "direction": "send",
             "label": "发送失败补发", "target": "HB", "parser": "outbox"},
        ],
    }
    spec.update(spec_over)
    return {
        "console": {"title": "T", "allow_actions": [], "allow_write": False,
                    "secret_envs": ["HB_NOTICE_TOKEN"],
                    "max_section_rows": 200, "max_section_text": 8000,
                    "max_view_bytes": 262144},
        "groups": [{"id": "stream", "name": "流水"}],
        "resources": [{
            "id": "his-stream", "name": "HIS 收发流水", "group": "stream",
            "kind": "stream_log", "enabled": True, "spec": spec,
        }],
    }


class StreamKindTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = {
            "events": os.path.join(self.tmp.name, "events.jsonl"),
            "audit": os.path.join(self.tmp.name, "notice-audit.log"),
            "outbox": os.path.join(self.tmp.name, "notice-outbox.jsonl"),
        }
        _write(self.paths["events"], EVENTS)
        _write(self.paths["audit"], AUDIT)
        _write(self.paths["outbox"], OUTBOX)

    def tearDown(self):
        self.tmp.cleanup()

    def _build(self, **spec_over):
        cfg = _cfg(self.paths, **spec_over)
        return schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})

    def test_timeline_shape_and_order(self):
        view = self._build()
        section = view["sections"][0]
        self.assertEqual(section["type"], "timeline")
        items = section["items"]
        # 6 条源记录，按时间倒序：delete(10:06) > shopping(10:05) > outbox(10:02) ...
        self.assertEqual(len(items), 6)
        self.assertEqual(items[0]["summary"], "删除 · r3")
        self.assertEqual(items[0]["direction"], "receive")
        self.assertEqual(items[0]["source"], "DailyStack")
        times = [item["time"] for item in items]
        self.assertEqual(times, sorted(times, reverse=True))

    def test_summaries_per_parser(self):
        view = self._build()
        items = view["sections"][0]["items"]
        ds_items = [i for i in items if i["source"] == "DailyStack"]
        self.assertEqual(ds_items[0]["summary"], "删除 · r3")  # 最近一条
        # 通知出口最近一条是 fail
        send_items = [i for i in items if i["source"] == "通知出口"]
        self.assertEqual(send_items[0]["summary"], "his-feishu → HB · 展览 · 失败（expo-2）")
        outbox_items = [i for i in items if i["source"] == "发送失败补发"]
        self.assertEqual(outbox_items[0]["summary"], "发送失败 → HB · expo-2")

    def test_detail_redacted(self):
        import unittest.mock as _mock
        with _mock.patch.dict(os.environ, {"HB_NOTICE_TOKEN": "supersecrettoken"}):
            view = self._build()
        details = "\n".join(item["detail"] for item in view["sections"][0]["items"])
        self.assertNotIn("supersecrettoken", details)
        self.assertIn("***", details)

    def test_detail_truncated(self):
        long_payload = {"seq": 9, "kind": "schedule", "op": "upsert",
                        "record_id": "r9", "received_at": "2026-12-19T11:00:00+0800",
                        "payload": {"title": "长" * 5000}}
        _write(self.paths["events"], [long_payload])
        view = self._build(detail_max_chars=100)
        detail = view["sections"][0]["items"][0]["detail"]
        self.assertLessEqual(len(detail), 100)

    def test_missing_source_is_warn(self):
        cfg = _cfg(self.paths)
        cfg["resources"][0]["spec"]["sources"].append(
            {"path": os.path.join(self.tmp.name, "nope.jsonl"),
             "direction": "receive", "label": "缺失源", "parser": "auto"})
        view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["state"], "ok")  # 部分缺失不判 bad
        labels = [m["label"] for m in view["metrics"]]
        self.assertIn("缺失源", labels)

    def test_all_missing_is_warn(self):
        cfg = _cfg(self.paths)
        for source in cfg["resources"][0]["spec"]["sources"]:
            source["path"] = os.path.join(self.tmp.name, "nope.jsonl")
        view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["state"], "warn")
        self.assertEqual(view["sections"][0]["items"], [])

    def test_auto_parser_detects_shapes(self):
        cfg = _cfg(self.paths)
        for source in cfg["resources"][0]["spec"]["sources"]:
            source["parser"] = "auto"
        view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(len(view["sections"][0]["items"]), 6)

    def test_bad_lines_skipped(self):
        with open(self.paths["audit"], "a", encoding="utf-8") as handle:
            handle.write("这不是 JSON\n")
            handle.write("\n")
        view = self._build()
        self.assertEqual(len(view["sections"][0]["items"]), 6)

    def test_max_entries_caps(self):
        view = self._build(max_entries=2)
        self.assertEqual(len(view["sections"][0]["items"]), 2)

    def test_same_batch_grouped(self):
        rows = [{"ts": "2026-12-19T08:10:0%d+0800" % i, "actor": "his-feishu",
                 "action": "notice.publish",
                 "detail": {"id": "expo-%d" % i, "channel": "http"},
                 "result": "ok"} for i in range(5)]
        _write(self.paths["audit"], rows)
        _write(self.paths["events"], [])
        _write(self.paths["outbox"], [])
        view = self._build()
        items = view["sections"][0]["items"]
        self.assertEqual(len(items), 1)
        self.assertIn("共 5 条", items[0]["summary"])
        self.assertEqual(items[0]["detail"].count("\n---\n"), 4)

    def test_distant_not_grouped(self):
        rows = [
            {"ts": "2026-12-19T08:10:00+0800", "actor": "his-feishu",
             "action": "notice.publish", "detail": {"id": "expo-1"}, "result": "ok"},
            {"ts": "2026-12-19T08:10:30+0800", "actor": "his-feishu",
             "action": "notice.publish", "detail": {"id": "expo-2"}, "result": "ok"},
        ]
        _write(self.paths["audit"], rows)
        _write(self.paths["events"], [])
        _write(self.paths["outbox"], [])
        view = self._build()
        self.assertEqual(len(view["sections"][0]["items"]), 2)

    def test_full_group_kind_accepted(self):
        # 「流水」用整页分组（kind=full）：schema 不限制 group.kind，校验应 0 问题。
        cfg = _cfg(self.paths)
        cfg["groups"][0]["kind"] = "full"
        self.assertEqual(schema.validate(cfg), [])

    def test_min_per_source_keeps_both_directions(self):
        # 接收源时间更近且量大，若不保底会把发送源整段挤掉。
        recv = [{"ts": "2026-12-19T12:{:02d}:00+0800".format(i),
                 "action": "recv", "n": i} for i in range(40)]
        send = [{"ts": "2026-12-19T11:{:02d}:00+0800".format(i),
                 "action": "send", "n": i} for i in range(40)]
        _write(self.paths["events"], recv)
        _write(self.paths["audit"], send)
        view = self._build(max_entries=20, min_per_source=10)
        items = view["sections"][0]["items"]
        self.assertEqual(len(items), 20)
        directions = [item["direction"] for item in items]
        self.assertGreaterEqual(directions.count("receive"), 10)
        self.assertGreaterEqual(directions.count("send"), 10)


if __name__ == "__main__":
    unittest.main()
