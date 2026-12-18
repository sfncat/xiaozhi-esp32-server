#!/usr/bin/env python3
"""InfoHub 正式服务（统一查询 + 受控投递 + 配置校验，HA 纳管）。

- 默认只绑定 127.0.0.1:10098（config 可改）；同机消费，由 HA 随 VIP 启停；
- GET 只读查询接口 + 本地静态页，另开放 POST /api/info/deliver 受控投递端点（独立令牌）；
- 凭据只在环境变量里（config 只写 token_env 名字），未配置令牌的消费方一律 401；
- 所有数据/错误都按 consumer 白名单过滤（source/kind/字段），非管理方看不到源地址/原始错误。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from info_hub import (
    ApiError,
    ConfigError,
    HUB_VERSION,
    InfoStore,
    consumer_from_token,
    load_config,
    now_iso,
    query_items,
    render_voice_answer,
    sync_all,
    sync_due_sources,
)
from delivery import DeliveryLedger, publish_once

HERE = Path(__file__).resolve().parent

# HB NoticeRequest 允许的投递字段（对齐 feishu/feishu_gateway/notifier.py 的 _HTTP_FIELDS）
_DELIVER_FIELDS = ("id", "title", "body", "url", "source", "level", "ttl_s",
                   "subtitle", "layout", "accent", "items", "expires_at")


def notice_id_allowed(notice_id, allowed):
    """白名单匹配：精确 id 或 `前缀*` 通配（如 expo-* / culture-*）。

    - allowed 为空 = 不限制（兼容旧配置）；
    - 条目含 * ：按 startswith 匹配，但拒绝裸 `*` 全开（校验层已挡，这里再兜底）；
    - 条目无 * ：精确匹配。
    """
    if not allowed:
        return True
    for entry in allowed:
        if not isinstance(entry, str) or not entry:
            continue
        if "*" in entry:
            if entry.strip() == "*":
                continue  # 禁止裸通配
            prefix = entry.split("*", 1)[0]
            if notice_id.startswith(prefix):
                return True
        elif notice_id == entry:
            return True
    return False


def _json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")


def make_handler(cfg, store, delivery_ctx=None):
    delivery_ctx = delivery_ctx or {"enabled": False}

    class HubHandler(BaseHTTPRequestHandler):
        server_version = "his-info-hub/" + HUB_VERSION
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            sys.stderr.write("[info-hub] %s - %s\n" % (self.address_string(), fmt % args))

        def _send(self, status, body, content_type="application/json; charset=utf-8", extra=None):
            if isinstance(body, (dict, list)):
                body = _json_bytes(body)
            elif isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _error(self, status, code, message):
            self._send(status, {"ok": False, "error": {"code": code, "message": message}})

        def _consumer(self):
            auth = self.headers.get("Authorization", "")
            token = ""
            if auth.startswith("Bearer "):
                token = auth[len("Bearer "):].strip()
            consumer = consumer_from_token(cfg, token)
            if consumer is None:
                raise ApiError(401, "UNAUTHORIZED", "缺少或无效的消费方令牌")
            return consumer

        def _params(self):
            parsed = urlparse(self.path)
            return parsed.path, {
                k: v[0] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()
            }

        def do_GET(self):
            try:
                path, params = self._params()
                if path == "/health":
                    return self._send(200, {
                        "ok": True, "name": "his-info-hub", "version": HUB_VERSION,
                        "mode": "production", "server_time": now_iso(),
                    })
                if path in ("/", "/pilot"):
                    return self._pilot_page()
                if path.startswith("/api/info/"):
                    consumer = self._consumer()
                    if path == "/api/info/query":
                        return self._send(200, query_items(store, cfg, consumer, raw_params=params))
                    if path.startswith("/api/info/preset/"):
                        name = unquote(path[len("/api/info/preset/"):]).strip("/")
                        return self._send(200, query_items(store, cfg, consumer, preset_name=name))
                    if path == "/api/info/kinds":
                        return self._send(200, self._kinds(consumer))
                    if path == "/api/info/sources":
                        return self._send(200, self._sources(consumer))
                    if path == "/api/info/shadow-notices":
                        if not consumer.admin:
                            raise ApiError(403, "FORBIDDEN", "影子通知仅管理消费方可查看")
                        return self._send(200, {
                            "ok": True, "status": "shadow-only",
                            "note": "影子试算，无生产推送副作用（兼容只读入口，正式投递走 /api/info/deliver）",
                            "intents": store.list_shadow_notices(source=params.get("source")),
                        })
                    if path == "/api/info/voice/answer":
                        preset = params.pop("preset", None)
                        return self._send(200, render_voice_answer(
                            store, cfg, consumer, raw_params=params, preset_name=preset))
                raise ApiError(404, "NOT_FOUND", "未知路径")
            except ApiError as exc:
                self._error(exc.status, exc.code, exc.message)
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write("[info-hub] internal error: %s\n" % exc)
                self._error(500, "INTERNAL", "内部错误")

        def do_POST(self):
            """受控投递端点：默认关闭；开启后只接受独立 delivery 令牌，走唯一出口。"""
            path, _ = self._params()
            if path != "/api/info/deliver":
                return self._error(405, "READ_ONLY", "查询服务只读；仅 /api/info/deliver 可受控调用")
            if not delivery_ctx.get("enabled"):
                return self._error(403, "DELIVERY_DISABLED", "受控投递未启用")
            # 独立令牌：不复用消费方 token，避免 console/HB 凭据意外获得推送能力
            import hmac
            expected = os.environ.get(delivery_ctx.get("token_env") or "", "")
            auth = self.headers.get("Authorization", "")
            token = auth[len("Bearer "):].strip() if auth.startswith("Bearer ") else ""
            if not expected or not token or not hmac.compare_digest(expected, token):
                return self._error(401, "UNAUTHORIZED", "缺少或无效的投递令牌")
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 65536:
                    return self._error(400, "BAD_REQUEST", "请求体为空或过大")
                raw = self.rfile.read(length)
                notice = json.loads(raw.decode("utf-8"))
                if not isinstance(notice, dict):
                    return self._error(400, "BAD_REQUEST", "请求体必须是 JSON 对象")
            except (ValueError, UnicodeDecodeError) as exc:
                return self._error(400, "BAD_REQUEST", "请求体不是合法 JSON: %s" % exc)

            notice_id = notice.get("id")
            allowed = delivery_ctx.get("allowed_notice_ids") or []
            if not isinstance(notice_id, str) or not notice_id:
                return self._error(400, "BAD_REQUEST", "notice.id 必填")
            if not notice_id_allowed(notice_id, allowed):
                return self._error(403, "NOTICE_NOT_ALLOWED", "notice.id 不在允许清单: %s" % notice_id)
            # 字段白名单：只透传 HB NoticeRequest 允许字段，杜绝任意字段注入
            clean = {k: notice[k] for k in _DELIVER_FIELDS if k in notice}

            try:
                res = publish_once(
                    clean,
                    delivery_ctx["notice_cfg"],
                    delivery_ctx["ledger"],
                    delivery_ctx.get("source") or "infohub",
                    now_iso(),
                )
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write("[info-hub] deliver error: %s\n" % exc)
                return self._error(500, "DELIVER_ERROR", "投递失败: %s" % exc)
            self._audit_delivery(delivery_ctx, clean, res)
            return self._send(200 if res.get("ok") else 502, res)

        def _audit_delivery(self, ctx, notice, res):
            audit_path = ctx.get("audit_log")
            if not audit_path:
                return
            rec = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "actor": "his-infohub",
                "action": "notice.deliver",
                "detail": {"id": notice.get("id"), "status": res.get("status"),
                           "fingerprint": res.get("fingerprint"),
                           "skipped": bool(res.get("skipped")),
                           "channel": res.get("channel")},
                "result": "ok" if res.get("ok") else "fail",
            }
            if res.get("error"):
                rec["reason"] = res["error"]
            try:
                with open(audit_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except Exception as exc:  # noqa: BLE001 —— 审计失败不影响投递结果
                sys.stderr.write("[info-hub] deliver audit failed: %s\n" % exc)

        do_PUT = do_POST
        do_DELETE = do_POST

        def _pilot_page(self):
            page = HERE / "static" / "pilot.html"
            try:
                data = page.read_bytes()
            except OSError:
                raise ApiError(500, "INTERNAL", "pilot.html 不存在")
            return self._send(200, data, "text/html; charset=utf-8")

        def _kinds(self, consumer):
            out = []
            for kid, k in cfg["kinds"].items():
                if not consumer.allows_kind(kid):
                    continue
                fields = k.get("fields") or {}
                out.append({
                    "kind": kid,
                    "display_name": k.get("display_name"),
                    "aliases": k.get("aliases") or [],
                    "fields": [
                        {"key": fk, "label": fv.get("label", fk),
                         "type": fv.get("type", "string"), "unit": fv.get("unit")}
                        for fk, fv in fields.items()
                    ],
                    "card_fields": k.get("card_fields") or [],
                    "voice_template": k.get("voice_template"),
                    "default_query": k.get("default_query") or {},
                    "time": k.get("time") or {},
                })
            return {"ok": True, "kinds": out}

        def _sources(self, consumer):
            items = []
            for sid, s in cfg["sources"].items():
                if not consumer.allows_source(sid):
                    continue
                fr = store.freshness(cfg, sid)
                row = {
                    "id": sid,
                    "kind": s["kind"],
                    "sync_mode": s["sync_mode"],
                    "freshness": fr["state"],
                    "last_success_at": fr["last_success_at"],
                    "last_attempt_at": fr["last_attempt_at"],
                    "age_s": fr["age_s"],
                    "health_note": fr["health_note"],
                }
                if fr["sync_mode"] == "rolling_window":
                    row["scope_note"] = "已采集的最近条目，不等于完整目录；滚出窗口不代表上游删除"
                if consumer.admin:
                    row.update({
                        "enabled": s.get("enabled", True),
                        "connector": s.get("connector"),
                        "endpoint": s.get("url") or s.get("path"),
                        "scope": s.get("scope"),
                        "last_error": fr["last_error"],
                        "counts": store.source_counts(sid),
                    })
                items.append(row)
            return {"ok": True, "sources": items}

    return HubHandler


def _scheduler_loop(cfg, store, stop_event, synced_on_start=False):
    """后台按 source.poll_every_s 定期刷新源（默认 900s）；失败不退出、不污染其它源。"""
    due_map = {}
    mono = time.monotonic()
    if synced_on_start:
        for sid, s in cfg["sources"].items():
            if s.get("enabled", True):
                due_map[sid] = mono + int(s.get("poll_every_s", 900))
    while not stop_event.is_set():
        try:
            results = sync_due_sources(store, cfg, due_map, time.monotonic())
            if results:
                ok = sum(1 for r in results if r.get("ok"))
                sys.stderr.write("[info-hub] scheduled sync: %d source(s), ok=%d\n" % (len(results), ok))
                for r in results:
                    if not r.get("ok"):
                        sys.stderr.write("[info-hub] sync failed %s: %s\n" % (
                            r.get("source"), str(r.get("error"))[:200]))
        except Exception as exc:  # noqa: BLE001 —— 调度线程不能因单次异常退出
            sys.stderr.write("[info-hub] scheduler error: %s\n" % exc)
        mono = time.monotonic()
        enabled = [sid for sid, s in cfg["sources"].items() if s.get("enabled", True)]
        if enabled:
            wait = max(1.0, min(30.0, min(due_map.get(sid, mono) for sid in enabled) - mono))
        else:
            wait = 30.0
        stop_event.wait(wait)


def build_delivery_ctx(cfg):
    """从 delivery 配置构建投递上下文；未启用返回 {enabled:False}。"""
    d = cfg.get("delivery") or {}
    if not d.get("enabled"):
        return {"enabled": False}
    notice_cfg = {}
    ncpath = d.get("notice_config")
    if ncpath and os.path.exists(ncpath):
        with open(ncpath, encoding="utf-8") as fh:
            full = json.load(fh)
        notice_cfg = full.get("notice") or {}
    else:
        raise ConfigError("delivery.enabled=true 但 notice_config 不存在: %s" % ncpath)
    ledger = DeliveryLedger(cfg["db_path"])
    return {
        "enabled": True,
        "token_env": d.get("token_env"),
        "allowed_notice_ids": d.get("allowed_notice_ids") or [],
        "notice_cfg": notice_cfg,
        "ledger": ledger,
        "source": d.get("source") or "infohub",
        "audit_log": d.get("audit_log"),
    }


def run_server(cfg, store, synced_on_start=False):
    delivery_ctx = build_delivery_ctx(cfg)
    if delivery_ctx.get("enabled"):
        sys.stderr.write("[info-hub] controlled delivery ENABLED (ids=%s)\n"
                         % (delivery_ctx["allowed_notice_ids"],))
    handler = make_handler(cfg, store, delivery_ctx)
    bind = cfg["server"]["bind"]
    port = int(cfg["server"]["port"])
    httpd = ThreadingHTTPServer((bind, port), handler)
    httpd.daemon_threads = True
    stop_event = threading.Event()
    scheduler = threading.Thread(
        target=_scheduler_loop, args=(cfg, store, stop_event, synced_on_start),
        name="info-hub-scheduler", daemon=True,
    )
    scheduler.start()
    sys.stderr.write("[info-hub] listening on http://%s:%s (delivery=%s)\n"
                     % (bind, port, "on" if delivery_ctx.get("enabled") else "readonly"))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        httpd.server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="HIS InfoHub (production, HA-managed; query + controlled delivery)")
    parser.add_argument("--config", required=True)
    parser.add_argument("--check-config", action="store_true", help="只校验配置，不启动/不改数据")
    parser.add_argument("--sync", action="store_true", help="同步 enabled 源一次后退出")
    parser.add_argument("--serve", action="store_true", help="起查询/投递服务（默认动作）")
    parser.add_argument("--sync-on-start", action="store_true", help="先同步再起服务")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        sys.stderr.write("CONFIG ERROR: %s\n" % exc)
        return 2
    if args.check_config:
        print(json.dumps({
            "ok": True, "config_version": 1,
            "kinds": sorted(cfg["kinds"]), "sources": sorted(cfg["sources"]),
            "presets": sorted(cfg.get("presets") or {}),
            "consumers": [c["name"] for c in cfg["consumers"]],
            "notes": "配置白名单校验通过；未连接/未启动服务",
        }, ensure_ascii=False, indent=2))
        return 0
    store = InfoStore(cfg["db_path"])
    if args.sync or args.sync_on_start:
        results = sync_all(store, cfg)
        print(json.dumps({"ok": all(r.get("ok") for r in results), "results": results},
                         ensure_ascii=False, indent=2))
        if args.sync and not args.serve and not args.sync_on_start:
            return 0 if all(r.get("ok") for r in results) else 1
    if args.serve or not args.sync:
        if not args.check_config:
            run_server(cfg, store, synced_on_start=bool(args.sync or args.sync_on_start))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
