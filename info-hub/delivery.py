#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""InfoHub 受控投递闸门（单发送者切流的账本 + 发送决策层）。

边界（严格对齐 `docs/design/HIS信息中心统一接入与多消费方案-2026-12-17.md` §3.4）：
- **不自带 HTTP/MQTT 实现**：真正的发送仍调用 HIS 唯一出口 `notifier.publish()`；
  本模块只做「该不该发 + 去重账本 + 审计」，不复制 outbox/重试逻辑。
- **幂等键是内容指纹，不是 notice.id**：游戏卡 id 恒为 `games-update`，
  用 id 做键会导致第二天同 id 被误判为重复；用 (id, title, body, expires_at) 的
  稳定 hash 作为去重键。`ttl_s` 由出口按当前时刻换算，不进指纹。
- **去重账本落 delivery_intents 表**（扩展状态 pending/sent/unknown），与影子意图共用一表；
  `notice_id` 唯一键保证同一指纹只发一次。
- **不宣称 exactly-once**：DB 提交与发送之间断电可能留下 pending；
  恢复后由运维显式决定重放，不自动补发（见 §3.4 / §6）。
- **双发闸门**：调用方（网关脚本）必须在本模块 `enabled=true` 时关闭自己的直接发送；
  本模块不检测"网关是否也在发"——那是部署侧的单发送者开关责任。

成功的定义（对齐 notifier.publish 契约）：`publish()` 返回 `ok=True` 即视为已投递，
写入 status=sent；失败保留 status=pending 并记 last_error，供人工重放。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
# notifier.py 依赖 feishu/common.py，且 feishu/ 不是包；按 notifier 既有惯例补 sys.path。
_FEISHU_DIR = _HERE.parent / "feishu"
if str(_FEISHU_DIR) not in sys.path:
    sys.path.insert(0, str(_FEISHU_DIR))

VALID_STATUS = ("pending", "sent", "unknown", "failed")


def compute_fingerprint(notice):
    """稳定去重键：id + 内容。顺序固定，避免 dict 插入顺序影响。"""
    parts = [
        str(notice.get("id") or ""),
        str(notice.get("title") or ""),
        str(notice.get("body") or ""),
        str(notice.get("subtitle") or ""),
        str(notice.get("expires_at") or ""),
    ]
    payload = "\x1f".join(parts)
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


class DeliveryLedger:
    """投递账本：delivery_intents 表上的幂等 + 状态 + 审计。"""

    def __init__(self, db_path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self):
        conn = self._conn()
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS delivery_intents (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  notice_id TEXT NOT NULL UNIQUE,
                  source TEXT NOT NULL,
                  kind TEXT NOT NULL,
                  item_id TEXT NOT NULL,
                  title TEXT NOT NULL,
                  body TEXT NOT NULL,
                  level TEXT NOT NULL,
                  ttl_seconds INTEGER NOT NULL,
                  expires_at TEXT,
                  status TEXT NOT NULL DEFAULT 'shadow',
                  payload_json TEXT NOT NULL,
                  created_at TEXT NOT NULL
                )
            """)
        finally:
            conn.close()

    def status_of(self, notice_id):
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT status FROM delivery_intents WHERE notice_id=?", (notice_id,)
            ).fetchone()
            return row["status"] if row else None
        finally:
            conn.close()

    def reserve(self, notice_id, notice, source, now_iso):
        """原子占位：已存在返回 False（幂等命中），否则插入 pending 返回 True。"""
        fp = notice_id  # 调用方传入的即为内容指纹（含前缀），作为唯一键
        conn = self._conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            exists = conn.execute(
                "SELECT 1 FROM delivery_intents WHERE notice_id=?", (fp,)
            ).fetchone()
            if exists:
                conn.rollback()
                return False
            payload = {
                "id": notice.get("id"),
                "title": notice.get("title"),
                "body": notice.get("body"),
                "items": notice.get("items"),
                "fingerprint": fp,
            }
            conn.execute(
                """INSERT INTO delivery_intents
                   (notice_id, source, kind, item_id, title, body, level,
                    ttl_seconds, expires_at, status, payload_json, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (fp, source or "infohub", "delivery", str(notice.get("id") or ""),
                 str(notice.get("title") or ""), str(notice.get("body") or ""),
                 str(notice.get("level") or "info"),
                 int(notice.get("ttl_s", 0) or 0), notice.get("expires_at"),
                 "pending", json.dumps(payload, ensure_ascii=False), now_iso),
            )
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def mark(self, notice_id, status, now_iso, error=None):
        """更新状态；created_at 复用为最后状态变更时刻（列名历史遗留，不改 schema）。"""
        conn = self._conn()
        try:
            if error is not None:
                row = conn.execute(
                    "SELECT payload_json FROM delivery_intents WHERE notice_id=?", (notice_id,)
                ).fetchone()
                if row:
                    try:
                        payload = json.loads(row["payload_json"] or "{}")
                    except (ValueError, TypeError):
                        payload = {}
                    payload["last_error"] = str(error)[:500]
                    conn.execute(
                        "UPDATE delivery_intents SET payload_json=? WHERE notice_id=?",
                        (json.dumps(payload, ensure_ascii=False), notice_id),
                    )
            conn.execute(
                "UPDATE delivery_intents SET status=?, created_at=? WHERE notice_id=?",
                (status, now_iso, notice_id),
            )
            conn.commit()
        finally:
            conn.close()

    def list_recent(self, limit=50, status=None):
        conn = self._conn()
        try:
            if status:
                rows = conn.execute(
                    "SELECT * FROM delivery_intents WHERE status=? ORDER BY id DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM delivery_intents WHERE kind='delivery' ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def publish_once(notice, notice_cfg, ledger, source, now_iso, publish_fn=None):
    """幂等投递：同一内容指纹只发一次。

    返回 dict：{ok, status, fingerprint, skipped?, channel?, error?}
    - status=sent：本次新发且成功；
    - status=already_sent / pending_frozen：命中账本，未发送（不算失败）；
    - status=failed：本次发送失败，账本保留 pending。
    """
    fp = compute_fingerprint(notice)
    if not ledger.reserve(fp, notice, source, now_iso):
        prior = ledger.status_of(fp)
        return {
            "ok": True,
            "status": "already_sent" if prior == "sent" else "pending_frozen",
            "fingerprint": fp,
            "skipped": True,
            "prior_status": prior,
        }

    if publish_fn is None:
        from feishu_gateway import notifier as publish_mod  # noqa: E402
        publish_fn = publish_mod.publish

    try:
        res = publish_fn(notice, notice_cfg)
    except Exception as exc:  # noqa: BLE001 —— 出口异常也要落账本
        ledger.mark(fp, "failed", now_iso, error="%s: %s" % (type(exc).__name__, exc))
        return {"ok": False, "status": "failed", "fingerprint": fp,
                "error": "%s: %s" % (type(exc).__name__, exc)}

    if res and res.get("ok"):
        ledger.mark(fp, "sent", now_iso)
        return {"ok": True, "status": "sent", "fingerprint": fp,
                "channel": res.get("channel")}
    ledger.mark(fp, "failed", now_iso,
                error=(res or {}).get("error") or "publish returned not ok")
    return {"ok": False, "status": "failed", "fingerprint": fp,
            "error": (res or {}).get("error") or "publish returned not ok"}
