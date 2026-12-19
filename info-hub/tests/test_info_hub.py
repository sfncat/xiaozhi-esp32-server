import copy
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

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


class ServerTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()


class RealSourceConnectorTests(unittest.TestCase):
    AIR_VIEW = {
        "ok": True, "version": "1", "name": "his-airmonitor-view",
        "air": {
            "bedroom": {"co2": 555, "pm25": 9, "temp": 21.7, "level": "优"},
            "source": "airmonitor", "source_ts": 1797497482,
            "linkage": {"advice": "可开窗通风", "ventilation": "optional",
                        "reasons": ["室外 17.0℃ 低于室内 22.1℃，可开窗降温"]},
        },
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

    def _cfg(self, tmp):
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
            for c in raw["consumers"]:
                if not c.get("admin"):
                    c["kinds"].extend(["air", "schedule"])
                    c["sources"].extend(["air_view", "schedule_view"])
                    c["fields"].extend([
                        "attributes.roon" if False else "attributes.date",
                        "attributes.list", "attributes.status", "attributes.done",
                        "attributes.co2", "attributes.pm25", "attributes.temp",
                        "attributes.level", "attributes.advice",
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

今天/周末速览（12/16）— 还能冲！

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
                                  ("今天/周末速览\n#\n活动名称\n", "NO_DATA")):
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
