#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DailyStack 待办「标记已完成」写回服务（HomeBrief panel 消费）。

跨项目闭环：HB kiosk 点「已办」→ panel 代理 → 本服务 → DailyStack
``POST /api/db/updateRecord``，把 DB_PLAN 里那条待办的 ``状态`` 改成 ``已完成``。

**为什么写回单独成服务、不塞进 schedule-view**：schedule-view 是只读服务、不持 DS
凭据（bridge README §5 纪律 1/2）。持有 DS 令牌、写审计、触发本地 pull 的只有本桥。
本服务与订阅器共用同一份 ``run/`` 目录：写完 DS 后只写 B6 控制文件
``run/pull-request.json``，由常驻订阅器在既有 ``_poll_lock`` 串行路径里落盘，
**不另起进程写 events.jsonl**（避免并发写坏文件）。

**安全写回（关键）**：DailyStack 的 ``records`` 表带同步层（rev / device_id /
natural_key / content_hash + changes / tombstones / conflicts）。``api_update`` 的
语义（server.py:1471）：

- 带 ``baseRev`` 且 != 服务端当前 rev → 返回 409、写 ``conflicts`` 表、不覆盖；
- 不带 ``baseRev`` → 网页端式盲覆盖，会盖掉手机上刚打的勾。

所以本服务**绝不盲写**：先用 ``/api/sync/pull``（DS 会把每条 change 的 ``rev``
刷成 records 表当前值，server.py:1838）取该 recordId 的当前 rev；若已是
``状态=已完成`` 则直接 200（幂等、不产生第二条变更）；否则带 ``baseRev`` 调用
``updateRecord``，抢先被改就 409 交人工。写入用独立 ``deviceId``，不冒充网页端
``legacy-web`` 或手机。

只用标准库；令牌走受管环境变量，不进配置、不进事件、不进代码。
"""
import argparse
import hmac
import http.server
import json
import os
import re
import sys
import threading
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))

PLAN_DB_ID = "kfcOwpte1qIqLkJaUI4Tnf"
DONE_STATUS = "已完成"
DONE_PROPERTIES = {"状态": DONE_STATUS}

#: DS recordId = uuid4().hex（32 位小写 hex）。白名单防注入，长度上限即 32。
RECORD_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")

DEFAULT_BIND = "127.0.0.1"
DEFAULT_PORT = 10101
DEFAULT_WRITE_TOKEN_ENV = "HIS_TODO_WRITE_TOKEN"
DEFAULT_DS_TOKEN_ENV = "HIS_DAILYSTACK_WRITE_TOKEN"
DEFAULT_DEVICE_ID = "his-todo-writeback"
DEFAULT_AUDIT_LOG = "run/write-audit.log"
DEFAULT_CONTROL_FILE = "run/pull-request.json"
MAX_BODY_BYTES = 4096
PULL_LIMIT = 200
MAX_PULL_PAGES = 100          # 防拉全库扫到天荒地老；超限 fail-closed，不盲写


def now_iso():
    return datetime.now(CST).isoformat(timespec="seconds")


def _atomic_json(path, obj):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


# ---------------------------------------------------------------- config ---
def resolve_paths(cfg, config_path):
    """相对路径以配置文件所在目录为基准（与订阅器一致）。"""
    base = os.path.dirname(os.path.abspath(config_path))

    def rp(value):
        return value if os.path.isabs(value) else os.path.normpath(os.path.join(base, value))

    return {
        "audit_log": rp(cfg.get("write_audit_log") or DEFAULT_AUDIT_LOG),
        "control_file": rp(cfg.get("control_file") or DEFAULT_CONTROL_FILE),
    }


def resolve_token(cfg, env_name):
    """从环境变量取令牌；空值返回 None（503 fail-closed，绝不降级到空令牌）。"""
    value = os.environ.get(env_name, "").strip()
    return value or None


# ---------------------------------------------------------------- client ---
class DsError(Exception):
    """上游 DS 返回异常或网络错误。"""


class DsWriteClient:
    """DailyStack 写回客户端。``opener`` 可注入假实现（离线测试用）。"""

    def __init__(self, base_url, token, timeout=3.0, opener=None):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = float(timeout)
        self._opener = opener or urllib.request.urlopen

    def _post(self, path, payload):
        req = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Authorization": "Bearer " + self.token,
            },
        )
        with self._opener(req, timeout=self.timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))

    def pull(self, since, database_id, limit=PULL_LIMIT, kind="todo"):
        code, obj = self._post("/api/sync/pull", {
            "since": int(since), "limit": int(limit),
            "databaseId": database_id, "kind": kind,
        })
        if code != 200 or not isinstance(obj, dict) or "changes" not in obj:
            raise DsError("pull HTTP %s: %s" % (code, str(obj)[:160]))
        return obj

    def update(self, database_id, record_id, properties, device_id, base_rev):
        """返回 ``(code, obj)``，与 DS ``api_update`` 的 (200/409/404, body) 对齐。"""
        return self._post("/api/db/updateRecord", {
            "databaseId": database_id,
            "recordId": record_id,
            "properties": properties,
            "deviceId": device_id,
            "baseRev": int(base_rev),
        })


# ---------------------------------------------------------------- service ---
class WriteService:
    """与 HTTP 解耦的业务核心，便于离线单测。"""

    def __init__(self, cfg, paths, ds_client, expected_token, source_label="panel"):
        self.cfg = cfg
        self.paths = paths
        self.client = ds_client
        self.expected_token = expected_token   # None = 503 fail-closed
        self.source_label = source_label
        self.db_id = str(cfg.get("write_database") or PLAN_DB_ID)
        self.device_id = str(cfg.get("write_device_id") or DEFAULT_DEVICE_ID)
        self._locks_guard = threading.Lock()
        self._id_locks = {}

    def _lock_for(self, rid):
        with self._locks_guard:
            lock = self._id_locks.get(rid)
            if lock is None:
                lock = threading.Lock()
                self._id_locks[rid] = lock
            return lock

    def audit(self, action, detail, ok=True):
        line = {
            "ts": now_iso(),
            "actor": "his-todo-write",
            "action": action,
            "source": self.source_label,
            "detail": detail,
            "result": "ok" if ok else "fail",
        }
        folder = os.path.dirname(self.paths["audit_log"])
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(self.paths["audit_log"], "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def trigger_pull(self):
        """写 B6 控制文件；常驻订阅器在既有 _poll_lock 串行路径里落盘。"""
        _atomic_json(self.paths["control_file"], {
            "ts": now_iso(), "nonce": uuid.uuid4().hex,
        })

    def _find_current(self, rid):
        """扫 DS 变更流取该 recordId 的当前 change（含当前 rev / data）。

        DS 会把每条 change 的 ``rev`` 刷成 records 表当前值（server.py:1838），
        所以按 seq 顺序最后一条命中即当前事实。返回 None 表示不存在 / 不是待办 /
        已删除；超限抛 ``DsError``（fail-closed，绝不盲写）。
        """
        since = 0
        found = None
        for _page in range(int(self.cfg.get("max_pull_pages", MAX_PULL_PAGES))):
            resp = self.client.pull(since=since, database_id=self.db_id, kind="todo")
            for ch in (resp.get("changes") or []):
                if ch.get("recordId") == rid:
                    found = ch
            next_seq = int(resp.get("nextSeq") or since)
            if not resp.get("hasMore") or next_seq <= since:
                return found
            since = next_seq
        raise DsError("扫 DS 变更流超过页数上限，拒绝盲写")

    def _done_response(self, rid, rev, seq, outcome):
        return 200, {
            "ok": True, "id": rid, "rev": int(rev), "seq": int(seq),
            "outcome": outcome,
        }

    def handle_done(self, raw_body, auth_header, source):
        """处理一次写回请求，返回 ``(http_status, obj)``。

        ``source`` 是请求来源（远端 IP 或 panel 标识），只用于审计，不写 token。
        """
        rid = None
        detail = {"source": source}

        def finish(status, obj, action="todo_done", ok=None, **extra):
            if ok is None:
                ok = 200 <= status < 300
            self.audit(action, dict(detail, **extra), ok=ok)
            return status, obj

        # 1) 解析 body（仅为审计取 id；解析失败留到 400）
        try:
            obj = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except (ValueError, UnicodeDecodeError):
            obj = None
        if isinstance(obj, dict):
            rid = obj.get("id")
        detail["id"] = rid if isinstance(rid, str) else "<invalid>"

        # 2) token 配置检查（503 fail-closed，优先于鉴权/id 校验）
        if not self.expected_token:
            return finish(503, {"error": "write token not configured"},
                          ok=False, outcome="no_token")

        # 3) 鉴权（固定时间比较，防时序侧信道）
        presented = str(auth_header or "")
        if not hmac.compare_digest(presented, "Bearer " + self.expected_token):
            return finish(401, {"error": "unauthorized"}, ok=False, outcome="unauthorized")

        # 4) id 白名单
        if not isinstance(rid, str) or not RECORD_ID_RE.match(rid):
            return finish(400, {"error": "invalid id"}, ok=False, outcome="invalid_id")

        # 5) 串行化同 id 的并发请求：第二个看到「已完成」走幂等 200
        with self._lock_for(rid):
            try:
                current = self._find_current(rid)
            except DsError as exc:
                return finish(502, {"error": "upstream lookup failed"},
                              ok=False, outcome="lookup_error", error=str(exc))
            except Exception as exc:  # noqa: BLE001 网络异常等
                return finish(502, {"error": "upstream error"},
                              ok=False, outcome="upstream_error",
                              error="%s: %s" % (type(exc).__name__, exc))

            if current is None or current.get("deleted"):
                return finish(404, {"error": "record not found or not a todo"},
                              ok=False, outcome="not_found")

            data = current.get("data") or {}
            zh_kind = str(data.get("种类") or "").strip()
            status = str(data.get("状态") or "").strip()
            if zh_kind == "记录" or status == "已记录":
                return finish(404, {"error": "record is not a todo"},
                              ok=False, outcome="not_todo")

            # 幂等：已经完成 → 直接 200，不写、不产生第二条变更
            if status == DONE_STATUS:
                return finish(*self._done_response(
                    rid, current.get("rev", 0), current.get("seq", 0), "already_done"),
                    ok=True, outcome="already_done")

            rev = current.get("rev")
            if not isinstance(rev, int):
                return finish(502, {"error": "upstream rev missing"},
                              ok=False, outcome="rev_missing")
            detail["base_rev"] = rev

            try:
                code, resp = self.client.update(
                    self.db_id, rid, DONE_PROPERTIES, self.device_id, rev)
            except Exception as exc:  # noqa: BLE001
                return finish(502, {"error": "upstream error"},
                              ok=False, outcome="write_error",
                              error="%s: %s" % (type(exc).__name__, exc))

            if code == 409:
                return finish(409, {"error": "conflict", "id": rid,
                                    "serverRev": resp.get("serverRev")},
                              ok=False, outcome="conflict")
            if code == 404:
                return finish(404, {"error": "record not found"},
                              ok=False, outcome="not_found")
            if code != 200 or not isinstance(resp, dict) or not resp.get("ok"):
                return finish(502, {"error": "upstream write failed"},
                              ok=False, outcome="write_failed", upstream=code)

            # 写成功 → 触发一次本地 pull（复用订阅器串行路径，不另起进程）
            try:
                self.trigger_pull()
                pulled = True
            except Exception as exc:  # noqa: BLE001 触发失败不影响写回结果，但要留痕
                pulled = False
                self.audit("pull_trigger", {"id": rid, "error": str(exc)}, ok=False)
            detail["rev"] = resp.get("rev")
            detail["seq"] = resp.get("seq")
            detail["pull_triggered"] = pulled
            return finish(200, {
                "ok": True, "id": rid, "rev": resp.get("rev"),
                "seq": resp.get("seq"), "outcome": "written",
            }, ok=True)


# ------------------------------------------------------------------ http ---
class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/api/todo/done":
            self._send(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send(400, {"error": "invalid body length"})
            return
        raw = self.rfile.read(length)
        auth = self.headers.get("Authorization", "")
        source = self.client_address[0] if self.client_address else self.server.service.source_label
        status, obj = self.server.service.handle_done(raw, auth, source)
        self._send(status, obj)

    def log_message(self, fmt, *args):
        # 不写默认访问日志：审计由 WriteService 统一落持久路径，且不记录令牌。
        pass


def build_server(cfg, paths):
    """装配 HTTP 服务；令牌缺失时仍起服务，但所有请求 503（fail-closed）。"""
    token = resolve_token(cfg, cfg.get("write_token_env") or DEFAULT_WRITE_TOKEN_ENV)
    ds_token = resolve_token(cfg, cfg.get("ds_token_env") or DEFAULT_DS_TOKEN_ENV)
    client = DsWriteClient(cfg["base_url"], ds_token or "", timeout=cfg.get("timeout_s", 3.0))
    service = WriteService(cfg, paths, client, token)
    server = http.server.ThreadingHTTPServer(
        (cfg.get("write_bind") or DEFAULT_BIND, int(cfg.get("write_port") or DEFAULT_PORT)),
        _Handler,
    )
    server.daemon_threads = True
    server.service = service
    return server


def main(argv=None):
    ap = argparse.ArgumentParser(description="DailyStack 待办「标记已完成」写回服务")
    ap.add_argument("--config", required=True, help="config.json 路径（部署目录，不入库）")
    ap.add_argument("--check-config", action="store_true", help="只校验配置并退出")
    args = ap.parse_args(argv)

    with open(args.config, encoding="utf-8") as f:
        cfg = json.load(f)
    if not str(cfg.get("base_url", "")).startswith(("http://", "https://")):
        raise ValueError("base_url 必须是 http:// 或 https://")
    paths = resolve_paths(cfg, args.config)
    if args.check_config:
        print(json.dumps({"ok": True, "paths": paths,
                          "write_token_env": cfg.get("write_token_env") or DEFAULT_WRITE_TOKEN_ENV,
                          "ds_token_env": cfg.get("ds_token_env") or DEFAULT_DS_TOKEN_ENV},
                         ensure_ascii=False, indent=2))
        return 0

    server = build_server(cfg, paths)
    host, port = server.server_address[:2]
    print("[%s] todo-write listening on http://%s:%s/api/todo/done" % (now_iso(), host, port))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
