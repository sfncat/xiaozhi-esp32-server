"""airmonitor-view 离线用例：映射口径、TTL/stale 降级、鉴权、错误码。

不联网、不碰真实 token —— 上游用假 fetcher 打桩。
"""

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import view_server as vs  # noqa: E402


# ------------------------------------------------------------ 上游样本 ----

FORECAST_BODY = {
    "ok": True,
    "forecast": {
        "issued_ts": 1797285640,
        "location": {"lat": 22.5455, "lng": 114.0646},
        "days": [
            {
                "date": "2026-12-15", "weather": "多云", "temp_max": 22.0,
                "temp_min": 14.56, "precipitation": 0.0, "rain_probability": 0.0,
                "humidity": 61.0, "wind_speed": 2.81, "aqi": 27,
            },
            {
                "date": "2026-12-16", "weather": "小雨", "temp_max": 20.37,
                "temp_min": 18.14, "precipitation": 0.0486, "rain_probability": 60.0,
                "humidity": 70.0, "wind_speed": 2.97, "aqi": 29,
            },
        ],
    },
}

OVERVIEW_BODY = {
    "mqtt": {"connected": True},
    "now": 1797303652,
    "ranges": {"co2": "优<600 良<1000 预警<1500 危险>=1500"},
    "nodes": [
        {
            "node": "airmonitor-s3", "last_ts": 1796987733,
            "ratings": {"air": None, "comfort": None},
            "slugs": {"temperature": {"value": "21.5", "level": 0}},
        },
        {
            "node": "bedroom-air", "last_ts": 1797303681,
            "ratings": {"air": "优", "comfort": "舒适"},
            "slugs": {
                "co2": {"value": "467", "ts": 1797303680, "level": 0},
                "pm2_5": {"value": "22", "ts": 1797303628, "level": 0},
                "temperature": {"value": "22.3", "ts": 1797303501, "level": 0},
                "pm10": {"value": "23"},
            },
        },
        {"node": "living-air", "last_ts": 1797303698,
         "ratings": {"air": None, "comfort": "舒适"},
         "slugs": {"tvoc": {"value": "88"}}},
    ],
}

LINKAGE_BODY = {
    "ts": 1797303653,
    "weather": {"temperature": 18.0, "weather": "晴", "humidity": 70.0,
                "aqi": 28.0, "received_ts": 1797303126},
    "indoor_comfort": {"living-air": {"online": True, "comfortable": True}},
    "outdoor": {
        "season": "12月", "temp_suitable": True, "ventilation_ok": True,
        "reasons": ["室外 18.0℃ 低于室内 21.9℃，可开窗降温",
                    "天气「晴」适宜自然通风",
                    "第三条不应出现在屏上"],
    },
    "assessment": {
        "code": "comfortable_ventilatable", "comfort_space": True,
        "ventilation": "optional", "weather_adjusted": False,
        "advice": "可开窗通风",
    },
}

SAMPLES = {
    "/api/forecast/latest?days=2": FORECAST_BODY,
    "/api/overview": OVERVIEW_BODY,
    "/api/linkage/view?node=auto": LINKAGE_BODY,
}


def make_adapter(fetcher=None, ttl=15.0, node="bedroom-air"):
    """造一个用假 fetcher 的适配器。fetcher(path) -> dict。"""
    calls = []

    def fake(path):
        calls.append(path)
        if fetcher is not None:
            return fetcher(path)
        return SAMPLES[path]

    ad = vs.AirMonitorAdapter(base="http://am.invalid", node_id=node,
                               ttl=ttl, timeout=1.0, fetcher=fake)
    return ad, calls


# ------------------------------------------------------------ 映射口径 ----

class MapTests(unittest.TestCase):
    def test_forecast_maps_today_and_tomorrow(self):
        out = vs.map_forecast(FORECAST_BODY)
        self.assertEqual(out["today"]["date"], "2026-12-15")
        self.assertEqual(out["today"]["high"], 22)       # 22.0 舍入
        self.assertEqual(out["today"]["low"], 15)        # 14.56 舍入
        self.assertEqual(out["today"]["text"], "多云")
        self.assertEqual(out["today"]["precip"], 0)
        self.assertEqual(out["tomorrow"]["date"], "2026-12-16")
        self.assertEqual(out["tomorrow"]["precip"], 60)
        # precip_mm 与 HB 同款：round(x, 1) → 0.0486 → 0.0（一位小数）
        self.assertEqual(out["tomorrow"]["precip_mm"], 0.0)
        self.assertEqual(out["source"], "airmonitor")
        self.assertEqual(out["source_ts"], 1797285640)

    def test_forecast_without_days_returns_none(self):
        self.assertIsNone(vs.map_forecast({"forecast": {"days": []}}))
        self.assertIsNone(vs.map_forecast({}))

    def test_forecast_single_day_tomorrow_is_none(self):
        body = {"forecast": {"days": [FORECAST_BODY["forecast"]["days"][0]]}}
        out = vs.map_forecast(body)
        self.assertIsNotNone(out["today"])
        self.assertIsNone(out["tomorrow"])

    def test_overview_picks_configured_node(self):
        out = vs.map_overview(OVERVIEW_BODY, "bedroom-air")
        self.assertEqual(out["bedroom"]["co2"], 467)
        self.assertEqual(out["bedroom"]["pm25"], 22)
        self.assertEqual(out["bedroom"]["temp"], 22.3)
        self.assertEqual(out["bedroom"]["level"], "优")   # 取上游 ratings 文案
        self.assertEqual(out["source_ts"], 1797303681)

    def test_overview_missing_node_returns_none(self):
        self.assertIsNone(vs.map_overview(OVERVIEW_BODY, "no-such-node"))

    def test_overview_level_falls_back_to_numeric_level(self):
        """上游 ratings 缺失时，用 level 整数映射成文案（不重算阈值）。"""
        body = {
            "nodes": [{
                "node": "bedroom-air", "last_ts": 1,
                "ratings": {"air": None},
                "slugs": {"co2": {"value": "900", "level": 1}},
            }],
        }
        out = vs.map_overview(body, "bedroom-air")
        self.assertEqual(out["bedroom"]["level"], "良")

    def test_overview_all_values_none_returns_none(self):
        body = {"nodes": [{"node": "bedroom-air", "last_ts": 1, "slugs": {}}]}
        self.assertIsNone(vs.map_overview(body, "bedroom-air"))

    def test_linkage_truncates_reasons_to_two(self):
        out = vs.map_linkage(LINKAGE_BODY)
        self.assertEqual(out["advice"], "可开窗通风")
        self.assertEqual(len(out["reasons"]), 2)
        self.assertNotIn("第三条", out["reasons"][1])
        self.assertEqual(out["ventilation"], "optional")
        self.assertTrue(out["temp_suitable"])
        self.assertEqual(out["outdoor_weather"]["temperature"], 18.0)
        self.assertEqual(out["source_ts"], 1797303126)   # 优先 received_ts

    def test_linkage_insufficient_data_returns_none(self):
        self.assertIsNone(vs.map_linkage({"assessment": {"advice": "数据不足"}}))
        self.assertIsNone(vs.map_linkage({"assessment": {}}))
        self.assertIsNone(vs.map_linkage({}))

    def test_num_accepts_string_float_and_rejects_junk(self):
        self.assertEqual(vs._num("467"), 467.0)
        self.assertEqual(vs._num(12.5), 12.5)
        self.assertIsNone(vs._num("abc"))
        self.assertIsNone(vs._num(None))
        self.assertIsNone(vs._num(True))       # bool 不当数字


# --------------------------------------------------------- TTL / stale ----

class CacheTests(unittest.TestCase):
    def test_ttl_hit_does_not_refetch(self):
        ad, calls = make_adapter(ttl=60.0)
        ad.weather()
        ad.weather()
        self.assertEqual(len(calls), 1)

    def test_ttl_expiry_refetches(self):
        ad, calls = make_adapter(ttl=0.0)
        ad.weather()
        ad.weather()
        self.assertEqual(len(calls), 2)

    def test_failure_before_any_success_returns_none(self):
        def boom(path):
            raise RuntimeError("上游炸了")
        ad, _calls = make_adapter(fetcher=boom)
        self.assertIsNone(ad.weather())
        self.assertEqual(ad._weather.state, "error")
        self.assertIsNotNone(ad._weather.err)

    def test_failure_after_success_keeps_value_and_marks_stale(self):
        state = {"n": 0}

        def flaky(path):
            state["n"] += 1
            if state["n"] == 1:
                return SAMPLES[path]
            raise RuntimeError("上游炸了")

        ad, _calls = make_adapter(fetcher=flaky, ttl=0.0)
        first = ad.weather()
        self.assertIsNotNone(first)
        second = ad.weather()
        self.assertIsNotNone(second)
        self.assertTrue(second["stale"])
        self.assertIn("age_s", second)
        self.assertEqual(ad._weather.state, "stale")

    def test_one_feed_failure_does_not_break_others(self):
        def partial(path):
            if path == "/api/overview":
                raise RuntimeError("overview 挂了")
            return SAMPLES[path]

        ad, _calls = make_adapter(fetcher=partial)
        view = ad.view()
        self.assertIsNotNone(view["weather"])
        self.assertIsNone(view["air"])
        self.assertEqual(view["upstreams"]["weather"]["state"], "ok")
        self.assertEqual(view["upstreams"]["air"]["state"], "error")

    def test_linkage_missing_does_not_kill_air(self):
        """联动建议不可用 → air 仍可用（linkage 键为 None，屏端静默隐藏角标）。"""
        def no_linkage(path):
            if path.startswith("/api/linkage"):
                return {"assessment": {"advice": "数据不足"}}
            return SAMPLES[path]

        ad, _calls = make_adapter(fetcher=no_linkage)
        view = ad.view()
        self.assertIsNotNone(view["air"])
        self.assertIsNone(view["air"]["linkage"])

    def test_status_reports_all_feeds(self):
        ad, _calls = make_adapter()
        ad.view()
        st = ad.status()
        self.assertEqual(sorted(st["feeds"].keys()), ["air", "linkage", "weather"])
        self.assertEqual(st["state"], "ok")
        self.assertTrue(st["ok"])


# ------------------------------------------------------------- 服务层 ----

class HandlerTests(unittest.TestCase):
    """真起一个本地服务，用 urllib 打（不走代理）。"""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cfg_path = Path(cls.dir.name) / "config.json"
        cfg_path.write_text(json.dumps({
            "listen_host": "127.0.0.1",
            "port": 0,
            "token_env": "HIS_AM_TOKEN",
            "upstream_base": "http://am.invalid",
            "node_id": "bedroom-air",
        }), encoding="utf-8")
        vs.load_config(str(cfg_path))

        cls.adapter, _calls = make_adapter()
        vs.ViewHandler.adapter = cls.adapter
        vs.ViewHandler.token = "secret-token"

        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), vs.ViewHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.dir.cleanup()

    def _get(self, path, token="secret-token"):
        url = "http://127.0.0.1:%d%s" % (self.port, path)
        req = urllib.request.Request(url)
        if token is not None:
            req.add_header("Authorization", "Bearer " + token)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8")
            try:
                return e.code, json.loads(body)
            except ValueError:
                return e.code, body

    def test_health_is_public(self):
        status, body = self._get("/health", token=None)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["name"], "his-airmonitor-view")
        self.assertIn("upstream", body)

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
        self.assertEqual(body["source"], "homeinfoserver:airmonitor-view")
        self.assertEqual(body["weather"]["today"]["high"], 22)
        self.assertEqual(body["air"]["bedroom"]["co2"], 467)
        self.assertEqual(body["air"]["linkage"]["advice"], "可开窗通风")

    def test_weather_endpoint(self):
        status, body = self._get("/api/weather")
        self.assertEqual(status, 200)
        self.assertEqual(body["item"]["today"]["date"], "2026-12-15")
        self.assertIn("weather", body["upstreams"])

    def test_air_endpoint(self):
        status, body = self._get("/api/air")
        self.assertEqual(status, 200)
        self.assertEqual(body["item"]["bedroom"]["pm25"], 22)
        self.assertEqual(body["linkage"]["advice"], "可开窗通风")
        self.assertIn("linkage", body["upstreams"])

    def test_unknown_endpoint(self):
        status, body = self._get("/api/nope")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "NOT_FOUND")

    def test_no_token_configured_fails_closed(self):
        """进程没配令牌 → 503 fail-closed（不静默放行）。"""
        old = vs.ViewHandler.token
        vs.ViewHandler.token = ""
        try:
            status, body = self._get("/api/view")
            self.assertEqual(status, 503)
            self.assertEqual(body["error"]["code"], "TOKEN_NOT_CONFIGURED")
        finally:
            vs.ViewHandler.token = old


class ConfigTests(unittest.TestCase):
    def test_load_config_requires_upstream_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "c.json"
            p.write_text(json.dumps({"port": 1}), encoding="utf-8")
            with self.assertRaises(ValueError):
                vs.load_config(str(p))

    def test_load_config_rejects_non_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "c.json"
            p.write_text(json.dumps([1, 2]), encoding="utf-8")
            with self.assertRaises(ValueError):
                vs.load_config(str(p))

    def test_now_iso_has_timezone_offset(self):
        """G-2：时间一律带时区偏移，不能是裸 naive 时间。"""
        s = vs.now_iso()
        self.assertTrue(s.endswith("+08:00"), s)


if __name__ == "__main__":
    unittest.main()
