import copy
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import quote

HUB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HUB_DIR))

import info_hub  # noqa: E402
import server as hub_server  # noqa: E402

EXAMPLE = json.loads((HUB_DIR / "config.example.json").read_text(encoding="utf-8"))
NOW = "2026-12-17T09:00:00+08:00"
TOKENS = {
    "HIS_INFO_HB_TOKEN": "test-hb-token",
    "HIS_INFO_VOICE_TOKEN": "test-voice-token",
    "HIS_INFO_CONSOLE_TOKEN": "test-console-token",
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


def payload():
    return json.loads((HUB_DIR / "samples" / "exhibitions.json").read_text(encoding="utf-8"))


def rss_bytes():
    return (HUB_DIR / "samples" / "engineering_news.xml").read_bytes()


def _wait_until(pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return False


def _read_sse(resp):
    """读一帧 SSE，返回 (event, data, id)。

    注释心跳 → ("ping", None, None)；连接结束 → ("eof", None, None)；没有 data 的空帧
    （如开头的 retry）跳过。阻塞读受 urlopen 的 timeout 约束，等不到帧即用例失败。
    """
    event, data, eid = "message", [], None
    while True:
        raw = resp.readline()
        if not raw:
            return ("eof", None, eid)
        line = raw.decode("utf-8").rstrip("\r\n")
        if line.startswith(":"):
            return ("ping", None, None)
        if not line:
            if event != "message" or data:
                return (event, json.loads("\n".join(data)) if data else None, eid)
            continue
        field, _, value = line.partition(":")
        value = value.lstrip(" ")
        if field == "event":
            event = value
        elif field == "data":
            data.append(value)
        elif field == "id":
            eid = int(value)


class ConfigTests(unittest.TestCase):
    def test_example_config_valid(self):
        cfg = info_hub.load_config(str(HUB_DIR / "config.example.json"))
        self.assertEqual(set(cfg["kinds"]), {"exhibition", "article"})
        self.assertEqual({c["name"] for c in cfg["consumers"]}, {"hb", "voice", "console"})

    def test_reject_unknown_key_and_unsupported_modes(self):
        cases = [
            lambda r: r.update({"surprise": 1}),
            lambda r: r["sources"]["expo_sample"].update({"connector": "ftp"}),
            lambda r: r["sources"]["expo_sample"].update({"sync_mode": "delta"}),
            lambda r: r["kinds"]["exhibition"].update({"voice_template": "{title} {nope}"}),
            lambda r: r["sources"]["expo_sample"]["mapping"].pop("updated_at"),
            lambda r: r["sources"]["expo_sample"].pop("scope"),
            lambda r: r["consumers"][0].pop("fields"),
            lambda r: r["consumers"][0].update({"fields": ["password"]}),
            lambda r: r["presets"]["upcoming_exhibitions"].update({"kind": "nope"}),
            lambda r: r["presets"]["upcoming_exhibitions"].update({"window": "soon"}),
            lambda r: r["sources"]["expo_sample"]["mapping"]["pagination"].update(
                {"type": "page", "page_param": "page", "page_size": 2, "max_pages": 5}),
        ]
        for i, mutate in enumerate(cases):
            with self.subTest(i=i), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(info_hub.ConfigError):
                    make_cfg(tmp, mutate)

    def test_wake_subscription_config_whitelist(self):
        good = {"url": "http://unit-sched/api/schedule/events", "token_env": "TEST_WAKE_TOKEN"}
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp, lambda r: r["sources"]["expo_sample"].update({"wake": good}))
            self.assertEqual(cfg["sources"]["expo_sample"]["wake"], good)
        bad = [
            ({"url": "tcp://unit-sched/events"}, "wake.url"),
            ({"url": "http://unit-sched/events", "token_env": ""}, "wake.token_env"),
            ({"url": "http://unit-sched/events", "token_env": 7}, "wake.token_env"),
            ("http://unit-sched/events", "必须是对象"),
            ({"url": "http://unit-sched/events", "bogus": 1}, "白名单"),
        ]
        for wake, needle in bad:
            with self.subTest(wake=wake), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(info_hub.ConfigError) as ctx:
                    make_cfg(tmp, lambda r: r["sources"]["expo_sample"].update({"wake": wake}))
                self.assertIn(needle, str(ctx.exception))


class RegisteredConsumerContractTests(unittest.TestCase):
    """已登记消费方依赖的预设与白名单是对外契约（首个终端消费方 HomeBrief，2026-12-20）。

    改名 / 下线 / 换 kind 或 source / 收窄 hb 白名单，在这里先红——要改先走对接指南
    「已登记消费方与稳定性承诺」的变更流程（登记预告 + 知会 + 过渡期），再改这张表。
    """

    # 预设名 → (kind, 显式 source；None = 该 kind 的全部源)
    HOMEBRIEF_PRESETS = {
        "home_air": ("air", None),
        "pending_schedule": ("schedule", None),
        "home_weather": ("weather", None),
        "upcoming_exhibitions": ("exhibition", None),
        "recent_shows": ("show", "culture_feishu"),
        "recent_games": ("game", None),
        "discount_shows": ("show", "shows_motianlun"),
    }

    @staticmethod
    def _real_cfg():
        return info_hub.load_config(str(HUB_DIR / "config.real-sources.example.json"))

    def test_real_sources_example_is_valid(self):
        cfg = self._real_cfg()
        self.assertEqual(cfg["server"]["events_retention_days"], 30)
        self.assertEqual(set(c["name"] for c in cfg["consumers"]), {"hb", "voice", "console"})

    def test_homebrief_presets_exist_with_stable_kind_and_source(self):
        cfg = self._real_cfg()
        hb = next(c for c in cfg["consumers"] if c["name"] == "hb")
        for name, (kind, source) in self.HOMEBRIEF_PRESETS.items():
            with self.subTest(preset=name):
                p = cfg["presets"].get(name)
                self.assertIsNotNone(p, "预设 %s 被改名或下线：HomeBrief 展示在用" % name)
                self.assertEqual(p["kind"], kind, "预设 %s 换了 kind" % name)
                self.assertEqual(p.get("source"), source, "预设 %s 换了 source 归属" % name)
                self.assertIn(kind, hb["kinds"], "hb 看不到 kind=%s" % kind)
                if source:
                    self.assertIn(source, hb["sources"], "hb 看不到 source=%s" % source)

    def test_homebrief_attribute_visibility(self):
        """`attributes`（全部属性）必须在 hb 的 fields 里：开窗角标 linkage 与天气 today/tomorrow 都靠它。

        收窄成逐个 `attributes.xxx` 也能过这条的话，新增属性（如 linkage 里的新字段）会静默消失——
        所以这里要求的就是 `attributes` 本身。
        """
        cfg = self._real_cfg()
        hb = next(c for c in cfg["consumers"] if c["name"] == "hb")
        self.assertIn("attributes", hb["fields"])
        for sid in ("air_view", "weather_view", "schedule_view"):
            self.assertIn(sid, hb["sources"], "hb 看不到 source=%s" % sid)
        # 真用 hb 的白名单过一遍：空气联动 / 今明天气都要原样可见
        consumer = info_hub.Consumer(cfg, hb, hb["token_env"])
        air = consumer.filter_item({"id": "bedroom", "title": "卧室空气", "summary": "",
                                     "attributes": {"room": "bedroom", "co2": 600,
                                                    "linkage": {"ventilation": "discouraged",
                                                                "outdoor_weather": {"temperature": 10.0}}}})
        self.assertEqual(air["attributes"]["linkage"]["ventilation"], "discouraged")
        self.assertIn("outdoor_weather", air["attributes"]["linkage"])
        weather = consumer.filter_item({"id": "forecast", "title": "天气预报", "summary": "",
                                        "attributes": {"today": {"precip_mm": 0.0}, "tomorrow": {"high": 15}}})
        self.assertEqual(weather["attributes"]["today"], {"precip_mm": 0.0})
        self.assertEqual(weather["attributes"]["tomorrow"], {"high": 15})


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_cfg(self.tmp.name)
        self.store = info_hub.InfoStore(self.cfg["db_path"])
        self.env = mock.patch.dict(os.environ, TOKENS)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_snapshot_sync_query_window_shadow_and_idempotency(self):
        res = info_hub.sync_json_source(self.store, self.cfg, "expo_sample", now=NOW)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["inserted"], 3)
        self.assertEqual(res["events"], 3)
        # 过期旧展（close < NOW）不生成影子通知；其余 2 条生成 shadow
        self.assertEqual(len(res["shadow_notices"]), 2)
        self.assertTrue(all("ex-2026-000" not in x for x in res["shadow_notices"]))

        hb = info_hub.consumer_from_token(self.cfg, TOKENS["HIS_INFO_HB_TOKEN"])
        r = info_hub.query_items(self.store, self.cfg, hb, preset_name="upcoming_exhibitions", now=NOW)
        self.assertEqual(r["count"], 2)
        self.assertFalse(r["truncated"])
        self.assertEqual([i["id"] for i in r["items"]], ["ex-2026-002", "ex-2026-001"])
        self.assertEqual(r["items"][0]["tags"], ["摄影", "免费"])
        self.assertEqual(r["sources"]["expo_sample"]["state"], "ok")
        self.assertEqual(r["sources"]["expo_sample"]["sync_mode"], "snapshot")
        # 同 kind 别名可查
        r_alias = info_hub.query_items(self.store, self.cfg, hb, raw_params={"kind": "展览"}, now=NOW)
        self.assertEqual(r_alias["query"]["kind"], "exhibition")
        self.assertEqual(r_alias["count"], 2)
        # q 过滤
        r_q = info_hub.query_items(self.store, self.cfg, hb, raw_params={"kind": "exhibition", "q": "摄影"}, now=NOW)
        self.assertEqual([i["id"] for i in r_q["items"]], ["ex-2026-002"])
        # limit=1 -> truncated
        r_tr = info_hub.query_items(self.store, self.cfg, hb, raw_params={"kind": "exhibition", "limit": "1"}, now=NOW)
        self.assertEqual(r_tr["count"], 1)
        self.assertTrue(r_tr["truncated"])
        self.assertEqual(r_tr["total"], 2)

        # 重复导入无变化：不新建 event/shadow
        res2 = info_hub.sync_json_source(self.store, self.cfg, "expo_sample", now="2026-12-17T09:05:00+08:00")
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(res2["unchanged"], 3)
        self.assertEqual(res2["inserted"], 0)
        self.assertEqual(res2["events"], 0)
        self.assertEqual(self.store.get_source_state("expo_sample")["commit_seq"], 2)

    def test_partial_invalid_scope_failure_preserve_and_tombstone(self):
        info_hub.sync_json_source(self.store, self.cfg, "expo_sample", now=NOW)
        # 不完整快照拒收
        p = payload()
        res = info_hub.ingest_json_payload(self.store, self.cfg, "expo_sample", p,
                                           now="2026-12-17T09:10:00+08:00", complete=False)
        self.assertFalse(res["ok"])
        self.assertIn("INCOMPLETE_SNAPSHOT", res["error"])
        hb = info_hub.consumer_from_token(self.cfg, TOKENS["HIS_INFO_HB_TOKEN"])
        r = info_hub.query_items(self.store, self.cfg, hb, preset_name="upcoming_exhibitions",
                                 now="2026-12-17T09:10:00+08:00")
        self.assertEqual(r["count"], 2)
        self.assertEqual(r["sources"]["expo_sample"]["state"], "stale")
        # 畸形条目整批拒收，不污染旧数据
        bad = payload()
        bad["records"][0].pop("digest")
        res = info_hub.ingest_json_payload(self.store, self.cfg, "expo_sample", bad,
                                           now="2026-12-17T09:11:00+08:00")
        self.assertFalse(res["ok"])
        r = info_hub.query_items(self.store, self.cfg, hb, preset_name="upcoming_exhibitions",
                                 now="2026-12-17T09:11:00+08:00")
        self.assertEqual(r["count"], 2)
        # scope 变化拒收
        cfg2 = copy.deepcopy(self.cfg)
        cfg2["sources"]["expo_sample"]["scope"] = "other_scope"
        res = info_hub.ingest_json_payload(self.store, cfg2, "expo_sample", payload(),
                                           now="2026-12-17T09:12:00+08:00")
        self.assertFalse(res["ok"])
        self.assertIn("SCOPE_MISMATCH", res["error"])
        self.assertEqual(info_hub.query_items(self.store, self.cfg, hb, preset_name="upcoming_exhibitions",
                                              now="2026-12-17T09:12:00+08:00")["count"], 2)

        # 完整新快照：删掉 ex-001（派生 tombstone）、改 ex-002、加 ex-003
        p2 = payload()
        records = [r for r in p2["records"] if r["rec_id"] not in ("ex-2026-001", "ex-2026-000")]
        for rec in records:
            if rec["rec_id"] == "ex-2026-002":
                rec["digest"] = "更新后的摄影年展摘要"
        records.append({
            "rec_id": "ex-2026-003", "name": "新展 003", "digest": "新快照样例",
            "open": "2026-12-20 10:00", "close": "2027-01-20 18:00",
            "place": "光明艺术中心", "ticket": "30", "currency": "CNY",
            "state": "active", "tags": ["新展"], "link": "https://example.org/expo/3",
            "updated": "2026-12-17 09:20",
        })
        p2["records"] = records
        res = info_hub.ingest_json_payload(self.store, self.cfg, "expo_sample", p2,
                                           now="2026-12-17T09:20:00+08:00")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["tombstoned"], 2)  # ex-001 + 旧 ex-000 都缺（ex-000 仍 active -> tombstone）
        self.assertEqual(res["updated"], 1)
        self.assertEqual(res["inserted"], 1)
        r = info_hub.query_items(self.store, self.cfg, hb, preset_name="upcoming_exhibitions",
                                 now="2026-12-17T09:20:00+08:00")
        ids = [i["id"] for i in r["items"]]
        self.assertIn("ex-2026-003", ids)
        self.assertNotIn("ex-2026-001", ids)
        updated = [i for i in r["items"] if i["id"] == "ex-2026-002"][0]
        self.assertIn("更新后", updated["summary"])
        # explicit tombstone 状态可被 admin 查到
        console = info_hub.consumer_from_token(self.cfg, TOKENS["HIS_INFO_CONSOLE_TOKEN"])
        tr = info_hub.query_items(self.store, self.cfg, console,
                                  raw_params={"kind": "exhibition", "status": "tombstone"}, now=NOW)
        self.assertGreaterEqual(tr["count"], 2)

    def test_mapping_and_page_pagination_config_only(self):
        """第二个同 kind 源：字段路径/时间格式/分页全不同，只加配置不改代码。"""
        data = {
            "data": {"list": [
                {"uid": "s-001", "name": "分页样例一", "brief": "摘要一",
                 "start": "2026-12-19", "end": "2026-12-25",
                 "updated": "2026-12-17", "place": "A 馆", "price": "10"},
                {"uid": "s-002", "name": "分页样例二", "brief": "摘要二",
                 "start": "2026-12-20", "end": "2026-12-26",
                 "updated": "2026-12-17", "place": "B 馆", "price": "20"},
                {"uid": "s-003", "name": "分页样例三", "brief": "摘要三",
                 "start": "2026-12-21", "end": "2026-12-27",
                 "updated": "2026-12-17", "place": "C 馆", "price": "30"},
            ], "paging": {"has_more": False}}
        }
        state = {"fail_page2": False}

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                from urllib.parse import urlparse, parse_qs
                q = parse_qs(urlparse(self.path).query)
                page = int(q.get("page", ["1"])[0])
                size = int(q.get("size", ["2"])[0])
                if state["fail_page2"] and page >= 2:
                    self.send_response(500)
                    self.end_headers()
                    return
                rows = data["data"]["list"]
                chunk = rows[(page - 1) * size: page * size]
                more = page * size < len(rows)
                body = json.dumps({"data": {"list": chunk, "paging": {"has_more": more}}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        port = httpd.server_address[1]
        try:
            def mutate(raw):
                raw["sources"]["expo_second"] = {
                    "kind": "exhibition", "connector": "http_json", "sync_mode": "snapshot",
                    "enabled": True, "url": "http://127.0.0.1:%d/items" % port,
                    "scope": "expo_second:all", "shadow_notice": False,
                    "mapping": {
                        "items_path": "data.list",
                        "id": "uid", "title": "name", "summary": "brief",
                        "updated_at": {"path": "updated", "type": "datetime", "format": "%Y-%m-%d"},
                        "status": {"default": "active"},
                        "start_at": {"path": "start", "type": "datetime", "format": "%Y-%m-%d"},
                        "end_at": {"path": "end", "type": "datetime", "format": "%Y-%m-%d"},
                        "expires_at": {"path": "end", "type": "datetime", "format": "%Y-%m-%d"},
                        "attributes": {
                            "venue": {"path": "place"},
                            "price": {"path": "price", "type": "money"},
                        },
                        "pagination": {
                            "type": "page", "page_param": "page", "size_param": "size",
                            "page_size": 2, "max_pages": 5,
                            "has_more_path": "data.paging.has_more",
                        },
                    },
                }
                # 同 kind 新源也加到 consumer 白名单（仍是配置）
                for c in raw["consumers"]:
                    if not c.get("admin"):
                        c["sources"].append("expo_second")
            cfg = make_cfg(self.tmp.name, mutate)
            store = info_hub.InfoStore(cfg["db_path"])
            res = info_hub.sync_json_source(store, cfg, "expo_second", now=NOW)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["inserted"], 3)
            hb = info_hub.consumer_from_token(cfg, TOKENS["HIS_INFO_HB_TOKEN"])
            r = info_hub.query_items(store, cfg, hb, raw_params={"kind": "展览", "limit": "50"}, now=NOW)
            self.assertEqual(r["count"], 3)
            self.assertTrue(all(i["source"] == "expo_second" for i in r["items"]))
            # 部分分页失败：不误删、不推进成功状态
            state["fail_page2"] = True
            res_fail = info_hub.sync_json_source(store, cfg, "expo_second", now="2026-12-17T09:30:00+08:00")
            self.assertFalse(res_fail["ok"])
            r2 = info_hub.query_items(store, cfg, hb, raw_params={"kind": "exhibition", "source": "expo_second"}, now=NOW)
            self.assertEqual(r2["count"], 3)
            self.assertEqual(r2["sources"]["expo_second"]["state"], "stale")
        finally:
            httpd.shutdown()
            httpd.server_close()


class RssTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_cfg(self.tmp.name)
        self.store = info_hub.InfoStore(self.cfg["db_path"])
        self.env = mock.patch.dict(os.environ, TOKENS)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_rss_parse_identity_missing_date_update_rolling_and_304(self):
        res = info_hub.sync_rss_source(self.store, self.cfg, "engineering_news", now=NOW)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["inserted"], 2)
        self.assertEqual(res["quarantined"], 1)
        hb = info_hub.consumer_from_token(self.cfg, TOKENS["HIS_INFO_HB_TOKEN"])
        r = info_hub.query_items(self.store, self.cfg, hb, preset_name="recent_articles", now=NOW)
        self.assertEqual([i["id"] for i in r["items"]], ["news-001", "news-002"])
        self.assertEqual(r["sources"]["engineering_news"]["health_note"],
                         "quarantined 1 item(s) without stable identity")
        self.assertIn("scope_note", r["sources"]["engineering_news"])
        first_obs = {i["id"]: i["observed_at"] for i in r["items"]}
        # 同 guid 内容修订：更新但不新增影子/不重置首次观察时间
        updated_feed = rss_bytes().replace("统一只读查询与通用消费验证开始".encode(),
                                           "统一只读查询与通用消费验证（修订）".encode())
        res2 = info_hub.sync_rss_source(self.store, self.cfg, "engineering_news",
                                        now="2026-12-17T09:30:00+08:00",
                                        feed_override=updated_feed)
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(res2["updated"], 1)
        self.assertEqual(res2["inserted"], 0)
        r2 = info_hub.query_items(self.store, self.cfg, hb, raw_params={"kind": "article"}, now=NOW)
        obs = {i["id"]: i["observed_at"] for i in r2["items"]}
        self.assertEqual(obs["news-001"], first_obs["news-001"])
        # 滚出窗口（只返回 news-002）：不删除 news-001
        out = rss_bytes().split(b"<item>")
        only_second = (out[0] + b"<item>" + out[2] +
                       b"</channel>\n</rss>")
        res3 = info_hub.sync_rss_source(self.store, self.cfg, "engineering_news",
                                        now="2026-12-17T09:40:00+08:00",
                                        feed_override=only_second)
        self.assertTrue(res3["ok"], res3)
        r3 = info_hub.query_items(self.store, self.cfg, hb, raw_params={"kind": "article"}, now=NOW)
        self.assertEqual({i["id"] for i in r3["items"]}, {"news-001", "news-002"})
        # 304：成功且无变化，不清空、不改时间
        res4 = info_hub.sync_rss_source(
            self.store, self.cfg, "engineering_news",
            now="2026-12-17T09:50:00+08:00",
            feed_override={"status": 304, "body": b"", "etag": '"v1"'},
        )
        self.assertTrue(res4["ok"], res4)
        self.assertTrue(res4["not_modified"])
        r4 = info_hub.query_items(self.store, self.cfg, hb, raw_params={"kind": "article"}, now=NOW)
        self.assertEqual(len(r4["items"]), 2)
        self.assertEqual({i["id"]: i["observed_at"] for i in r4["items"]}, obs)
        self.assertEqual(self.store.get_source_state("engineering_news")["etag"], '"v1"')
        # 缺少发布日期不伪造；只进已收录，不进最近发布
        no_date = ('<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>'
                   '<item><guid>no-date-1</guid><title>无日期条目</title>'
                   '<description>无发布日期</description></item></channel></rss>').encode("utf-8")
        res5 = info_hub.sync_rss_source(self.store, self.cfg, "engineering_news",
                                        now="2026-12-17T10:00:00+08:00", feed_override=no_date)
        self.assertTrue(res5["ok"], res5)
        admin = info_hub.consumer_from_token(self.cfg, TOKENS["HIS_INFO_CONSOLE_TOKEN"])
        allr = info_hub.query_items(self.store, self.cfg, admin,
                                    raw_params={"kind": "article", "q": "无日期"}, now="2026-12-17T10:00:00+08:00")
        self.assertEqual(allr["count"], 1)
        self.assertIsNone(allr["items"][0]["published_at"])
        pub = info_hub.query_items(self.store, self.cfg, hb, preset_name="recent_articles",
                                   now="2026-12-17T10:00:00+08:00")
        self.assertNotIn("no-date-1", {i["id"] for i in pub["items"]})
        collected = info_hub.query_items(self.store, self.cfg, hb, preset_name="recent_collected",
                                         now="2026-12-17T10:00:00+08:00")
        self.assertIn("no-date-1", {i["id"] for i in collected["items"]})

    def test_rss_parse_failure_dtd_and_atom(self):
        info_hub.sync_rss_source(self.store, self.cfg, "engineering_news", now=NOW)
        # 解析失败保留旧数据、标 stale
        res = info_hub.sync_rss_source(self.store, self.cfg, "engineering_news",
                                       now="2026-12-17T09:20:00+08:00",
                                       feed_override=b"<rss><channel>")
        self.assertFalse(res["ok"])
        admin = info_hub.consumer_from_token(self.cfg, TOKENS["HIS_INFO_CONSOLE_TOKEN"])
        r = info_hub.query_items(self.store, self.cfg, admin, raw_params={"kind": "article"}, now=NOW)
        self.assertEqual(r["count"], 2)
        self.assertEqual(r["sources"]["engineering_news"]["state"], "stale")
        # DTD/ENTITY 拒绝，保持旧数据
        res = info_hub.sync_rss_source(
            self.store, self.cfg, "engineering_news", now="2026-12-17T09:21:00+08:00",
            feed_override=b'<!DOCTYPE x [<!ENTITY a "b">]><rss version="2.0"><channel/></rss>')
        self.assertFalse(res["ok"])
        self.assertIn("UNSAFE_XML", res["error"])
        self.assertEqual(info_hub.query_items(self.store, self.cfg, admin,
                                              raw_params={"kind": "article"}, now=NOW)["count"], 2)
        # Atom 样例解析
        atom = (HUB_DIR / "samples" / "engineering_news.atom.xml").read_bytes()
        res = info_hub.sync_rss_source(self.store, self.cfg, "engineering_news",
                                       now="2026-12-17T09:30:00+08:00", feed_override=atom)
        self.assertTrue(res["ok"], res)
        r = info_hub.query_items(self.store, self.cfg, admin, raw_params={"kind": "article", "q": "Atom"}, now=NOW)
        self.assertEqual(r["count"], 1)
        self.assertEqual(r["items"][0]["id"], "urn:his-sample:article:atom-001")


class AuthAndVisibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, TOKENS)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def _cfg(self):
        def mutate(raw):
            raw["kinds"]["private_note"] = {
                "display_name": "私人笔记",
                "required": ["title", "summary"],
                "fields": {},
                "time": {"mode": "point", "field": "updated_at"},
                "default_query": {"window": "all", "sort": "updated_at", "order": "desc", "limit": 20},
                "voice_template": "{title}",
                "card_fields": ["title"],
            }
            raw["sources"]["private_src"] = {
                "kind": "private_note", "connector": "http_json", "sync_mode": "snapshot",
                "enabled": False, "path": str(HUB_DIR / "samples" / "exhibitions.json"),
                "scope": "private:all", "shadow_notice": False,
                "mapping": {
                    "items_path": "records", "id": "rec_id", "title": "name",
                    "summary": "digest",
                    "updated_at": {"path": "updated", "type": "datetime", "format": "%Y-%m-%d %H:%M"},
                },
            }
        return make_cfg(self.tmp.name, mutate)

    def test_consumer_tokens_whitelist_fields_and_sources_redaction(self):
        cfg = self._cfg()
        store = info_hub.InfoStore(cfg["db_path"])
        info_hub.sync_json_source(store, cfg, "expo_sample", now=NOW)
        store.record_source_failure("expo_sample", "SECRET raw upstream error", attempted_at=NOW)
        self.assertIsNone(info_hub.consumer_from_token(cfg, ""))
        self.assertIsNone(info_hub.consumer_from_token(cfg, "wrong"))
        hb = info_hub.consumer_from_token(cfg, TOKENS["HIS_INFO_HB_TOKEN"])
        voice = info_hub.consumer_from_token(cfg, TOKENS["HIS_INFO_VOICE_TOKEN"])
        console = info_hub.consumer_from_token(cfg, TOKENS["HIS_INFO_CONSOLE_TOKEN"])
        self.assertTrue(console.admin)
        self.assertFalse(hb.allows_kind("private_note"))
        # 无权限 kind/source → 403；不返回内容
        with self.assertRaises(info_hub.ApiError) as cm:
            info_hub.query_items(store, cfg, hb, raw_params={"kind": "private_note"}, now=NOW)
        self.assertEqual(cm.exception.status, 403)
        with self.assertRaises(info_hub.ApiError) as cm2:
            info_hub.query_items(store, cfg, hb, raw_params={"source": "private_src"}, now=NOW)
        self.assertEqual(cm2.exception.status, 403)
        # 字段白名单：voice 看不到 url/status/tags/updated_at
        rv = info_hub.query_items(store, cfg, voice, preset_name="upcoming_exhibitions", now=NOW)
        first = rv["items"][0]
        self.assertIn("title", first)
        self.assertIn("attributes", first)
        self.assertIn("venue", first["attributes"])
        self.assertNotIn("url", first)
        self.assertNotIn("status", first)
        self.assertNotIn("tags", first)
        self.assertNotIn("updated_at", first)
        # 非管理方 sources 不带地址/原始错误；admin 带
        hb_sources = hub_server.make_handler(cfg, store)
        # 直接用端点函数不行（是 handler 内部方法），用本地 HTTP 验证（见下个测试）
        fr = store.freshness(cfg, "expo_sample", now=NOW)
        self.assertEqual(fr["state"], "stale")
        self.assertIn("SECRET", fr["last_error"])

    def test_voice_answer_template_cap_and_fallback(self):
        cfg = self._cfg()
        store = info_hub.InfoStore(cfg["db_path"])
        info_hub.sync_json_source(store, cfg, "expo_sample", now=NOW)
        voice = info_hub.consumer_from_token(cfg, TOKENS["HIS_INFO_VOICE_TOKEN"])
        ans = info_hub.render_voice_answer(store, cfg, voice, preset_name="upcoming_exhibitions", now=NOW)
        self.assertTrue(ans["ok"])
        self.assertIn("城市摄影年展", ans["answer"])
        self.assertLessEqual(len(ans["answer"]), 500)
        short = info_hub.render_voice_answer(store, cfg, voice, preset_name="upcoming_exhibitions",
                                             now=NOW, max_chars=20)
        self.assertLessEqual(len(short["answer"]), 20)
        self.assertTrue(short["answer"].endswith("…"))
        none = info_hub.render_voice_answer(store, cfg, voice,
                                            raw_params={"kind": "exhibition", "q": "不存在的关键词"}, now=NOW)
        self.assertEqual(none["answer"], "没有找到相关内容。")


class _ServerBase(unittest.TestCase):
    """起一个真实的 InfoHub HTTP 服务（127.0.0.1 随机端口）；HTTP 层用例共用。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, TOKENS)
        self.env.start()
        self.cfg = make_cfg(self.tmp.name)
        self.store = info_hub.InfoStore(self.cfg["db_path"])
        info_hub.sync_all(self.store, self.cfg, now=NOW)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), hub_server.make_handler(self.cfg, self.store))
        self.port = self.httpd.server_address[1]
        self.th = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.th.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.env.stop()
        self.tmp.cleanup()

    def _get(self, path, token=None, method="GET"):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), method=method)
        if token:
            req.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")


class ServerTests(_ServerBase):
    def test_http_readonly_auth_endpoints(self):
        st, body = self._get("/health")
        self.assertEqual(st, 200)
        self.assertIn("production", body)
        self.assertIn(info_hub.HUB_VERSION, body)  # 跟随版本号，不写死（fact 接入已升 1.1.0）
        st, body = self._get("/")
        self.assertEqual(st, 200)
        self.assertIn("InfoHub", body)
        st, body = self._get("/api/info/query")
        self.assertEqual(st, 401)
        self.assertIn("UNAUTHORIZED", body)
        st, body = self._get("/api/info/preset/upcoming_exhibitions", TOKENS["HIS_INFO_HB_TOKEN"])
        self.assertEqual(st, 200)
        data = json.loads(body)
        self.assertEqual(data["count"], 2)
        self.assertFalse(data["truncated"])
        st, body = self._get("/api/info/kinds", TOKENS["HIS_INFO_HB_TOKEN"])
        self.assertEqual(st, 200)
        self.assertEqual({k["kind"] for k in json.loads(body)["kinds"]}, {"exhibition", "article"})
        st, body = self._get("/api/info/sources", TOKENS["HIS_INFO_HB_TOKEN"])
        self.assertEqual(st, 200)
        src = json.loads(body)["sources"][0]
        self.assertNotIn("endpoint", src)
        self.assertNotIn("last_error", src)
        st, body = self._get("/api/info/sources", TOKENS["HIS_INFO_CONSOLE_TOKEN"])
        self.assertEqual(st, 200)
        src = json.loads(body)["sources"][0]
        self.assertIn("endpoint", src)
        self.assertIn("counts", src)
        by_id = {s["id"]: s for s in json.loads(body)["sources"]}
        self.assertEqual(by_id["expo_sample"]["counts"]["total"], 3)
        self.assertEqual(by_id["expo_sample"]["counts"]["active"], 2)  # 旧展过期不计 active
        self.assertNotIn("counts", json.loads(self._get("/api/info/sources", TOKENS["HIS_INFO_HB_TOKEN"])[1])["sources"][0])
        st, body = self._get("/api/info/shadow-notices", TOKENS["HIS_INFO_HB_TOKEN"])
        self.assertEqual(st, 403)
        st, body = self._get("/api/info/shadow-notices", TOKENS["HIS_INFO_CONSOLE_TOKEN"])
        self.assertEqual(st, 200)
        intents = json.loads(body)["intents"]
        self.assertEqual(len(intents), 2)
        self.assertTrue(all(i["status"] == "shadow" for i in intents))
        # 只读：POST 被拒
        st, body = self._get("/api/info/query", TOKENS["HIS_INFO_CONSOLE_TOKEN"], method="POST")
        self.assertEqual(st, 405)
        self.assertIn("READ_ONLY", body)
        # 语音固定入口
        st, body = self._get("/api/info/voice/answer?preset=upcoming_exhibitions",
                             TOKENS["HIS_INFO_VOICE_TOKEN"])
        self.assertEqual(st, 200)
        ans = json.loads(body)
        self.assertIn("城市摄影年展", ans["answer"])
        self.assertLessEqual(len(ans["answer"]), 500)
        # 参数错误
        st, body = self._get("/api/info/query?kind=exhibition&limit=999", TOKENS["HIS_INFO_HB_TOKEN"])
        self.assertEqual(st, 400)
        self.assertIn("BAD_LIMIT", body)
        st, body = self._get("/api/info/query?kind=exhibition&window=soon", TOKENS["HIS_INFO_HB_TOKEN"])
        self.assertEqual(st, 400)
        self.assertIn("BAD_WINDOW", body)
        st, body = self._get("/api/info/query?kind=nope", TOKENS["HIS_INFO_HB_TOKEN"])
        self.assertEqual(st, 400)
        self.assertIn("BAD_KIND", body)

    def test_favicon_svg(self):
        st, body = self._get("/favicon.svg")
        self.assertEqual(st, 200)
        self.assertIn("<svg", body)
        self.assertIn("信", body)


class PresetsEnumerationTests(_ServerBase):
    """预设枚举 `GET /api/info/presets`（1.3.0）：免手填预设名的自描述口。

    白名单同一授权过滤——kind 不在消费方白名单内的预设「不出现」（不是 403）；
    管理消费方看全部；只回名字与查询参数，不含任何条目内容。
    """

    def test_auth_shape_and_admin_sees_all(self):
        st, body = self._get("/api/info/presets")
        self.assertEqual(st, 401)
        self.assertIn("UNAUTHORIZED", body)
        st, body = self._get("/api/info/presets", TOKENS["HIS_INFO_HB_TOKEN"])
        self.assertEqual(st, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        by_name = {p["name"]: p for p in data["presets"]}
        self.assertEqual(set(by_name), {"upcoming_exhibitions", "recent_articles", "recent_collected"})
        ex = by_name["upcoming_exhibitions"]
        self.assertEqual(ex["kind"], "exhibition")
        self.assertEqual(ex["kind_display_name"], "展览")
        self.assertEqual(ex["window"], "upcoming_14d")
        self.assertEqual(ex["sort"], "start_at")
        self.assertEqual(ex["limit"], 20)
        ra = by_name["recent_articles"]
        self.assertEqual(ra["time_field"], "published_at")   # point 型 kind 的枚举带 time_field
        st, body = self._get("/api/info/presets", TOKENS["HIS_INFO_CONSOLE_TOKEN"])
        self.assertEqual(st, 200)
        self.assertEqual({p["name"] for p in json.loads(body)["presets"]},
                         {"upcoming_exhibitions", "recent_articles", "recent_collected"})
        st, body = self._get("/api/info/presets", TOKENS["HIS_INFO_HB_TOKEN"], method="POST")
        self.assertEqual(st, 405)
        self.assertIn("READ_ONLY", body)

    def test_presets_filtered_by_consumer_kinds(self):
        def mutate(raw):
            raw["kinds"]["private_note"] = {
                "display_name": "私人笔记", "required": ["title"],
                "fields": {}, "time": {"mode": "point", "field": "updated_at"},
                "default_query": {"window": "all", "sort": "updated_at", "order": "desc", "limit": 20},
                "voice_template": "{title}", "card_fields": ["title"],
            }
            raw["presets"]["private_digest"] = {
                "kind": "private_note", "window": "all", "sort": "updated_at",
                "order": "desc", "limit": 5, "status": "active",
            }
        self.cfg = make_cfg(self.tmp.name, mutate)
        self.store = info_hub.InfoStore(self.cfg["db_path"])
        self.httpd.shutdown()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), hub_server.make_handler(self.cfg, self.store))
        self.port = self.httpd.server_address[1]
        self.th = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.th.start()
        st, body = self._get("/api/info/presets", TOKENS["HIS_INFO_HB_TOKEN"])
        names = {p["name"] for p in json.loads(body)["presets"]}
        self.assertNotIn("private_digest", names)            # kind 不在 hb 白名单 → 不出现（非 403）
        st, body = self._get("/api/info/presets", TOKENS["HIS_INFO_CONSOLE_TOKEN"])
        names_admin = {p["name"] for p in json.loads(body)["presets"]}
        self.assertIn("private_digest", names_admin)         # 管理消费方看全部


class EventsStreamTests(_ServerBase):
    """变更门铃 `GET /api/info/events`：replay / tail / 白名单 / 游标 / 保活 / 并发上限。"""

    def setUp(self):
        super().setUp()
        self._streams = []
        # 加速 tail / 心跳 / 轮换，用例秒级跑完
        for name, val in (("SSE_TAIL_POLL_SEC", 0.05), ("SSE_HEARTBEAT_SEC", 0.3),
                          ("SSE_ROTATION_SEC", 1.0)):
            patcher = mock.patch.object(hub_server, name, val)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        # 先关流、等门铃线程发现客户端已走（心跳 0.3s 内），再拆临时目录——
        # 否则残留线程会对着已删掉的库报错
        for resp in getattr(self, "_streams", []):
            resp.close()
        _wait_until(lambda: hub_server._streams._value == hub_server.SSE_MAX_STREAMS, timeout=3)
        self.httpd.daemon_threads = True
        super().tearDown()

    def _open_stream(self, token, since=None, headers=None, query=""):
        url = "http://127.0.0.1:%d/api/info/events" % self.port
        qs = (["since=%d" % since] if since is not None else []) + ([query] if query else [])
        if qs:
            url += "?" + "&".join(qs)
        req = urllib.request.Request(url, headers=dict(headers or {}))
        req.add_header("Authorization", "Bearer " + token)
        resp = urllib.request.urlopen(req, timeout=5)
        self._streams.append(resp)
        self.addCleanup(resp.close)
        return resp

    def _sync_extra_expo(self, n=1):
        """往样例里加一条新展览并同步 → expo_sample/exhibition 落一条 created 事件。"""
        data = payload()
        data["records"].append(dict(data["records"][0], rec_id="ex-2026-09%d" % n,
                                    name="门铃样例新展览 %d" % n))
        path = Path(self.tmp.name) / ("expo-plus-%d.json" % n)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.cfg["sources"]["expo_sample"]["path"] = str(path)
        res = info_hub.sync_source(self.store, self.cfg, "expo_sample", now=NOW)
        self.assertEqual(res["inserted"], 1, res)

    def test_events_stream_replay_ready_tail_change_and_watermark(self):
        hb = TOKENS["HIS_INFO_HB_TOKEN"]
        latest = self.store.latest_seq()
        self.assertGreater(latest, 2)
        # 快照带全局水位 latest_seq，客户端拿它开订阅
        snap = json.loads(self._get("/api/info/query?kind=exhibition", hb)[1])
        self.assertEqual(snap["latest_seq"], latest)
        resp = self._open_stream(hb, since=0)
        self.assertEqual(resp.headers.get("Content-Type"), "text/event-stream; charset=utf-8")
        self.assertEqual(resp.headers.get("X-Accel-Buffering"), "no")
        replayed = []
        while True:
            event, data, eid = _read_sse(resp)
            if event == "ready":
                break
            self.assertEqual(event, "change", (event, data))
            replayed.append(data)
            self.assertEqual(eid, data["seq"])
            # 闹钟只报「哪个源的哪类东西变了」，不带 item_id / 标题
            self.assertEqual(set(data), {"seq", "source", "kind", "op", "observed_at"})
        self.assertEqual(data, {"since": 0, "cursor": latest})
        self.assertEqual([e["seq"] for e in replayed],
                         [e["seq"] for e in self.store.events_after(0)])
        # 新变更落库 → tail 到 change 帧；快照水位同步前进
        self._sync_extra_expo()
        event, data, eid = _read_sse(resp)
        self.assertEqual(event, "change")
        self.assertEqual(data["seq"], latest + 1)
        self.assertEqual((data["source"], data["kind"], data["op"]),
                         ("expo_sample", "exhibition", "created"))
        self.assertEqual(eid, latest + 1)
        snap = json.loads(self._get("/api/info/query?kind=exhibition", hb)[1])
        self.assertEqual(snap["latest_seq"], latest + 1)

    def test_events_stream_auth_bad_since_cursor_ahead_and_overflow(self):
        hb = TOKENS["HIS_INFO_HB_TOKEN"]
        st, body = self._get("/api/info/events")
        self.assertEqual((st, json.loads(body)["error"]["code"]), (401, "UNAUTHORIZED"))
        for bad in ("abc", "-1", "1.5"):
            st, body = self._get("/api/info/events?since=" + bad, hb)
            self.assertEqual((st, json.loads(body)["error"]["code"]), (400, "BAD_SINCE"), bad)
        latest = self.store.latest_seq()
        # 游标领先本机水位（HA 漂到库更小的那台）：发 gap 后断开，不假装追平
        resp = self._open_stream(hb, since=latest + 100)
        event, data, _ = _read_sse(resp)
        self.assertEqual(event, "gap")
        self.assertEqual((data["reason"], data["since"], data["latest_seq"]),
                         ("cursor_ahead", latest + 100, latest))
        self.assertEqual(_read_sse(resp)[0], "eof")
        # since 缺省回落 Last-Event-ID（EventSource 自动重连带的是请求头）
        resp = self._open_stream(hb, headers={"Last-Event-ID": str(latest)})
        event, data, _ = _read_sse(resp)
        self.assertEqual((event, data), ("ready", {"since": latest, "cursor": latest}))
        # replay 超过单批上限 → gap，客户端取快照后带其 latest_seq 重连
        with mock.patch.object(hub_server, "SSE_MAX_EVENTS", 2):
            resp = self._open_stream(hb, since=0)
            event, data, _ = _read_sse(resp)
            self.assertEqual(event, "gap")
            self.assertEqual((data["reason"], data["limit"], data["latest_seq"]),
                             ("replay_overflow", 2, latest))

    def test_events_stream_respects_consumer_whitelist(self):
        hb_latest = self.store.latest_seq()
        self._sync_extra_expo()  # seq = hb_latest + 1（展览；voice 下面收窄后看不见）
        # voice 收窄成只看 article：展览源的变更不进它的门铃
        voice = next(c for c in self.cfg["consumers"] if c["name"] == "voice")
        voice["kinds"], voice["sources"] = ["article"], ["engineering_news"]
        visible = self.store.events_after(0, sources={"engineering_news"}, kinds={"article"})
        self.assertTrue(visible)
        resp = self._open_stream(TOKENS["HIS_INFO_VOICE_TOKEN"], since=0)
        replayed = []
        event, data, _ = _read_sse(resp)
        while event == "change":
            replayed.append(data)
            event, data, _ = _read_sse(resp)
        self.assertEqual(event, "ready", (event, data))
        self.assertEqual([e["seq"] for e in replayed], [e["seq"] for e in visible])
        # cursor 停在最后一个「自己看得见」的事件，不是全局水位
        self.assertEqual(data, {"since": 0, "cursor": visible[-1]["seq"]})
        self.assertLess(data["cursor"], self.store.latest_seq())
        # 管理员没有白名单：同一时刻看得到
        admin = self._open_stream(TOKENS["HIS_INFO_CONSOLE_TOKEN"], since=hb_latest + 1)
        event, data, _ = _read_sse(admin)
        self.assertEqual((event, data), ("ready", {"since": hb_latest + 1, "cursor": hb_latest + 1}))
        self._sync_extra_expo(2)  # seq = hb_latest + 2
        for _ in range(2):  # voice：跨两个心跳间隔（远超 tail 周期）只应看到 ping
            event, seen, _ = _read_sse(resp)
            self.assertEqual(event, "ping", (event, seen))
        event, data, _ = _read_sse(admin)
        self.assertEqual((event, data["seq"]), ("change", hb_latest + 2))

    def test_events_stream_per_connection_filter(self):
        """?source / ?kind 只在自己的白名单里再收窄：只关心某一源的连接不被别的源吵。"""
        hb = TOKENS["HIS_INFO_HB_TOKEN"]
        expo_only = self.store.events_after(0, sources={"expo_sample"}, kinds={"exhibition"})
        self.assertTrue(expo_only)
        # kind 可写别名；source + kind 同时给 = 同时满足（AND）
        resp = self._open_stream(hb, since=0, query="source=expo_sample&kind=" + quote("展会"))
        replayed = []
        event, data, _ = _read_sse(resp)
        while event == "change":
            replayed.append(data)
            event, data, _ = _read_sse(resp)
        self.assertEqual(event, "ready", (event, data))
        self.assertEqual([e["seq"] for e in replayed], [e["seq"] for e in expo_only])
        self.assertEqual(data["cursor"], expo_only[-1]["seq"])
        # 只看文章源的连接：展览的新变更不进来（只看到 ping）
        news = self._open_stream(hb, since=self.store.latest_seq(), query="source=engineering_news")
        event, data, _ = _read_sse(news)
        self.assertEqual(event, "ready", (event, data))
        self._sync_extra_expo()
        event, seen, _ = _read_sse(news)
        self.assertEqual(event, "ping", (event, seen))
        event, data, _ = _read_sse(resp)
        self.assertEqual((event, data["source"]), ("change", "expo_sample"))
        # 越权 / 名字不认识：响应头还没发，走普通 JSON 错误
        voice = next(c for c in self.cfg["consumers"] if c["name"] == "voice")
        voice["kinds"], voice["sources"] = ["article"], ["engineering_news"]
        vt = TOKENS["HIS_INFO_VOICE_TOKEN"]
        cases = [
            (hb, "source=nope", 400, "BAD_SOURCE"),
            (hb, "kind=nope", 400, "BAD_KIND"),
            (vt, "source=expo_sample", 403, "FORBIDDEN"),
            (vt, "kind=" + quote("展会"), 403, "FORBIDDEN"),
            (vt, "source=engineering_news,expo_sample", 403, "FORBIDDEN"),
        ]
        for token, query, status, code in cases:
            st, body = self._get("/api/info/events?" + query, token)
            self.assertEqual((st, json.loads(body)["error"]["code"]), (status, code), query)
        # 收窄后仍可用：voice 只订文章源
        resp2 = self._open_stream(vt, since=0, query="source=engineering_news&kind=" + quote("文章"))
        replayed = []
        event, data, _ = _read_sse(resp2)
        while event == "change":
            replayed.append(data)
            event, data, _ = _read_sse(resp2)
        self.assertEqual(event, "ready", (event, data))
        self.assertTrue(replayed)
        self.assertEqual({e["source"] for e in replayed}, {"engineering_news"})
        # 管理消费方没有白名单：过滤是纯收窄，不存在越权；不认识的照样 400
        admin = TOKENS["HIS_INFO_CONSOLE_TOKEN"]
        resp3 = self._open_stream(admin, since=0, query="source=expo_sample")
        replayed = []
        event, data, _ = _read_sse(resp3)
        while event == "change":
            replayed.append(data)
            event, data, _ = _read_sse(resp3)
        self.assertEqual([e["seq"] for e in replayed],
                         [e["seq"] for e in self.store.events_after(0, sources={"expo_sample"})])
        st, body = self._get("/api/info/events?source=nope", admin)
        self.assertEqual((st, json.loads(body)["error"]["code"]), (400, "BAD_SOURCE"))

    def test_events_stream_gap_when_replay_expired(self):
        """since 之后最早的一段已被保留期清掉 → gap(replay_expired)，不假装追平。"""
        hb = TOKENS["HIS_INFO_HB_TOKEN"]
        self.assertEqual(self.store.first_seq(), 1)
        conn = self.store._conn()
        try:
            with conn:
                conn.execute("DELETE FROM events WHERE seq <= 3")  # 模拟保留期清理
        finally:
            conn.close()
        self.assertEqual(self.store.first_seq(), 4)
        latest = self.store.latest_seq()
        resp = self._open_stream(hb, since=1)
        event, data, _ = _read_sse(resp)
        self.assertEqual(event, "gap")
        self.assertEqual((data["reason"], data["since"], data["latest_seq"]),
                         ("replay_expired", 1, latest))
        self.assertEqual(_read_sse(resp)[0], "eof")
        # since 正好停在最后一条被清掉的位置：不算缺口，从现存最早的续传
        resp = self._open_stream(hb, since=3)
        event, data, _ = _read_sse(resp)
        self.assertEqual((event, data["seq"]), ("change", 4))

    def test_events_stream_ping_rotation_and_stream_cap(self):
        hb = TOKENS["HIS_INFO_HB_TOKEN"]
        latest = self.store.latest_seq()
        resp = self._open_stream(hb, since=latest)
        saw_ping = False
        while True:
            event, data, _ = _read_sse(resp)
            if event == "bye":
                break
            if event == "ping":
                saw_ping = True
            else:
                self.assertEqual(event, "ready", (event, data))
        self.assertTrue(saw_ping)  # 无数据期间靠注释心跳保活
        self.assertEqual(data, {"reason": "rotation", "cursor": latest})
        self.assertEqual(_read_sse(resp)[0], "eof")
        # 并发长连接占满 → 新连接 503 JSON，不静默挂起
        cap = threading.BoundedSemaphore(1)
        cap.acquire()
        try:
            with mock.patch.object(hub_server, "_streams", cap):
                st, body = self._get("/api/info/events", hb)
            self.assertEqual((st, json.loads(body)["error"]["code"]), (503, "TOO_MANY_STREAMS"))
        finally:
            cap.release()


if __name__ == "__main__":
    unittest.main()


class RealSourceConnectorTests(unittest.TestCase):
    AIR_VIEW = {
        "ok": True, "version": "1", "name": "his-airmonitor-view",
        "air": {
            "bedroom": {"co2": 555, "pm25": 9, "temp": 21.7, "level": "优"},
            "source": "airmonitor", "source_ts": 1797497482,
            "linkage": {"advice": "可开窗通风", "ventilation": "optional",
                        "temp_suitable": True,
                        "reasons": ["室外 17.0℃ 低于室内 22.1℃，可开窗降温"],
                        "outdoor_weather": {"temperature": 17.0, "text": "多云"}},
        },
    }
    WEATHER = {
        "ok": True, "version": "1", "name": "his-airmonitor-view",
        "item": {
            "today": {"date": "2026-12-19", "high": 21, "low": 12, "text": "多云",
                      "precip": 10, "precip_mm": 0.0},
            "tomorrow": {"date": "2026-12-20", "high": 22, "low": 13, "text": "晴",
                         "precip": 0, "precip_mm": 0.0},
            "source": "airmonitor", "source_ts": 1797497482,
        },
        "upstreams": {"weather": {"state": "ok"}},
    }
    SCHEDULE = {
        "ok": True, "scope": "pending", "latest_seq": 219,
        "items": [
            {"id": "s1", "title": "交电费", "date": "2026-12-18", "list": "生活",
             "status": "待完成", "item_kind": "todo", "done": False,
             "updated_at": "2026-12-17T08:30:00+08:00"},
            {"id": "s2", "title": "预约体检", "date": "2026-12-20", "list": "健康",
             "status": "待完成", "item_kind": "todo", "done": False,
             "updated_at": "2026-12-17T08:20:00+08:00"},
        ],
    }

    @staticmethod
    def _cfg(tmp):
        def mutate(raw):
            raw["kinds"]["air"] = {
                "display_name": "空气", "aliases": ["空气", "空气质量"],
                "required": ["title", "summary"],
                "fields": {
                    "co2": {"label": "CO2", "type": "number", "unit": "ppm"},
                    "pm25": {"label": "PM2.5", "type": "number"},
                    "temp": {"label": "温度", "type": "number", "unit": "℃"},
                    "level": {"label": "等级", "type": "string"},
                    "advice": {"label": "通风建议", "type": "string"},
                },
                "time": {"mode": "point", "field": "updated_at"},
                "default_query": {"window": "all", "sort": "updated_at", "order": "desc",
                                  "limit": 5, "status": "active"},
                "voice_template": "{title}，{summary}",
                "card_fields": ["title", "summary", "attributes.level", "attributes.advice"],
            }
            raw["kinds"]["schedule"] = {
                "display_name": "待办", "aliases": ["日程", "待办", "计划", "任务"],
                "required": ["title", "summary"],
                "fields": {
                    "date": {"label": "日期", "type": "string"},
                    "list": {"label": "清单", "type": "string"},
                    "status": {"label": "状态", "type": "string"},
                    "done": {"label": "完成", "type": "bool"},
                },
                "time": {"mode": "point", "field": "updated_at"},
                "default_query": {"window": "all", "sort": "updated_at", "order": "desc",
                                  "limit": 20, "status": "active"},
                "voice_template": "{title}（{attributes.date}，{attributes.list}）",
                "card_fields": ["title", "attributes.date", "attributes.list", "attributes.status"],
            }
            raw["sources"]["air_view"] = {
                "kind": "air", "connector": "his_air_view", "sync_mode": "snapshot",
                "enabled": True, "url": "http://unit-air/api/view",
                "scope": "airmonitor_view:rooms", "token_env": "TEST_HIS_AM_TOKEN",
                "projection": True, "timeout_s": 2,
            }
            raw["sources"]["schedule_view"] = {
                "kind": "schedule", "connector": "his_schedule_view", "sync_mode": "snapshot",
                "enabled": True, "url": "http://unit-sched/api/schedule?scope=pending",
                "scope": "schedule_view:pending", "token_env": "TEST_HIS_VIEW_TOKEN",
                "projection": True, "timeout_s": 2,
            }
            # 天气（空气视图 /api/weather）与摩天轮只读投影：kind / mapping / 预设直接取样例配置，
            # 顺带验证样例本身可用
            real = json.loads((HUB_DIR / "config.real-sources.example.json").read_text(encoding="utf-8"))
            raw["kinds"]["show"] = copy.deepcopy(real["kinds"]["show"])
            raw["kinds"]["weather"] = copy.deepcopy(real["kinds"]["weather"])
            raw["presets"]["home_weather"] = copy.deepcopy(real["presets"]["home_weather"])
            raw["presets"]["discount_shows"] = copy.deepcopy(real["presets"]["discount_shows"])
            raw["sources"]["weather_view"] = {
                "kind": "weather", "connector": "his_weather_view", "sync_mode": "snapshot",
                "enabled": True, "url": "http://unit-air/api/weather",
                "scope": "airmonitor_view:forecast", "token_env": "TEST_HIS_AM_TOKEN",
                "timeout_s": 2,
            }
            raw["sources"]["shows_motianlun"] = copy.deepcopy(real["sources"]["shows_motianlun"])
            raw["sources"]["shows_motianlun"].update(
                enabled=True, path=str(HUB_DIR / "samples" / "motianlun-shows.json"))
            for c in raw["consumers"]:
                if not c.get("admin"):
                    c["kinds"].extend(["air", "schedule", "weather", "show"])
                    c["sources"].extend(["air_view", "schedule_view", "weather_view",
                                         "shows_motianlun"])
                    c["fields"].extend([
                        "attributes.roon" if False else "attributes.date",
                        "attributes.list", "attributes.status", "attributes.done",
                        "attributes.co2", "attributes.pm25", "attributes.temp",
                        "attributes.level", "attributes.advice",
                        "attributes.today", "attributes.tomorrow",
                        "attributes.date_text", "attributes.venue", "attributes.price",
                        "attributes.discount", "attributes.min_price",
                        "attributes.yield_to_feishu", "attributes.feishu_price",
                    ])
        return make_cfg(tmp, mutate)

    def test_air_view_projection_freshness_and_failure_preserve(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(tmp)
            store = info_hub.InfoStore(cfg["db_path"])
            calls = []
            env = {"TEST_HIS_AM_TOKEN": "am-secret", "TEST_HIS_VIEW_TOKEN": "view-secret", **TOKENS}
            patcher = mock.patch.dict(os.environ, env)
            patcher.start()
            self.addCleanup(patcher.stop)

            def fake_get(url, timeout=8, headers=None):
                calls.append((url, headers))
                return 200, json.dumps(self.AIR_VIEW, ensure_ascii=False).encode(), {}

            with mock.patch.dict(os.environ, env):
                with mock.patch.object(info_hub, "_http_get", side_effect=fake_get):
                    res = info_hub.sync_source(store, cfg, "air_view", now=NOW)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["inserted"], 1)
            self.assertEqual(calls[0][0], "http://unit-air/api/view")
            self.assertEqual(calls[0][1]["Authorization"], "Bearer am-secret")
            hb = info_hub.consumer_from_token(cfg, TOKENS["HIS_INFO_HB_TOKEN"])
            r = info_hub.query_items(store, cfg, hb, raw_params={"kind": "空气质量"}, now=NOW)
            self.assertEqual(r["count"], 1)
            it = r["items"][0]
            self.assertEqual(it["title"], "卧室空气")
            self.assertIn("CO2 555", it["summary"])
            self.assertIn("PM2.5 9", it["summary"])
            self.assertEqual(it["attributes"]["level"], "优")
            self.assertEqual(it["attributes"]["advice"], "可开窗通风")
            # 不编造缺失字段（如 aqi/humidity）
            self.assertNotIn("aqi", it["attributes"])
            self.assertNotIn("humidity", it["attributes"])
            # 同内容重复拉取不新建事件
            with mock.patch.dict(os.environ, env), \
                 mock.patch.object(info_hub, "_http_get", side_effect=fake_get):
                res2 = info_hub.sync_source(store, cfg, "air_view", now="2026-12-17T09:10:00+08:00")
            self.assertTrue(res2["ok"], res2)
            self.assertEqual(res2["unchanged"], 1)
            self.assertEqual(res2["events"], 0)
            # 开窗联动整体透传：通风高亮 / reasons / 室外天气角标都在 attributes.linkage，
            # 与视图的 air.linkage 完全一致（不重算、不裁剪）
            self.assertEqual(it["attributes"]["linkage"], self.AIR_VIEW["air"]["linkage"])
            # 联动变了（optional → recommended）才算一次更新：落一条事件，门铃会响
            changed = json.loads(json.dumps(self.AIR_VIEW))
            changed["air"]["linkage"]["ventilation"] = "recommended"
            with mock.patch.dict(os.environ, env), \
                 mock.patch.object(info_hub, "_http_get", side_effect=lambda *a, **kw: (
                     200, json.dumps(changed, ensure_ascii=False).encode("utf-8"), {})):
                res3 = info_hub.sync_source(store, cfg, "air_view", now="2026-12-17T09:15:00+08:00")
            self.assertTrue(res3["ok"], res3)
            self.assertEqual((res3["updated"], res3["events"]), (1, 1))
            r3 = info_hub.query_items(store, cfg, hb, raw_params={"kind": "air"},
                                      now="2026-12-17T09:15:00+08:00")
            self.assertEqual(r3["items"][0]["attributes"]["linkage"]["ventilation"], "recommended")
            self.assertEqual(r3["latest_seq"], store.latest_seq())  # 快照带事件水位
            # 字段白名单照旧：语音消费方没配 attributes.linkage，就看不到
            voice = info_hub.consumer_from_token(cfg, TOKENS["HIS_INFO_VOICE_TOKEN"])
            v = info_hub.query_items(store, cfg, voice, raw_params={"kind": "空气"},
                                     now="2026-12-17T09:15:00+08:00")
            self.assertEqual(v["items"][0]["attributes"]["advice"], "可开窗通风")
            self.assertNotIn("linkage", v["items"][0]["attributes"])
            # 上游故障：保留最后成功值，标 stale
            with mock.patch.dict(os.environ, env), \
                 mock.patch.object(info_hub, "_http_get",
                                   side_effect=info_hub.IngestError("HTTP_ERROR", "down")):
                bad = info_hub.sync_source(store, cfg, "air_view", now="2026-12-17T09:20:00+08:00")
            self.assertFalse(bad["ok"])
            r2 = info_hub.query_items(store, cfg, hb, raw_params={"kind": "air"},
                                      now="2026-12-17T09:20:00+08:00")
            self.assertEqual(r2["count"], 1)
            self.assertEqual(r2["sources"]["air_view"]["state"], "stale")

    def test_schedule_view_projection_view_exit_latest_seq_and_voice_date_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(tmp)
            store = info_hub.InfoStore(cfg["db_path"])
            env = {"TEST_HIS_AM_TOKEN": "am-secret", "TEST_HIS_VIEW_TOKEN": "view-secret", **TOKENS}
            patcher = mock.patch.dict(os.environ, env)
            patcher.start()
            self.addCleanup(patcher.stop)

            def fake_get(url, timeout=8, headers=None):
                return 200, json.dumps(self.SCHEDULE, ensure_ascii=False).encode(), {}

            with mock.patch.dict(os.environ, env), \
                 mock.patch.object(info_hub, "_http_get", side_effect=fake_get):
                res = info_hub.sync_source(store, cfg, "schedule_view", now=NOW)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["inserted"], 2)
            st = store.get_source_state("schedule_view")
            self.assertEqual(json.loads(st["cursor_json"])["latest_seq"], 219)
            hb = info_hub.consumer_from_token(cfg, TOKENS["HIS_INFO_HB_TOKEN"])
            r = info_hub.query_items(store, cfg, hb, raw_params={"kind": "待办"}, now=NOW)
            self.assertEqual([i["title"] for i in r["items"]], ["交电费", "预约体检"])
            voice = info_hub.consumer_from_token(cfg, TOKENS["HIS_INFO_VOICE_TOKEN"])
            ans = info_hub.render_voice_answer(store, cfg, voice, raw_params={"kind": "日程"}, now=NOW)
            self.assertIn("交电费", ans["answer"])
            self.assertIn("12月18日", ans["answer"])
            self.assertNotIn("2026-12-18", ans["answer"])
            # 下一轮视图为空：移出视图用 view_exit 事件，不冒充 DS 删除
            with mock.patch.dict(os.environ, env), \
                 mock.patch.object(info_hub, "_http_get",
                                   side_effect=lambda *a, **kw: (200, b'{"ok": true, "latest_seq": 220, "items": []}', {})):
                res2 = info_hub.sync_source(store, cfg, "schedule_view", now="2026-12-17T09:30:00+08:00")
            self.assertTrue(res2["ok"], res2)
            self.assertEqual(res2["tombstoned"], 2)
            r2 = info_hub.query_items(store, cfg, hb, raw_params={"kind": "schedule"},
                                      now="2026-12-17T09:30:00+08:00")
            self.assertEqual(r2["count"], 0)
            import sqlite3
            conn = sqlite3.connect(cfg["db_path"])
            try:
                ops = [row[0] for row in conn.execute(
                    "SELECT op FROM events WHERE source='schedule_view' ORDER BY seq").fetchall()]
            finally:
                conn.close()
            self.assertIn("view_exit", ops)
            # 畸形/部分响应拒收并保旧
            with mock.patch.dict(os.environ, env), \
                 mock.patch.object(info_hub, "_http_get", side_effect=fake_get):
                info_hub.sync_source(store, cfg, "schedule_view", now="2026-12-17T09:40:00+08:00")
            with mock.patch.dict(os.environ, env), \
                 mock.patch.object(info_hub, "_http_get",
                                   side_effect=lambda *a, **kw: (200, b'{"items": [{"id": "bad"}]}', {})):
                bad = info_hub.sync_source(store, cfg, "schedule_view", now="2026-12-17T09:50:00+08:00")
            self.assertFalse(bad["ok"])
            r3 = info_hub.query_items(store, cfg, hb, raw_params={"kind": "schedule"},
                                      now="2026-12-17T09:50:00+08:00")
            self.assertEqual(r3["count"], 2)

    def test_weather_view_projection_passthrough_stale_and_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(tmp)
            store = info_hub.InfoStore(cfg["db_path"])
            env = {"TEST_HIS_AM_TOKEN": "am-secret", "TEST_HIS_VIEW_TOKEN": "view-secret", **TOKENS}
            patcher = mock.patch.dict(os.environ, env)
            patcher.start()
            self.addCleanup(patcher.stop)
            calls = []

            def view(payload):
                def fake_get(url, timeout=8, headers=None):
                    calls.append((url, headers))
                    return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8"), {}
                return mock.patch.object(info_hub, "_http_get", side_effect=fake_get)

            hb = info_hub.consumer_from_token(cfg, TOKENS["HIS_INFO_HB_TOKEN"])
            with view(self.WEATHER) as p:
                p.start()
                res = info_hub.sync_source(store, cfg, "weather_view", now=NOW)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["inserted"], 1)
            self.assertEqual((calls[0][0], calls[0][1]["Authorization"]),
                             ("http://unit-air/api/weather", "Bearer am-secret"))
            r = info_hub.query_items(store, cfg, hb, raw_params={"kind": "天气"}, now=NOW)
            self.assertEqual(r["count"], 1)
            it = r["items"][0]
            self.assertEqual((it["source"], it["kind"], it["id"], it["title"]),
                             ("weather_view", "weather", "forecast", "天气预报"))
            # today / tomorrow 原样透传，形状与视图一致；正常时没有 stale
            self.assertEqual(it["attributes"]["today"], self.WEATHER["item"]["today"])
            self.assertEqual(it["attributes"]["tomorrow"], self.WEATHER["item"]["tomorrow"])
            self.assertEqual(it["attributes"]["source"], "airmonitor")
            self.assertNotIn("stale", it["attributes"])
            self.assertEqual(it["summary"], "今天 多云 12~21℃ 降水概率 10%；明天 晴 13~22℃ 降水概率 0%")
            self.assertEqual(it["updated_at"], info_hub.parse_dt(1797497482))  # source_ts 是预报发布时间
            # 预设与语音模板都指向同一条
            p = info_hub.query_items(store, cfg, hb, preset_name="home_weather", now=NOW)
            self.assertEqual((p["count"], p["query"]["preset"]), (1, "home_weather"))
            voice = info_hub.consumer_from_token(cfg, TOKENS["HIS_INFO_VOICE_TOKEN"])
            ans = info_hub.render_voice_answer(store, cfg, voice, raw_params={"kind": "天气预报"},
                                               now=NOW)
            self.assertIn("今天 多云 12~21℃", ans["answer"])
            # 视图降级：stale 标记透传，消费方知道这是最后一次成功值
            degraded = json.loads(json.dumps(self.WEATHER))
            degraded["item"]["stale"] = True
            with view(degraded) as p:
                p.start()
                res2 = info_hub.sync_source(store, cfg, "weather_view", now="2026-12-17T09:10:00+08:00")
            self.assertEqual((res2["ok"], res2["updated"]), (True, 1))
            self.assertIs(info_hub.query_items(store, cfg, hb, raw_params={"kind": "天气"},
                                               now="2026-12-17T09:10:00+08:00")["items"][0]
                          ["attributes"].get("stale"), True)
            # 上游没有今日预报：不编造，保留上一份并把这一个源标 stale（空气读数不受影响）
            with view({"ok": True, "item": None}) as p:
                p.start()
                bad = info_hub.sync_source(store, cfg, "weather_view", now="2026-12-17T09:20:00+08:00")
            self.assertFalse(bad["ok"])
            self.assertIn("NO_DATA", bad["error"])
            r2 = info_hub.query_items(store, cfg, hb, raw_params={"kind": "天气"},
                                      now="2026-12-17T09:20:00+08:00")
            self.assertEqual(r2["count"], 1)
            self.assertEqual(r2["sources"]["weather_view"]["state"], "stale")

    def test_motianlun_snapshot_source_mapping_yield_flag_and_tombstone(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, TOKENS):
            cfg = self._cfg(tmp)   # shows_motianlun.path → samples/motianlun-shows.json（读文件，不需要上游令牌）
            store = info_hub.InfoStore(cfg["db_path"])
            hb = info_hub.consumer_from_token(cfg, TOKENS["HIS_INFO_HB_TOKEN"])
            res = info_hub.sync_source(store, cfg, "shows_motianlun", now=NOW)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["inserted"], 4)
            r = info_hub.query_items(store, cfg, hb, raw_params={"source": "shows_motianlun"},
                                     now=NOW)
            # 默认只看 active：已结束的那场被 expires_at 挡在外面
            self.assertEqual(r["count"], 3)
            by_title = {i["title"]: i for i in r["items"]}
            kept = by_title["卡农 · 经典名曲音乐会"]
            self.assertEqual(kept["kind"], "show")   # 与飞书活动速报同一个 kind、不同 source
            self.assertEqual(kept["summary"], "12月20日-12月29日 · 深圳音乐厅 · ¥166 起 · 6.2折起")
            self.assertEqual(kept["attributes"]["date_text"], "12月20日-12月29日")
            self.assertEqual((kept["attributes"]["venue"], kept["attributes"]["price"]),
                             ("深圳音乐厅", "¥166 起"))
            self.assertEqual((kept["attributes"]["min_price"], kept["attributes"]["discount"]),
                             (166, "6.2折起"))
            self.assertEqual(kept["tags"], ["6.2折起", "≤¥200"])
            self.assertEqual(kept["expires_at"], "2026-12-29T23:59:59+08:00")
            self.assertTrue(kept["url"].startswith("https://www.motianlun.cn/show/6001?name="))
            # 两源各留各的事实：让位给飞书速报的场次带着标记和对方价
            self.assertIs(kept["attributes"]["yield_to_feishu"], False)
            self.assertNotIn("feishu_price", kept["attributes"])
            yielded = by_title["《爱乐之城》经典电影作品音乐会"]
            self.assertIs(yielded["attributes"]["yield_to_feishu"], True)
            self.assertEqual(yielded["attributes"]["feishu_price"], 50)
            # 预设只看摩天轮源（recent_shows 在样例配置里收窄到速报源，不被摩天轮刷屏——生产验证时核对）
            p = info_hub.query_items(store, cfg, hb, preset_name="discount_shows", now=NOW)
            self.assertEqual((p["count"], p["query"]["source"]), (3, "shows_motianlun"))
            # 快照里少了两场：完整快照语义 → 判下架（tombstone）
            doc = json.loads((HUB_DIR / "samples" / "motianlun-shows.json").read_text(encoding="utf-8"))
            doc["items"] = [i for i in doc["items"] if i["id"] == "6001"]
            path = Path(tmp) / "shows-snapshot.json"
            path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            cfg["sources"]["shows_motianlun"]["path"] = str(path)
            res2 = info_hub.sync_source(store, cfg, "shows_motianlun", now="2026-12-17T09:10:00+08:00")
            self.assertTrue(res2["ok"], res2)
            self.assertEqual(res2["tombstoned"], 3)
            self.assertEqual(info_hub.query_items(store, cfg, hb, preset_name="discount_shows",
                                                  now="2026-12-17T09:10:00+08:00")["count"], 1)
            # 快照文件缺失 / 损坏：保旧并标 stale，不把「读不到」当成「都下架了」
            for content in (None, "{not json"):
                if content is None:
                    path.unlink()
                else:
                    path.write_text(content, encoding="utf-8")
                bad = info_hub.sync_source(store, cfg, "shows_motianlun",
                                           now="2026-12-17T09:20:00+08:00")
                self.assertFalse(bad["ok"], (content, bad))
            r3 = info_hub.query_items(store, cfg, hb, preset_name="discount_shows",
                                      now="2026-12-17T09:20:00+08:00")
            self.assertEqual((r3["count"], r3["sources"]["shows_motianlun"]["state"]), (1, "stale"))


class EventsRetentionTests(unittest.TestCase):
    """门铃事件保留期：events 只服务续传，过期即删；配置项有默认值且校验类型。"""

    def test_purge_events_before_and_daily_helper(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            store = info_hub.InfoStore(cfg["db_path"])
            info_hub.sync_all(store, cfg, now=NOW)  # 2026-12-17 09:00
            total = len(store.events_after(0, limit=1000))
            self.assertGreater(total, 2)
            self.assertEqual(store.purge_events_before("2026-12-01T00:00:00+08:00"), 0)  # 全在期内
            self.assertEqual(store.purge_events_before(NOW), 0)  # 早于才算，边界那条留着
            # 每日清理（真实「现在」比 NOW 晚好几天）：保留 1 天 → 全清；0 = 不清理
            self.assertEqual(hub_server._purge_events_daily(store, 0), 0)
            self.assertEqual(hub_server._purge_events_daily(store, 1), total)
            self.assertEqual((store.first_seq(), store.latest_seq(), store.events_after(0)), (0, 0, []))
            # 清掉之后 seq 不回用（AUTOINCREMENT）：新事件接着往后排
            data = payload()
            data["records"].append(dict(data["records"][0], rec_id="ex-2026-retention",
                                        name="保留期样例新展览"))
            path = Path(tmp) / "expo-plus.json"
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            cfg["sources"]["expo_sample"]["path"] = str(path)
            res = info_hub.sync_source(store, cfg, "expo_sample", now=NOW)
            self.assertEqual(res["inserted"], 1, res)
            self.assertGreater(store.first_seq(), total)

    def test_retention_config_default_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(make_cfg(tmp)["server"]["events_retention_days"], 30)
            self.assertEqual(make_cfg(
                tmp, lambda r: r["server"].__setitem__("events_retention_days", 0))
                ["server"]["events_retention_days"], 0)  # 0 = 不清理，合法
            for bad in ("30", -1, True, 1.5):
                with self.assertRaises(info_hub.ConfigError):
                    make_cfg(tmp, lambda r: r["server"].__setitem__("events_retention_days", bad))

    def test_scheduler_loop_purges_events_once_per_day_even_without_fact(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            store = info_hub.InfoStore(cfg["db_path"])
            stop = threading.Event()
            with mock.patch.object(hub_server, "_purge_events_daily", return_value=0) as purge:
                th = threading.Thread(target=hub_server._scheduler_loop, args=(cfg, store, stop),
                                      daemon=True)
                th.start()
                try:
                    self.assertTrue(_wait_until(lambda: purge.call_count >= 1))
                    time.sleep(0.5)  # 同一天内只跑一次
                    self.assertEqual(purge.call_count, 1)
                    purge.assert_called_once_with(store, 30)
                finally:
                    stop.set()
                    th.join(3)


class _FakeUpstreamSSE(BaseHTTPRequestHandler):
    """假上游 SSE：第 1 条连接发一帧 change 后关连接，之后的连接发 bye 后关连接。"""

    def do_GET(self):
        self.server.seen.append({"path": self.path, "auth": self.headers.get("Authorization")})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"retry: 3000\n\n: ping\n\n")
        if len(self.server.seen) == 1:
            self.wfile.write(b'id: 220\nevent: change\ndata: {"seq": 220}\n\n')
        else:
            self.wfile.write(b'event: bye\ndata: {"reason": "rotation"}\n\n')
        self.wfile.flush()

    def log_message(self, fmt, *args):
        pass


class WakeSubscriberTests(unittest.TestCase):
    """上游变更订阅（source.wake）：帧只当闹钟，叫醒调度立刻拉快照；轮询仍是兜底。"""

    ENV = {"TEST_HIS_VIEW_TOKEN": "view-secret"}

    def _upstream(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FakeUpstreamSSE)
        httpd.daemon_threads = True
        httpd.seen = []
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd

    @staticmethod
    def _cfg(tmp, wake_url):
        cfg = RealSourceConnectorTests._cfg(tmp)
        for sid in ("expo_sample", "engineering_news", "air_view"):
            cfg["sources"][sid]["enabled"] = False
        cfg["sources"]["schedule_view"]["wake"] = {
            "url": wake_url, "token_env": "TEST_HIS_VIEW_TOKEN"}
        return cfg

    @staticmethod
    def _run_subscriber(cfg, store, wakes):
        stop = threading.Event()
        th = threading.Thread(
            target=hub_server._wake_subscriber,
            args=(cfg, store, "schedule_view", wakes.append, stop), daemon=True)
        th.start()
        return th, stop

    def test_wake_subscriber_resumes_from_cursor_and_requests_sync(self):
        upstream = self._upstream()
        snapshot = (200, json.dumps(RealSourceConnectorTests.SCHEDULE, ensure_ascii=False)
                    .encode("utf-8"), {})
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, self.ENV), \
             mock.patch.object(info_hub, "_http_get", return_value=snapshot):
            cfg = self._cfg(tmp, "http://127.0.0.1:%d/api/schedule/events"
                            % upstream.server_address[1])
            store = info_hub.InfoStore(cfg["db_path"])
            self.assertTrue(info_hub.sync_source(store, cfg, "schedule_view", now=NOW)["ok"])
            wakes = []
            th, stop = self._run_subscriber(cfg, store, wakes)
            try:
                self.assertTrue(_wait_until(lambda: len(wakes) >= 3), (wakes, upstream.seen))
            finally:
                stop.set()
                th.join(3)
            self.assertFalse(th.is_alive())  # stop 后线程收得住
        # 连上即请求一次；第 1 条连接的 change 帧再一次；bye 后重连（第 2 条）又一次
        self.assertEqual(len(wakes), 3, upstream.seen)
        self.assertEqual(len(upstream.seen), 2)
        # 续传游标 = 本源上次快照存的 latest_seq（不从头 replay 到溢出）；令牌只从 env 读
        self.assertEqual(upstream.seen[0]["path"], "/api/schedule/events?since=219")
        self.assertEqual(upstream.seen[0]["auth"], "Bearer view-secret")

    def test_wake_subscriber_without_cursor_or_upstream_only_requests_sync(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()  # 端口随即空出 = 上游不在
        url = "http://127.0.0.1:%d/api/schedule/events" % port
        snapshot = (200, json.dumps(RealSourceConnectorTests.SCHEDULE).encode("utf-8"), {})
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, self.ENV):
            cfg = self._cfg(tmp, url)
            store = info_hub.InfoStore(cfg["db_path"])
            # 还没成功拉过快照：先等首轮同步写出游标（这里把等待压到 0.1s），
            # 等不到才叫醒调度去拉——不连上游
            reqs, stop_evt = [], threading.Event()
            with mock.patch.object(hub_server, "WAKE_CURSOR_WAIT_SEC", 0.1):
                err = hub_server._wake_connect_once(
                    store, "schedule_view", url, "TEST_HIS_VIEW_TOKEN", reqs.append, stop_evt)
            self.assertEqual((err, reqs), ("no cursor yet", ["schedule_view"]))
            # 有游标但上游连不上：每次重试都补拉一次（轮询兜底之外再兜一层），线程不退出
            with mock.patch.object(info_hub, "_http_get", return_value=snapshot):
                self.assertTrue(info_hub.sync_source(store, cfg, "schedule_view", now=NOW)["ok"])
            wakes = []
            th, stop = self._run_subscriber(cfg, store, wakes)
            try:
                self.assertTrue(_wait_until(lambda: len(wakes) >= 2), wakes)
                self.assertTrue(th.is_alive())
            finally:
                stop.set()
                th.join(3)
            self.assertFalse(th.is_alive())

    def test_wake_connect_waits_for_first_sync_cursor(self):
        """冷启动：订阅线程先于首轮同步启动时不抢拉，等游标写出来再连。"""
        upstream = self._upstream()
        snapshot = (200, json.dumps(RealSourceConnectorTests.SCHEDULE).encode("utf-8"), {})
        url = "http://127.0.0.1:%d/api/schedule/events" % upstream.server_address[1]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, self.ENV), \
             mock.patch.object(info_hub, "_http_get", return_value=snapshot), \
             mock.patch.object(hub_server, "WAKE_CURSOR_WAIT_SEC", 5.0):
            cfg = self._cfg(tmp, url)
            store = info_hub.InfoStore(cfg["db_path"])
            wakes, stop_evt = [], threading.Event()
            th = threading.Thread(
                target=hub_server._wake_connect_once,
                args=(store, "schedule_view", url, "TEST_HIS_VIEW_TOKEN", wakes.append, stop_evt),
                daemon=True)
            th.start()
            time.sleep(0.5)  # 此时还没有游标：既不连上游，也不叫醒调度重复拉
            self.assertEqual((upstream.seen, wakes), ([], []))
            self.assertTrue(info_hub.sync_source(store, cfg, "schedule_view", now=NOW)["ok"])
            th.join(5)
            self.assertFalse(th.is_alive())
        # 首轮同步落地后拿它的 latest_seq 续连；连上请求一次、change 帧再一次
        self.assertEqual(wakes, ["schedule_view", "schedule_view"])
        self.assertEqual(upstream.seen[0]["path"], "/api/schedule/events?since=219")


class FeishuConnectorTests(unittest.TestCase):
    """真实飞书源（展览多维表 / 活动速报 docx / 游戏全表 docx）离线用例：假 HTTP，不联网。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = self._make_cfg(self.tmp.name)
        self.store = info_hub.InfoStore(self.cfg["db_path"])
        self.env = mock.patch.dict(os.environ, {
            **TOKENS, "FEISHU_APP_ID": "cli_test", "FEISHU_APP_SECRET": "sec_test",
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def _make_cfg(self, tmp, mutate=None):
        raw = json.loads((HUB_DIR / "config.real-sources.example.json").read_text(encoding="utf-8"))
        raw["db_path"] = str(Path(tmp) / "info.db")
        for s in raw["sources"].values():
            if s.get("path"):
                s["path"] = str(HUB_DIR / s["path"])
            s["enabled"] = s.get("id") == "noop"
        raw["sources"]["expo_feishu"]["app_token"] = "app_test"
        raw["sources"]["expo_feishu"]["table_id"] = "tbl_test"
        raw["sources"]["culture_feishu"]["doc_token"] = "doc_culture"
        raw["sources"]["games_feishu"]["doc_token"] = "doc_games"
        if mutate:
            mutate(raw)
        return info_hub.validate_config(raw, str(tmp))

    def _rec(self, rid, **fields):
        return {"record_id": rid, "fields": fields}

    def test_config_rejects_malformed_feishu_sources(self):
        cases = [
            lambda r: r["sources"]["expo_feishu"].pop("app_token"),
            lambda r: r["sources"]["culture_feishu"].pop("doc_token"),
            lambda r: r["sources"]["expo_feishu"].update({"sync_mode": "delta"}),
            lambda r: r["sources"]["expo_feishu"].update({"path": "x.json"}),
            lambda r: r["sources"]["games_feishu"].update({"poll_every_s": 1}),
            lambda r: r["sources"]["expo_feishu"]["mapping"]["updated_at"].update({"epoch_unit": "ns"}),
            lambda r: r["sources"]["expo_feishu"]["mapping"]["status"].update({"map": ["x"]}),
        ]
        for i, mutate in enumerate(cases):
            with self.subTest(i=i), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(info_hub.ConfigError):
                    self._make_cfg(tmp, mutate)

    def test_bitable_mapping_epoch_ms_value_map_defaults_and_dash(self):
        recs = [
            self._rec(
                "rec_active", 活动名称="城市摄影年展", 活动简介="", 更新时间=1797451758000,
                活动开始时间=1797350400000, 活动结束时间=1802620800000, 展览状态="展览中",
                活动链接={"link": "https://example.org/expo/a", "text": "详情"},
                场馆="南山创意园 B 馆", 城市="深圳", 收费信息="免费",
            ),
            self._rec(
                "rec_ignored", 活动名称="不关注的展", 活动简介="旧展", 更新时间=1797451758000,
                活动开始时间=1797350400000, 活动结束时间=1802620800000, 展览状态="不关注",
                活动链接="https://example.org/expo/b", 场馆="旧馆", 城市="香港", 收费信息="",
            ),
            self._rec(
                "rec_ended", 活动名称="已结束的展", 活动简介="结束", 更新时间=1797451758000,
                活动开始时间=1700000000000, 活动结束时间=1702000000000, 展览状态="已结束",
                活动链接="https://example.org/expo/c", 场馆="旧馆 2", 城市="深圳", 收费信息="收费",
            ),
        ]
        res = info_hub.sync_feishu_bitable(self.store, self.cfg, "expo_feishu", now=NOW, records=recs)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["inserted"], 3)
        hb = info_hub.consumer_from_token(self.cfg, TOKENS["HIS_INFO_HB_TOKEN"])
        r = info_hub.query_items(self.store, self.cfg, hb, raw_params={"kind": "展览"}, now=NOW)
        self.assertEqual([i["id"] for i in r["items"]], ["rec_active"])
        it = r["items"][0]
        self.assertEqual(it["summary"], "暂无简介")
        self.assertEqual(it["url"], "https://example.org/expo/a")
        self.assertEqual(it["attributes"]["venue"], "南山创意园 B 馆")
        self.assertEqual(it["attributes"]["city"], "深圳")
        self.assertEqual(it["attributes"]["price"], "免费")
        # ms 时间戳按秒换算后落到 2026 年（不是 1970 年）
        self.assertTrue(it["updated_at"].startswith("2026-"))
        self.assertTrue(it["start_at"].startswith("2026-"))
        admin = info_hub.consumer_from_token(self.cfg, TOKENS["HIS_INFO_CONSOLE_TOKEN"])
        allr = info_hub.query_items(self.store, self.cfg, admin,
                                    raw_params={"kind": "exhibition", "status": "active,cancelled,expired", "limit": "50"}, now=NOW)
        byid = {i["id"]: i for i in allr["items"]}
        self.assertEqual(byid["rec_ignored"]["status"], "cancelled")
        self.assertEqual(byid["rec_ignored"]["attributes"]["price"], "未标注")
        self.assertEqual(byid["rec_ended"]["status"], "expired")
        # 重复同步无变化
        res2 = info_hub.sync_feishu_bitable(self.store, self.cfg, "expo_feishu",
                                           now="2026-12-17T09:10:00+08:00", records=recs)
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(res2["unchanged"], 3)
        self.assertEqual(res2["events"], 0)

    def test_bitable_fetch_full_pagination_and_incomplete_preserves_old(self):
        calls = []

        def fake_post(url, payload, timeout=8, headers=None):
            calls.append(("POST", url, payload))
            self.assertIn("/tenant_access_token/internal", url)
            return 200, json.dumps({"code": 0, "tenant_access_token": "t-abc"}).encode(), {}

        state = {"mode": "ok"}

        def fake_get(url, timeout=8, headers=None):
            calls.append(("GET", url, headers))
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(url).query)
            if state["mode"] == "ok":
                if not q.get("page_token"):
                    return 200, json.dumps({
                        "code": 0, "data": {"items": [self._rec(
                            "rec1", 活动名称="展一", 活动简介="简介", 更新时间=1797451758000,
                            活动开始时间=1797350400000, 活动结束时间=1802620800000,
                            展览状态="展览中", 活动链接={"link": "https://e/1"},
                            场馆="馆一", 城市="深圳", 收费信息="免费")],
                            "has_more": True, "page_token": "p2", "total": 2},
                    }, ensure_ascii=False).encode(), {}
                self.assertEqual(q.get("page_token"), ["p2"])
                return 200, json.dumps({
                    "code": 0, "data": {"items": [self._rec(
                        "rec2", 活动名称="展二", 活动简介="简介2", 更新时间=1797451758000,
                        活动开始时间=1797350400000, 活动结束时间=1802620800000,
                        展览状态="即将开始", 活动链接="https://e/2",
                        场馆="馆二", 城市="深圳", 收费信息="收费")],
                        "has_more": False, "total": 2},
                }, ensure_ascii=False).encode(), {}
            # total 不一致：应判不完整并保留旧快照
            return 200, json.dumps({
                "code": 0, "data": {"items": [self._rec(
                    "rec1", 活动名称="展一改", 活动简介="简介", 更新时间=1797451758000,
                    活动开始时间=1797350400000, 活动结束时间=1802620800000,
                    展览状态="展览中", 活动链接="https://e/1",
                    场馆="馆一", 城市="深圳", 收费信息="免费")],
                    "has_more": False, "total": 5},
            }, ensure_ascii=False).encode(), {}

        with mock.patch.object(info_hub, "_http_post_json", side_effect=fake_post), \
             mock.patch.object(info_hub, "_http_get", side_effect=fake_get):
            res = info_hub.sync_feishu_bitable(self.store, self.cfg, "expo_feishu", now=NOW)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["inserted"], 2)
            get_calls = [c for c in calls if c[0] == "GET"]
            self.assertEqual(len(get_calls), 2)
            self.assertEqual(get_calls[0][2]["Authorization"], "Bearer t-abc")
            self.assertIn("page_size=200", get_calls[0][1])
            hb = info_hub.consumer_from_token(self.cfg, TOKENS["HIS_INFO_HB_TOKEN"])
            r = info_hub.query_items(self.store, self.cfg, hb, raw_params={"kind": "展览"}, now=NOW)
            self.assertEqual(r["count"], 2)

            state["mode"] = "bad_total"
            bad = info_hub.sync_feishu_bitable(self.store, self.cfg, "expo_feishu",
                                               now="2026-12-17T09:20:00+08:00")
            self.assertFalse(bad["ok"])
            self.assertIn("INCOMPLETE_SNAPSHOT", bad["error"])
            r2 = info_hub.query_items(self.store, self.cfg, hb, raw_params={"kind": "exhibition", "limit": "50"},
                                      now="2026-12-17T09:20:00+08:00")
            self.assertEqual(r2["count"], 2)
            self.assertEqual(r2["sources"]["expo_feishu"]["state"], "stale")

        # 缺飞书凭据：不发请求，返回 NO_TOKEN
        with mock.patch.dict(os.environ, {"FEISHU_APP_ID": "", "FEISHU_APP_SECRET": ""}), \
             mock.patch.object(info_hub, "_http_post_json",
                               side_effect=AssertionError("不应发请求")):
            none = info_hub.sync_feishu_bitable(self.store, self.cfg, "expo_feishu",
                                                now="2026-12-17T09:30:00+08:00")
        self.assertFalse(none["ok"])
        self.assertIn("NO_TOKEN", none["error"])

    CULTURE_DOC = """深圳坂田·龙华·福田北部 近期活动速报（非儿童向）
搜索范围：坂田街道
时间窗口：2026-12-15 ~ 2027-01-12

今天/本周速览（12/16）— 还能冲！

#

活动名称

时间

地点

票价

购票/备注

1

昨天的脱口秀

12/16 20:00

福田 · 小剧场

¥80 起

大麦

未来两周演出

#

活动名称

演出时间

地点

票价

亮点

2

周末经典音乐会

12/20 20:00

南山 · 音乐厅

¥120 起

经典配乐

# 场馆位置参考

内容
"""

    def test_culture_docx_parse_status_dates_and_preserve_on_bad_doc(self):
        res = info_hub.sync_feishu_docx_culture(
            self.store, self.cfg, "culture_feishu", now=NOW, content=self.CULTURE_DOC)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["inserted"], 2)
        hb = info_hub.consumer_from_token(self.cfg, TOKENS["HIS_INFO_HB_TOKEN"])
        r = info_hub.query_items(self.store, self.cfg, hb, raw_params={"kind": "活动"}, now=NOW)
        self.assertEqual(r["count"], 1)
        self.assertEqual(r["items"][0]["title"], "周末经典音乐会")
        self.assertTrue(r["items"][0]["id"].startswith("culture-"))
        self.assertEqual(r["items"][0]["attributes"]["date_text"], "12/20 20:00")
        self.assertEqual(r["items"][0]["attributes"]["venue"], "南山 · 音乐厅")
        self.assertEqual(r["items"][0]["attributes"]["price"], "¥120 起")
        self.assertEqual(r["items"][0]["attributes"]["section"], "twoweeks")
        self.assertEqual(r["items"][0]["updated_at"], "2026-12-15T00:00:00+08:00")
        admin = info_hub.consumer_from_token(self.cfg, TOKENS["HIS_INFO_CONSOLE_TOKEN"])
        allr = info_hub.query_items(self.store, self.cfg, admin,
                                    raw_params={"kind": "show", "status": "active,expired", "limit": "50"}, now=NOW)
        bytitle = {i["title"]: i for i in allr["items"]}
        self.assertEqual(bytitle["昨天的脱口秀"]["status"], "expired")
        self.assertEqual(bytitle["周末经典音乐会"]["status"], "active")
        # 语音模板走日期/属性，不露 ISO
        voice = info_hub.consumer_from_token(self.cfg, TOKENS["HIS_INFO_VOICE_TOKEN"])
        ans = info_hub.render_voice_answer(self.store, self.cfg, voice, raw_params={"kind": "演出"}, now=NOW)
        self.assertIn("周末经典音乐会", ans["answer"])
        self.assertIn("12/20 20:00", ans["answer"])
        self.assertIn("¥120 起", ans["answer"])
        # 同内容重复同步无事件
        res2 = info_hub.sync_feishu_docx_culture(
            self.store, self.cfg, "culture_feishu", now="2026-12-17T09:10:00+08:00", content=self.CULTURE_DOC)
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(res2["events"], 0)
        # 格式坏掉/无条目：拒收保旧并标 stale
        for bad_content, code in (("完全不是活动文档", "PARSE_ERROR"),
                                  ("今天/本周速览\n#\n活动名称\n", "NO_DATA")):
            bad = info_hub.sync_feishu_docx_culture(
                self.store, self.cfg, "culture_feishu",
                now="2026-12-17T09:20:00+08:00", content=bad_content)
            self.assertFalse(bad["ok"])
            self.assertIn(code, bad["error"])
            r2 = info_hub.query_items(self.store, self.cfg, hb, raw_params={"kind": "show"},
                                      now="2026-12-17T09:20:00+08:00")
            self.assertEqual(r2["count"], 1)
            self.assertEqual(r2["sources"]["culture_feishu"]["state"], "stale")

    GAMES_DOC = """nx2android 支持游戏列表
本列表整理自 GitHub 仓库，共 2 款游戏。
支持游戏列表

中文名

英文名

开始支持日期

游戏类型

状态

Title ID

新美妙世界

NEO: The World Ends with You

2026-10-25

动作 RPG

可玩

010043B013C5C000

异度神剑 3

Xenoblade Chronicles 3

2026-10-26

JRPG

开发中

010074F013262000
"""

    def test_games_docx_full_catalog_tombstone_and_bad_doc_preserves_old(self):
        res = info_hub.sync_feishu_docx_games(
            self.store, self.cfg, "games_feishu", now=NOW, content=self.GAMES_DOC)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["inserted"], 2)
        hb = info_hub.consumer_from_token(self.cfg, TOKENS["HIS_INFO_HB_TOKEN"])
        r = info_hub.query_items(self.store, self.cfg, hb, raw_params={"kind": "游戏"}, now=NOW)
        self.assertEqual([i["title"] for i in r["items"]], ["异度神剑 3", "新美妙世界"])
        first = r["items"][0]
        self.assertEqual(first["id"], "010074F013262000")
        self.assertEqual(first["attributes"]["support_date"], "2026-10-26")
        self.assertEqual(first["attributes"]["type"], "JRPG")
        self.assertEqual(first["attributes"]["support_status"], "开发中")
        self.assertTrue(first["updated_at"].startswith("2026-10-26"))
        voice = info_hub.consumer_from_token(self.cfg, TOKENS["HIS_INFO_VOICE_TOKEN"])
        ans = info_hub.render_voice_answer(self.store, self.cfg, voice, raw_params={"kind": "游戏"}, now=NOW)
        self.assertIn("异度神剑 3", ans["answer"])
        self.assertIn("JRPG", ans["answer"])
        # 全表快照缺失一款 → tombstone；仍可查剩下一款
        removed = self.GAMES_DOC.split("异度神剑 3")[0]
        res2 = info_hub.sync_feishu_docx_games(
            self.store, self.cfg, "games_feishu", now="2026-12-17T09:10:00+08:00", content=removed)
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(res2["tombstoned"], 1)
        r2 = info_hub.query_items(self.store, self.cfg, hb, raw_params={"kind": "game"},
                                  now="2026-12-17T09:10:00+08:00")
        self.assertEqual([i["title"] for i in r2["items"]], ["新美妙世界"])
        # 文档格式变化/无游戏 → 拒收，旧数据保留且标 stale
        bad = info_hub.sync_feishu_docx_games(
            self.store, self.cfg, "games_feishu", now="2026-12-17T09:20:00+08:00",
            content="文档改版了，没有 TitleID 表格")
        self.assertFalse(bad["ok"])
        self.assertIn("PARSE_ERROR", bad["error"])
        r3 = info_hub.query_items(self.store, self.cfg, hb, raw_params={"kind": "game"},
                                  now="2026-12-17T09:20:00+08:00")
        self.assertEqual([i["title"] for i in r3["items"]], ["新美妙世界"])
        self.assertEqual(r3["sources"]["games_feishu"]["state"], "stale")


class SchedulerTests(unittest.TestCase):
    def test_sync_due_sources_respects_poll_every_s(self):
        with tempfile.TemporaryDirectory() as tmp:
            def mutate(raw):
                raw["sources"]["engineering_news"]["enabled"] = False
            cfg = make_cfg(tmp, mutate)
            store = info_hub.InfoStore(cfg["db_path"])
            due = {}
            res1 = info_hub.sync_due_sources(store, cfg, due, now_mono=100.0, now=NOW)
            self.assertEqual([r["source"] for r in res1], ["expo_sample"])
            self.assertEqual(due["expo_sample"], 100.0 + 900)
            seq1 = store.get_source_state("expo_sample")["commit_seq"]
            res2 = info_hub.sync_due_sources(store, cfg, due, now_mono=200.0, now=NOW)
            self.assertEqual(res2, [])
            self.assertEqual(store.get_source_state("expo_sample")["commit_seq"], seq1)
            res3 = info_hub.sync_due_sources(store, cfg, due, now_mono=1000.0, now=NOW)
            self.assertEqual([r["source"] for r in res3], ["expo_sample"])
            self.assertEqual(store.get_source_state("expo_sample")["commit_seq"], seq1 + 1)

    def test_sync_due_sources_force_syncs_early_and_restarts_poll_clock(self):
        with tempfile.TemporaryDirectory() as tmp:
            def mutate(raw):
                raw["sources"]["engineering_news"]["enabled"] = False
            cfg = make_cfg(tmp, mutate)
            store = info_hub.InfoStore(cfg["db_path"])
            due = {}
            info_hub.sync_due_sources(store, cfg, due, now_mono=100.0, now=NOW)
            seq1 = store.get_source_state("expo_sample")["commit_seq"]
            # 未到期、没被叫醒：不同步
            self.assertEqual(info_hub.sync_due_sources(store, cfg, due, now_mono=110.0, now=NOW), [])
            # 未到期但被上游变更帧叫醒：立刻同步，并从这一刻重新计轮询周期
            res = info_hub.sync_due_sources(store, cfg, due, now_mono=150.0, now=NOW,
                                            force=("expo_sample",))
            self.assertEqual([r["source"] for r in res], ["expo_sample"])
            self.assertEqual(store.get_source_state("expo_sample")["commit_seq"], seq1 + 1)
            self.assertEqual(due["expo_sample"], 150.0 + 900)
            # 叫醒一个已停用的源：不动
            self.assertEqual(info_hub.sync_due_sources(
                store, cfg, due, now_mono=160.0, now=NOW, force=("engineering_news",)), [])

    def test_wake_signals_drain_without_losing_requests(self):
        sig = hub_server._WakeSignals()
        sig.request("a")
        sig.request("a")
        sig.request("b")
        self.assertEqual(sig.drain(), {"a", "b"})  # 同一源的连续帧合并成一次
        self.assertEqual(sig.drain(), set())
        self.assertFalse(sig.evt.is_set())
        sig.request("c")
        self.assertTrue(sig.evt.is_set())
        self.assertEqual(sig.drain(), {"c"})

    def test_scheduler_loop_wake_syncs_immediately(self):
        with tempfile.TemporaryDirectory() as tmp:
            def mutate(raw):
                raw["sources"]["engineering_news"]["enabled"] = False
            cfg = make_cfg(tmp, mutate)
            store = info_hub.InfoStore(cfg["db_path"])
            real = hub_server.sync_due_sources
            forced_seen = []

            def spy(store_, cfg_, due_map, now_mono, now=None, force=None):
                forced_seen.append(set(force or ()))
                return real(store_, cfg_, due_map, now_mono, now=now, force=force)

            wake = hub_server._WakeSignals()
            stop = threading.Event()
            with mock.patch.object(hub_server, "sync_due_sources", side_effect=spy):
                th = threading.Thread(target=hub_server._scheduler_loop, args=(cfg, store, stop),
                                      kwargs={"wake": wake}, daemon=True)
                th.start()
                try:
                    seq = lambda: (store.get_source_state("expo_sample") or {}).get("commit_seq", 0)
                    self.assertTrue(_wait_until(lambda: seq() >= 1))  # 启动即同步一次
                    time.sleep(0.5)  # 轮询周期 900s：没有闹钟就不会有第二次
                    self.assertEqual((seq(), forced_seen), (1, [set()]))
                    wake.request("expo_sample")
                    self.assertTrue(_wait_until(lambda: seq() >= 2), forced_seen)
                    self.assertEqual(forced_seen[-1], {"expo_sample"})
                    wake.request("expo_sample")  # 同一源连响两次：合并成一次同步
                    wake.request("expo_sample")
                    self.assertTrue(_wait_until(lambda: seq() >= 3), forced_seen)
                    time.sleep(0.5)
                    self.assertEqual((seq(), forced_seen),
                                     (3, [set(), {"expo_sample"}, {"expo_sample"}]))
                finally:
                    stop.set()
                    th.join(3)
                self.assertFalse(th.is_alive())
