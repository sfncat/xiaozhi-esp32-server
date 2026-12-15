#!/usr/bin/env python3
"""HIS 日程/待买只读视图服务（供 HomeBrief 等展示层消费）。

定位：**HIS 侧只读适配器**（`docs/design/角色定位与消息统一规范-2026-12-14.md` §4 模式 B
与 §8「HB ← HIS ← 服务」）。展示层只认这一个端点，不再直连 DailyStack。

数据来源：`dailystack-bridge` 落盘的事件流（`run/events.jsonl`）与游标（`run/cursor.json`）。
**本服务不连 DailyStack、不持任何 DS 凭据** —— 它只是把本地已沉淀的事件折叠成「当前状态」。

折叠口径：同一 `record_id` 取 `seq` 最大的一条事件；`op=delete` / `deleted=true` 的记录不进结果。
这与 `dailystack-bridge/subscriber.py` 的落盘顺序（先写事件、再提交游标）一致，
所以只要游标已提交，事件流里就一定有对应的最新态。

零依赖、标准库实现。
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

CST = timezone(timedelta(hours=8))
VIEW_VERSION = "1"

# 折叠后单类最多返回多少条（与 HB 屏端「取前 6 条」和其原客户端的 50 条上限对齐，取 50 留余量）
MAX_ITEMS = 50

# SSE 订阅（同 DS /api/sync/events 的形态与语义）：
# - 变更帧 event: change，id 为事件 seq；客户端拿 since/Last-Event-ID 续传
# - replay 超过上限发 gap 并断开，客户端取快照后带最新 seq 重连
# - 30s 无数据发注释心跳；连接满 10 分钟发 bye 正常轮换
SSE_MAX_EVENTS = 256
SSE_HEARTBEAT_SEC = 30
SSE_EVENT_TIMEOUT = 600
SSE_TAIL_POLL_SEC = 0.25


def now_iso():
    """本地时间（带 +08:00 偏移）。G-2：时间一律带时区偏移。"""
    return datetime.now(CST).isoformat(timespec="seconds")


def today_str():
    return datetime.now(CST).strftime("%Y-%m-%d")


class ViewError(Exception):
    """带错误码的异常（G-3：错误体统一 {"error":{"code","message"}}）。"""

    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


# ----------------------------------------------------------------- 折叠 ----

def fold_events(path):
    """把事件流折叠成 {record_id: 事件} —— 同 id 取 seq 最大的一条。

    返回 (状态字典, 统计)。状态字典的 value 是「最新那条事件」。
    统计里带 ``latest_seq``（全文件最大事件 seq，SSE 位点/快照对齐用）。
    读文件失败抛 ViewError（调用方转成 500）。
    """
    latest = {}
    total = 0
    malformed = 0
    latest_seq = 0
    p = Path(path)
    if not p.exists():
        return latest, {"total": 0, "malformed": 0, "missing": True,
                        "latest_seq": 0}
    with p.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            total += 1
            try:
                ev = json.loads(line)
            except ValueError:
                malformed += 1
                continue
            if not isinstance(ev, dict):
                malformed += 1
                continue
            rid = ev.get("record_id")
            if rid is None:
                malformed += 1
                continue
            cur = latest.get(rid)
            seq = ev.get("seq")
            seq = int(seq) if isinstance(seq, (int, float)) else -1
            if seq > latest_seq:
                latest_seq = seq
            if cur is None:
                latest[rid] = ev
                continue
            cur_seq = cur.get("seq")
            cur_seq = int(cur_seq) if isinstance(cur_seq, (int, float)) else -1
            if seq >= cur_seq:
                latest[rid] = ev
    return latest, {"total": total, "malformed": malformed,
                    "missing": False, "latest_seq": latest_seq}


def read_events(path):
    """按文件顺序读出合法事件（含 seq），同时返回全文件最大 seq。

    SSE 订阅用；与 fold_events 的合法性判定一致（dict + record_id + seq）。
    文件不存在返回 ([], 0)，不抛异常（与缺失事件流的空视图一致）。
    """
    events = []
    latest_seq = 0
    p = Path(path)
    if not p.exists():
        return events, 0
    with p.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict) or ev.get("record_id") is None:
                continue
            raw_seq = ev.get("seq")
            if not isinstance(raw_seq, (int, float)):
                continue
            seq = int(raw_seq)
            if seq > latest_seq:
                latest_seq = seq
            events.append((seq, ev))
    return events, latest_seq


def is_deleted(ev):
    return bool(ev.get("deleted")) or ev.get("op") == "delete"


def schedule_items(latest, kind="schedule", limit=MAX_ITEMS, scope="all",
                   today=None, include_done=True):
    """从折叠结果里取出某一类的存活记录，按日期排序。

    scope：``all``（全部）/ ``today``（今天）/ ``week``（今周）/ ``pending``（未完成且今天及以后）。

    **只输出待办**：「记录」类（``item_kind="note"``）一律不进待办视图，
    与 DailyStack 网页端 ``mergePlan()`` 和 HomeBrief 现有 ``map_todo()`` 的口径一致
    （记录不是待办，不可打勾）。**口径在服务端做完，展示层不复制** ——
    这是 HomeBrief 对 AirMonitor 已有纪律（等级口径全在 ``levels.py``）的同一条要求。

    这里**没有** ``include_notes`` 开关：记录类不是待办，视图不提供出口。
    上游 `dailystack-bridge` 已只订 `kind=todo`（记录类连数据都不过网）；
    视图这层再挡一次，是为了兜住「状态=已记录但没有种类字段」的旧数据 ——
    DS 的 ``derive_kind()`` 判不出 kind 会放行，而网页端 ``mergePlan()`` 认它是记录。
    """
    today = today or today_str()
    year, month, day = (int(x) for x in today.split("-"))
    import datetime as _dt
    today_date = _dt.date(year, month, day)
    week_end = today_date + _dt.timedelta(days=6 - today_date.weekday())

    out = []
    for ev in latest.values():
        if ev.get("kind") != kind:
            continue
        if is_deleted(ev):
            continue
        payload = ev.get("payload")
        if not isinstance(payload, dict):
            continue
        if payload.get("item_kind") == "note":
            continue                      # 记录类不是待办（口径同 mergePlan）
        date_str = str(payload.get("date") or "")[:10]
        done = bool(payload.get("done"))
        if scope == "today" and date_str != today:
            continue
        if scope == "week":
            try:
                d = _dt.date(*(int(x) for x in date_str.split("-")))
            except Exception:
                continue
            if not (today_date <= d <= week_end):
                continue
        if scope == "pending":
            if done:
                continue
            try:
                d = _dt.date(*(int(x) for x in date_str.split("-")))
            except Exception:
                continue
            if d < today_date:
                continue
        if not include_done and done:
            continue
        out.append({
            "id": ev.get("record_id"),
            "title": payload.get("title") or "",
            "date": date_str,
            "list": payload.get("list") or "",
            "status": payload.get("status") or "",
            "item_kind": payload.get("item_kind") or "todo",
            "done": done,
            "updated_at": ev.get("updated_at"),
        })
    out.sort(key=lambda x: (x.get("date") or "", x.get("title") or ""))
    if limit is not None and limit > 0:
        out = out[:limit]
    return out


def shopping_items(latest, limit=MAX_ITEMS):
    """待买清单。购物库的口径在 `dailystack-bridge` 里是 bought 标记。"""
    out = []
    for ev in latest.values():
        if ev.get("kind") != "shopping":
            continue
        if is_deleted(ev):
            continue
        payload = ev.get("payload")
        if not isinstance(payload, dict):
            continue
        out.append({
            "id": ev.get("record_id"),
            "name": payload.get("name") or "",
            "quantity": payload.get("quantity"),
            "price": payload.get("price"),
            "bought": bool(payload.get("bought")),
            "note": payload.get("note") or "",
            "updated_at": ev.get("updated_at"),
        })
    out.sort(key=lambda x: (bool(x.get("bought")), x.get("name") or ""))
    if limit is not None and limit > 0:
        out = out[:limit]
    return out


def read_cursors(path):
    p = Path(path)
    if not p.exists():
        return {}
    try:
        with p.open(encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        return {str(k): int(v) for k, v in data.items()}
    except (ValueError, OSError):
        return {}


def build_view(cfg, scope="all", limit=MAX_ITEMS, include_done=True):
    """组装统一视图。"""
    latest, stats = fold_events(cfg["event_log"])
    cursors = read_cursors(cfg["cursor_file"])
    sched = schedule_items(latest, "schedule", limit=limit, scope=scope,
                           include_done=include_done)
    shop = shopping_items(latest, limit=limit)
    mtime = None
    try:
        mtime = Path(cfg["event_log"]).stat().st_mtime
    except OSError:
        pass
    return {
        "ok": True,
        "version": VIEW_VERSION,
        "name": "his-schedule-view",
        "serverTime": now_iso(),
        "tz": "+08:00",
        "generated_at": now_iso(),
        "source": "homeinfoserver:dailystack-bridge",
        "scope": scope,
        "cursors": cursors,
        "schedule": sched,
        "shopping": shop,
        "counts": {
            "schedule": len(sched),
            "shopping": len(shop),
            "events_total": stats["total"],
            "events_malformed": stats["malformed"],
        },
        "latest_seq": stats.get("latest_seq", 0),
        "event_log_mtime": (
            datetime.fromtimestamp(mtime, CST).isoformat(timespec="seconds")
            if mtime else None
        ),
    }


# ----------------------------------------------------------------- 服务 ----

def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ValueError("配置不是 JSON 对象")
    for key in ("event_log", "cursor_file"):
        if not cfg.get(key):
            raise ValueError("配置缺少 %s" % key)
    # 相对路径按**配置文件所在目录**解析（不是进程 CWD）——
    # unit 的 WorkingDirectory 是仓库目录，用 CWD 解析会指到错误位置。
    base = Path(path).resolve().parent
    for key in ("event_log", "cursor_file"):
        p = Path(cfg[key])
        if not p.is_absolute():
            cfg[key] = str(base / p)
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
    server_version = "his-schedule-view/" + VIEW_VERSION
    protocol_version = "HTTP/1.1"

    # 配置在 server 上（每个进程一份）
    config = None
    token = ""

    def log_message(self, fmt, *args):
        sys.stderr.write("[his-schedule-view] %s - %s\n"
                         % (self.address_string(), fmt % args))

    def _params(self, query):
        """解析并校验查询参数。三个端点共用，避免改一处漏两处。"""
        scope = (query.get("scope") or ["all"])[0]
        if scope not in ("all", "today", "week", "pending"):
            raise ViewError("BAD_SCOPE", "scope 只能是 all/today/week/pending")
        raw_limit = (query.get("limit") or [str(MAX_ITEMS)])[0]
        try:
            limit = int(raw_limit)
        except ValueError:
            raise ViewError("BAD_LIMIT", "limit 必须是整数")
        if limit <= 0 or limit > 200:
            raise ViewError("BAD_LIMIT", "limit 需在 1..200 之间")
        include_done = (query.get("include_done") or ["1"])[0] != "0"
        return scope, limit, include_done

    def _authorized(self):
        """Bearer 令牌校验。令牌从进程环境读（systemd Environment= 或 600 env 文件），
        **不写进 config.json**。未配置令牌 → 503 fail-closed（与 HB 的 notice 端点同纪律）。"""
        if not self.token:
            raise ViewError("TOKEN_NOT_CONFIGURED",
                            "服务未配置读令牌（fail-closed）", 503)
        header = self.headers.get("Authorization") or ""
        if not header.startswith("Bearer "):
            raise ViewError("UNAUTHORIZED", "缺少 Bearer 令牌", 401)
        got = header[len("Bearer "):].strip()
        # 常数时间比较，避免时序侧信道
        import hmac
        if not hmac.compare_digest(got, self.token):
            raise ViewError("UNAUTHORIZED", "令牌无效", 401)

    def _parse_since(self, query):
        raw = (query.get("since") or [""])[0]
        if not raw:
            raw = (self.headers.get("Last-Event-ID") or "0").strip()
        try:
            since = int(raw)
        except (TypeError, ValueError):
            raise ViewError("BAD_SINCE", "since 必须是整数")
        if since < 0:
            raise ViewError("BAD_SINCE", "since 不能为负")
        return since

    @staticmethod
    def _event_log_stamp(path):
        try:
            st = os.stat(path)
            return (st.st_ino, st.st_size, st.st_mtime_ns)
        except OSError:
            return None

    def _serve_schedule_sse(self, query):
        """SSE 日程变更订阅（形态/语义同 DS `/api/sync/events`）。

        - 先 replay `seq > since` 的 schedule 变更，再持续 tail 文件新增行；
        - 帧：`event: change` + `id: <seq>` + 完整事件 JSON（HB 只当闹钟，
          落盘口径仍走 `/api/schedule` 快照）；控制帧 gap / bye；`: ping` 保活；
        - replay/tail 超过 ``SSE_MAX_EVENTS`` 发 ``gap``（带 ``latest_seq``）并断开。
        """
        since = self._parse_since(query)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.close_connection = True
        except Exception:  # noqa: BLE001 —— 连接已断
            return

        def write_raw(chunk):
            try:
                self.wfile.write(chunk)
                self.wfile.flush()
                return True
            except (BrokenPipeError, ConnectionResetError, OSError):
                return False

        def sse_write(ev):
            payload = json.dumps(ev, ensure_ascii=False)
            frame = ("id: %d\nevent: change\ndata: %s\n\n"
                     % (int(ev.get("seq") or 0), payload)).encode("utf-8")
            return write_raw(frame)

        def sse_event(name, payload):
            body = json.dumps(payload, ensure_ascii=False)
            return write_raw(("event: %s\ndata: %s\n\n"
                              % (name, body)).encode("utf-8"))

        if not write_raw(b"retry: 3000\n\n"):
            return

        path = self.config["event_log"]
        last_seq = since
        last_write = time.time()
        deadline = last_write + SSE_EVENT_TIMEOUT
        stamp = self._event_log_stamp(path)
        try:
            events, latest_seq = read_events(path)
        except OSError:
            events, latest_seq = [], 0

        pending = [(seq, ev) for seq, ev in events
                   if ev.get("kind") == "schedule" and seq > since]
        if len(pending) > SSE_MAX_EVENTS:
            sse_event("gap", {
                "since": since, "pending": len(pending),
                "limit": SSE_MAX_EVENTS, "latest_seq": latest_seq,
                "hint": "fetch /api/schedule snapshot then reconnect with latest_seq",
            })
            return
        for seq, ev in pending:
            if not sse_write(ev):
                return
            last_seq = max(last_seq, seq)
        last_write = time.time()

        while time.time() < deadline:
            time.sleep(SSE_TAIL_POLL_SEC)
            cur_stamp = self._event_log_stamp(path)
            if cur_stamp != stamp:
                stamp = cur_stamp
                try:
                    events, latest_seq = read_events(path)
                except OSError:
                    events, latest_seq = [], 0
                new = [(seq, ev) for seq, ev in events
                       if ev.get("kind") == "schedule" and seq > last_seq]
                if len(new) > SSE_MAX_EVENTS:
                    sse_event("gap", {
                        "reason": "replay_overflow", "since": last_seq,
                        "pending": len(new), "limit": SSE_MAX_EVENTS,
                        "latest_seq": latest_seq,
                        "hint": "fetch /api/schedule snapshot then reconnect with latest_seq",
                    })
                    return
                for seq, ev in new:
                    if not sse_write(ev):
                        return
                    last_seq = max(last_seq, seq)
                    last_write = time.time()
            now = time.time()
            if now - last_write >= SSE_HEARTBEAT_SEC:
                if not write_raw(b": ping\n\n"):
                    return
                last_write = now

        sse_event("bye", {"reason": "rotation"})

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        try:
            if path in ("/health", "/healthz"):
                # 健康端点公开（G-1），不校验令牌
                _send_json(self, 200, {
                    "ok": True,
                    "name": "his-schedule-view",
                    "version": VIEW_VERSION,
                    "serverTime": now_iso(),
                    "tz": "+08:00",
                })
                return

            if path == "/api/view":
                self._authorized()
                scope, limit, include_done = self._params(query)
                _send_json(self, 200, build_view(self.config, scope=scope,
                                                  limit=limit,
                                                  include_done=include_done))
                return

            if path == "/api/schedule":
                self._authorized()
                scope, limit, include_done = self._params(query)
                latest, stats = fold_events(self.config["event_log"])
                items = schedule_items(latest, "schedule", limit=limit,
                                       scope=scope, include_done=include_done)
                _send_json(self, 200, {
                    "ok": True,
                    "version": VIEW_VERSION,
                    "serverTime": now_iso(),
                    "scope": scope,
                    "items": items,
                    "count": len(items),
                    "latest_seq": stats.get("latest_seq", 0),
                })
                return

            if path == "/api/schedule/events":
                self._authorized()
                self._serve_schedule_sse(query)
                return

            if path == "/api/shopping":
                self._authorized()
                _scope, limit, _include_done = self._params(query)
                latest, _stats = fold_events(self.config["event_log"])
                items = shopping_items(latest, limit=limit)
                _send_json(self, 200, {
                    "ok": True,
                    "version": VIEW_VERSION,
                    "serverTime": now_iso(),
                    "items": items,
                    "count": len(items),
                })
                return

            _send_json(self, 404, {"error": {"code": "NOT_FOUND",
                                              "message": "无此端点"}})
        except ViewError as exc:
            _send_json(self, exc.status,
                       {"error": {"code": exc.code, "message": exc.message}})
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("[his-schedule-view] 未预期错误: %r\n" % (exc,))
            _send_json(self, 500, {"error": {"code": "INTERNAL",
                                              "message": "服务内部错误"}})


def main(argv=None):
    ap = argparse.ArgumentParser(description="HIS 日程/待买只读视图服务")
    ap.add_argument("--config", required=True, help="配置文件路径")
    ap.add_argument("--host", default=None, help="监听地址（默认取配置 listen_host）")
    ap.add_argument("--port", type=int, default=None, help="监听端口（默认取配置 port）")
    ap.add_argument("--print-view", action="store_true",
                    help="只打印一次视图到 stdout 后退出（不启服务）")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    token = os.environ.get(cfg.get("token_env", "HIS_VIEW_TOKEN"), "")
    if not args.print_view and not token:
        sys.stderr.write(
            "[his-schedule-view] 未设置 %s → 按 fail-closed 拒绝提供数据\n"
            % cfg.get("token_env", "HIS_VIEW_TOKEN"))
        return 2

    if args.print_view:
        print(json.dumps(build_view(cfg), ensure_ascii=False, indent=2))
        return 0

    host = args.host or cfg.get("listen_host", "0.0.0.0")
    port = args.port or int(cfg.get("port", 10069))

    ViewHandler.config = cfg
    ViewHandler.token = token
    httpd = ThreadingHTTPServer((host, port), ViewHandler)
    sys.stderr.write("[his-schedule-view] 监听 %s:%d（%s）\n"
                     % (host, port, cfg.get("event_log")))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
