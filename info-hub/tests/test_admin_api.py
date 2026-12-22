"""管理接口与页面签发令牌测试（重构阶段 1 / R1.1 + R1.5）。

不联网、不碰生产：
- 管理监听在测试里直接用 make_admin_handler + ThreadingHTTPServer(("127.0.0.1", 0))；
  「只绑回环」由 admin.ADMIN_BIND 写死保证，跨机不可达在部署验收（G1）实测。
- 主查询接口用 make_handler 带 token_store，验证签发令牌回落鉴权。
"""
import copy
import json
import os
import sqlite3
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

import admin as admin_mod  # noqa: E402
import info_hub  # noqa: E402
import server as hub_server  # noqa: E402
import tokens as tokens_mod  # noqa: E402
from fact import FactLedger  # noqa: E402

EXAMPLE = json.loads((HUB_DIR / "config.example.json").read_text(encoding="utf-8"))
ADMIN_TOKEN = "test-admin-token-value-0f9e8d7c"
HB_ENV_TOKEN = "test-hb-token-value-1a2b3c"

BASE_ENV = {
    "HIS_INFO_HB_TOKEN": HB_ENV_TOKEN,
    "HIS_INFO_VOICE_TOKEN": "test-voice-token",
    "HIS_INFO_CONSOLE_TOKEN": "test-console-token",
    admin_mod.ADMIN_TOKEN_ENV: ADMIN_TOKEN,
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


class _AdminHarness(unittest.TestCase):
    """双监听骨架：主查询 + 管理（同库同 ctx）。"""

    def start(self, cfg, audit_path=None):
        self.tmp = tempfile.mkdtemp()
        self.store = info_hub.InfoStore(cfg["db_path"])
        self.token_store = tokens_mod.TokenStore(cfg["db_path"])
        self.delivery_ctx = {"enabled": False}
        if audit_path:
            self.delivery_ctx = {"enabled": False, "audit_log": str(audit_path)}
        self.fact_ctx = {"enabled": False}
        self.admin_ctx = admin_mod.build_admin_ctx(
            cfg, self.store, self.delivery_ctx, self.fact_ctx, self.token_store)
        main_handler = hub_server.make_handler(cfg, self.store, self.delivery_ctx,
                                               self.fact_ctx, token_store=self.token_store)
        admin_handler = admin_mod.make_admin_handler(self.admin_ctx)
        self.main_httpd = ThreadingHTTPServer(("127.0.0.1", 0), main_handler)
        self.admin_httpd = ThreadingHTTPServer(("127.0.0.1", 0), admin_handler)
        for httpd in (self.main_httpd, self.admin_httpd):
            th = threading.Thread(target=httpd.serve_forever, daemon=True)
            th.start()
            self.addCleanup(httpd.shutdown)
            self.addCleanup(httpd.server_close)
        self.main_port = self.main_httpd.server_address[1]
        self.admin_port = self.admin_httpd.server_address[1]
        env = mock.patch.dict(os.environ, BASE_ENV)
        env.start()
        self.addCleanup(env.stop)

    def admin_get(self, path, token=ADMIN_TOKEN, port=None):
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (port or self.admin_port, path))
        if token:
            req.add_header("Authorization", "Bearer " + token)
        return _open(req)

    def admin_post(self, path, body, token=ADMIN_TOKEN):
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.admin_port, path),
            data=json.dumps(body).encode("utf-8"), method="POST")
        if token:
            req.add_header("Authorization", "Bearer " + token)
        return _open(req)

    def admin_delete(self, path, token=ADMIN_TOKEN):
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.admin_port, path), method="DELETE")
        if token:
            req.add_header("Authorization", "Bearer " + token)
        return _open(req)

    def admin_patch(self, path, body, token=ADMIN_TOKEN):
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.admin_port, path),
            data=json.dumps(body).encode("utf-8"), method="PATCH")
        if token:
            req.add_header("Authorization", "Bearer " + token)
        return _open(req)

    def main_get(self, path, token):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.main_port, path))
        if token:
            req.add_header("Authorization", "Bearer " + token)
        return _open(req)


def _open(req):
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, raw


def _seed_items(store, cfg):
    res = info_hub.ingest_json_payload(store, cfg, "expo_sample", payload())
    assert res["ok"], res


class _TempFile:
    """给 tempfile.TemporaryDirectory 套一层 addCleanup 的轻包装。"""

    def __enter__(self):
        import tempfile as _tf
        self.path = _tf.mkdtemp()
        import shutil
        self._shutil = shutil
        return self.path

    def __exit__(self, *exc):
        self._shutil.rmtree(self.path, ignore_errors=True)
        return False


class AdminAuthTests(_AdminHarness):
    def setUp(self):
        self.tmp_root = tempfile.mkdtemp()
        self.addCleanup(_rmd, self.tmp_root)
        cfg = make_cfg(self.tmp_root)
        self.start(cfg)

    def test_missing_token_401(self):
        st, body = self.admin_get("/api/admin/summary", token=None)
        self.assertEqual(st, 401)
        self.assertEqual(body["error"]["code"], "UNAUTHORIZED")

    def test_wrong_token_401(self):
        st, body = self.admin_get("/api/admin/summary", token="nope")
        self.assertEqual(st, 401)

    def test_unset_env_401_even_without_token(self):
        with mock.patch.dict(os.environ, {admin_mod.ADMIN_TOKEN_ENV: ""}):
            st, _ = self.admin_get("/api/admin/summary", token=ADMIN_TOKEN)
            self.assertEqual(st, 401)

    def test_summary_shape(self):
        _seed_items(self.store, self.admin_ctx["cfg"])
        st, body = self.admin_get("/api/admin/summary")
        self.assertEqual(st, 200, body)
        self.assertGreater(body["items"]["total"], 0)
        kinds = {k["kind"] for k in body["kind_counts"]}
        self.assertIn("exhibition", kinds)
        self.assertEqual(body["consumers"]["count"], 3)
        self.assertTrue(any(s["id"] == "expo_sample" for s in body["sources"]))
        self.assertIn("deliveries_today", body)

    def test_summary_flags_problem_source(self):
        cfg = self.admin_ctx["cfg"]
        self.store.record_source_failure("expo_sample", "upstream boom")
        st, body = self.admin_get("/api/admin/summary")
        problems = {p["scope"] for p in body["problems"]}
        self.assertIn("source:expo_sample", problems)

    def test_bind_is_loopback_constant(self):
        self.assertEqual(admin_mod.ADMIN_BIND, "127.0.0.1")


class AdminItemsTests(_AdminHarness):
    def setUp(self):
        self.tmp_root = tempfile.mkdtemp()
        self.addCleanup(_rmd, self.tmp_root)
        cfg = make_cfg(self.tmp_root)
        self.start(cfg)
        _seed_items(self.store, cfg)

    def test_items_filter_and_pagination(self):
        st, body = self.admin_get("/api/admin/items?status=active&limit=2")
        self.assertEqual(st, 200)
        self.assertLessEqual(len(body["items"]), 2)
        self.assertGreater(body["total"], 0)
        st2, body2 = self.admin_get("/api/admin/items?status=active&limit=2&offset=2")
        self.assertEqual(st2, 200)
        first_ids = {it["id"] for it in body["items"]}
        second_ids = {it["id"] for it in body2["items"]}
        self.assertFalse(first_ids & second_ids, "翻页不得重复")

    def test_items_kind_filter_and_kind_counts(self):
        st, body = self.admin_get("/api/admin/items?kind=exhibition")
        self.assertEqual(st, 200)
        self.assertTrue(all(it["kind"] == "exhibition" for it in body["items"]))
        self.assertTrue(body["kind_counts"])

    def test_items_q_filter(self):
        import urllib.parse
        q = urllib.parse.quote(_q_of(payload()))
        st, body = self.admin_get("/api/admin/items?status=active&q=" + q)
        self.assertEqual(st, 200)
        self.assertTrue(body["items"], "按样例标题关键字应能命中")

    def test_items_bad_params(self):
        self.assertEqual(self.admin_get("/api/admin/items?status=nope")[0], 400)
        self.assertEqual(self.admin_get("/api/admin/items?limit=0")[0], 400)
        self.assertEqual(self.admin_get("/api/admin/items?kind=unknown_kind")[0], 400)


def _q_of(res):
    return res["records"][0]["name"]


class AdminTimelineTests(_AdminHarness):
    def setUp(self):
        self.tmp_root = tempfile.mkdtemp()
        self.addCleanup(_rmd, self.tmp_root)
        audit = Path(self.tmp_root) / "delivery-audit.log"
        # 「今天」动态生成（原写死 2026-12-20，跨天必挂）；昨天 = 今天往前推一天
        import datetime as _dt
        _cst = _dt.timezone(_dt.timedelta(hours=8))
        _now = _dt.datetime.now(_cst)
        _t1 = _now.replace(hour=8, minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%S%z")
        _t2 = _now.replace(hour=8, minute=10, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%S%z")
        _t9 = (_now - _dt.timedelta(days=1)).replace(
            hour=8, minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%S%z")
        audit.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in [
            {"ts": _t1, "actor": "his-infohub",
             "action": "notice.deliver",
             "detail": {"id": "expo-1", "status": "sent", "skipped": False,
                        "channel": "http"},
             "result": "ok"},
            {"ts": _t2, "actor": "his-infohub",
             "action": "notice.deliver",
             "detail": {"id": "expo-2", "status": "failed"},
             "result": "fail", "reason": "boom"},
            {"ts": _t9, "actor": "x",
             "action": "other.action", "detail": {}, "result": "ok"},
        ]), encoding="utf-8")
        cfg = make_cfg(self.tmp_root)
        self.start(cfg, audit_path=audit)
        _seed_items(self.store, cfg)

    def test_timeline_in_channel_from_events(self):
        st, body = self.admin_get("/api/admin/timeline?channel=in&limit=5")
        self.assertEqual(st, 200)
        self.assertGreater(body["in"]["total"], 0)
        rows = body["in"]["rows"]
        self.assertTrue(all("seq" in r and "source" in r for r in rows))

    def test_timeline_out_channel_from_audit(self):
        st, body = self.admin_get("/api/admin/timeline?channel=out&limit=10")
        self.assertEqual(st, 200)
        ids = [r["notice_id"] for r in body["out"]["rows"]]
        self.assertIn("expo-1", ids)
        self.assertNotIn("other.action", [r.get("notice_id") for r in body["out"]["rows"]])
        sent = [r for r in body["out"]["rows"] if r["notice_id"] == "expo-1"][0]
        self.assertEqual(sent["result"], "ok")
        self.assertEqual(sent["notice_type"], "展览")

    def test_notice_type_label(self):
        self.assertEqual(admin_mod.notice_type_label("expo-1"), "展览")
        self.assertEqual(admin_mod.notice_type_label("culture-1"), "活动速报")
        self.assertEqual(admin_mod.notice_type_label("motianlun:digest"), "摩天轮")
        self.assertEqual(admin_mod.notice_type_label("games-update"), "游戏")
        self.assertEqual(admin_mod.notice_type_label("unknown-id"), "通知")

    def test_timeline_summary_counts_today_only(self):
        st, body = self.admin_get("/api/admin/summary")
        today = body["deliveries_today"]
        # 两条 notice.deliver 是今天（08:00/08:10），昨天那条不算
        self.assertEqual(today["sent"] + today["failed"], 2)


class AdminConsumersDeliveriesFactsTests(_AdminHarness):
    def setUp(self):
        self.tmp_root = tempfile.mkdtemp()
        self.addCleanup(_rmd, self.tmp_root)
        cfg = make_cfg(self.tmp_root)
        self.start(cfg)

    def test_consumers_shape_and_token_source(self):
        st, body = self.admin_get("/api/admin/consumers")
        self.assertEqual(st, 200)
        by_name = {c["name"]: c for c in body["consumers"]}
        self.assertEqual(by_name["hb"]["token_source"], "env")
        self.assertEqual(by_name["hb"]["token_env"], "HIS_INFO_HB_TOKEN")
        self.assertIn("fields", by_name["hb"])

    def test_deliveries_empty_when_no_ledger(self):
        st, body = self.admin_get("/api/admin/deliveries")
        self.assertEqual(st, 200)
        self.assertEqual(body["deliveries"], [])

    def test_deliveries_lists_ledger_rows(self):
        from delivery import DeliveryLedger
        ledger = DeliveryLedger(self.admin_ctx["cfg"]["db_path"])
        ledger.reserve("sha256:fp1", {"id": "expo-9", "title": "t", "body": "b"}, "infohub",
                       "2026-12-20T09:00:00+08:00")
        ledger.mark("sha256:fp1", "sent", "2026-12-20T09:00:01+08:00")
        st, body = self.admin_get("/api/admin/deliveries")
        self.assertEqual(st, 200)
        self.assertEqual(body["deliveries"][0]["notice_id"], "sha256:fp1")
        self.assertEqual(body["deliveries"][0]["status"], "sent")

    def test_facts_disabled_returns_enabled_false(self):
        st, body = self.admin_get("/api/admin/facts")
        self.assertEqual(st, 200)
        self.assertFalse(body["enabled"])

    def test_facts_enabled_lists_rows(self):
        ledger = FactLedger(self.admin_ctx["cfg"]["db_path"])
        rec = {"v": 1, "id": "n1", "type": "wan_hard_fail", "level": "P1",
               "key": "wan1", "occurred_at": "2026-12-20T08:00:00+00:00",
               "payload": {"level": "P1", "title": "断网", "detail": "d"},
               "canon": "x"}
        ledger.ingest(rec, "netwatch", "2026-12-20T08:00:01+08:00")
        # harness 默认 fact 关闭；这里直接把 ctx 切到启用（handler 持同一 dict 引用）
        self.admin_ctx["fact"] = {
            "enabled": True, "ledger": ledger,
            "sources": {"netwatch": {"token_env": "X"}},
        }
        st, body = self.admin_get("/api/admin/facts")
        self.assertEqual(st, 200)
        self.assertTrue(body["enabled"])
        self.assertEqual(body["facts"][0]["id"], "n1")


class AdminConfigTests(_AdminHarness):
    def setUp(self):
        self.tmp_root = tempfile.mkdtemp()
        self.addCleanup(_rmd, self.tmp_root)
        cfg = make_cfg(self.tmp_root)
        self.start(cfg)

    def test_config_has_no_token_values(self):
        st, body = self.admin_get("/api/admin/config")
        self.assertEqual(st, 200)
        raw = json.dumps(body, ensure_ascii=False)
        self.assertNotIn(ADMIN_TOKEN, raw)
        self.assertNotIn(HB_ENV_TOKEN, raw)
        self.assertNotIn("_tz", raw)
        # env 名保留（页面要显示「令牌来源：环境变量 XXX」）
        self.assertIn("HIS_INFO_HB_TOKEN", raw)

    def test_sanitize_redacts_secret_keys(self):
        dirty = {"delivery": {"app_secret": "raw-secret-xyz", "token_env": "SOME_ENV"},
                 "nested": {"password": "hunter2", "keep": 1}}
        clean = admin_mod.sanitize_config(dirty)
        self.assertEqual(clean["delivery"]["app_secret"], "<redacted>")
        self.assertEqual(clean["nested"]["password"], "<redacted>")
        self.assertEqual(clean["delivery"]["token_env"], "SOME_ENV")
        self.assertEqual(clean["nested"]["keep"], 1)


class TokenIssueTests(_AdminHarness):
    def setUp(self):
        self.tmp_root = tempfile.mkdtemp()
        self.addCleanup(_rmd, self.tmp_root)
        self.cfg = make_cfg(self.tmp_root)
        self.audit = Path(self.tmp_root) / "admin-audit.log"
        self.cfg["server"]["admin_audit_log"] = str(self.audit)
        # validate 已过；手动同步 ctx 的 audit 路径（build_admin_ctx 从 server 节取）
        self.start(self.cfg)
        self.admin_ctx["audit_path"] = str(self.audit)
        _seed_items(self.store, self.cfg)

    def test_issue_then_query_works(self):
        st, body = self.admin_post("/api/admin/tokens", {
            "subject_type": "consumer", "subject_id": "hb", "label": "kiosk"})
        self.assertEqual(st, 200, body)
        plaintext = body["token"]["token"]
        self.assertTrue(plaintext.startswith(tokens_mod.TOKEN_PREFIX))
        st2, body2 = self.main_get("/api/info/query?kind=exhibition", plaintext)
        self.assertEqual(st2, 200, body2)
        # 白名单跟消费方走：hb 只能看自己的 kind/source
        self.assertEqual(body2["query"]["kind"], "exhibition")

    def test_revoke_then_401_immediately(self):
        _, body = self.admin_post("/api/admin/tokens", {
            "subject_type": "consumer", "subject_id": "hb"})
        plaintext = body["token"]["token"]
        token_id = body["token"]["id"]
        st, _ = self.main_get("/api/info/kinds", plaintext)
        self.assertEqual(st, 200)
        st2, body2 = self.admin_delete("/api/admin/tokens/%d" % token_id)
        self.assertEqual(st2, 200)
        st3, _ = self.main_get("/api/info/kinds", plaintext)
        self.assertEqual(st3, 401, "吊销后必须立刻 401")

    def test_no_plaintext_in_db_or_audit(self):
        _, body = self.admin_post("/api/admin/tokens", {
            "subject_type": "consumer", "subject_id": "voice", "label": "L"})
        plaintext = body["token"]["token"]
        db_bytes = Path(self.cfg["db_path"]).read_bytes()
        self.assertNotIn(plaintext.encode("utf-8"), db_bytes, "库里不得出现明文")
        # 审计（先补一次审计写：ctx 的 audit_path 已在 setUp 指向文件）
        tokens_mod.write_audit(self.admin_ctx["audit_path"], "token.issue",
                               {"id": body["token"]["id"]})
        audit_bytes = self.audit.read_bytes()
        self.assertNotIn(plaintext.encode("utf-8"), audit_bytes, "审计不得出现明文")
        # 哈希在库：lookup 能验回
        self.assertIsNotNone(self.token_store.lookup(plaintext))

    def test_env_tokens_still_work_and_do_not_collide(self):
        st, _ = self.main_get("/api/info/kinds", HB_ENV_TOKEN)
        self.assertEqual(st, 200)
        _, body = self.admin_post("/api/admin/tokens", {
            "subject_type": "consumer", "subject_id": "hb"})
        self.assertNotEqual(body["token"]["token"], HB_ENV_TOKEN)

    def test_restart_persists_tokens(self):
        _, body = self.admin_post("/api/admin/tokens", {
            "subject_type": "consumer", "subject_id": "hb"})
        plaintext = body["token"]["token"]
        fresh = tokens_mod.TokenStore(self.cfg["db_path"])
        hit = fresh.lookup(plaintext)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["subject_id"], "hb")

    def test_issue_validation_errors(self):
        self.assertEqual(self.admin_post("/api/admin/tokens", {
            "subject_type": "consumer", "subject_id": "nope"})[0], 400)
        self.assertEqual(self.admin_post("/api/admin/tokens", {
            "subject_type": "alien", "subject_id": "hb"})[0], 400)
        self.assertEqual(self.admin_post("/api/admin/tokens", {
            "subject_type": "source", "subject_id": "nope_source"})[0], 400)
        # source 主体合法
        st, _ = self.admin_post("/api/admin/tokens", {
            "subject_type": "source", "subject_id": "expo_sample"})
        self.assertEqual(st, 200)

    def test_revoke_unknown_404(self):
        st, _ = self.admin_delete("/api/admin/tokens/99999")
        self.assertEqual(st, 404)

    def test_issued_token_for_consumer_without_env(self):
        """无 token_env 的消费方：validate 接受，签发令牌后可用。"""
        raw = copy.deepcopy(EXAMPLE)
        raw["db_path"] = str(Path(self.tmp_root) / "other.db")
        raw["consumers"].append({
            "name": "future_app", "admin": False,
            "kinds": ["exhibition"], "sources": ["expo_sample"],
            "fields": ["id", "title"],
        })
        for s in raw["sources"].values():
            if s.get("path"):
                s["path"] = str(HUB_DIR / s["path"])
        cfg = info_hub.validate_config(raw, self.tmp_root)
        tid, plaintext = self.token_store.issue("consumer", "future_app")
        handler = hub_server.make_handler(cfg, self.store,
                                          {"enabled": False}, {"enabled": False},
                                          token_store=self.token_store)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(httpd.shutdown)
        self.addCleanup(httpd.server_close)
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        port = httpd.server_address[1]
        req = urllib.request.Request("http://127.0.0.1:%d/api/info/kinds" % port)
        req.add_header("Authorization", "Bearer " + plaintext)
        st2, body2 = _open(req)
        self.assertEqual(st2, 200, body2)

    def test_consumers_endpoint_marks_issued_source(self):
        self.admin_post("/api/admin/tokens", {
            "subject_type": "consumer", "subject_id": "hb", "label": "kiosk"})
        st, body = self.admin_get("/api/admin/consumers")
        hb = [c for c in body["consumers"] if c["name"] == "hb"][0]
        self.assertEqual(hb["token_source"], "both")
        self.assertEqual(len(hb["issued_tokens"]), 1)
        self.assertIn("token_prefix", hb["issued_tokens"][0])
        self.assertEqual(hb["issued_tokens"][0]["subject_type"], "consumer")
        self.assertEqual(hb["issued_tokens"][0]["subject_id"], "hb")
        self.assertEqual(hb["issued_tokens"][0]["subject_display"], "hb")


class TokenUpdateTests(_AdminHarness):
    """令牌修改（PATCH label/scope，2026-12-21）：明文不变、scope 即时生效、审计记 from/to。"""

    def setUp(self):
        self.tmp_root = tempfile.mkdtemp()
        self.addCleanup(_rmd, self.tmp_root)
        self.cfg = make_cfg(self.tmp_root)
        self.audit = Path(self.tmp_root) / "admin-audit.log"
        self.cfg["server"]["admin_audit_log"] = str(self.audit)
        self.start(self.cfg)
        self.admin_ctx["audit_path"] = str(self.audit)
        _seed_items(self.store, self.cfg)
        _, body = self.admin_post("/api/admin/tokens", {
            "subject_type": "consumer", "subject_id": "hb", "label": "hb 读"})
        self.plaintext = body["token"]["token"]
        self.token_id = body["token"]["id"]

    def test_update_label_only(self):
        st, body = self.admin_patch("/api/admin/tokens/%d" % self.token_id,
                                    {"label": "hb 主令牌"})
        self.assertEqual(st, 200, body)
        self.assertEqual(body["token"]["label"], "hb 主令牌")
        self.assertEqual(body["changes"], {"label": {"from": "hb 读", "to": "hb 主令牌"}})
        # 明文不变：旧令牌照常可用
        st2, _ = self.main_get("/api/info/kinds", self.plaintext)
        self.assertEqual(st2, 200)

    def test_update_scope_then_write_gate_follows(self):
        # read → write：改完立刻能过写闸门（还有消费方 allow_write 兜底，见 test_write_gate）
        st, body = self.admin_patch("/api/admin/tokens/%d" % self.token_id,
                                    {"scope": "write"})
        self.assertEqual(st, 200, body)
        self.assertEqual(body["changes"]["scope"], {"from": "read", "to": "write"})
        self.assertEqual(body["token"]["scope"], "write")
        hit = self.token_store.lookup(self.plaintext)
        self.assertEqual(hit["scope"], "write")
        # write → read 收回
        st2, body2 = self.admin_patch("/api/admin/tokens/%d" % self.token_id,
                                      {"scope": "read"})
        self.assertEqual(st2, 200)
        self.assertEqual(body2["changes"]["scope"], {"from": "write", "to": "read"})
        self.assertEqual(self.token_store.lookup(self.plaintext)["scope"], "read")

    def test_update_no_change_returns_empty_changes(self):
        st, body = self.admin_patch("/api/admin/tokens/%d" % self.token_id,
                                    {"label": "hb 读", "scope": "read"})
        self.assertEqual(st, 200)
        self.assertEqual(body["changes"], {})

    def test_update_unknown_keys_400(self):
        st, body = self.admin_patch("/api/admin/tokens/%d" % self.token_id,
                                    {"subject_id": "voice"})
        self.assertEqual(st, 400)
        self.assertIn("吊销后重签", body["error"]["message"])

    def test_update_bad_scope_400(self):
        st, _ = self.admin_patch("/api/admin/tokens/%d" % self.token_id, {"scope": "root"})
        self.assertEqual(st, 400)

    def test_update_source_token_to_write_400(self):
        _, body = self.admin_post("/api/admin/tokens", {
            "subject_type": "source", "subject_id": "expo_sample"})
        st, body2 = self.admin_patch("/api/admin/tokens/%d" % body["token"]["id"],
                                     {"scope": "write"})
        self.assertEqual(st, 400)

    def test_update_revoked_404(self):
        self.admin_delete("/api/admin/tokens/%d" % self.token_id)
        st, _ = self.admin_patch("/api/admin/tokens/%d" % self.token_id, {"label": "x"})
        self.assertEqual(st, 404)

    def test_update_audit_records_changes_without_plaintext(self):
        self.admin_patch("/api/admin/tokens/%d" % self.token_id, {"scope": "write"})
        text = self.audit.read_text(encoding="utf-8")
        self.assertIn("token.update", text)
        self.assertIn('"to": "write"', text)
        self.assertNotIn(self.plaintext, text)


class SourceDisplayNameTests(_AdminHarness):
    """信息源显示名称/别名（2026-12-21）：PATCH 落配置文件 + 内存立即生效 + 引用处显示。"""

    def setUp(self):
        self.tmp_root = tempfile.mkdtemp()
        self.addCleanup(_rmd, self.tmp_root)
        raw = copy.deepcopy(EXAMPLE)
        raw["db_path"] = str(Path(self.tmp_root) / "info.db")
        raw.setdefault("server", {})["admin_audit_log"] = str(
            Path(self.tmp_root) / "admin-audit.log")
        for s in raw["sources"].values():
            if s.get("path"):
                s["path"] = str(HUB_DIR / s["path"])
        self.cfg_path = Path(self.tmp_root) / "config.json"
        self.cfg_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        self.cfg = info_hub.load_config(str(self.cfg_path))
        self.audit = Path(self.tmp_root) / "admin-audit.log"
        self.start(self.cfg)
        _seed_items(self.store, self.cfg)

    def _source_row(self):
        st, body = self.admin_get("/api/admin/summary")
        self.assertEqual(st, 200, body)
        return [s for s in body["sources"] if s["id"] == "expo_sample"][0]

    def test_rename_persists_and_shows_everywhere(self):
        self.assertEqual(self._source_row()["display_name"], "样例展览")
        st, body = self.admin_patch("/api/admin/sources/expo_sample",
                                    {"display_name": " 我的展览 "})
        self.assertEqual(st, 200, body)
        self.assertEqual(body["source"]["display_name"], "我的展览")
        self.assertTrue(body["source"]["custom"])
        self.assertEqual(body["changes"]["display_name"],
                         {"from": "样例展览", "to": "我的展览"})
        # 内存立即生效：summary / config / items / timeline 都带新名称
        self.assertEqual(self._source_row()["display_name"], "我的展览")
        st, conf = self.admin_get("/api/admin/config")
        self.assertEqual(st, 200)
        self.assertEqual(conf["config"]["sources"]["expo_sample"]["display_name"], "我的展览")
        self.assertNotIn("_config_path", json.dumps(conf, ensure_ascii=False))
        st, items = self.admin_get("/api/admin/items?status=active")
        self.assertEqual(st, 200)
        self.assertTrue(items["items"])
        self.assertTrue(all(it["source_display"] == "我的展览" for it in items["items"]))
        st, tl = self.admin_get("/api/admin/timeline?channel=in&limit=5")
        self.assertEqual(st, 200)
        self.assertTrue(tl["in"]["rows"])
        self.assertTrue(all(r["source_display"] == "我的展览"
                            for r in tl["in"]["rows"]))
        # 已落配置文件：重载仍生效；审计记录 from/to
        reloaded = info_hub.load_config(str(self.cfg_path))
        self.assertEqual(reloaded["sources"]["expo_sample"]["display_name"], "我的展览")
        text = self.audit.read_text(encoding="utf-8")
        self.assertIn("source.display_name.update", text)
        self.assertIn("我的展览", text)

    def test_clear_display_name_falls_back_to_id(self):
        st, body = self.admin_patch("/api/admin/sources/expo_sample",
                                    {"display_name": "   "})
        self.assertEqual(st, 200, body)
        self.assertEqual(body["source"]["display_name"], "expo_sample")
        self.assertFalse(body["source"]["custom"])
        self.assertEqual(body["changes"]["display_name"],
                         {"from": "样例展览", "to": "expo_sample"})
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertNotIn("display_name", raw["sources"]["expo_sample"])
        self.assertEqual(self._source_row()["display_name"], "expo_sample")

    def test_validation_errors_do_not_touch_config(self):
        before = self.cfg_path.read_text(encoding="utf-8")
        self.assertEqual(self.admin_patch("/api/admin/sources/nope",
                                          {"display_name": "x"})[0], 404)
        self.assertEqual(self.admin_patch("/api/admin/sources/expo_sample",
                                          {"name": "x"})[0], 400)
        self.assertEqual(self.admin_patch("/api/admin/sources/expo_sample", {})[0], 400)
        self.assertEqual(self.admin_patch("/api/admin/sources/expo_sample",
                                          {"display_name": 5})[0], 400)
        self.assertEqual(self.admin_patch("/api/admin/sources/expo_sample",
                                          {"display_name": "x" * 41})[0], 400)
        self.assertEqual(self.admin_patch("/api/admin/sources/expo_sample",
                                          {"display_name": "a\nb"})[0], 400)
        self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), before)

    def test_source_token_listing_uses_display_name(self):
        st, body = self.admin_post("/api/admin/tokens", {
            "subject_type": "source", "subject_id": "expo_sample", "label": "ingest"})
        self.assertEqual(st, 200, body)
        self.admin_patch("/api/admin/sources/expo_sample", {"display_name": "我的展览"})
        st, cons = self.admin_get("/api/admin/consumers")
        self.assertEqual(st, 200)
        tokens = [t for t in cons["source_tokens"] if t["subject_id"] == "expo_sample"]
        self.assertEqual(len(tokens), 1)
        self.assertEqual(tokens[0]["subject_type"], "source")
        self.assertEqual(tokens[0]["subject_display"], "我的展览")

    def test_problem_uses_display_name(self):
        self.store.record_source_failure("expo_sample", "upstream boom")
        st, body = self.admin_get("/api/admin/summary")
        problems = [p for p in body["problems"] if p["scope"] == "source:expo_sample"]
        self.assertEqual(len(problems), 1)
        self.assertEqual(problems[0]["source"], "expo_sample")
        self.assertEqual(problems[0]["display_name"], "样例展览")


class TokenConfigTests(unittest.TestCase):
    """配置校验：admin_port / admin_audit_log 进白名单；token_env 可省略。"""

    def _errors(self, raw):
        with _TempFile() as tmp:
            try:
                info_hub.validate_config(raw, tmp)
                return []
            except Exception as exc:  # noqa: BLE001
                return str(exc).split("；")

    def setUp(self):
        self.raw = copy.deepcopy(EXAMPLE)

    def test_admin_port_accepted(self):
        self.raw["server"]["admin_port"] = 10198
        self.raw["server"]["admin_audit_log"] = "run/admin-audit.log"
        self.assertEqual(self._errors(self.raw), [])

    def test_admin_port_range(self):
        self.raw["server"]["admin_port"] = 0
        self.assertTrue(any("admin_port" in e for e in self._errors(self.raw)))
        self.raw["server"]["admin_port"] = "x"
        self.assertTrue(any("admin_port" in e for e in self._errors(self.raw)))

    def test_unknown_admin_key_rejected(self):
        self.raw["server"]["admin_bind"] = "0.0.0.0"
        self.assertTrue(any("server" in e for e in self._errors(self.raw)))

    def test_consumer_without_token_env_accepted(self):
        self.raw["consumers"].append({
            "name": "future_app", "admin": False,
            "kinds": ["exhibition"], "sources": ["expo_sample"],
            "fields": ["id"],
        })
        self.assertEqual(self._errors(self.raw), [])

    def test_empty_token_env_still_rejected(self):
        self.raw["consumers"][0]["token_env"] = ""
        self.assertTrue(any("token_env" in e for e in self._errors(self.raw)))

    def test_source_display_name_accepted_and_bounded(self):
        self.raw["sources"]["expo_sample"]["display_name"] = "飞书展览"
        self.assertEqual(self._errors(self.raw), [])
        for bad in ("", "   ", "x" * 41, "a\nb", 5):
            self.raw["sources"]["expo_sample"]["display_name"] = bad
            self.assertTrue(any("display_name" in e for e in self._errors(self.raw)),
                            "应拒绝 display_name=%r" % (bad,))


def _rmd(path):
    import shutil
    shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
