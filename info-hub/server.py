#!/usr/bin/env python3
"""InfoHub 正式服务（统一查询 + 受控投递 + 配置校验，HA 纳管）。

- 默认只绑定 127.0.0.1:10098（config 可改）；同机消费，由 HA 随 VIP 启停；
- GET 只读查询接口 + 本地静态页，另开放 POST /api/info/deliver 受控投递端点（独立令牌）；
- 凭据只在环境变量里（config 只写 token_env 名字），未配置令牌的消费方一律 401；
- 所有数据/错误都按 consumer 白名单过滤（source/kind/字段），非管理方看不到源地址/原始错误。
"""

from __future__ import annotations

import argparse
import hmac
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
    sync_source,
)
from delivery import DeliveryLedger, publish_once
from fact import (  # noqa: F401  fact 接入（签认单冻结契约）；MAX_BODY_BYTES 供端点用
    FactError,
    FactLedger,
    MAX_BODY_BYTES,
    RateLimiter,
    normalize_since,
    validate_fact,
)

HERE = Path(__file__).resolve().parent

# 「抓取 → 提交」串行化：后台调度与手动同步共享同一把锁（评审 P0-4）。
# SQLite 只串行化写入，抓取发生在事务之前，没有这把锁时旧快照可能晚提交覆盖新条目。
_SYNC_LOCK = threading.Lock()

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


def make_handler(cfg, store, delivery_ctx=None, fact_ctx=None):
    delivery_ctx = delivery_ctx or {"enabled": False}
    fact_ctx = fact_ctx or {"enabled": False}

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

        def _error(self, status, code, message, extra=None):
            self._send(status, {"ok": False, "error": {"code": code, "message": message}},
                       extra=extra)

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
                    if path == "/api/info/facts":
                        return self._handle_facts_query(consumer, params)
                raise ApiError(404, "NOT_FOUND", "未知路径")
            except ApiError as exc:
                self._error(exc.status, exc.code, exc.message)
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write("[info-hub] internal error: %s\n" % exc)
                self._error(500, "INTERNAL", "内部错误")

        def do_POST(self):
            """受控写路径：/api/info/deliver（通知闸门）与 /api/info/fact（fact 接入）。
            两者凭据、账本、限流完全独立；其余路径一律 405 只读。"""
            path, _ = self._params()
            if path == "/api/info/fact":
                return self._handle_fact()
            if path == "/api/info/admin/sync":
                try:
                    return self._handle_admin_sync()
                except ApiError as exc:
                    return self._error(exc.status, exc.code, exc.message)
            if path != "/api/info/deliver":
                return self._error(405, "READ_ONLY",
                                   "查询服务只读；仅 /api/info/deliver、/api/info/fact 与 "
                                   "/api/info/admin/sync 可受控调用")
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

        def _handle_admin_sync(self):
            """管理消费方触发的一次「受限来源」同步（评审 P0-4 / 方案 §4.3）。

            - 独立令牌（admin_sync.token_env，默认 HIS_INFO_SYNC_TOKEN），不复用查询 / fact / 投递凭据；
            - 默认关闭（admin_sync.enabled=false），开启后仍受 allowed_sources 白名单约束；
            - 与后台调度共享 _SYNC_LOCK（抓取 → 提交串行），不触发任何投递。
            """
            path, _ = self._params()
            if path != "/api/info/admin/sync":
                raise ApiError(404, "NOT_FOUND", "未知路径")
            gate = cfg.get("admin_sync") or {}
            if not gate.get("enabled"):
                raise ApiError(403, "ADMIN_SYNC_DISABLED", "管理同步未启用")
            expected = os.environ.get(gate.get("token_env") or "HIS_INFO_SYNC_TOKEN", "")
            auth = self.headers.get("Authorization", "")
            token = auth[len("Bearer "):].strip() if auth.startswith("Bearer ") else ""
            if not expected or not token or not hmac.compare_digest(expected, token):
                raise ApiError(401, "UNAUTHORIZED", "缺少或无效的同步令牌")
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 65536:
                    raise ApiError(400, "BAD_REQUEST", "请求体为空或过大")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(body, dict):
                    raise ApiError(400, "BAD_REQUEST", "请求体必须是 JSON 对象")
            except (ValueError, UnicodeDecodeError) as exc:
                raise ApiError(400, "BAD_REQUEST", "请求体不是合法 JSON: %s" % exc)
            requested = body.get("sources")
            allowed = gate.get("allowed_sources") or []
            if requested is None:
                # 「全部」= 启用 ∩ 白名单（白名单未列的不静默同步，直接不纳入）。
                targets = [sid for sid, s in cfg["sources"].items()
                           if s.get("enabled", True) and (not allowed or sid in allowed)]
            elif isinstance(requested, list) and all(isinstance(x, str) for x in requested):
                targets = requested
            else:
                raise ApiError(400, "BAD_REQUEST", "sources 必须是字符串数组")
            results = []
            with _SYNC_LOCK:
                for sid in targets:
                    if sid not in cfg["sources"]:
                        results.append({"ok": False, "source": sid, "error": "UNKNOWN_SOURCE"})
                        continue
                    if allowed and sid not in allowed:
                        results.append({"ok": False, "source": sid, "error": "SOURCE_NOT_ALLOWED"})
                        continue
                    if not cfg["sources"][sid].get("enabled", True):
                        results.append({"ok": False, "source": sid, "error": "SOURCE_DISABLED"})
                        continue
                    try:
                        results.append(sync_source(store, cfg, sid))
                    except Exception as exc:  # noqa: BLE001 —— 单源失败不影响其它源
                        sys.stderr.write("[info-hub] admin sync %s failed: %s\n" % (sid, exc))
                        results.append({"ok": False, "source": sid, "error": "INTERNAL: %s" % exc})
            ok = bool(results) and all(r.get("ok") for r in results)
            return self._send(200 if ok else 502, {"ok": ok, "results": results})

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

        def _handle_fact(self):
            """fact 接入端点（签认单 §2/§3 冻结契约）：令牌↔source 绑定、幂等三分、
            持久化成功才确认；fact 不触发任何通知（与 notice 闸门完全独立）。"""
            import hmac
            import sqlite3
            if not fact_ctx.get("enabled"):
                return self._error(403, "FACT_DISABLED", "fact 接入未启用")
            # 授权只看令牌：令牌在服务端绑定唯一 source，请求体自报来源不参与授权
            auth = self.headers.get("Authorization", "")
            token = auth[len("Bearer "):].strip() if auth.startswith("Bearer ") else ""
            bound_source = None
            if token:
                for src_name, src_cfg in (fact_ctx.get("sources") or {}).items():
                    expected = os.environ.get(src_cfg.get("token_env") or "", "")
                    if expected and hmac.compare_digest(expected, token):
                        bound_source = src_name
                        break
            if bound_source is None:
                self._audit_fact(None, None, "rejected", reason="unauthorized", ok=False)
                return self._error(401, "UNAUTHORIZED", "缺少或无效的 fact 令牌")
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length <= 0 or length > MAX_BODY_BYTES:
                return self._error(400, "BAD_REQUEST", "请求体为空或过大")
            try:
                raw = self.rfile.read(length)
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                return self._error(400, "BAD_REQUEST", "请求体不是合法 JSON: %s" % exc)
            if not isinstance(body, dict):
                # JSON 合法但不是对象：按契约 400 永久拒绝，不当跨来源
                self._audit_fact(bound_source, None, "rejected", reason="BAD_REQUEST", ok=False)
                return self._error(400, "BAD_REQUEST", "请求体必须是 JSON 对象")

            src_cfg = fact_ctx["sources"][bound_source]
            # 顶层 source 与令牌绑定不符 / 未注册来源：跨来源拒绝并落审计
            body_source = body.get("source")
            if body_source != bound_source:
                self._audit_fact(body_source, None, "rejected",
                                 reason="cross_source", ok=False)
                return self._error(403, "CROSS_SOURCE",
                                   "source 与令牌绑定不符: %s" % body_source)

            # 限流独立于 notice 闸门（签认单 §3.3：背压 429/503 + Retry-After）
            limiter = fact_ctx.get("limiter")
            ok, retry_after = limiter.allow(bound_source, time.monotonic())
            if not ok:
                self._audit_fact(bound_source, body.get("id"),
                                 "rate_limited", reason="rate_limit", ok=False)
                return self._error(429, "RATE_LIMITED", "fact 限流，请按 Retry-After 退避",
                                   extra={"Retry-After": str(retry_after)})
            try:
                rec = validate_fact(body, src_cfg)
            except FactError as exc:
                self._audit_fact(bound_source, body.get("id"),
                                 "rejected", reason=exc.code, ok=False)
                return self._error(exc.status, exc.code, exc.message)
            ledger = fact_ctx.get("ledger")
            try:
                status = ledger.ingest(rec, bound_source, now_iso())
            except sqlite3.OperationalError as exc:
                # 库忙/锁超时 → 背压 503，发送方按 Retry-After 退避补发（同 id）
                sys.stderr.write("[info-hub] fact store busy: %s\n" % exc)
                return self._error(503, "STORE_BUSY", "存储暂不可用，请退避重试",
                                   extra={"Retry-After": "5"})
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write("[info-hub] fact ingest error: %s\n" % exc)
                self._audit_fact(bound_source, rec["id"], "error",
                                 reason="%s: %s" % (type(exc).__name__, exc), ok=False)
                return self._error(500, "FACT_ERROR", "入库失败")
            self._audit_fact(bound_source, rec["id"], status, ok=(status != "conflict"))
            if status == "conflict":
                return self._error(409, "CONFLICT",
                                   "同 id 但内容不一致，发送方应停止该 id 重试并告警")
            return self._send(200, {"ok": True, "status": status, "id": rec["id"]})

        def _handle_facts_query(self, consumer, params):
            """fact 历史只读查询（签认单 §4.2）：一期仅管理令牌；since 是筛选不是游标；
            truncated 不称回放；不展示「当前故障」。"""
            if not consumer.admin:
                raise ApiError(403, "FORBIDDEN", "fact 历史查询仅管理消费方可访问")
            if not fact_ctx.get("enabled"):
                raise ApiError(403, "FACT_DISABLED", "fact 接入未启用")
            limit = params.get("limit", "20")
            try:
                limit = int(limit)
            except ValueError:
                raise ApiError(400, "BAD_REQUEST", "limit 必须是整数")
            level = params.get("level")
            if level is not None and level not in ("P0", "P1"):
                raise ApiError(400, "BAD_REQUEST", "level 只允许 P0/P1")
            since = params.get("since")
            if since is not None:
                try:
                    since = normalize_since(since)  # 归一到库内 +08:00 形态再做字符串比较
                except (ValueError, TypeError):
                    raise ApiError(400, "BAD_REQUEST",
                                   "since 必须为带时区的 ISO8601 时间（如 2026-12-18T00:00:00+08:00）")
            try:
                rows, truncated = fact_ctx["ledger"].query(
                    source=params.get("source"), level=level,
                    since=since, limit=limit)
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write("[info-hub] facts query error: %s\n" % exc)
                raise ApiError(500, "INTERNAL", "查询失败")
            facts = [{
                "id": r["id"], "source": r["source"], "type": r["type"],
                "key": r["key"], "occurred_at": r["occurred_at"], "ts": r["ts"],
                "payload": json.loads(r["payload_json"]),
            } for r in rows]
            return self._send(200, {
                "ok": True,
                "facts": facts,
                "count": len(facts),
                "limit": max(1, min(50, limit)),
                "truncated": truncated,
                "note": "since 为筛选条件（ts>=since），不是回放游标；truncated 表示超过本页上限",
            })

        def _audit_fact(self, source, fact_id, status, reason=None, ok=True):
            """fact 全量审计：accepted/duplicate/rejected/rate_limited/conflict/error 都记。"""
            audit_path = fact_ctx.get("audit_log")
            if not audit_path:
                return
            rec = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "actor": "his-infohub",
                "action": "fact.ingest",
                "detail": {"source": source, "id": fact_id, "status": status},
                "result": "ok" if ok else "fail",
            }
            if reason:
                rec["reason"] = reason
            try:
                with open(audit_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except Exception as exc:  # noqa: BLE001 —— 审计失败不影响接收结果
                sys.stderr.write("[info-hub] fact audit failed: %s\n" % exc)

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


def _scheduler_loop(cfg, store, stop_event, synced_on_start=False, fact_ctx=None):
    """后台按 source.poll_every_s 定期刷新源（默认 900s）；失败不退出、不污染其它源。"""
    due_map = {}
    mono = time.monotonic()
    if synced_on_start:
        for sid, s in cfg["sources"].items():
            if s.get("enabled", True):
                due_map[sid] = mono + int(s.get("poll_every_s", 900))
    last_purge_day = None
    while not stop_event.is_set():
        try:
            with _SYNC_LOCK:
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
        # fact 保留期：每日一次（跨天才跑，避免频繁 DELETE）
        if fact_ctx and fact_ctx.get("enabled"):
            today = time.strftime("%Y-%m-%d")
            if today != last_purge_day:
                last_purge_day = today
                try:
                    _purge_facts_daily(fact_ctx)
                except Exception as exc:  # noqa: BLE001 —— 清理失败不影响同步
                    sys.stderr.write("[info-hub] fact purge failed: %s\n" % exc)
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


def build_fact_ctx(cfg):
    """从 fact 配置构建 fact 接入上下文；未启用返回 {enabled:False}（签认单 §4.1）。"""
    f = cfg.get("fact") or {}
    if not f.get("enabled"):
        return {"enabled": False}
    sources = f.get("sources") or {}
    if not sources:
        raise ConfigError("fact.enabled=true 但 fact.sources 为空")
    return {
        "enabled": True,
        "sources": sources,  # {name: {token_env, types, href_prefixes}}；令牌在请求时从 env 读
        "ledger": FactLedger(cfg["db_path"]),
        "limiter": RateLimiter(f.get("rate_limit_per_min") or 60),
        "audit_log": f.get("audit_log"),
        "retain_days": f.get("retain_days") or 90,
    }


def _purge_facts_daily(fact_ctx):
    """保留期清理：启动一次 + 调度线程每日一次（签认单 §3.4：HIS 侧 ≥90 天）。"""
    import datetime as _dt
    cutoff = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=fact_ctx["retain_days"]))
    # 归一到库内 ts 同形态（+08:00 秒级）再做字符串比较，跨时区比较会误删
    cutoff_iso = normalize_since(cutoff.isoformat(timespec="seconds"))
    removed = fact_ctx["ledger"].purge_before(cutoff_iso)
    if removed:
        sys.stderr.write("[info-hub] fact purge: removed %d row(s) older than %dd\n"
                         % (removed, fact_ctx["retain_days"]))
    return removed


def run_server(cfg, store, synced_on_start=False):
    delivery_ctx = build_delivery_ctx(cfg)
    if delivery_ctx.get("enabled"):
        sys.stderr.write("[info-hub] controlled delivery ENABLED (ids=%s)\n"
                         % (delivery_ctx["allowed_notice_ids"],))
    fact_ctx = build_fact_ctx(cfg)
    if fact_ctx.get("enabled"):
        _purge_facts_daily(fact_ctx)
        sys.stderr.write("[info-hub] fact ingest ENABLED (sources=%s)\n"
                         % sorted(fact_ctx["sources"]))
    handler = make_handler(cfg, store, delivery_ctx, fact_ctx)
    bind = cfg["server"]["bind"]
    port = int(cfg["server"]["port"])
    httpd = ThreadingHTTPServer((bind, port), handler)
    httpd.daemon_threads = True
    stop_event = threading.Event()
    scheduler = threading.Thread(
        target=_scheduler_loop, args=(cfg, store, stop_event, synced_on_start),
        kwargs={"fact_ctx": fact_ctx},
        name="info-hub-scheduler", daemon=True,
    )
    scheduler.start()
    sys.stderr.write("[info-hub] listening on http://%s:%s (delivery=%s, fact=%s)\n"
                     % (bind, port,
                        "on" if delivery_ctx.get("enabled") else "readonly",
                        "on" if fact_ctx.get("enabled") else "off"))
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
