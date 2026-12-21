#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""IH 页面签发令牌（重构阶段 1 / R1.5，方案 §3.4）。

- IH 本地库只存哈希（pbkdf2_sha256，与 his-console 口令同格式）；明文只在签发
  响应里出现一次，之后任何接口 / 审计 / 库内容都拿不到（2026-12-20 拍板，
  AGENTS「凭据只走受管位置」的登记例外：读令牌与送数据令牌可页面签发）。
- 令牌与主体（消费方 / 信息源）绑定：subject_type ∈ {consumer, source}。
  consumer → 充当该消费方的取数令牌（白名单跟消费方配置走）；
  source   → 阶段 2 送数据入口（/api/info/ingest）用，令牌↔源一对一。
- scope ∈ {read, write}（2026-12-20 写控制收进 IH）：read = 只读取数；
  write = 额外可调受控写路由（仍受消费方 allow_write 白名单二次收窄）。
  环境变量令牌永远是 read——写能力只认库签发令牌，env 令牌意外获得写权限不可能。
- 已有环境变量令牌继续有效且优先匹配（consumer_from_token 先查 env，
  查不到才回落这里）；吊销只影响库内令牌。
- last_used_at 供页面显示「最近使用」；节流写入（60s 内不重复落盘）。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import sys
import time
from pathlib import Path

SUBJECT_TYPES = ("consumer", "source")
SCOPES = ("read", "write")
# 明文形态：可读前缀 + 192bit 随机；前缀只用于页面辨识，不参与校验
TOKEN_PREFIX = "iht_"
PBKDF2_ITERATIONS = 60000
LAST_USED_THROTTLE_S = 60

_SCHEMA = """
CREATE TABLE IF NOT EXISTS api_tokens (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  label TEXT NOT NULL DEFAULT '',
  subject_type TEXT NOT NULL,
  subject_id TEXT NOT NULL,
  scope TEXT NOT NULL DEFAULT 'read',
  token_hash TEXT NOT NULL,
  token_prefix TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  revoked_at TEXT,
  last_used_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_api_tokens_subject ON api_tokens(subject_type, subject_id);
"""


def hash_token(plaintext, iterations=PBKDF2_ITERATIONS, salt=None):
    salt = salt or secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", plaintext.encode("utf-8"), salt, iterations)
    return "pbkdf2_sha256${}${}${}".format(iterations, salt.hex(), derived.hex())


def _verify(plaintext, encoded):
    try:
        algorithm, iterations, salt_hex, hash_hex = encoded.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        derived = hashlib.pbkdf2_hmac(
            "sha256", plaintext.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations))
        return hmac.compare_digest(derived.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


class TokenError(ValueError):
    """签发 / 吊销参数不合法（admin 层转 400/404）。"""


class TokenStore:
    """api_tokens 表的读写；与条目 / 事件 / 账本共用同一个 info.db（随 datasync 备份）。"""

    def __init__(self, db_path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _conn(self):
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self):
        conn = self._conn()
        try:
            with conn:
                conn.executescript(_SCHEMA)
                # 旧库迁移（1.4.0 前无 scope 列）：补列，存量令牌默认 read，行为不变
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(api_tokens)")}
                if "scope" not in cols:
                    conn.execute(
                        "ALTER TABLE api_tokens ADD COLUMN scope TEXT NOT NULL DEFAULT 'read'")
        finally:
            conn.close()

    # ------------------------------------------------------------- 签发/吊销
    def issue(self, subject_type, subject_id, label="", created_at=None, scope="read"):
        """生成新令牌：返回 (token_id, 明文)。明文只在返回值里存在这一次。"""
        if subject_type not in SUBJECT_TYPES:
            raise TokenError("subject_type 只允许 %s" % "/".join(SUBJECT_TYPES))
        scope = scope or "read"
        if scope not in SCOPES:
            raise TokenError("scope 只允许 %s" % "/".join(SCOPES))
        if subject_type == "source" and scope != "read":
            # 送数据能力走 fact 契约的令牌↔源绑定，不跟 write scope 走
            raise TokenError("source 令牌不支持 write scope")
        if not isinstance(subject_id, str) or not subject_id:
            raise TokenError("subject_id 必填")
        label = str(label or "")[:100]
        plaintext = TOKEN_PREFIX + secrets.token_urlsafe(24)
        now = created_at or time.strftime("%Y-%m-%dT%H:%M:%S%z")
        conn = self._conn()
        try:
            with conn:
                cur = conn.execute(
                    "INSERT INTO api_tokens(label, subject_type, subject_id, scope, "
                    "token_hash, token_prefix, created_at) VALUES (?,?,?,?,?,?,?)",
                    (label, subject_type, subject_id, scope, hash_token(plaintext),
                     plaintext[:10], now),
                )
                token_id = cur.lastrowid
        finally:
            conn.close()
        return token_id, plaintext

    def revoke(self, token_id, revoked_at=None):
        """吊销；返回 False = 不存在或已吊销（幂等）。"""
        now = revoked_at or time.strftime("%Y-%m-%dT%H:%M:%S%z")
        conn = self._conn()
        try:
            with conn:
                cur = conn.execute(
                    "UPDATE api_tokens SET revoked_at=? "
                    "WHERE id=? AND revoked_at IS NULL", (now, int(token_id)))
                return cur.rowcount > 0
        except (TypeError, ValueError):
            return False
        finally:
            conn.close()

    def get(self, token_id):
        """单枚令牌（不含哈希）；未找到返回 None。"""
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT id, label, subject_type, subject_id, scope, token_prefix, "
                "created_at, revoked_at, last_used_at FROM api_tokens WHERE id=?",
                (int(token_id),)).fetchone()
            return dict(row) if row else None
        except (TypeError, ValueError):
            return None
        finally:
            conn.close()

    def update(self, token_id, label=None, scope=None):
        """改备注 / 改 scope（2026-12-21 界面修改需求：改权限不必吊销重发明文）。

        - 只改传入的字段；scope 变更即时生效（lookup 每次现读库）。
        - source 令牌不允许改成 write（与 issue 同一口径，抛 TokenError）。
        - 已吊销令牌是终态，不接受修改（WHERE revoked_at IS NULL）。
        - 返回 (更新后的完整行, changes)；未找到/已吊销/参数非整数返回 (None, {})。
          changes 形如 {"scope": {"from": "read", "to": "write"}}，供审计记录。
        """
        try:
            token_id_int = int(token_id)
        except (TypeError, ValueError):
            return None, {}
        changes = {}
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT id, label, scope, subject_type FROM api_tokens "
                "WHERE id=? AND revoked_at IS NULL", (token_id_int,)).fetchone()
            if row is None:
                return None, {}
            sets, args = [], []
            if label is not None:
                if not isinstance(label, str) or len(label) > 100:
                    raise TokenError("label 必须是字符串且不超过 100 字符")
                if label != row["label"]:
                    changes["label"] = {"from": row["label"], "to": label}
                    sets.append("label=?")
                    args.append(label)
            if scope is not None:
                if scope not in SCOPES:
                    raise TokenError("scope 只允许 %s" % "/".join(SCOPES))
                if row["subject_type"] == "source" and scope != "read":
                    raise TokenError("source 令牌不支持 write scope")
                if scope != (row["scope"] or "read"):
                    changes["scope"] = {"from": row["scope"] or "read", "to": scope}
                    sets.append("scope=?")
                    args.append(scope)
            if not sets:
                return self.get(token_id_int), {}
            with conn:
                conn.execute("UPDATE api_tokens SET %s WHERE id=?" % ",".join(sets),
                             args + [token_id_int])
            return self.get(token_id_int), changes
        finally:
            conn.close()

    # --------------------------------------------------------------- 校验
    def lookup(self, plaintext, now=None):
        """明文 → {token_id, subject_type, subject_id}；未命中 / 已吊销 → None。

        只对未吊销令牌逐条 pbkdf2 比对（家规模几枚令牌，量可忽略）；
        环境变量令牌在调用方（server._consumer）先行匹配，命中即不进这里。
        """
        if not plaintext:
            return None
        now = now or time.strftime("%Y-%m-%dT%H:%M:%S%z")
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT id, subject_type, subject_id, scope, token_hash, last_used_at "
                "FROM api_tokens WHERE revoked_at IS NULL ORDER BY id").fetchall()
        finally:
            conn.close()
        for row in rows:
            if _verify(plaintext, row["token_hash"]):
                self._touch(row["id"], row["last_used_at"], now)
                return {"token_id": row["id"], "subject_type": row["subject_type"],
                        "subject_id": row["subject_id"], "scope": row["scope"] or "read"}
        return None

    def _touch(self, token_id, last_used_at, now):
        """节流刷新 last_used_at；失败不影响请求（尽力而为）。"""
        if last_used_at:
            try:
                from info_hub import _dt_from_iso
                if (_dt_from_iso(now) - _dt_from_iso(last_used_at)).total_seconds() < LAST_USED_THROTTLE_S:
                    return
            except (ValueError, TypeError):
                pass
        try:
            conn = self._conn()
            try:
                with conn:
                    conn.execute("UPDATE api_tokens SET last_used_at=? WHERE id=?", (now, token_id))
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("[info-hub] token last_used update failed: %s\n" % exc)

    # --------------------------------------------------------------- 列表
    def list(self, subject_type=None, subject_id=None):
        """令牌列表（不含哈希明文之外的一切敏感物；页面 / consumers 端点用）。"""
        sql = ("SELECT id, label, subject_type, subject_id, scope, token_prefix, created_at, "
               "revoked_at, last_used_at FROM api_tokens")
        conds, args = [], []
        if subject_type:
            conds.append("subject_type=?")
            args.append(subject_type)
        if subject_id:
            conds.append("subject_id=?")
            args.append(subject_id)
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " ORDER BY id"
        conn = self._conn()
        try:
            rows = conn.execute(sql, args).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def active_count(self):
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM api_tokens WHERE revoked_at IS NULL").fetchone()
            return int(row["n"])
        finally:
            conn.close()


def write_audit(path, action, detail, ok=True):
    """令牌写操作审计（R1.5 验收：审计日志中不得出现明文——这里只记 id / 主体 / 前缀）。"""
    rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "actor": "ih-admin",
        "action": action,
        "detail": detail,
        "result": "ok" if ok else "fail",
    }
    line = json.dumps(rec, ensure_ascii=False) + "\n"
    if not path:
        sys.stderr.write("[info-hub] admin-audit %s" % line)
        return False
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(line)
        return True
    except OSError as exc:
        sys.stderr.write("[info-hub] admin-audit write failed: %s\n" % exc)
        return False
