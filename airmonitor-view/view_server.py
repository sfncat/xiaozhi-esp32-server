#!/usr/bin/env python3
"""HIS 侧 AirMonitor 只读适配器（供 HomeBrief 等展示层消费）。

定位：**HIS 侧只读适配器**（`docs/design/角色定位与消息统一规范-2026-12-14.md` §4 模式 B
与 §8「HB ← HIS ← 服务」）。展示层只认这一个端点，不再直连 AirMonitor。

上游是 AirMonitor（`10057`，本体在 home-a/home-b，VIP `192.168.5.100:10057`），
只读三个免 token 端点：

| 上游端点 | 本服务的 feed | 屏端消费面 |
|---|---|---|
| `/api/forecast/latest?days=2` | `weather` | 今日/明日 最高最低温、天气、降水 |
| `/api/overview` | `air` | 卧室 CO2 / PM2.5 / 温度 / 等级 |
| `/api/linkage/view?node=auto` | `air.linkage` | 天气联动建议（可开窗通风等） |

**口径在服务端做完，展示层不复制** —— 这是本项目的核心纪律：
等级文案取自 AirMonitor 的 `ratings`，通风建议取自 AirMonitor 现算的 `advice`，
本服务**不重算阈值、不自己拼解释**（照搬 HomeBrief 对 AirMonitor 的既有纪律：
等级口径全在 `levels.py`，面板不复制任何阈值）。

降级纪律（照搬 HomeBrief `upstreams.py`）：
- TTL 缓存（默认 15s）：屏端 30s 轮询不会反复打上游。
- 上游失败 → 沿用**最后一次成功值**并标 `stale=True` + `age_s`；从未成功过 → 该 feed 为 `null`。
- 单个 feed 失败不拖垮其它 feed。

**本服务不持 AirMonitor 凭据**（三个上游端点免 token），也不改动 AirMonitor 任何状态。
对外只读凭据是本服务自己的读令牌（`HIS_AM_TOKEN` 环境变量，fail-closed）。

零外部依赖、标准库实现。
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

CST = timezone(timedelta(hours=8))
VIEW_VERSION = "1"

# AirMonitor 的 level 是 0–3 整数（ranges：优/良/预警/危险）。
# **只作兜底**：上游 `ratings` 有文案时一律用上游的；这里不重算阈值。
LEVEL_TEXT = {0: "优", 1: "良", 2: "预警", 3: "危险"}


def now_iso():
    """本地时间（带 +08:00 偏移）。时间一律带时区偏移。"""
    return datetime.now(CST).isoformat(timespec="seconds")


def _num(v):
    """宽松数值转换 —— AirMonitor 的 slug value 是字符串（"467"）。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            return None
    return None


class ViewError(Exception):
    """带错误码的异常（错误体统一 {"error":{"code","message"}}）。"""

    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


# ----------------------------------------------------------------- 缓存 ----

class FeedCache:
    """单个 feed 的 TTL 缓存 + stale 降级。

    语义与 HomeBrief `upstreams.py::_Cache` 一致：
    - TTL 内直接返回上次成功值（不打上游）；
    - 拉取失败 → 保留旧值并标 stale（附 age_s）；从未成功过 → 返回 None。
    """

    def __init__(self, ttl=15.0):
        self.ttl = float(ttl)
        self.value = None
        self.ok_ts = 0.0
        self.err = None

    @property
    def state(self):
        """idle=从未成功且未失败（未探测）/ ok / stale（有旧值但最近失败）/ error。"""
        if self.value is None:
            return "idle" if self.err is None else "error"
        return "ok" if self.err is None else "stale"

    def age_s(self):
        if self.value is None:
            return None
        return int(time.time() - self.ok_ts)

    def get(self, fetch):
        """取缓存值；过期或未缓存时调 fetch() 拉取。"""
        now = time.time()
        if self.value is not None and now - self.ok_ts < self.ttl:
            return self.value
        try:
            value = fetch()
            if value is None:
                raise ValueError("上游返回空映射")
            self.value = value
            self.ok_ts = now
            self.err = None
        except Exception as exc:  # noqa: BLE001 —— 上游故障是运维状态，不是致命错误
            self.err = "%s: %s" % (type(exc).__name__, exc)
            if self.value is None:
                return None
        if self.err:
            # 沿用最后一次成功值，标 stale（屏端降透明度；不影响其它字段）
            return dict(self.value, stale=True, age_s=self.age_s())
        return self.value

    def status(self):
        return {
            "state": self.state,
            "ok": self.err is None and self.value is not None,
            "age_s": self.age_s(),
            "err": self.err,
        }


# ----------------------------------------------------------------- 上游 ----

def http_get_json(base, path, timeout):
    """GET 一个上游 JSON 端点。失败抛异常（由 FeedCache 转 stale）。"""
    url = base.rstrip("/") + path
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8"))


# ----------------------------------------------------------------- 归一 ----

def map_forecast(body):
    """`/api/forecast/latest?days=2` → weather 契约。

    屏端解析键：high/low/text/precip（另兼容 temp_max/temp_min/weather）。
    """
    fc = (body or {}).get("forecast") or {}
    days = fc.get("days") or []
    if not days:
        return None

    def day(d):
        hi = _num(d.get("temp_max"))
        lo = _num(d.get("temp_min"))
        pp = _num(d.get("rain_probability"))
        pm = _num(d.get("precipitation"))
        return {
            "date": d.get("date"),
            "high": int(round(hi)) if hi is not None else None,
            "low": int(round(lo)) if lo is not None else None,
            "text": d.get("weather"),
            "precip": int(round(pp)) if pp is not None else None,
            "precip_mm": round(pm, 1) if pm is not None else None,
        }

    return {
        "today": day(days[0]),
        "tomorrow": day(days[1]) if len(days) > 1 else None,
        "source": "airmonitor",
        "source_ts": fc.get("issued_ts"),
    }


def map_overview(body, node_id):
    """`/api/overview` → air 契约（取指定 node 的子集）。

    屏端解析：air.bedroom.{co2,pm25,temp,level}；level 用上游 ratings.air 文案。
    """
    nodes = (body or {}).get("nodes") or []
    node = next((n for n in nodes if n.get("node") == node_id), None)
    if node is None:
        return None
    slugs = node.get("slugs") or {}

    def val(name):
        return _num((slugs.get(name) or {}).get("value"))

    co2 = val("co2")
    pm25 = val("pm2_5")
    temp = val("temperature")
    if co2 is None and pm25 is None and temp is None:
        return None

    lv = (slugs.get("co2") or {}).get("level")
    level = (node.get("ratings") or {}).get("air")
    if not level and isinstance(lv, int):
        level = LEVEL_TEXT.get(lv)
    return {
        "bedroom": {
            "co2": int(round(co2)) if co2 is not None else None,
            "pm25": int(round(pm25)) if pm25 is not None else None,
            "temp": round(temp, 1) if temp is not None else None,
            "level": level or "",
        },
        "source": "airmonitor",
        "source_ts": node.get("last_ts"),
    }


def map_linkage(body):
    """`/api/linkage/view?node=auto` → air.linkage 契约（只留屏端展示面）。

    advice 是上游**现算**的可直接显示短语；reasons 截前 2 条。
    等级/阈值口径全在 AirMonitor `levels.py`，本服务不复制任何阈值。
    advice 为空或「数据不足」→ None（屏端静默隐藏角标）。
    """
    a = (body or {}).get("assessment") or {}
    advice = a.get("advice")
    if not advice or advice == "数据不足":
        return None
    w = (body or {}).get("weather") or {}
    outdoor = (body or {}).get("outdoor") or {}
    return {
        "advice": advice,
        "ventilation": a.get("ventilation"),
        "comfort_space": a.get("comfort_space"),
        "temp_suitable": outdoor.get("temp_suitable"),
        "reasons": (outdoor.get("reasons") or [])[:2],
        "outdoor_weather": {"temperature": w.get("temperature"), "text": w.get("weather")},
        "source_ts": w.get("received_ts") or w.get("ts"),
    }


# --------------------------------------------------------------- 聚合器 ----

class AirMonitorAdapter:
    """三个 feed 的聚合器。配置在构造时注入，便于离线测试。"""

    def __init__(self, base, node_id="bedroom-air", ttl=15.0, timeout=3.0,
                 fetcher=None):
        self.base = base.rstrip("/")
        self.node_id = node_id
        self.timeout = float(timeout)
        self._fetch = fetcher or (lambda path: http_get_json(self.base, path, self.timeout))
        self._weather = FeedCache(ttl)
        self._air = FeedCache(ttl)
        self._linkage = FeedCache(ttl)

    def weather(self):
        return self._weather.get(lambda: map_forecast(self._fetch("/api/forecast/latest?days=2")))

    def air(self):
        return self._air.get(lambda: map_overview(self._fetch("/api/overview"), self.node_id))

    def linkage(self):
        return self._linkage.get(
            lambda: map_linkage(self._fetch("/api/linkage/view?node=auto")))

    def view(self):
        """聚合视图。air 成功时把 linkage 挂到 air.linkage（与 HB dashboard 同构）。"""
        weather = self.weather()
        air = self.air()
        if air is not None:
            # 联动建议是 air 契约的可选增补键；None = 联动不可用（降级同 schema）
            air = dict(air)
            air["linkage"] = self.linkage()
        return {
            "weather": weather,
            "air": air,
            "upstreams": {
                "weather": self._weather.status(),
                "air": self._air.status(),
                "linkage": self._linkage.status(),
            },
        }

    def status(self):
        """只报缓存状态，不触发新请求（给 /health 用）。"""
        feeds = {
            "weather": self._weather.status(),
            "air": self._air.status(),
            "linkage": self._linkage.status(),
        }
        ages = [f["age_s"] for f in feeds.values() if f["age_s"] is not None]
        errs = [f["err"] for f in feeds.values() if f["err"]]
        states = [f["state"] for f in feeds.values()]
        if all(s == "ok" for s in states):
            state = "ok"
        elif any(s == "ok" or s == "stale" for s in states):
            state = "stale"
        elif any(s == "error" for s in states):
            state = "error"
        else:
            state = "idle"
        return {
            "url": self.base,
            "state": state,
            "ok": all(f["state"] == "ok" for f in feeds.values()),
            "age_s": min(ages) if ages else None,
            "err": "; ".join(errs) if errs else None,
            "feeds": feeds,
        }


# ----------------------------------------------------------------- 服务 ----

def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ValueError("配置不是 JSON 对象")
    if not cfg.get("upstream_base"):
        raise ValueError("配置缺少 upstream_base")
    return cfg


def _send_json(handler, status, payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()
    handler.wfile.write(body)


class ViewHandler(BaseHTTPRequestHandler):
    server_version = "his-airmonitor-view/" + VIEW_VERSION
    protocol_version = "HTTP/1.1"

    # 在 server 上（每个进程一份）
    adapter = None
    token = ""

    def log_message(self, fmt, *args):
        sys.stderr.write("[his-airmonitor-view] %s - %s\n"
                         % (self.address_string(), fmt % args))

    def _authorized(self):
        """Bearer 令牌校验。令牌从进程环境读（systemd Environment= 或 600 env 文件），
        **不写进 config.json**。未配置令牌 → 503 fail-closed。"""
        if not self.token:
            raise ViewError("TOKEN_NOT_CONFIGURED",
                            "服务未配置读令牌（fail-closed）", 503)
        header = self.headers.get("Authorization") or ""
        if not header.startswith("Bearer "):
            raise ViewError("UNAUTHORIZED", "缺少 Bearer 令牌", 401)
        got = header[len("Bearer "):].strip()
        import hmac
        if not hmac.compare_digest(got, self.token):
            raise ViewError("UNAUTHORIZED", "令牌无效", 401)

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path in ("/health", "/healthz"):
                # 健康端点公开，不校验令牌
                _send_json(self, 200, {
                    "ok": True,
                    "name": "his-airmonitor-view",
                    "version": VIEW_VERSION,
                    "serverTime": now_iso(),
                    "tz": "+08:00",
                    "upstream": self.adapter.status(),
                })
                return

            if path == "/api/view":
                self._authorized()
                payload = self.adapter.view()
                payload.update({
                    "ok": True,
                    "version": VIEW_VERSION,
                    "name": "his-airmonitor-view",
                    "serverTime": now_iso(),
                    "tz": "+08:00",
                    "generated_at": now_iso(),
                    "source": "homeinfoserver:airmonitor-view",
                })
                _send_json(self, 200, payload)
                return

            if path == "/api/weather":
                self._authorized()
                _send_json(self, 200, {
                    "ok": True,
                    "version": VIEW_VERSION,
                    "serverTime": now_iso(),
                    "item": self.adapter.weather(),
                    # 形状与 /api/view 的 upstreams 一致（都是 feeds 字典），消费方不用记两套
                    "upstreams": {"weather": self.adapter._weather.status()},
                })
                return

            if path == "/api/air":
                self._authorized()
                _send_json(self, 200, {
                    "ok": True,
                    "version": VIEW_VERSION,
                    "serverTime": now_iso(),
                    "item": self.adapter.air(),
                    "linkage": self.adapter.linkage(),
                    "upstreams": {
                        "air": self.adapter._air.status(),
                        "linkage": self.adapter._linkage.status(),
                    },
                })
                return

            _send_json(self, 404, {"error": {"code": "NOT_FOUND",
                                              "message": "无此端点"}})
        except ViewError as exc:
            _send_json(self, exc.status,
                       {"error": {"code": exc.code, "message": exc.message}})
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("[his-airmonitor-view] 未预期错误: %r\n" % (exc,))
            _send_json(self, 500, {"error": {"code": "INTERNAL",
                                              "message": "服务内部错误"}})


def main(argv=None):
    ap = argparse.ArgumentParser(description="HIS AirMonitor 只读视图服务")
    ap.add_argument("--config", required=True, help="配置文件路径")
    ap.add_argument("--host", default=None, help="监听地址（默认取配置 listen_host）")
    ap.add_argument("--port", type=int, default=None, help="监听端口（默认取配置 port）")
    ap.add_argument("--print-view", action="store_true",
                    help="只打印一次视图到 stdout 后退出（不启服务）")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    token = os.environ.get(cfg.get("token_env", "HIS_AM_TOKEN"), "")
    if not args.print_view and not token:
        sys.stderr.write(
            "[his-airmonitor-view] 未设置 %s → 按 fail-closed 拒绝提供数据\n"
            % cfg.get("token_env", "HIS_AM_TOKEN"))
        return 2

    adapter = AirMonitorAdapter(
        base=cfg["upstream_base"],
        node_id=cfg.get("node_id", "bedroom-air"),
        ttl=cfg.get("ttl_s", 15.0),
        timeout=cfg.get("timeout_s", 3.0),
    )

    if args.print_view:
        print(json.dumps(adapter.view(), ensure_ascii=False, indent=2))
        return 0

    host = args.host or cfg.get("listen_host", "0.0.0.0")
    port = args.port or int(cfg.get("port", 10071))

    ViewHandler.adapter = adapter
    ViewHandler.token = token
    httpd = ThreadingHTTPServer((host, port), ViewHandler)
    sys.stderr.write("[his-airmonitor-view] 监听 %s:%d（上游 %s，node=%s）\n"
                     % (host, port, cfg["upstream_base"], adapter.node_id))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
