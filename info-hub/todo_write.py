#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""IH 受控写闸门的内部执行器：待办「已办」写回 DailyStack（2026-12-21 内化）。

**为什么内化（2026-12-21）**：待办写回最初做成独立服务 ``dailystack-bridge/write_server.py``
（10101），IH 写闸门（10098）只做 HTTP 透传。但 HB 对 HIS 就是个客户端——鉴权（scope=write
令牌 ∧ 消费方 allow_write）、路由白名单、审计本就全在 IH 写闸门里，写 DS 没有理由再绕一个
独立端口 + unit + HA 登记。故把写 DS 核心搬进 IH 进程内，10101 下线。**HB 侧零改动**：它
仍只调 ``POST /api/write/todo/done``，链路变成
``kiosk → HB panel:10060 → IH:10098（本执行器）→ DS``，全程无新端口。

**安全写回**（沿用 write_server.py 已验证逻辑，不重新发明）：DS ``records`` 表带同步层
（rev/device_id/changes/conflicts），``api_update`` 带 ``baseRev`` 且 != 服务端当前 rev 会
返回 409 入冲突表、不覆盖手机；不带则网页式盲覆盖。所以先用 ``/api/sync/pull`` 取该
recordId 当前 rev，已是「已完成」直接 200（幂等），否则带 ``baseRev`` 写，抢先被改 → 409
交人工。写入用独立 deviceId，不冒充网页端或手机。写完写 B6 控制文件，由常驻订阅器在既有
``_poll_lock`` 串行路径里落盘，不另起进程写 events.jsonl。

只用标准库；DS 写令牌走 IH 进程受管 env，不进配置、不进代码、不进事件、不进审计。
鉴权与审计由 IH 写闸门负责（本模块只返回 ``(status, obj)``，不碰令牌比较、不写审计文件）。
"""
import json
import os
import re
import threading
import urllib.request
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))

DONE_STATUS = "已完成"
DONE_PROPERTIES = {"状态": DONE_STATUS}
DEFAULT_DB_ID = "kfcOwpte1qIqLkJaUI4Tnf"
DEFAULT_DEVICE_ID = "his-todo-writeback"
DEFAULT_DS_TOKEN_ENV = "HIS_DAILYSTACK_WRITE_TOKEN"
PULL_LIMIT = 200
MAX_PULL_PAGES = 100          # 防拉全库扫到天荒地老；超限 fail-closed，绝不盲写

#: DS recordId = uuid4().hex（32 位 hex）。白名单防注入。
RECORD_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")


class DsError(Exception):
    """上游 DS 返回异常或网络错误。"""


def now_iso():
    return datetime.now(CST).isoformat(timespec="seconds")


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


def _env_token_getter(env_name):
    """返回一个 getter：每次调用现读 env（令牌换发/测试 patch 即时生效，不缓存）。"""
    def get():
        return os.environ.get(env_name, "").strip() or None
    return get


class TodoDoneExecutor:
    """与 IH 写闸门解耦的业务核心：只做「校验 id → 写 DS」，返回 (status, obj)。

    令牌经 ``token_getter`` 每次请求现读（None = 503 fail-closed，绝不降级空令牌），
    与 IH 写闸门「后端令牌每次请求现读 env」的既有语义一致。
    ``write_control_file`` 由外部注入（订阅器 pull 控制文件），便于离线测试。
    """

    def __init__(self, cfg, token_getter, write_control_file=None, source_label="ih"):
        self.cfg = cfg
        self._token_getter = token_getter
        self._write_control_file = write_control_file
        self.source_label = source_label
        self.db_id = str(cfg.get("database_id") or DEFAULT_DB_ID)
        self.device_id = str(cfg.get("device_id") or DEFAULT_DEVICE_ID)
        self.base_url = str(cfg.get("ds_base_url") or "")
        self.timeout = float(cfg.get("timeout_s") or 3.0)
        self._locks_guard = threading.Lock()
        self._id_locks = {}

    def _client(self, token):
        return DsWriteClient(self.base_url, token or "", timeout=self.timeout)

    def _lock_for(self, rid):
        with self._locks_guard:
            lock = self._id_locks.get(rid)
            if lock is None:
                lock = threading.Lock()
                self._id_locks[rid] = lock
            return lock

    def _find_current(self, rid, client):
        """扫 DS 变更流取该 recordId 当前 change（含当前 rev / data / seq）。"""
        since = 0
        found = None
        for _page in range(int(self.cfg.get("max_pull_pages", MAX_PULL_PAGES))):
            resp = client.pull(since=since, database_id=self.db_id, kind="todo")
            for ch in (resp.get("changes") or []):
                if ch.get("recordId") == rid:
                    found = ch
            next_seq = int(resp.get("nextSeq") or since)
            if not resp.get("hasMore") or next_seq <= since:
                return found
            since = next_seq
        raise DsError("扫 DS 变更流超过页数上限，拒绝盲写")

    def _done_response(self, rid, rev, seq, outcome):
        return 200, {"ok": True, "id": rid, "rev": int(rev), "seq": int(seq),
                     "outcome": outcome}

    def execute(self, rid, source):
        """处理一次写回，返回 ``(http_status, obj)``；obj 一定带 outcome 供审计。

        鉴权/审计由 IH 写闸门负责；本方法只做 id 白名单 + 写 DS 安全逻辑。
        """
        token = self._token_getter()
        if not token:
            return 503, {"error": "DS 写令牌未配置", "outcome": "no_ds_token"}
        if not isinstance(rid, str) or not RECORD_ID_RE.match(rid):
            return 400, {"error": "invalid id", "outcome": "invalid_id"}

        client = self._client(token)
        with self._lock_for(rid):
            try:
                current = self._find_current(rid, client)
            except DsError as exc:
                return 502, {"error": "upstream lookup failed",
                             "outcome": "lookup_error", "error": str(exc)}
            except Exception as exc:  # noqa: BLE001 网络异常等
                return 502, {"error": "upstream error", "outcome": "upstream_error",
                             "error": "%s: %s" % (type(exc).__name__, exc)}

            if current is None or current.get("deleted"):
                return 404, {"error": "record not found or not a todo",
                             "outcome": "not_found"}

            data = current.get("data") or {}
            zh_kind = str(data.get("种类") or "").strip()
            status = str(data.get("状态") or "").strip()
            if zh_kind == "记录" or status == "已记录":
                return 404, {"error": "record is not a todo", "outcome": "not_todo"}

            if status == DONE_STATUS:
                return self._done_response(
                    rid, current.get("rev", 0), current.get("seq", 0), "already_done")

            rev = current.get("rev")
            if not isinstance(rev, int):
                return 502, {"error": "upstream rev missing", "outcome": "rev_missing"}

            try:
                code, resp = client.update(
                    self.db_id, rid, DONE_PROPERTIES, self.device_id, rev)
            except Exception as exc:  # noqa: BLE001
                return 502, {"error": "upstream error", "outcome": "write_error",
                             "error": "%s: %s" % (type(exc).__name__, exc)}

            if code == 409:
                return 409, {"error": "conflict", "id": rid,
                             "serverRev": resp.get("serverRev"), "outcome": "conflict"}
            if code == 404:
                return 404, {"error": "record not found", "outcome": "not_found"}
            if code != 200 or not isinstance(resp, dict) or not resp.get("ok"):
                return 502, {"error": "upstream write failed", "outcome": "write_failed",
                             "upstream": code}

            # 写成功 → 触发一次本地 pull（复用订阅器串行路径，不另起进程）
            pulled = True
            if self._write_control_file is not None:
                try:
                    self._write_control_file()
                except Exception:  # noqa: BLE001 触发失败不影响写回结果
                    pulled = False
            return 200, {"ok": True, "id": rid, "rev": resp.get("rev"),
                         "seq": resp.get("seq"), "outcome": "written",
                         "pull_triggered": pulled}


def build_executor(route_cfg, token_getter=None, control_file=None):
    """从 write route 配置装配执行器；token_getter 缺省 = 每次现读受管 env。"""
    cfg = dict(route_cfg or {})
    env_name = str(cfg.get("ds_token_env") or DEFAULT_DS_TOKEN_ENV)
    return TodoDoneExecutor(cfg, token_getter or _env_token_getter(env_name),
                            write_control_file=control_file)
