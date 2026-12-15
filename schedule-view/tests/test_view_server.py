"""schedule-view 离线用例：折叠口径、scope 过滤、鉴权、错误码。

不联网、不碰真实 token —— 用临时目录里造的 events.jsonl。
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import view_server as vs  # noqa: E402


def ev(seq, rid, kind="schedule", op="upsert", payload=None, deleted=False):
    e = {
        "seq": seq,
        "kind": kind,
        "op": op,
        "record_id": rid,
        "database_id": "db1",
        "rev": seq,
        "device_id": "dev1",
        "updated_at": "2026-12-14T00:00:00+00:00",
        "received_at": "2026-12-14T22:35:57+08:00",
        "deleted": deleted,
    }
    if payload is not None:
        e["payload"] = payload
    return e


def plan(date, title, status="待完成", kind="待办"):
    note = (kind == "记录" or status == "已记录")
    return {
        "date": date,
        "title": title,
        "list": "生活",
        "status": status,
        "item_kind": "note" if note else "todo",
        "done": (not note and status == "已完成"),
    }


class FoldTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "events.jsonl"

    def tearDown(self):
        self.dir.cleanup()

    def write(self, events):
        with self.path.open("w", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")

    def test_same_id_takes_max_seq(self):
        self.write([
            ev(1, "a", payload=plan("2026-12-14", "旧标题")),
            ev(5, "a", payload=plan("2026-12-14", "新标题")),
            ev(3, "b", payload=plan("2026-12-14", "另一个")),
        ])
        latest, stats = vs.fold_events(self.path)
        self.assertEqual(len(latest), 2)
        self.assertEqual(stats["total"], 3)
        items = vs.schedule_items(latest)
        titles = sorted(i["title"] for i in items)
        self.assertEqual(titles, ["另一个", "新标题"])

    def test_delete_removes_record(self):
        self.write([
            ev(1, "a", payload=plan("2026-12-14", "将被删")),
            ev(9, "a", op="delete", deleted=True),
        ])
        latest, _ = vs.fold_events(self.path)
        self.assertEqual(len(latest), 1)
        self.assertEqual(vs.schedule_items(latest), [])

    def test_delete_before_upsert_keeps_upsert(self):
        # seq 小的 delete 不应盖掉 seq 大的 upsert
        self.write([
            ev(1, "a", op="delete", deleted=True),
            ev(9, "a", payload=plan("2026-12-14", "后到的")),
        ])
        latest, _ = vs.fold_events(self.path)
        items = vs.schedule_items(latest)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "后到的")

    def test_malformed_lines_are_counted_not_fatal(self):
        self.path.write_text(
            json.dumps(ev(1, "a", payload=plan("2026-12-14", "好的"))) + "\n"
            + "{不是 json\n"
            + json.dumps({"seq": 2, "kind": "schedule"}) + "\n",  # 缺 record_id
            encoding="utf-8")
        latest, stats = vs.fold_events(self.path)
        self.assertEqual(stats["malformed"], 2)
        self.assertEqual(len(latest), 1)

    def test_missing_file_returns_empty(self):
        latest, stats = vs.fold_events(Path(self.dir.name) / "不存在.jsonl")
        self.assertEqual(latest, {})
        self.assertTrue(stats["missing"])


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "events.jsonl"
        today = vs.today_str()
        y, m, d = (int(x) for x in today.split("-"))
        import datetime as dt
        td = dt.date(y, m, d)
        self.today = today
        self.events = [
            ev(1, "today1", payload=plan(today, "今天的事")),
            ev(2, "done1", payload=plan(today, "今天做完的", status="已完成")),
            ev(3, "past", payload=plan(str(td - dt.timedelta(days=3)), "过去的事")),
            ev(4, "future", payload=plan(str(td + dt.timedelta(days=3)), "将来的事")),
            ev(5, "note1", payload=plan(today, "一条记录", kind="记录")),
        ]
        with self.path.open("w", encoding="utf-8") as f:
            for e in self.events:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        self.latest, _ = vs.fold_events(self.path)

    def tearDown(self):
        self.dir.cleanup()

    def test_scope_today(self):
        items = vs.schedule_items(self.latest, scope="today")
        self.assertEqual(sorted(i["title"] for i in items),
                         ["今天做完的", "今天的事"])

    def test_scope_today_exclude_done(self):
        items = vs.schedule_items(self.latest, scope="today", include_done=False)
        self.assertEqual([i["title"] for i in items], ["今天的事"])

    def test_scope_pending(self):
        items = vs.schedule_items(self.latest, scope="pending")
        titles = sorted(i["title"] for i in items)
        self.assertEqual(titles, ["今天的事", "将来的事"])

    def test_scope_all_includes_past(self):
        items = vs.schedule_items(self.latest, scope="all")
        titles = sorted(i["title"] for i in items)
        self.assertIn("过去的事", titles)
        self.assertEqual(len(items), 4)   # 「一条记录」默认不进待办视图

    def test_note_excluded_always(self):
        """口径同 mergePlan/map_todo：记录类不是待办，**永远**不出现。"""
        items = vs.schedule_items(self.latest, scope="all")
        self.assertNotIn("一条记录", [i["title"] for i in items])
        # 出来的全是待办
        self.assertTrue(all(i["item_kind"] == "todo" for i in items))

    def test_note_can_never_be_included(self):
        """视图不提供 include_notes 出口 —— 记录类没有开关能放出来。"""
        with self.assertRaises(TypeError):
            vs.schedule_items(self.latest, scope="all", include_notes=True)
        # 也不能从 build_view 绕进去
        cfg = {"event_log": str(self.path), "cursor_file": str(self.path) + ".cursor"}
        with self.assertRaises(TypeError):
            vs.build_view(cfg, include_notes=True)

    def test_limit_applies(self):
        items = vs.schedule_items(self.latest, scope="all", limit=2)
        self.assertEqual(len(items), 2)

    def test_sorting_by_date(self):
        items = vs.schedule_items(self.latest, scope="all")
        dates = [i["date"] for i in items]
        self.assertEqual(dates, sorted(dates))


class ShoppingTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "events.jsonl"
        with self.path.open("w", encoding="utf-8") as f:
            f.write(json.dumps(ev(1, "s1", kind="shopping", payload={
                "name": "牛奶", "quantity": "1", "price": 12.5,
                "bought": False, "note": ""}), ensure_ascii=False) + "\n")
            f.write(json.dumps(ev(2, "s2", kind="shopping", payload={
                "name": "面包", "quantity": "2", "price": 8,
                "bought": True, "note": ""}), ensure_ascii=False) + "\n")
        self.latest, _ = vs.fold_events(self.path)

    def tearDown(self):
        self.dir.cleanup()

    def test_unbought_first(self):
        items = vs.shopping_items(self.latest)
        self.assertEqual([i["name"] for i in items], ["牛奶", "面包"])
        self.assertFalse(items[0]["bought"])
        self.assertTrue(items[1]["bought"])


class ConfigTests(unittest.TestCase):
    def test_now_iso_is_not_epoch(self):
        """回归：曾用 time.localtime(CST_OFFSET) 把 epoch 秒当时间戳格式化，
        serverTime 变成 1970-01-01。这类错位不会报错，只会静默显示错时间。"""
        s = vs.now_iso()
        self.assertTrue(s.endswith("+08:00"), s)
        self.assertNotIn("1970-01-01", s, s)
        year = int(s[:4])
        self.assertGreaterEqual(year, 2026, s)

    def test_today_str_format(self):
        t = vs.today_str()
        self.assertRegex(t, r"^\d{4}-\d{2}-\d{2}$")

    def test_load_config_requires_event_log(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            p.write_text(json.dumps({"cursor_file": "x"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                vs.load_config(str(p))

    def test_relative_paths_resolve_against_config_dir(self):
        """回归：unit 的 WorkingDirectory 是仓库目录，相对路径必须按**配置文件所在目录**
        解析，否则会指到错误位置（进程 CWD ≠ 配置目录）。"""
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / "run").mkdir()
            (base / "run" / "events.jsonl").write_text("", encoding="utf-8")
            p = base / "config.json"
            p.write_text(json.dumps({
                "event_log": "run/events.jsonl",
                "cursor_file": "run/cursor.json",
            }), encoding="utf-8")
            cfg = vs.load_config(str(p))
            self.assertEqual(cfg["event_log"],
                             str(base / "run" / "events.jsonl"))
            self.assertTrue(cfg["event_log"].startswith(str(base)))
            self.assertTrue(cfg["cursor_file"].startswith(str(base)))

    def test_absolute_paths_kept_as_is(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            p.write_text(json.dumps({
                "event_log": "/abs/events.jsonl",
                "cursor_file": "/abs/cursor.json",
            }), encoding="utf-8")
            cfg = vs.load_config(str(p))
            self.assertEqual(cfg["event_log"], "/abs/events.jsonl")
            self.assertEqual(cfg["cursor_file"], "/abs/cursor.json")

    def test_build_view_shape(self):
        with tempfile.TemporaryDirectory() as d:
            evp = Path(d) / "events.jsonl"
            cur = Path(d) / "cursor.json"
            with evp.open("w", encoding="utf-8") as f:
                f.write(json.dumps(ev(1, "a", payload=plan(vs.today_str(), "一件"))) + "\n")
            cur.write_text(json.dumps({"db1": 7}), encoding="utf-8")
            cfg = {"event_log": str(evp), "cursor_file": str(cur)}
            view = vs.build_view(cfg)
            self.assertTrue(view["ok"])
            self.assertEqual(view["version"], vs.VIEW_VERSION)
            self.assertEqual(view["cursors"], {"db1": 7})
            self.assertEqual(len(view["schedule"]), 1)
            self.assertEqual(view["counts"]["schedule"], 1)
            # G-2：时间带时区偏移
            self.assertTrue(view["serverTime"].endswith("+08:00"))
            self.assertEqual(view["tz"], "+08:00")


class HttpTests(unittest.TestCase):
    """起一个真的 HTTP 服务，用 urllib 打。"""

    @classmethod
    def setUpClass(cls):
        import threading
        import urllib.request
        cls.urllib = urllib.request
        cls.dir = tempfile.TemporaryDirectory()
        d = Path(cls.dir.name)
        evp = d / "events.jsonl"
        with evp.open("w", encoding="utf-8") as f:
            f.write(json.dumps(ev(1, "a", payload=plan(vs.today_str(), "一件事"))) + "\n")
        (d / "cursor.json").write_text(json.dumps({"db1": 3}), encoding="utf-8")
        cls.cfg = {"event_log": str(evp), "cursor_file": str(d / "cursor.json")}
        vs.ViewHandler.config = cls.cfg
        vs.ViewHandler.token = "secret-token"
        cls.httpd = vs.ThreadingHTTPServer(("127.0.0.1", 0), vs.ViewHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.dir.cleanup()

    def _get(self, path, token="secret-token"):
        req = self.urllib.Request(
            "http://127.0.0.1:%d%s" % (self.port, path))
        if token is not None:
            req.add_header("Authorization", "Bearer " + token)
        try:
            with self.urllib.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except self.urllib.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_health_is_public(self):
        status, body = self._get("/health", token=None)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["name"], "his-schedule-view")
        self.assertTrue(body["serverTime"].endswith("+08:00"))

    def test_view_requires_token(self):
        status, body = self._get("/api/view", token=None)
        self.assertEqual(status, 401)
        self.assertEqual(body["error"]["code"], "UNAUTHORIZED")

    def test_view_rejects_bad_token(self):
        status, body = self._get("/api/view", token="wrong")
        self.assertEqual(status, 401)
        self.assertEqual(body["error"]["code"], "UNAUTHORIZED")

    def test_view_ok(self):
        status, body = self._get("/api/view")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(len(body["schedule"]), 1)
        self.assertEqual(body["schedule"][0]["title"], "一件事")

    def test_schedule_endpoint(self):
        status, body = self._get("/api/schedule?scope=today")
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["items"][0]["title"], "一件事")
        self.assertEqual(body["latest_seq"], 1)

    def test_bad_scope(self):
        status, body = self._get("/api/view?scope=bogus")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "BAD_SCOPE")

    def test_bad_limit(self):
        status, body = self._get("/api/view?limit=abc")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "BAD_LIMIT")

    def test_unknown_endpoint(self):
        status, body = self._get("/api/nope")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "NOT_FOUND")


class SseTests(unittest.TestCase):
    """SSE 订阅端点（/api/schedule/events）：replay / 实时 tail / gap / 鉴权。"""

    def setUp(self):
        import http.client  # noqa: F401
        import threading
        self.http_client = http.client
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "events.jsonl"
        self.cfg = {"event_log": str(self.path),
                    "cursor_file": str(Path(self.dir.name) / "cursor.json")}
        vs.ViewHandler.config = self.cfg
        vs.ViewHandler.token = "secret-token"
        self.httpd = vs.ThreadingHTTPServer(("127.0.0.1", 0), vs.ViewHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.conns = []

    def tearDown(self):
        for conn, resp in self.conns:
            try:
                resp.close()
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass
        self.httpd.shutdown()
        self.httpd.server_close()
        self.dir.cleanup()

    def write(self, events):
        with self.path.open("w", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")

    def append(self, event):
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")

    def connect(self, path, headers=None):
        hdrs = {"Authorization": "Bearer secret-token"}
        hdrs.update(headers or {})
        conn = self.http_client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path, headers=hdrs)
        resp = conn.getresponse()
        self.conns.append((conn, resp))
        return conn, resp

    @staticmethod
    def read_frame(resp):
        """读到下一个带 event/data 的 SSE 帧（注释/心跳帧返回 None）。"""
        event = None
        data = []
        event_id = None
        while True:
            line = resp.readline()
            if not line:
                return None
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if text == "":
                if event is None and not data:
                    event = None
                    data = []
                    event_id = None
                    continue
                return {"event": event or "message", "data": "\n".join(data),
                        "id": event_id}
            if text.startswith(":"):
                continue
            field, sep, value = text.partition(":")
            if not sep:
                continue
            if value.startswith(" "):
                value = value[1:]
            if field == "event":
                event = value
            elif field == "data":
                data.append(value)
            elif field == "id":
                event_id = value

    def test_replay_and_live_tail(self):
        self.write([
            ev(1, "a", payload=plan(vs.today_str(), "旧")),
            ev(2, "s", kind="shopping", payload={"name": "牛奶"}),
            ev(3, "b", payload=plan(vs.today_str(), "新")),
        ])
        _conn, resp = self.connect("/api/schedule/events?since=1")
        self.assertEqual(resp.status, 200)
        self.assertTrue(resp.getheader("Content-Type").startswith("text/event-stream"))
        # retry 帧是注释/字段帧，读到第一个 change 帧
        frame = None
        for _ in range(5):
            frame = self.read_frame(resp)
            if frame and frame["event"] == "change":
                break
        self.assertIsNotNone(frame)
        self.assertEqual(frame["event"], "change")
        self.assertEqual(frame["id"], "3")
        data = json.loads(frame["data"])
        self.assertEqual(data["seq"], 3)
        self.assertEqual(data["payload"]["title"], "新")

        # 实时追加：无需重连就推出来
        self.append(ev(5, "c", payload=plan(vs.today_str(), "实时")))
        live = None
        for _ in range(20):
            frame = self.read_frame(resp)
            if frame and frame["event"] == "change":
                live = frame
                break
        self.assertIsNotNone(live)
        self.assertEqual(live["id"], "5")
        self.assertEqual(json.loads(live["data"])["payload"]["title"], "实时")

    def test_last_event_id_header(self):
        self.write([
            ev(1, "a", payload=plan(vs.today_str(), "旧")),
            ev(2, "b", payload=plan(vs.today_str(), "新")),
        ])
        _conn, resp = self.connect("/api/schedule/events",
                                   headers={"Last-Event-ID": "1"})
        for _ in range(5):
            frame = self.read_frame(resp)
            if frame and frame["event"] == "change":
                self.assertEqual(frame["id"], "2")
                return
        self.fail("未收到 Last-Event-ID 之后的 change 帧")

    def test_replay_overflow_sends_gap(self):
        self.write([
            ev(i, "r%d" % i, payload=plan(vs.today_str(), "t%d" % i))
            for i in range(1, vs.SSE_MAX_EVENTS + 2)
        ])
        _conn, resp = self.connect("/api/schedule/events?since=0")
        frame = self.read_frame(resp)
        self.assertEqual(frame["event"], "gap")
        data = json.loads(frame["data"])
        self.assertEqual(data["pending"], vs.SSE_MAX_EVENTS + 1)
        self.assertEqual(data["latest_seq"], vs.SSE_MAX_EVENTS + 1)

    def test_rotation_sends_bye(self):
        self.write([])
        old = vs.SSE_EVENT_TIMEOUT
        vs.SSE_EVENT_TIMEOUT = 0.4
        try:
            _conn, resp = self.connect("/api/schedule/events?since=0")
            frame = self.read_frame(resp)
            self.assertIsNotNone(frame)
            self.assertEqual(frame["event"], "bye")
        finally:
            vs.SSE_EVENT_TIMEOUT = old

    def test_sse_auth_and_bad_since(self):
        import urllib.request
        import urllib.error
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/schedule/events" % self.port)
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 401)
        self.assertEqual(json.loads(cm.exception.read().decode())["error"]["code"],
                         "UNAUTHORIZED")

        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/schedule/events?since=abc" % self.port,
            headers={"Authorization": "Bearer secret-token"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 400)
        self.assertEqual(json.loads(cm.exception.read().decode())["error"]["code"],
                         "BAD_SINCE")


if __name__ == "__main__":
    unittest.main()
