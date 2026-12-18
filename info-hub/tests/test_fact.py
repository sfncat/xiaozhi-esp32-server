"""fact 事件接入测试：信封校验、幂等三分、令牌↔source 绑定、限流、历史查询、保留期。

契约真值：`docs/design/InfoHub-fact接入-HIS签认单-2026-12-18.md` §2/§3（冻结版）。
不联网、不碰生产：账本落临时目录，令牌走 mock env。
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
import fact as fact_mod  # noqa: E402
import server as hub_server  # noqa: E402

NOW = "2026-12-18T15:00:00+08:00"
FACT_TOKEN = "test-fact-netwatch-token"
CONSOLE_TOKEN = "test-console-token"
HB_TOKEN = "test-hb-token"

NETWATCH_TYPES = ["wan_redial_failed", "wan_redial_failed_recovered"]


def sample_fact(fid="nw-20261218-150001-a1b2", type_="wan_redial_failed",
                source="netwatch", level="P0", **payload_extra):
    payload = {"source": source, "level": level, "kind": "wan",
               "title": "WAN 重拨后仍不通", "detail": "WANCNT=12",
               "node": "route50", "result": "fail",
               "recovered": False, "incident_id": fid,
               "href": "/#tab-netmon"}
    payload.update(payload_extra)
    body = {"v": 1, "id": fid, "source": source, "type": type_,
            "key": "netwatch:wan", "occurred_at": "2026-12-18T15:00:01+08:00",
            "payload": payload}
    return body


def fact_sources_cfg(types=None):
    return {"netwatch": {"token_env": "TEST_FACT_TOKEN",
                         "types": types if types is not None else NETWATCH_TYPES,
                         "href_prefixes": ["/#tab-netmon"]}}


def make_fact_ctx(tmpdir, sources=None, per_min=1000, retain_days=90):
    return {
        "enabled": True,
        "sources": sources or fact_sources_cfg(),
        "ledger": fact_mod.FactLedger(str(Path(tmpdir) / "info.db")),
        "limiter": fact_mod.RateLimiter(per_min),
        "audit_log": str(Path(tmpdir) / "fact-audit.log"),
        "retain_days": retain_days,
    }


def consumers_cfg():
    return [
        {"name": "hb", "token_env": "TEST_HB_TOKEN", "admin": False,
         "kinds": [], "sources": [], "fields": []},
        {"name": "console", "token_env": "TEST_CONSOLE_TOKEN", "admin": True},
    ]


# --------------------------------------------------------------- 账本 ----

class FactLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = fact_mod.FactLedger(str(Path(self.tmp.name) / "info.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def _rec(self, body):
        return fact_mod.validate_fact(body, fact_sources_cfg()["netwatch"])

    def test_accept_then_duplicate_same_canon(self):
        body = sample_fact()
        rec = self._rec(body)
        self.assertEqual(self.ledger.ingest(rec, "netwatch", NOW), "accepted")
        # 同 id 重发（含键序不同）→ duplicate，不重复入库
        reordered = {k: body[k] for k in reversed(list(body))}
        rec2 = self._rec(reordered)
        self.assertEqual(self.ledger.ingest(rec2, "netwatch", NOW), "duplicate")
        rows, trunc = self.ledger.query()
        self.assertEqual(len(rows), 1)

    def test_conflict_same_id_different_payload(self):
        rec = self._rec(sample_fact())
        self.assertEqual(self.ledger.ingest(rec, "netwatch", NOW), "accepted")
        rec2 = self._rec(sample_fact(detail="内容变了"))
        self.assertEqual(self.ledger.ingest(rec2, "netwatch", NOW), "conflict")
        rows, _ = self.ledger.query()
        self.assertEqual(len(rows), 1)  # 冲突不入库
        self.assertEqual(json.loads(rows[0]["payload_json"])["detail"], "WANCNT=12")

    def test_conflict_when_occurred_at_differs(self):
        # 幂等比较覆盖 occurred_at（签认单 §2.3：不可变字段全量）
        body = sample_fact()
        self.ledger.ingest(self._rec(body), "netwatch", NOW)
        body2 = sample_fact()
        body2["occurred_at"] = "2026-12-18T15:00:02+08:00"
        self.assertEqual(self.ledger.ingest(self._rec(body2), "netwatch", NOW), "conflict")

    def test_payload_escaped_on_storage(self):
        body = sample_fact(title="标题<script>alert(1)</script>")
        self.ledger.ingest(self._rec(body), "netwatch", NOW)
        rows, _ = self.ledger.query()
        stored = json.loads(rows[0]["payload_json"])
        self.assertNotIn("<script>", stored["title"])
        self.assertIn("&lt;script&gt;", stored["title"])
        # 幂等比较仍按接收原文（canon），重发同原文判 duplicate
        self.assertEqual(self.ledger.ingest(self._rec(body), "netwatch", NOW), "duplicate")

    def test_query_filters_and_stable_order(self):
        for i, (src, lvl) in enumerate([("netwatch", "P0"), ("netwatch", "P1"),
                                        ("netwatch", "P0")]):
            body = sample_fact(fid="nw-id-%d" % i, level=lvl)
            body["source"] = src
            self.ledger.ingest(self._rec(body), src, "2026-12-18T15:00:0%d+08:00" % i)
        rows, trunc = self.ledger.query()
        self.assertEqual([r["id"] for r in rows], ["nw-id-2", "nw-id-1", "nw-id-0"])  # ts DESC
        self.assertFalse(trunc)
        rows, _ = self.ledger.query(level="P0")
        self.assertEqual(len(rows), 2)
        rows, trunc = self.ledger.query(limit=2)
        self.assertEqual(len(rows), 2)
        self.assertTrue(trunc)
        rows, _ = self.ledger.query(since="2026-12-18T15:00:01+08:00")
        self.assertEqual([r["id"] for r in rows], ["nw-id-2", "nw-id-1"])  # ts>=since 筛选

    def test_purge_before(self):
        self.ledger.ingest(self._rec(sample_fact(fid="nw-old")), "netwatch",
                           "2026-01-01T00:00:00+08:00")
        self.ledger.ingest(self._rec(sample_fact(fid="nw-new")), "netwatch", NOW)
        removed = self.ledger.purge_before("2026-06-01T00:00:00+08:00")
        self.assertEqual(removed, 1)
        rows, _ = self.ledger.query()
        self.assertEqual([r["id"] for r in rows], ["nw-new"])


# --------------------------------------------------------------- 校验 ----

class ValidateFactTests(unittest.TestCase):
    def _v(self, body):
        return fact_mod.validate_fact(body, fact_sources_cfg()["netwatch"])

    def test_valid_minimal(self):
        rec = self._v(sample_fact())
        self.assertEqual(rec["id"], "nw-20261218-150001-a1b2")
        self.assertIn('"source":"netwatch"', rec["canon"])

    def test_reject_unknown_top_level(self):
        body = sample_fact()
        body["evil"] = 1
        with self.assertRaises(fact_mod.FactError) as cm:
            self._v(body)
        self.assertEqual(cm.exception.status, 400)

    def test_reject_ts_present(self):
        body = sample_fact()
        body["ts"] = "2026-12-18T07:00:01+00:00"
        with self.assertRaises(fact_mod.FactError) as cm:
            self._v(body)
        self.assertEqual(cm.exception.status, 400)

    def test_reject_bad_version(self):
        body = sample_fact()
        body["v"] = 2
        with self.assertRaises(fact_mod.FactError):
            self._v(body)

    def test_reject_type_not_registered(self):
        body = sample_fact(type_="disk_watermark")
        with self.assertRaises(fact_mod.FactError) as cm:
            self._v(body)
        self.assertEqual(cm.exception.code, "TYPE_NOT_ALLOWED")

    def test_reject_naive_occurred_at(self):
        body = sample_fact()
        body["occurred_at"] = "2026-12-18T15:00:01"  # 无时区
        with self.assertRaises(fact_mod.FactError):
            self._v(body)

    def test_reject_level_out_of_range(self):
        for bad in ("P2", "info", None):
            body = sample_fact(level=bad)
            with self.assertRaises(fact_mod.FactError):
                self._v(body)

    def test_reject_long_title_detail(self):
        with self.assertRaises(fact_mod.FactError):
            self._v(sample_fact(title="x" * 61))
        with self.assertRaises(fact_mod.FactError):
            self._v(sample_fact(detail="x" * 501))

    def test_reject_href_outside_prefix(self):
        with self.assertRaises(fact_mod.FactError):
            self._v(sample_fact(href="http://evil.example/"))
        # 白名单内的 href 通过
        self._v(sample_fact(href="/#tab-netmon"))

    def test_canon_key_order_insensitive(self):
        a = fact_mod.canonical_fact(1, "netwatch", "t", "k", "o", {"a": 1, "b": 2})
        b = fact_mod.canonical_fact(1, "netwatch", "t", "k", "o", {"b": 2, "a": 1})
        self.assertEqual(a, b)


class RateLimiterTests(unittest.TestCase):
    def test_allow_then_block_with_retry_after(self):
        rl = fact_mod.RateLimiter(2)
        t0 = 1000.0
        self.assertTrue(rl.allow("netwatch", t0)[0])
        self.assertTrue(rl.allow("netwatch", t0 + 1)[0])
        ok, retry = rl.allow("netwatch", t0 + 2)
        self.assertFalse(ok)
        self.assertGreaterEqual(retry, 1)
        # 窗口滑过后恢复
        ok, _ = rl.allow("netwatch", t0 + 61)
        self.assertTrue(ok)

    def test_per_source_isolation(self):
        rl = fact_mod.RateLimiter(1)
        self.assertTrue(rl.allow("netwatch", 100.0)[0])
        self.assertFalse(rl.allow("netwatch", 101.0)[0])
        self.assertTrue(rl.allow("other", 101.0)[0])


class FactConfigTests(unittest.TestCase):
    def _cfg(self, fact):
        raw = {"config_version": 1, "db_path": "run/info.db",
               "kinds": {"k": {"display_name": "k",
                               "time": {"mode": "point", "field": "updated_at"}}},
               "sources": {"s1": {"kind": "k", "connector": "http_json",
                                  "sync_mode": "snapshot", "scope": "s1:all",
                                  "path": "samples/exhibitions.json",
                                  "mapping": {"items_path": "records", "id": "rid",
                                              "title": "t", "summary": "s",
                                              "updated_at": "u",
                                              "pagination": {"type": "none"}}}},
               "consumers": [{"name": "console", "token_env": "T", "admin": True}],
               "fact": fact}
        return info_hub.validate_config(raw, HUB_DIR)

    def test_valid_fact_config(self):
        cfg = self._cfg({"enabled": True, "sources": fact_sources_cfg(),
                         "audit_log": "run/fact-audit.log"})
        self.assertEqual(cfg["fact"]["retain_days"], 90)
        self.assertEqual(cfg["fact"]["rate_limit_per_min"], 60)

    def test_enabled_requires_sources(self):
        with self.assertRaises(info_hub.ConfigError):
            self._cfg({"enabled": True})

    def test_source_requires_token_env_and_types(self):
        with self.assertRaises(info_hub.ConfigError):
            self._cfg({"enabled": True, "sources": {"netwatch": {"types": ["t"]}}})
        with self.assertRaises(info_hub.ConfigError):
            self._cfg({"enabled": True,
                       "sources": {"netwatch": {"token_env": "X", "types": []}}})

    def test_unknown_fact_key_rejected(self):
        with self.assertRaises(info_hub.ConfigError):
            self._cfg({"enabled": False, "evil": 1})


# --------------------------------------------------------------- 端点 ----

class _FactHandlerHarness(unittest.TestCase):
    """起一个带 fact_ctx 的 HTTP server，验证端点鉴权/绑定/幂等/限流/查询。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = self.tmp.name
        self.httpd = None
        self._env = mock.patch.dict(os.environ, {
            "TEST_FACT_TOKEN": FACT_TOKEN,
            "TEST_CONSOLE_TOKEN": CONSOLE_TOKEN,
            "TEST_HB_TOKEN": HB_TOKEN,
        })
        self._env.start()
        self.addCleanup(self._env.stop)

    def tearDown(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
        self.tmp.cleanup()

    def start(self, fact_ctx=None, cfg_consumers=None):
        cfg = {"db_path": ":memory:", "consumers": cfg_consumers or consumers_cfg()}
        handler = hub_server.make_handler(
            cfg, None, {"enabled": False},
            fact_ctx or make_fact_ctx(self.tmpdir))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        th = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        th.start()
        self.addCleanup(self.httpd.shutdown)

    def _post(self, body, token=FACT_TOKEN):
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/info/fact" % self.port,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            method="POST", headers={"Content-Type": "application/json"})
        if token:
            req.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def _get(self, path, token=CONSOLE_TOKEN):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path))
        if token:
            req.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def _audit_lines(self):
        path = Path(self.tmpdir) / "fact-audit.log"
        if not path.exists():
            return []
        return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]


class FactEndpointTests(_FactHandlerHarness):
    def test_accepted_then_duplicate(self):
        self.start()
        st, body = self._post(sample_fact())
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["status"], "accepted")
        st, body = self._post(sample_fact())
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["status"], "duplicate")

    def test_conflict_same_id_different_content(self):
        self.start()
        self._post(sample_fact())
        st, body = self._post(sample_fact(detail="变了"))
        self.assertEqual(st, 409)
        self.assertEqual(json.loads(body)["error"]["code"], "CONFLICT")

    def test_no_or_wrong_token_401(self):
        self.start()
        self.assertEqual(self._post(sample_fact(), token=None)[0], 401)
        self.assertEqual(self._post(sample_fact(), token="wrong")[0], 401)

    def test_cross_source_403(self):
        self.start()
        st, body = self._post(sample_fact(source="disk-guard"))
        self.assertEqual(st, 403)
        self.assertEqual(json.loads(body)["error"]["code"], "CROSS_SOURCE")

    def test_unregistered_source_403(self):
        # 令牌有效但 source 未在 fact_ctx 注册（ctx 只绑 netwatch）
        self.start(fact_ctx=make_fact_ctx(
            self.tmpdir, sources={"netwatch": fact_sources_cfg()["netwatch"]}))
        self.assertEqual(self._post(sample_fact(source="devmon"))[0], 403)

    def test_bad_payload_400(self):
        self.start()
        cases = [
            ("ts_present", lambda b: b.update({"ts": NOW})),
            ("unknown_key", lambda b: b.update({"evil": 1})),
            ("bad_level", lambda b: b["payload"].update({"level": "P2"})),
            ("bad_type", lambda b: b.update({"type": "not_registered"})),
            ("bad_href", lambda b: b["payload"].update({"href": "http://x/"})),
        ]
        for name, mutate in cases:
            body = sample_fact()
            mutate(body)
            st, _ = self._post(body)
            self.assertEqual(st, 400, "%s 应 400" % name)

    def test_non_object_body_400_not_403(self):
        # JSON 合法但不是对象：按契约 400 永久拒绝，不误判成跨来源 403
        self.start()
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/info/fact" % self.port,
            data=json.dumps([1, 2]).encode("utf-8"), method="POST",
            headers={"Authorization": "Bearer " + FACT_TOKEN})
        try:
            urllib.request.urlopen(req, timeout=5)
            self.fail("应触发 400")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 400)

    def test_audit_covers_all_outcomes(self):
        self.start()
        self._post(sample_fact())                       # accepted
        self._post(sample_fact(detail="x"))             # conflict
        self._post(sample_fact(), token=None)           # 401（source 未知，id 未解析）
        self._post(sample_fact(level="P2"))             # 400
        lines = self._audit_lines()
        statuses = [l["detail"]["status"] for l in lines]
        self.assertIn("accepted", statuses)
        self.assertIn("conflict", statuses)
        self.assertIn("rejected", statuses)
        self.assertTrue(all(l["action"] == "fact.ingest" for l in lines))

    def test_rate_limit_429_with_retry_after(self):
        self.start(fact_ctx=make_fact_ctx(self.tmpdir, per_min=2))
        fid_base = "nw-rl-%d"
        st1, _ = self._post(sample_fact(fid=fid_base % 1))
        st2, _ = self._post(sample_fact(fid=fid_base % 2))
        self.assertEqual(st1, 200)
        self.assertEqual(st2, 200)
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/info/fact" % self.port,
            data=json.dumps(sample_fact(fid=fid_base % 3)).encode("utf-8"),
            method="POST", headers={"Authorization": "Bearer " + FACT_TOKEN})
        try:
            urllib.request.urlopen(req, timeout=5)
            self.fail("应触发 429")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 429)
            self.assertIn("Retry-After", exc.headers)

    def test_disabled_returns_403(self):
        cfg = {"db_path": ":memory:", "consumers": consumers_cfg()}
        handler = hub_server.make_handler(cfg, None, {"enabled": False},
                                          {"enabled": False})
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(httpd.server_close)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        self.addCleanup(httpd.shutdown)
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/info/fact" % port,
            data=json.dumps(sample_fact()).encode("utf-8"),
            method="POST", headers={"Authorization": "Bearer " + FACT_TOKEN})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 403)

    def test_other_post_paths_still_405(self):
        self.start()
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/info/query" % self.port, data=b"{}", method="POST")
        try:
            urllib.request.urlopen(req, timeout=5)
            self.fail("应触发 405")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 405)


class FactsQueryEndpointTests(_FactHandlerHarness):
    def _seed(self):
        ledger = fact_mod.FactLedger(str(Path(self.tmpdir) / "info.db"))
        for i in range(3):
            body = sample_fact(fid="nw-q-%d" % i,
                               level="P0" if i % 2 == 0 else "P1")
            ledger.ingest(
                fact_mod.validate_fact(body, fact_sources_cfg()["netwatch"]),
                "netwatch", "2026-12-18T15:00:0%d+08:00" % i)
        return ledger

    def test_admin_only(self):
        self.start(fact_ctx=make_fact_ctx(self.tmpdir))
        self._seed()
        st, body = self._get("/api/info/facts?limit=10")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["count"], 3)
        # 非管理消费方 → 403
        st, _ = self._get("/api/info/facts?limit=10", token=HB_TOKEN)
        self.assertEqual(st, 403)
        # 无令牌 → 401
        st, _ = self._get("/api/info/facts?limit=10", token=None)
        self.assertEqual(st, 401)

    def test_filters_level_source_limit(self):
        self.start(fact_ctx=make_fact_ctx(self.tmpdir))
        self._seed()
        st, body = self._get("/api/info/facts?level=P0")
        self.assertEqual(json.loads(body)["count"], 2)
        st, body = self._get("/api/info/facts?limit=2")
        data = json.loads(body)
        self.assertEqual(data["count"], 2)
        self.assertTrue(data["truncated"])
        st, body = self._get("/api/info/facts?since=2026-12-18T15:00:01%2B08:00")
        self.assertEqual(json.loads(body)["count"], 2)
        # 任意时区偏移的 since 归一后比较结果一致（07:00Z == 15:00+08:00）
        st, body = self._get("/api/info/facts?since=2026-12-18T07:00:01Z")
        self.assertEqual(json.loads(body)["count"], 2)
        # 无时区 / 非法 since → 400
        self.assertEqual(self._get("/api/info/facts?since=2026-12-18T15:00:01")[0], 400)
        self.assertEqual(self._get("/api/info/facts?since=notatime")[0], 400)
        # 非法参数
        self.assertEqual(self._get("/api/info/facts?limit=abc")[0], 400)
        self.assertEqual(self._get("/api/info/facts?level=P9")[0], 400)

    def test_response_has_no_current_incident_semantics(self):
        # 一期只存历史：响应里没有「当前故障」视图字段
        self.start(fact_ctx=make_fact_ctx(self.tmpdir))
        self._seed()
        st, body = self._get("/api/info/facts")
        data = json.loads(body)
        self.assertNotIn("open", data)
        self.assertNotIn("current", data)
        self.assertIn("note", data)


class BuildFactCtxTests(unittest.TestCase):
    def test_disabled_by_default(self):
        self.assertFalse(hub_server.build_fact_ctx({"db_path": ":memory:"})["enabled"])

    def test_enabled_requires_sources(self):
        with self.assertRaises(info_hub.ConfigError):
            hub_server.build_fact_ctx(
                {"db_path": ":memory:", "fact": {"enabled": True}})


if __name__ == "__main__":
    unittest.main(verbosity=2)
