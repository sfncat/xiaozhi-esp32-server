#!/usr/bin/env python3
"""InfoHub 正式服务（统一查询 + 受控投递 + 配置校验，HA 纳管）。

- 默认只绑定 127.0.0.1:10098（config 可改）；同机消费，由 HA 随 VIP 启停；
- GET 只读查询接口 + 本地静态页，另开放 POST /api/info/deliver 受控投递端点（独立令牌）；
- GET /api/info/events 是变更门铃（SSE 长连接）：帧只当闹钟，内容仍回拉查询快照；
- source.wake 订阅上游 SSE 同样只当闹钟（叫醒调度立刻拉快照），轮询 poll_every_s 仍是兜底；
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
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import todo_write

from info_hub import (
    ApiError,
    DEFAULT_EVENTS_RETENTION_DAYS,
    ConfigError,
    HUB_VERSION,
    InfoStore,
    consumer_from_config_row,
    consumer_from_token,
    load_config,
    now_iso,
    query_items,
    render_voice_answer,
    resolve_kind_id,
    sync_all,
    sync_due_sources,
    sync_source,
)
import admin as admin_mod  # 管理接口（阶段 1 只读 + 令牌签发，重构 R1.1/R1.5）
import tokens as tokens_mod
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

# 变更门铃 `GET /api/info/events`（形态/语义对齐 schedule-view `/api/schedule/events`）：
# - 帧 event: change，id 为 events.seq；客户端拿 since / Last-Event-ID 续传；
# - replay/tail 单批超过 SSE_MAX_EVENTS 发 gap 并断开，客户端取快照后带其 latest_seq 重连；
# - 30s 无数据发注释心跳；连接满 10 分钟发 bye 正常轮换；
# - events 表只服务续传，按 server.events_retention_days 清理（默认 30 天，0 = 不清理）；
#   since 早于现存最早事件 → gap(replay_expired)，不假装追平；
# - 连接级过滤 ?source=a,b&kind=x,y：只能在消费方白名单内再收窄（空气 15s 一响，
#   只关心待办的连接不必被它吵）。
SSE_MAX_EVENTS = 256
SSE_HEARTBEAT_SEC = 30
SSE_ROTATION_SEC = 600
SSE_TAIL_POLL_SEC = 1.0
SSE_MAX_STREAMS = 32  # 并发长连接上限（每条占一个线程，防线程被占满）
_streams = threading.BoundedSemaphore(SSE_MAX_STREAMS)

# 上游变更订阅（source.wake）：上游 SSE 只当闹钟，帧一到就请求立刻拉快照。
WAKE_READ_TIMEOUT_SEC = 90      # 须大于上游心跳间隔（schedule-view 30s），否则空等也超时
WAKE_BACKOFF_MAX_SEC = 30.0
WAKE_CURSOR_WAIT_SEC = 15.0     # 冷启动时等首轮同步写出游标的最长时间，别抢着重复拉

# 受控写闸门（2026-12-20 写控制收进 IH）：IH 只做门（写令牌 + allow_write + 审计），
# body 原样透传配置的后端执行器（待办写回 = dailystack-bridge write_server）；
# 执行器上游凭据（DS 写令牌）不进 IH。后端令牌每次请求现读 env（测试可改、换值即生效）。
WRITE_BACKEND_TIMEOUT_S = 5.0
DEFAULT_WRITE_BODY_BYTES = 4096


def build_write_ctx(cfg):
    """从配置取受控写闸门 ctx；无 write 块 = 整闸门关闭（不放行）。

    executor="todo_done" 的路由在 IH 进程内装配写 DS 执行器（2026-12-21，10101 下线）：
    令牌 getter 每次现读 env，control_file 相对路径以 config 目录（_base_dir）为基准。
    """
    raw = cfg.get("write") or {}
    base_dir = cfg.get("_base_dir") or ""

    def _control_writer(path):
        if not path:
            return None

        def write():
            folder = os.path.dirname(path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                           "nonce": os.urandom(8).hex()}, fh, ensure_ascii=False)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        return write

    executors = {}
    routes = dict(raw.get("routes") or {})
    for name, route in routes.items():
        if isinstance(route, dict) and route.get("executor") == "todo_done":
            cf = str(route.get("control_file") or "")
            if cf and not os.path.isabs(cf):
                cf = os.path.normpath(os.path.join(base_dir, cf))
            executors[name] = todo_write.build_executor(
                route, control_file=_control_writer(cf))

    return {
        "enabled": bool(raw.get("enabled", False)),
        "routes": routes,
        "audit_log": raw.get("audit_log") or "",
        "executors": executors,
    }


class _WakeSignals:
    """订阅线程 → 调度线程的「立刻同步」信号：pending 集合天然合并同一源的连续帧。"""

    def __init__(self):
        self.pending = set()
        self._lock = threading.Lock()
        self.evt = threading.Event()

    def request(self, source_id):
        with self._lock:
            self.pending.add(source_id)
        self.evt.set()

    def drain(self):
        """先清事件再取集合：两步之间到达的请求仍留在 pending 里，不会被清掉。"""
        self.evt.clear()
        with self._lock:
            out = set(self.pending)
            self.pending.clear()
        return out


def _event_filter(cfg, consumer, params):
    """门铃连接级过滤 `?source=a,b&kind=x,y`（kind 可写 id / 别名 / 显示名）→ (sources, kinds)。

    只能在消费方白名单内再收窄：越权 403、名字不认识 400；两个都不给 = 白名单全集。
    返回 None 表示该维度不过滤（只有管理消费方）。"""
    def wanted(key):
        raw = params.get(key)
        if raw in (None, ""):
            return []
        out = []
        for x in (raw if isinstance(raw, list) else str(raw).split(",")):
            x = str(x).strip()
            if x and x not in out:
                out.append(x)
        return out

    want_src, want_kind = wanted("source"), wanted("kind")
    if not want_src and not want_kind:
        if consumer.admin:
            return None, None
        return set(consumer.sources), set(consumer.kinds)
    sources = None
    if want_src:
        sources = set()
        for sid in want_src:
            if sid not in cfg["sources"]:
                raise ApiError(400, "BAD_SOURCE", "未知 source: %s" % sid)
            if not consumer.allows_source(sid):
                raise ApiError(403, "FORBIDDEN", "当前消费方无权订阅该 source")
            sources.add(sid)
    elif not consumer.admin:
        sources = set(consumer.sources)
    kinds = None
    if want_kind:
        kinds = set()
        for name in want_kind:
            kid = resolve_kind_id(cfg, name)
            if not consumer.allows_kind(kid):
                raise ApiError(403, "FORBIDDEN", "当前消费方无权订阅该 kind")
            kinds.add(kid)
    elif not consumer.admin:
        kinds = set(consumer.kinds)
    return sources, kinds


def _parse_since(params, last_event_id):
    """since 取 query，缺省回落 Last-Event-ID（EventSource 自动重连带的是请求头）。"""
    raw = params.get("since")
    if raw is None or raw == "":
        raw = (last_event_id or "").strip() or "0"
    try:
        since = int(raw)
    except (TypeError, ValueError):
        raise ApiError(400, "BAD_SINCE", "since 必须是整数")
    if since < 0:
        raise ApiError(400, "BAD_SINCE", "since 不能为负")
    return since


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


def make_handler(cfg, store, delivery_ctx=None, fact_ctx=None, token_store=None):
    delivery_ctx = delivery_ctx or {"enabled": False}
    fact_ctx = fact_ctx or {"enabled": False}
    write_ctx = build_write_ctx(cfg)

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
            if consumer is None and token_store is not None:
                # 回落：页面签发令牌（R1.5）。env 令牌优先匹配，未命中才查库，
                # 常规流量零额外开销；吊销后 lookup 返回 None → 401。
                hit = token_store.lookup(token)
                if hit and hit["subject_type"] == "consumer":
                    row = next((c for c in cfg["consumers"]
                                if c["name"] == hit["subject_id"]), None)
                    if row is not None:
                        consumer = consumer_from_config_row(cfg, row)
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
                if path == "/":
                    return self._page()
                if path == "/favicon.svg":
                    return self._favicon()
                if path.startswith("/api/info/"):
                    consumer = self._consumer()
                    if path == "/api/info/query":
                        return self._send(200, query_items(store, cfg, consumer, raw_params=params))
                    if path.startswith("/api/info/preset/"):
                        name = unquote(path[len("/api/info/preset/"):]).strip("/")
                        return self._send(200, query_items(store, cfg, consumer, preset_name=name))
                    if path == "/api/info/kinds":
                        return self._send(200, self._kinds(consumer))
                    if path == "/api/info/presets":
                        return self._send(200, self._presets(consumer))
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
                    if path == "/api/info/events":
                        return self._serve_events(consumer, params)
                    if path == "/api/info/facts":
                        return self._handle_facts_query(consumer, params)
                raise ApiError(404, "NOT_FOUND", "未知路径")
            except ApiError as exc:
                self._error(exc.status, exc.code, exc.message)
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write("[info-hub] internal error: %s\n" % exc)
                self._error(500, "INTERNAL", "内部错误")

        # ------------------------------------------------------- 变更门铃（SSE）--
        def _serve_events(self, consumer, params):
            """SSE 变更门铃。鉴权/游标校验失败走普通 JSON 错误；响应头一旦发出就只能断连。"""
            since = _parse_since(params, self.headers.get("Last-Event-ID"))
            sources, kinds = _event_filter(cfg, consumer, params)  # 越权 / 名字不对 → 普通 JSON 错误
            if not _streams.acquire(blocking=False):
                raise ApiError(503, "TOO_MANY_STREAMS", "并发订阅连接已达上限，稍后重试")
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache, no-transform")
                self.send_header("Connection", "close")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                self.close_connection = True
            except Exception:  # noqa: BLE001 —— 连接已断
                _streams.release()
                return
            try:
                self._stream_events(since, sources, kinds)
            except Exception as exc:  # noqa: BLE001 —— 长连接里出错只能断连，回不了 JSON
                sys.stderr.write("[info-hub] events stream error: %s\n" % exc)
            finally:
                _streams.release()

        def _stream_events(self, since, sources, kinds):
            """先 replay `seq > since`，再 tail；帧只当闹钟，客户端回拉快照。

            - 只送 (sources, kinds) 范围内的事件（None = 不过滤），范围由 `_event_filter` 按消费方
              白名单收窄而来；
            - 游标领先本机水位（HA 漂到另一台、库更小）→ gap，不假装追平；
            - `ready` 的 `cursor` 是本连接已送到的最大 seq，断线后拿它续传——不能用全局水位，
              否则白名单窄的消费方会跳过自己看得见、却还没送到的事件。
            """
            def write_raw(chunk):
                try:
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    return True
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return False

            def sse_event(name, payload):
                body = json.dumps(payload, ensure_ascii=False)
                return write_raw(("event: %s\ndata: %s\n\n" % (name, body)).encode("utf-8"))

            def sse_change(ev):
                frame = ("id: %d\nevent: change\ndata: %s\n\n" % (
                    int(ev["seq"]), json.dumps(ev, ensure_ascii=False))).encode("utf-8")
                return write_raw(frame)

            def sse_gap(reason, cursor):
                return sse_event("gap", {
                    "reason": reason, "since": cursor, "latest_seq": store.latest_seq(),
                    "limit": SSE_MAX_EVENTS,
                    "hint": "fetch /api/info/query snapshot then reconnect with its latest_seq",
                })

            tail_err = None

            def fetch(after):
                nonlocal tail_err
                try:
                    rows = store.events_after(after, limit=SSE_MAX_EVENTS + 1,
                                              sources=sources, kinds=kinds)
                    tail_err = None
                    return rows
                except Exception as exc:  # noqa: BLE001 —— 读失败当本轮无数据，保住长连接
                    msg = "%s" % exc
                    if msg != tail_err:  # 每秒一轮 tail：同一个错误只记一行，不刷屏
                        sys.stderr.write("[info-hub] events tail error: %s\n" % msg)
                        tail_err = msg
                    return []

            if not write_raw(b"retry: 3000\n\n"):
                return
            if since > store.latest_seq():
                sse_gap("cursor_ahead", since)
                return
            if since + 1 < store.first_seq():
                # since 之后最早的一段已被保留期清掉：不假装追平，让客户端重取快照
                sse_gap("replay_expired", since)
                return
            last_seq = since
            pending = fetch(last_seq)
            if len(pending) > SSE_MAX_EVENTS:
                sse_gap("replay_overflow", last_seq)
                return
            for ev in pending:
                if not sse_change(ev):
                    return
                last_seq = ev["seq"]
            if not sse_event("ready", {"since": since, "cursor": last_seq}):
                return
            last_write = time.time()
            deadline = last_write + SSE_ROTATION_SEC
            while time.time() < deadline:
                time.sleep(SSE_TAIL_POLL_SEC)
                new = fetch(last_seq)
                if len(new) > SSE_MAX_EVENTS:
                    sse_gap("replay_overflow", last_seq)
                    return
                for ev in new:
                    if not sse_change(ev):
                        return
                    last_seq = ev["seq"]
                now = time.time()
                if new:
                    last_write = now
                elif now - last_write >= SSE_HEARTBEAT_SEC:
                    if not write_raw(b": ping\n\n"):
                        return
                    last_write = now
            sse_event("bye", {"reason": "rotation", "cursor": last_seq})

        def do_POST(self):
            """受控写路径：/api/write/<route>（写闸门）、/api/info/deliver（通知闸门）、
            /api/info/fact（fact 接入）与 /api/info/admin/sync（管理同步）。
            四者凭据、账本、限流完全独立；其余路径一律 405 只读。"""
            path, _ = self._params()
            if path.startswith("/api/write/"):
                try:
                    return self._handle_write(path[len("/api/write/"):])
                except ApiError as exc:
                    return self._error(exc.status, exc.code, exc.message)
            if path == "/api/info/fact":
                return self._handle_fact()
            if path == "/api/info/admin/sync":
                try:
                    return self._handle_admin_sync()
                except ApiError as exc:
                    return self._error(exc.status, exc.code, exc.message)
            if path != "/api/info/deliver":
                return self._error(405, "READ_ONLY",
                                   "查询服务只读；仅 /api/write/<route>、/api/info/deliver、"
                                   "/api/info/fact 与 /api/info/admin/sync 可受控调用")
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

        # ------------------------------------------- 受控写闸门（透传执行器）--
        def _handle_write(self, route):
            """POST /api/write/<route>：IH 受控写入口（2026-12-20 写控制收进 IH）。

            双重授权才放行：库签发令牌 scope=write（env 令牌永远只读，不在写路径认）
            ∧ 消费方配置 allow_write 含该路由。IH 只做门，body 原样透传后端执行器
            （待办写回 = dailystack-bridge write_server），响应状态码/body 原样回传；
            执行器的上游凭据（DS 写令牌）不进 IH。写失败语义由执行器定义
            （409 = 版本抢先交人工、400 = id 非法、404 = 非待办），IH 不改写。
            """
            if not write_ctx["enabled"]:
                raise ApiError(503, "WRITE_DISABLED", "受控写未启用")

            # 鉴权先于路由判定：未认证者一律 401，不给探测路由清单的机会
            auth = self.headers.get("Authorization", "")
            token = auth[len("Bearer "):].strip() if auth.startswith("Bearer ") else ""
            hit = token_store.lookup(token) if (token and token_store) else None
            if hit is None:
                raise ApiError(401, "UNAUTHORIZED", "缺少或无效的写令牌")
            if hit.get("scope") != "write":
                raise ApiError(403, "FORBIDDEN", "该令牌无写权限（写需 write scope 令牌）")
            row = next((c for c in cfg["consumers"] if c["name"] == hit["subject_id"]), None)
            if row is None:
                raise ApiError(403, "FORBIDDEN", "写令牌绑定的消费方已不存在")

            route_cfg = write_ctx["routes"].get(route)
            if route_cfg is None:
                raise ApiError(404, "UNKNOWN_ROUTE", "未登记的写路由")
            if route not in (row.get("allow_write") or []):
                raise ApiError(403, "ROUTE_NOT_ALLOWED", "消费方未开放该写路由")

            max_body = route_cfg.get("max_body_bytes") or DEFAULT_WRITE_BODY_BYTES
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if length <= 0 or length > max_body:
                raise ApiError(400, "BAD_REQUEST", "请求体为空或过大")
            raw = self.rfile.read(length)

            executor = write_ctx["executors"].get(route)
            if executor is not None:
                # 内化执行器（2026-12-21，10101 下线）：IH 进程内直接写 DS。
                # 鉴权/白名单/审计都在本闸门；执行器只做 id 校验 + 安全写回。
                try:
                    payload = json.loads(raw.decode("utf-8")) if raw else {}
                except (ValueError, UnicodeDecodeError):
                    payload = {}
                rid = payload.get("id") if isinstance(payload, dict) else None
                status, obj = executor.execute(rid, self.address_string())
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                ctype = "application/json; charset=utf-8"
            else:
                # 旧形态：HTTP 透传后端执行器（保留兼容其它路由；待办写回已切内化）
                backend_token = os.environ.get(route_cfg.get("backend_token_env") or "", "")
                if not backend_token:
                    # fail-closed：执行器令牌缺失宁可 503 拒写，不静默降级
                    raise ApiError(503, "WRITE_BACKEND_UNCONFIGURED", "后端执行器令牌未配置")
                status, body, ctype = self._proxy_write(
                    route_cfg["backend_url"], backend_token, raw, route,
                    timeout_s=float(route_cfg.get("timeout_s") or WRITE_BACKEND_TIMEOUT_S))
            self._audit_write(hit["subject_id"], route, status, 200 <= status < 300,
                              outcome=(obj.get("outcome") if executor is not None else None))
            self._send(status, body, ctype or "application/json; charset=utf-8")

        def _proxy_write(self, backend_url, backend_token, raw, route, timeout_s):
            """把已过闸门的请求体原样转给后端执行器；HTTPError 的状态码/body 一样算透传。"""
            req = urllib.request.Request(
                backend_url, data=raw, method="POST",
                headers={"Content-Type": "application/json",
                         "Authorization": "Bearer " + backend_token})
            try:
                with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                    return resp.status, resp.read(), resp.headers.get("Content-Type")
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read(), exc.headers.get("Content-Type")
            except Exception as exc:  # noqa: BLE001 —— 上游不可达不猜结果
                sys.stderr.write("[info-hub] write backend error (%s): %s\n" % (route, exc))
                raise ApiError(502, "WRITE_BACKEND_UNREACHABLE", "后端执行器不可达")

        def _audit_write(self, consumer, route, backend_status, ok, outcome=None):
            """写闸门审计（时间 + 消费方 + 路由 + 状态码 + 结果 + outcome；不记 body/令牌）。"""
            detail = {"backend_status": backend_status}
            if outcome is not None:
                detail["outcome"] = outcome
            rec = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "actor": consumer,
                "action": "write." + route,
                "detail": detail,
                "result": "ok" if ok else "fail",
            }
            line = json.dumps(rec, ensure_ascii=False) + "\n"
            path = write_ctx.get("audit_log") or ""
            try:
                if not path:
                    sys.stderr.write("[info-hub] write-audit %s" % line)
                    return
                p = Path(path)
                p.parent.mkdir(parents=True, exist_ok=True)
                with p.open("a", encoding="utf-8") as fh:
                    fh.write(line)
            except OSError as exc:
                sys.stderr.write("[info-hub] write audit failed: %s\n" % exc)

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

        def _page(self):
            page = HERE / "static" / "index.html"
            try:
                data = page.read_bytes()
            except OSError:
                raise ApiError(500, "INTERNAL", "index.html 不存在")
            return self._send(200, data, "text/html; charset=utf-8")

        def _favicon(self):
            icon = HERE / "static" / "favicon.svg"
            try:
                data = icon.read_bytes()
            except OSError:
                raise ApiError(404, "NOT_FOUND", "favicon.svg 不存在")
            return self._send(200, data, "image/svg+xml")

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

        def _presets(self, consumer):
            """预设枚举（1.3.0）：按消费方 kind 白名单过滤，只回名字与查询参数。

            给展示类消费方的配置页免手填预设名（HomeBrief kiosk 信息流区）；
            预设的 kind 不在消费方白名单内 → 该预设不出现（与 /preset/{name}
            的 403 同一授权口径，但枚举是「不出现」不是报错）。不含任何条目内容。
            """
            out = []
            for name, p in (cfg.get("presets") or {}).items():
                kind = p.get("kind") if isinstance(p, dict) else None
                if not kind or not consumer.allows_kind(kind):
                    continue
                out.append({
                    "name": name,
                    "kind": kind,
                    "kind_display_name": (cfg["kinds"].get(kind) or {}).get("display_name") or kind,
                    "window": p.get("window"),
                    "time_field": p.get("time_field"),
                    "sort": p.get("sort"),
                    "order": p.get("order"),
                    "limit": p.get("limit"),
                    "status": p.get("status"),
                })
            out.sort(key=lambda x: x["name"])
            return {"ok": True, "presets": out}

        def _sources(self, consumer):
            items = []
            for sid, s in cfg["sources"].items():
                if not consumer.allows_source(sid):
                    continue
                fr = store.freshness(cfg, sid)
                row = {
                    "id": sid,
                    "display_name": s.get("display_name") or sid,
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


def _cursor_latest_seq(store, source_id):
    """本源上次成功快照存的 latest_seq（没有 / 非法 → None），当上游 SSE 的续传游标。"""
    state = store.get_source_state(source_id) or {}
    try:
        cursor = json.loads(state.get("cursor_json") or "{}")
    except ValueError:
        cursor = {}
    seq = cursor.get("latest_seq") if isinstance(cursor, dict) else None
    if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0:
        return seq
    return None


def _wake_connect_once(store, source_id, url, token_env, request_wake, stop_event):
    """连一次上游 SSE 并读到断开为止；返回错误描述（None = 正常结束）。只当闹钟用。

    - 续传游标取本源上次成功快照存的 `latest_seq`，避免每次重连都从头 replay 到溢出；
    - 连上、每收到一帧变更都请求一次同步（调度侧合并），落盘内容仍只来自快照拉取；
    - gap / bye 是控制帧：直接重连（重连本身会补拉 + 换新游标）。
    """
    seq = _cursor_latest_seq(store, source_id)
    if seq is None:
        # 还没成功拉过快照：冷启动时先等调度的首轮同步把游标写出来，别抢着重复拉
        deadline = time.monotonic() + WAKE_CURSOR_WAIT_SEC
        while seq is None and not stop_event.is_set() and time.monotonic() < deadline:
            time.sleep(0.5)
            seq = _cursor_latest_seq(store, source_id)
        if seq is None:
            request_wake(source_id)  # 等不到（首轮同步一直没成）：叫醒调度去拉
            return "no cursor yet"
    target = url if "since=" in url else "%s%ssince=%d" % (url, "&" if "?" in url else "?", seq)
    token = os.environ.get(token_env or "", "")
    headers = {"Accept": "text/event-stream", "Cache-Control": "no-cache"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(target, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=WAKE_READ_TIMEOUT_SEC) as resp:
        request_wake(source_id)  # 连上即补拉一次，覆盖断线窗口
        event = None
        while not stop_event.is_set():
            raw = resp.readline()
            if not raw:
                return None  # 上游关连接（bye / 轮换）
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if not line:  # 空行 = 一帧结束
                if event in ("gap", "bye"):
                    return None
                if event:
                    request_wake(source_id)
                event = None
            elif not line.startswith(":"):  # `: ping` 注释心跳
                field, _, value = line.partition(":")
                if field == "event":
                    event = value.lstrip(" ")
    return None


def _wake_subscriber(cfg, store, source_id, request_wake, stop_event):
    """上游变更订阅线程（source.wake）：帧一到就叫醒调度立刻同步该源。

    轮询（poll_every_s）仍是兜底——订阅挂了只影响快慢、不影响对错；同一错误只记一次日志，
    恢复时记一行 recovered。退避 1s→30s，连上并撑满一个上限视为健康、归零。
    """
    s = cfg["sources"][source_id]
    w = s.get("wake") or {}
    url, token_env = w.get("url"), w.get("token_env") or s.get("token_env")
    backoff = 1.0
    last_err = None
    while not stop_event.is_set():
        started = time.monotonic()
        try:
            err = _wake_connect_once(store, source_id, url, token_env, request_wake, stop_event)
        except Exception as exc:  # noqa: BLE001 —— 订阅线程不能因单次异常退出
            request_wake(source_id)  # 断线窗口一律补拉
            err = "%s: %s" % (type(exc).__name__, exc)
        if stop_event.is_set():
            break
        if err:
            if err != last_err:
                sys.stderr.write("[info-hub] wake %s: %s（轮询兜底仍在）\n" % (source_id, err))
            last_err = err
        elif last_err:
            sys.stderr.write("[info-hub] wake %s: recovered\n" % source_id)
            last_err = None
        if time.monotonic() - started >= WAKE_BACKOFF_MAX_SEC:
            backoff = 1.0
        else:
            backoff = min(WAKE_BACKOFF_MAX_SEC, backoff * 2)
        stop_event.wait(backoff)


def _scheduler_loop(cfg, store, stop_event, synced_on_start=False, fact_ctx=None, wake=None):
    """后台按 source.poll_every_s 定期刷新源（默认 900s）；失败不退出、不污染其它源。

    wake（`_WakeSignals`，可为 None）：上游变更订阅叫醒时立刻同步对应源，不等下一个轮询点。
    """
    due_map = {}
    mono = time.monotonic()
    if synced_on_start:
        for sid, s in cfg["sources"].items():
            if s.get("enabled", True):
                due_map[sid] = mono + int(s.get("poll_every_s", 900))
    last_purge_day = None
    while not stop_event.is_set():
        forced = wake.drain() if wake is not None else ()
        try:
            with _SYNC_LOCK:
                results = sync_due_sources(store, cfg, due_map, time.monotonic(), force=forced)
            if results:
                ok = sum(1 for r in results if r.get("ok"))
                sys.stderr.write("[info-hub] scheduled sync: %d source(s), ok=%d\n" % (len(results), ok))
                for r in results:
                    if not r.get("ok"):
                        sys.stderr.write("[info-hub] sync failed %s: %s\n" % (
                            r.get("source"), str(r.get("error"))[:200]))
        except Exception as exc:  # noqa: BLE001 —— 调度线程不能因单次异常退出
            sys.stderr.write("[info-hub] scheduler error: %s\n" % exc)
        # 保留期清理：每日一次（跨天才跑，避免频繁 DELETE）
        today = time.strftime("%Y-%m-%d")
        if today != last_purge_day:
            last_purge_day = today
            if fact_ctx and fact_ctx.get("enabled"):
                try:
                    _purge_facts_daily(fact_ctx)
                except Exception as exc:  # noqa: BLE001 —— 清理失败不影响同步
                    sys.stderr.write("[info-hub] fact purge failed: %s\n" % exc)
            try:
                _purge_events_daily(
                    store, cfg.get("server", {}).get(
                        "events_retention_days", DEFAULT_EVENTS_RETENTION_DAYS))
            except Exception as exc:  # noqa: BLE001 —— 门铃事件清理失败不影响同步
                sys.stderr.write("[info-hub] events purge failed: %s\n" % exc)
        mono = time.monotonic()
        enabled = [sid for sid, s in cfg["sources"].items() if s.get("enabled", True)]
        if enabled:
            deadline = mono + max(1.0, min(30.0, min(due_map.get(sid, mono) for sid in enabled) - mono))
        else:
            deadline = mono + 30.0
        while not stop_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if wake is None:
                stop_event.wait(remaining)
                break
            if wake.evt.wait(min(remaining, 1.0)):  # 闹钟一响立刻回循环头；stop 后最多 1s 退出
                break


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


def _purge_events_daily(store, retention_days):
    """门铃事件保留期：启动后首个调度循环 + 每日一次；0 = 不清理。"""
    if not retention_days:
        return 0
    import datetime as _dt
    cutoff = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=retention_days)
    # 归一到库内 observed_at 同形态（+08:00 秒级）再做字符串比较
    cutoff_iso = normalize_since(cutoff.isoformat(timespec="seconds"))
    removed = store.purge_events_before(cutoff_iso)
    if removed:
        sys.stderr.write("[info-hub] events purge: removed %d row(s) older than %dd\n"
                         % (removed, retention_days))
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
    # 页面签发令牌库（R1.5）：与条目/事件/账本同库，随 datasync 通道同步备机
    token_store = tokens_mod.TokenStore(cfg["db_path"])
    handler = make_handler(cfg, store, delivery_ctx, fact_ctx, token_store=token_store)
    bind = cfg["server"]["bind"]
    port = int(cfg["server"]["port"])
    httpd = ThreadingHTTPServer((bind, port), handler)
    httpd.daemon_threads = True
    stop_event = threading.Event()
    # 管理接口（R1.1）：只绑 127.0.0.1 的独立监听；未配 admin_port = 关闭
    admin_httpd = None
    admin_ctx = admin_mod.build_admin_ctx(cfg, store, delivery_ctx, fact_ctx, token_store)
    started = admin_mod.start_admin_server(admin_ctx)
    if started:
        admin_httpd = started[0]
    # 上游变更订阅（source.wake）：每源一条线程，叫醒调度立刻拉快照；轮询仍是兜底
    wake = _WakeSignals()
    for sid, s in cfg["sources"].items():
        if s.get("enabled", True) and s.get("wake"):
            threading.Thread(
                target=_wake_subscriber, args=(cfg, store, sid, wake.request, stop_event),
                name="info-hub-wake-%s" % sid, daemon=True,
            ).start()
    scheduler = threading.Thread(
        target=_scheduler_loop, args=(cfg, store, stop_event, synced_on_start),
        kwargs={"fact_ctx": fact_ctx, "wake": wake},
        name="info-hub-scheduler", daemon=True,
    )
    scheduler.start()
    sys.stderr.write("[info-hub] listening on http://%s:%s (delivery=%s, fact=%s, admin=%s)\n"
                     % (bind, port,
                        "on" if delivery_ctx.get("enabled") else "readonly",
                        "on" if fact_ctx.get("enabled") else "off",
                        "on" if admin_httpd else "off"))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        if admin_httpd:
            admin_httpd.server_close()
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
