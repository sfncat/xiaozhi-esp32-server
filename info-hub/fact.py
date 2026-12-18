#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""InfoHub fact 事件接入（外部推入的写路径，与 notice 闸门完全独立）。

契约真值：`docs/design/InfoHub-fact接入-HIS签认单-2026-12-18.md`（两仓同一版，
network 回签单见 network 仓 `docs/netmon-his-fact-network-signoff-2026-12-18.md`）。

边界（签认单 §0 / §5）：
- **独立于 notice 闸门**：fact 入库不触发 `notifier.publish()`、不产生 HB 卡片；
  本模块不做任何发送，只做「校验 + 幂等账本 + 限流」。
- **不宣称 exactly-once**：DB 提交与响应之间断电由发送方同 id 重发幂等兜底；
  同 id 判 duplicate/conflict 的比较范围 = 发送方不可变字段全量（§2.3），
  排除服务端赋值字段（ts、入库序号）。
- **授权只看令牌**：令牌↔source 绑定在服务端配置，`payload.source` 只是数据字段；
  顶层 source 与令牌绑定不符 / 未注册来源一律拒绝并落审计。
- `action` 字段任何下游都不得执行（入库只是留档）。
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
import threading
from collections import deque
from datetime import datetime, timedelta as _TD, timezone
from pathlib import Path

FACT_VERSION = 1
# 顶层只允许契约字段（签认单 §2.1）；多字段一律拒绝，防契约静默漂移。
# 信封字段白名单（区别于 info_hub.py 的 ALLOWED_FACT_KEYS 配置节白名单）
ALLOWED_ENVELOPE_KEYS = {"v", "id", "source", "type", "key", "occurred_at", "payload"}
ALLOWED_LEVELS = ("P0", "P1")
MAX_ID_LEN = 128
MAX_KEY_LEN = 128
MAX_TITLE_LEN = 60
MAX_DETAIL_LEN = 500
# 与 /api/info/deliver 同一请求体上限
MAX_BODY_BYTES = 65536

_ID_RE = re.compile(r"^[\x21-\x7e]+$")  # 可打印 ASCII，不含空格


class FactError(Exception):
    """校验/授权失败，带 HTTP 语义；server 层直接映射为响应。"""

    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def canonical_fact(v, source, type_, key, occurred_at, payload):
    """发送方不可变字段的规范序列化（键排序、紧凑分隔符），幂等比较唯一依据。

    只含发送方赋值的字段；服务端赋值的 ts / 入库序号不在内（签认单 §2.3）。
    """
    return json.dumps(
        {"v": v, "source": source, "type": type_, "key": key,
         "occurred_at": occurred_at, "payload": payload},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )


def _escape_strings(obj):
    """payload 内所有字符串叶子做 HTML 转义（签认单 §2.1：存储前转义，展示侧安全渲染）。"""
    if isinstance(obj, str):
        return html.escape(obj, quote=True)
    if isinstance(obj, list):
        return [_escape_strings(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _escape_strings(v) for k, v in obj.items()}
    return obj


def _iso_with_tz(value):
    """ISO8601 且必须带时区偏移（签认单 §2.1 occurred_at 口径）。"""
    if not isinstance(value, str) or not value:
        return None
    text = value
    if text.endswith("Z"):  # py3.10 fromisoformat 不认 Z
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


# 库内 ts 由 now_iso() 生成（家用时区 +08:00、秒级，设计文档 §3.3 口径）；
# since 归一到同一形态才能可靠做字符串比较，任意时区偏移的 since 都能正确换算。
_CST = timezone(_TD(hours=8))


def normalize_since(value):
    """把 since（ISO8601，须带时区）归一到库内 ts 同形态；非法抛 ValueError。"""
    if not isinstance(value, str) or not value:
        raise ValueError("since 必须是非空 ISO8601 时间")
    text = value
    if text.endswith("Z"):  # py3.10 fromisoformat 不认 Z，先换成 +00:00
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)  # 可能抛 ValueError
    if dt.tzinfo is None:
        raise ValueError("since 必须带时区偏移")
    return dt.astimezone(_CST).isoformat(timespec="seconds")


def validate_fact(body, source_cfg):
    """按签认单 §2.1 校验信封；通过返回规整后的字段 dict，失败抛 FactError。

    source_cfg：该令牌绑定来源的配置（types / href_prefixes 白名单）。
    授权相关（令牌↔source 绑定）在 server 层先做，这里只做载荷校验。
    """
    if not isinstance(body, dict):
        raise FactError(400, "BAD_REQUEST", "请求体必须是 JSON 对象")
    unknown = set(body) - ALLOWED_ENVELOPE_KEYS
    if unknown:
        raise FactError(400, "BAD_REQUEST", "未知顶层字段: %s" % ",".join(sorted(unknown)))
    if "ts" in body:
        raise FactError(400, "BAD_REQUEST", "ts 由服务端赋值，请求不得携带")

    v = body.get("v")
    if not isinstance(v, int) or isinstance(v, bool) or v != FACT_VERSION:
        raise FactError(400, "BAD_REQUEST", "v 必须为 %d" % FACT_VERSION)

    fid = body.get("id")
    if not isinstance(fid, str) or not fid or len(fid) > MAX_ID_LEN or not _ID_RE.match(fid):
        raise FactError(400, "BAD_REQUEST", "id 必须为 1..%d 字符的可打印 ASCII" % MAX_ID_LEN)

    type_ = body.get("type")
    if not isinstance(type_, str) or not type_:
        raise FactError(400, "BAD_REQUEST", "type 必填")
    allowed_types = source_cfg.get("types") or []
    if type_ not in allowed_types:
        raise FactError(400, "TYPE_NOT_ALLOWED", "type 不在注册清单: %s" % type_)

    key = body.get("key")
    if key is not None and (not isinstance(key, str) or not key or len(key) > MAX_KEY_LEN):
        raise FactError(400, "BAD_REQUEST", "key 须为 1..%d 字符字符串或缺省" % MAX_KEY_LEN)

    occurred_at = _iso_with_tz(body.get("occurred_at"))
    if occurred_at is None:
        raise FactError(400, "BAD_REQUEST", "occurred_at 必须为带时区的 ISO8601 时间")

    payload = body.get("payload")
    if not isinstance(payload, dict):
        raise FactError(400, "BAD_REQUEST", "payload 必填且为对象")
    level = payload.get("level")
    if level not in ALLOWED_LEVELS:
        raise FactError(400, "BAD_REQUEST", "payload.level 只允许 P0/P1")
    title = payload.get("title")
    if title is not None and (not isinstance(title, str) or len(title) > MAX_TITLE_LEN):
        raise FactError(400, "BAD_REQUEST", "payload.title 须为 ≤%d 字符字符串" % MAX_TITLE_LEN)
    detail = payload.get("detail")
    if detail is not None and (not isinstance(detail, str) or len(detail) > MAX_DETAIL_LEN):
        raise FactError(400, "BAD_REQUEST", "payload.detail 须为 ≤%d 字符字符串" % MAX_DETAIL_LEN)
    href = payload.get("href")
    if href is not None:
        prefixes = source_cfg.get("href_prefixes") or []
        if not isinstance(href, str) or not any(href.startswith(p) for p in prefixes):
            raise FactError(400, "BAD_REQUEST", "payload.href 不在白名单前缀内")

    return {
        "v": FACT_VERSION,
        "id": fid,
        "type": type_,
        "level": level,  # 提升为列：查询过滤在 SQL 做，truncated 语义才准
        "key": key,
        "occurred_at": body.get("occurred_at"),  # 原样入库（发生时间，发送方口径）
        "payload": payload,                      # 接收原文，幂等比较用
        "canon": canonical_fact(FACT_VERSION, body.get("source"), type_, key,
                                body.get("occurred_at"), payload),
    }


class RateLimiter:
    """按 source 的滑动窗口限流（内存态，背压用，不做记账）。

    超限返回 429 + Retry-After；窗口按秒粒度估算，误差 ≤1s 可接受。
    """

    def __init__(self, per_minute):
        self.per_minute = max(1, int(per_minute))
        self._lock = threading.Lock()
        self._hits = {}

    def allow(self, source, now_mono):
        window = 60.0
        with self._lock:
            q = self._hits.setdefault(source, deque())
            while q and now_mono - q[0] >= window:
                q.popleft()
            if len(q) >= self.per_minute:
                retry_after = int(window - (now_mono - q[0])) + 1
                return False, max(1, retry_after)
            q.append(now_mono)
            return True, 0


class FactLedger:
    """fact 事件账本：fact_events 表（与 item/event/delivery_intents 同一个 info.db，
    随既有 SYNC_DB datasync 恢复点走，满足设计文档 §3.6 同一恢复点）。"""

    def __init__(self, db_path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _conn(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self):
        conn = self._conn()
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS fact_events (
                  seq INTEGER PRIMARY KEY AUTOINCREMENT,
                  id TEXT NOT NULL UNIQUE,
                  source TEXT NOT NULL,
                  type TEXT NOT NULL,
                  level TEXT NOT NULL,
                  key TEXT,
                  occurred_at TEXT NOT NULL,
                  payload_json TEXT NOT NULL,
                  canon_json TEXT NOT NULL,
                  ts TEXT NOT NULL
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_fact_events_ts ON fact_events(ts)")
        finally:
            conn.close()

    def ingest(self, rec, source, now_iso):
        """持久化后才算接收（签认单 §3：commit 后才返回确认）。

        返回 "accepted" | "duplicate" | "conflict"。
        幂等三分（签认单 §2.3）：同 id 且不可变字段全量一致 → duplicate（不重复入库）；
        同 id 但不一致 → conflict（调用方不入库并告警）。
        """
        payload_json = json.dumps(
            _escape_strings(rec["payload"]), ensure_ascii=False,
            sort_keys=True, separators=(",", ":"))
        conn = self._conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT canon_json FROM fact_events WHERE id=?", (rec["id"],)
            ).fetchone()
            if row is not None:
                conn.rollback()
                return "duplicate" if row["canon_json"] == rec["canon"] else "conflict"
            conn.execute(
                """INSERT INTO fact_events
                   (id, source, type, level, key, occurred_at, payload_json, canon_json, ts)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (rec["id"], source, rec["type"], rec["level"], rec["key"],
                 rec["occurred_at"], payload_json, rec["canon"], now_iso),
            )
            conn.commit()
            return "accepted"
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def query(self, source=None, level=None, since=None, limit=20):
        """只读历史查询（签认单 §4.2：since 是筛选不是游标；稳定序 ts DESC, seq DESC）。

        返回 (rows, truncated)：多取一条判断 truncated，不暴露总数游标。
        level 是表列，过滤在 SQL 做。
        """
        limit = max(1, min(50, int(limit)))
        sql = "SELECT * FROM fact_events"
        conds, args = [], []
        if source:
            conds.append("source=?")
            args.append(source)
        if level:
            conds.append("level=?")
            args.append(level)
        if since:
            conds.append("ts>=?")
            args.append(since)
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " ORDER BY ts DESC, seq DESC LIMIT ?"
        args.append(limit + 1)
        conn = self._conn()
        try:
            rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        finally:
            conn.close()
        truncated = len(rows) > limit
        return rows[:limit], truncated

    def purge_before(self, cutoff_iso):
        """保留期清理（签认单 §3.4：HIS 侧 ≥90 天）；审计不在本表，不受影响。"""
        conn = self._conn()
        try:
            cur = conn.execute("DELETE FROM fact_events WHERE ts<?", (cutoff_iso,))
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()
