#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""IH 管理接口（重构阶段 1 / R1.1，方案 §3.2）。

- 同进程第二个 HTTP 监听，**只绑 127.0.0.1**（bind 写死，不在配置里），
  独立端口 `server.admin_port`（属「需重启」项），独立令牌 `HIS_INFO_ADMIN_TOKEN`
  （env，常数时间比对）；不经反代、不进 registry 域名行，公网碰不到。
- 阶段 1 只读接口 + R1.5 令牌签发 / 吊销；阶段 2 再补配置写操作。
  接口按 HTTP 方法正确路由（不再沿用旧查询 API 的 do_PUT=do_POST 模式，§0 缺陷 4）。
- 读操作不写审计（照既有纪律）；令牌签发 / 吊销是写操作，全量审计且不含明文。
- 响应不含任何令牌值：config 先过 `_sanitize_config`（密钥形键值脱敏），
  consumers 只回 env 名与库内令牌元数据。
"""

from __future__ import annotations

import copy
import hmac
import json
import os
import re
import stat
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import tokens as tokens_mod
from info_hub import (
    ApiError,
    ConfigError,
    HUB_VERSION,
    MAX_SOURCE_DISPLAY_NAME_LEN,
    STATUSES,
    now_iso,
    resolve_kind_id,
    validate_config,
)

ADMIN_TOKEN_ENV = "HIS_INFO_ADMIN_TOKEN"
ADMIN_BIND = "127.0.0.1"  # 管理监听只允许本机回环；端口才进配置

# 阶段 1 只读端点（R1.2 的 HISC 转调层按同一张表放行）
ADMIN_READ_PATHS = (
    "/api/admin/summary", "/api/admin/config", "/api/admin/items",
    "/api/admin/timeline", "/api/admin/consumers", "/api/admin/deliveries",
    "/api/admin/facts",
)

# 配置响应里的脱敏键名（按子串匹配；当前配置白名单本就不收密钥值，纯纵深防御）
_SECRET_KEY_RE = re.compile(r"(secret|password|token_file)", re.IGNORECASE)
# timeline/ deliveries 的行数上限
MAX_LIMIT = 200
DEFAULT_LIMIT = 50


def sanitize_config(cfg):
    """管理页用的配置视图：去掉运行时私有键，密钥形键值统一脱敏。

    配置白名单本就只收「环境变量名」不收密钥值（AGENTS 硬约束），这里对
    *_secret* / *password* / *token_file* 再兜底脱敏；`_env` 结尾的键是 env
    名字，页面要显示「令牌来源：环境变量 XXX」，不脱敏。"""
    def walk(obj):
        if isinstance(obj, dict):
            out = {}
            for k, v in obj.items():
                if k in ("_tz",):  # 非序列化运行时对象
                    continue
                if isinstance(k, str) and _SECRET_KEY_RE.search(k) and v not in (None, "", True, False):
                    out[k] = "<redacted>"
                else:
                    out[k] = walk(v)
            return out
        if isinstance(obj, list):
            return [walk(x) for x in obj]
        return obj

    clean = copy.deepcopy(cfg)
    clean.pop("_tz", None)
    clean.pop("_base_dir", None)
    clean.pop("_config_path", None)
    return walk(clean)


def source_display_name(cfg, source_id):
    """信息源显示名称：配置里的 display_name（可界面编辑）优先，缺省回退内部 ID。"""
    src = (cfg.get("sources") or {}).get(source_id) or {}
    return src.get("display_name") or source_id


def source_display_names(cfg):
    return {sid: (s.get("display_name") or sid)
            for sid, s in (cfg.get("sources") or {}).items()}


# 投递审计只记 notice id，不记类别；按 id 前缀还原成人能看懂的类别（与 HISC stream_log 同口径）。
_NOTICE_TYPES = (
    ("expo", "展览"),
    ("culture", "活动速报"),
    ("motianlun", "摩天轮"),
    ("games", "游戏"),
    ("game", "游戏"),
    ("air", "空气"),
    ("schedule", "日程"),
)


def notice_type_label(notice_id):
    """从通知 id 前缀推断业务类别；认不出时回退「通知」。"""
    low = str(notice_id or "").lower()
    for prefix, label in _NOTICE_TYPES:
        if low.startswith(prefix):
            return label
    return "通知"


def _atomic_write_json(path, obj):
    """原子写配置文件（保留原权限；写临时文件 → fsync → replace）。"""
    p = Path(path)
    try:
        mode = stat.S_IMODE(p.stat().st_mode)
    except OSError:
        mode = 0o644
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".ih-config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, p)
    except OSError as exc:
        raise ApiError(500, "CONFIG_WRITE_FAILED", "写配置文件失败: %s" % exc)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _delivery_audit_tail(path, limit):
    """读投递审计 JSONL 的最后若干条（文件小，全读后取尾部；缺文件返回空）。"""
    rows = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return []
    return rows[-limit:]


def build_admin_ctx(cfg, store, delivery_ctx=None, fact_ctx=None, token_store=None,
                    config_path=None):
    return {
        "cfg": cfg,
        "store": store,
        "delivery": delivery_ctx or {"enabled": False},
        "fact": fact_ctx or {"enabled": False},
        "tokens": token_store,
        "audit_path": (cfg.get("server") or {}).get("admin_audit_log"),
        "config_path": config_path or cfg.get("_config_path"),
        "config_lock": threading.Lock(),
    }


def make_admin_handler(ctx):
    cfg = ctx["cfg"]
    store = ctx["store"]

    class AdminHandler(BaseHTTPRequestHandler):
        server_version = "his-info-hub-admin/" + HUB_VERSION
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            sys.stderr.write("[info-hub-admin] %s - %s\n" % (self.address_string(), fmt % args))

        # ------------------------------------------------------------- 基础
        def _send(self, status, body, extra=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8")
            elif isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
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

        def _authorized(self):
            """独立令牌；未配置一律 401（不暴露配置状态）。"""
            expected = os.environ.get(ADMIN_TOKEN_ENV, "")
            auth = self.headers.get("Authorization", "")
            token = auth[len("Bearer "):].strip() if auth.startswith("Bearer ") else ""
            if not expected or not token or not hmac.compare_digest(expected, token):
                self._error(401, "UNAUTHORIZED", "缺少或无效的管理令牌")
                return False
            return True

        def _params(self):
            parsed = urlparse(self.path)
            return parsed.path, {
                k: v[0] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()
            }

        def _int_param(self, params, name, default, lo, hi):
            raw = params.get(name)
            if raw in (None, ""):
                return default
            try:
                value = int(raw)
            except (TypeError, ValueError):
                raise ApiError(400, "BAD_%s" % name.upper(), "%s 必须是整数" % name)
            if not (lo <= value <= hi):
                raise ApiError(400, "BAD_%s" % name.upper(), "%s 需在 %d..%d" % (name, lo, hi))
            return value

        # -------------------------------------------------------------- 路由
        def do_GET(self):
            try:
                if not self._authorized():
                    return
                path, params = self._params()
                if path == "/api/admin/summary":
                    return self._send(200, self._summary())
                if path == "/api/admin/config":
                    return self._send(200, {"ok": True, "config": sanitize_config(cfg)})
                if path == "/api/admin/items":
                    return self._send(200, self._items(params))
                if path == "/api/admin/timeline":
                    return self._send(200, self._timeline(params))
                if path == "/api/admin/consumers":
                    return self._send(200, self._consumers())
                if path == "/api/admin/deliveries":
                    return self._send(200, self._deliveries(params))
                if path == "/api/admin/facts":
                    return self._send(200, self._facts(params))
                raise ApiError(404, "NOT_FOUND", "未知管理路径")
            except ApiError as exc:
                self._error(exc.status, exc.code, exc.message)
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write("[info-hub-admin] internal error: %s\n" % exc)
                self._error(500, "INTERNAL", "内部错误")

        def do_POST(self):
            try:
                if not self._authorized():
                    return
                path, _ = self._params()
                if path == "/api/admin/tokens":
                    return self._handle_token_issue()
                raise ApiError(405, "METHOD_NOT_ALLOWED", "管理接口阶段 1 仅只读 + 令牌签发")
            except ApiError as exc:
                self._error(exc.status, exc.code, exc.message)
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write("[info-hub-admin] internal error: %s\n" % exc)
                self._error(500, "INTERNAL", "内部错误")

        def do_DELETE(self):
            try:
                if not self._authorized():
                    return
                path, _ = self._params()
                if path.startswith("/api/admin/tokens/"):
                    token_id = unquote(path[len("/api/admin/tokens/"):]).strip("/")
                    return self._handle_token_revoke(token_id)
                raise ApiError(405, "METHOD_NOT_ALLOWED", "管理接口仅只读 + 令牌签发/吊销")
            except ApiError as exc:
                self._error(exc.status, exc.code, exc.message)
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write("[info-hub-admin] internal error: %s\n" % exc)
                self._error(500, "INTERNAL", "内部错误")

        def do_PATCH(self):
            try:
                if not self._authorized():
                    return
                path, _ = self._params()
                if path.startswith("/api/admin/tokens/"):
                    token_id = unquote(path[len("/api/admin/tokens/"):]).strip("/")
                    return self._handle_token_update(token_id)
                if path.startswith("/api/admin/sources/"):
                    source_id = unquote(path[len("/api/admin/sources/"):]).strip("/")
                    try:
                        return self._handle_source_update(source_id)
                    except ApiError as exc:
                        tokens_mod.write_audit(
                            ctx["audit_path"], "source.display_name.update",
                            {"source": source_id, "error": exc.code,
                             "message": exc.message}, ok=False)
                        raise
                    except Exception as exc:  # noqa: BLE001
                        tokens_mod.write_audit(
                            ctx["audit_path"], "source.display_name.update",
                            {"source": source_id, "error": "INTERNAL",
                             "message": str(exc)[:200]}, ok=False)
                        raise
                raise ApiError(405, "METHOD_NOT_ALLOWED",
                               "PATCH 仅用于令牌修改（label/scope）与信息源显示名称")
            except ApiError as exc:
                self._error(exc.status, exc.code, exc.message)
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write("[info-hub-admin] internal error: %s\n" % exc)
                self._error(500, "INTERNAL", "内部错误")

        # ------------------------------------------------------------ 实现
        def _read_body(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                raise ApiError(400, "BAD_REQUEST", "请求体为空或过大")
            if length <= 0 or length > 65536:
                raise ApiError(400, "BAD_REQUEST", "请求体为空或过大")
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise ApiError(400, "BAD_REQUEST", "请求体不是合法 JSON: %s" % exc)
            if not isinstance(body, dict):
                raise ApiError(400, "BAD_REQUEST", "请求体必须是 JSON 对象")
            return body

        def _summary(self):
            now = now_iso()
            statuses = {}
            for row in store.status_counts():
                statuses[row["status"]] = row["n"]
            kind_counts = store.kind_counts(now=now)
            kind_names = {kid: (k.get("display_name") or kid)
                          for kid, k in cfg["kinds"].items()}
            sources = []
            problems = []
            for sid, s in cfg["sources"].items():
                fr = store.freshness(cfg, sid, now=now)
                counts = store.source_counts(sid, now=now)
                row = {
                    "id": sid,
                    "display_name": s.get("display_name") or sid,
                    "kind": s["kind"],
                    "kind_display": kind_names.get(s["kind"], s["kind"]),
                    "connector": s.get("connector"),
                    "enabled": s.get("enabled", True),
                    "sync_mode": s["sync_mode"],
                    "poll_every_s": s.get("poll_every_s"),
                    "state": fr["state"],
                    "last_success_at": fr["last_success_at"],
                    "last_attempt_at": fr["last_attempt_at"],
                    "age_s": fr["age_s"],
                    "health_note": fr["health_note"],
                    "last_error": fr["last_error"],
                    "counts": counts,
                }
                sources.append(row)
                if s.get("enabled", True) and fr["state"] in ("stale", "error", "never_synced"):
                    if fr["state"] == "never_synced":
                        message = "尚未成功同步"
                    elif fr["state"] == "stale":
                        message = "最近一次同步失败"
                    else:
                        message = "同步失败"
                    message = fr.get("last_error") or fr.get("health_note") or message
                    problems.append({
                        "scope": "source:%s" % sid,
                        "source": sid,
                        "display_name": s.get("display_name") or sid,
                        "state": fr["state"],
                        "message": str(message)[:200],
                    })
            today = time.strftime("%Y-%m-%d")
            sent = failed = dedup = 0
            delivery_note = None
            audit_path = (ctx["delivery"] or {}).get("audit_log")
            if audit_path:
                for rec in _delivery_audit_tail(audit_path, 2000):
                    if not str(rec.get("ts") or "").startswith(today):
                        continue
                    if rec.get("action") != "notice.deliver":
                        continue
                    if rec.get("result") == "ok":
                        if rec.get("detail", {}).get("skipped"):
                            dedup += 1
                        else:
                            sent += 1
                    else:
                        failed += 1
            else:
                delivery_note = "投递审计未配置，无法统计今日发送"
            consumers = cfg["consumers"]
            token_count = ctx["tokens"].active_count() if ctx["tokens"] else 0
            return {
                "ok": True,
                "server_time": now,
                "items": {
                    "total": sum(statuses.values()),
                    "active": statuses.get("active", 0),
                    "status": {k: statuses.get(k, 0) for k in STATUSES},
                },
                "kind_counts": [
                    {"kind": r["kind"],
                     "display_name": kind_names.get(r["kind"], r["kind"]),
                     "active": r["active"], "total": r["total"]}
                    for r in kind_counts
                ],
                "sources": sources,
                "consumers": {"count": len(consumers),
                              "admin": sum(1 for c in consumers if c.get("admin"))},
                "deliveries_today": {"sent": sent, "failed": failed, "dedup": dedup,
                                     "note": delivery_note},
                "tokens": {"active": token_count},
                "problems": problems,
            }

        def _items(self, params):
            limit = self._int_param(params, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
            offset = self._int_param(params, "offset", 0, 0, 10 ** 9)
            kind_id = None
            if params.get("kind"):
                kind_id = resolve_kind_id(cfg, params["kind"])
            clauses, sql_params = [], []
            if kind_id:
                clauses.append("kind=?")
                sql_params.append(kind_id)
            if params.get("source"):
                if params["source"] not in cfg["sources"]:
                    raise ApiError(400, "BAD_SOURCE", "未知 source: %s" % params["source"])
                clauses.append("source=?")
                sql_params.append(params["source"])
            statuses = [x.strip() for x in str(params.get("status") or "active").split(",")
                        if x.strip()]
            if not statuses or any(x not in STATUSES for x in statuses):
                raise ApiError(400, "BAD_STATUS", "status 只允许 %s" % "/".join(STATUSES))
            clauses.append("status IN (%s)" % ",".join("?" * len(statuses)))
            sql_params.extend(statuses)
            q = params.get("q")
            if q:
                pat = "%" + str(q).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                clauses.append("(title LIKE ? ESCAPE '\\' OR summary LIKE ? ESCAPE '\\')")
                sql_params.extend([pat, pat])
            rows, total = store.admin_items(clauses, sql_params, limit=limit, offset=offset)
            now = now_iso()
            kind_counts = store.kind_counts(now=now)
            kind_names = {kid: (k.get("display_name") or kid)
                          for kid, k in cfg["kinds"].items()}
            source_names = source_display_names(cfg)
            items = []
            for row in rows:
                item = dict(row)
                item["source_display"] = source_names.get(item.get("source"), item.get("source"))
                items.append(item)
            return {
                "ok": True, "server_time": now,
                "items": items, "total": total,
                "limit": limit, "offset": offset,
                "kind_counts": [
                    {"kind": r["kind"], "display_name": kind_names.get(r["kind"], r["kind"]),
                     "active": r["active"], "total": r["total"]}
                    for r in kind_counts
                ],
            }

        def _timeline(self, params):
            limit = self._int_param(params, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
            offset = self._int_param(params, "offset", 0, 0, 10 ** 9)
            channel = params.get("channel") or "all"
            if channel not in ("all", "in", "out"):
                raise ApiError(400, "BAD_CHANNEL", "channel 只允许 all/in/out")
            out = {"ok": True, "limit": limit, "offset": offset, "channel": channel}
            if channel in ("all", "in"):
                rows, total = store.events_recent(limit=limit, offset=offset)
                source_names = source_display_names(cfg)
                for row in rows:
                    row["source_display"] = source_names.get(row.get("source"),
                                                             row.get("source"))
                out["in"] = {"rows": rows, "total": total}
            if channel in ("all", "out"):
                audit_path = (ctx["delivery"] or {}).get("audit_log")
                rows = []
                if audit_path:
                    for rec in _delivery_audit_tail(audit_path, 2000):
                        if rec.get("action") not in ("notice.deliver",):
                            continue
                        detail = rec.get("detail") or {}
                        rows.append({
                            "ts": rec.get("ts"),
                            "notice_id": detail.get("id"),
                            "notice_type": notice_type_label(detail.get("id")),
                            "status": detail.get("status"),
                            "channel": detail.get("channel"),
                            "result": rec.get("result"),
                            "reason": rec.get("reason"),
                        })
                total = len(rows)
                rows = list(reversed(rows))  # 新的在前
                rows = rows[offset:offset + limit]
                out["out"] = {"rows": rows, "total": total}
            return out

        def _consumers(self):
            issued = {}
            source_tokens = []
            source_names = source_display_names(cfg)
            if ctx["tokens"]:
                for row in ctx["tokens"].list():
                    if row["subject_type"] == "consumer":
                        issued.setdefault(row["subject_id"], []).append(row)
                    elif row["subject_type"] == "source":
                        item = {k: row[k] for k in ("id", "label", "scope", "token_prefix",
                                                    "created_at", "revoked_at",
                                                    "last_used_at", "subject_id")}
                        item["subject_type"] = "source"
                        item["subject_display"] = source_names.get(
                            row["subject_id"], row["subject_id"])
                        source_tokens.append(item)
            out = []
            for row in cfg["consumers"]:
                tokens_here = issued.get(row["name"], [])
                has_env = bool(row.get("token_env"))
                source = ("both" if has_env and tokens_here
                          else "issued" if tokens_here
                          else "env" if has_env else "none")
                out.append({
                    "name": row["name"],
                    "admin": bool(row.get("admin", False)),
                    "kinds": row.get("kinds") or [],
                    "sources": row.get("sources") or [],
                    "fields": row.get("fields") or [],
                    "allow_write": row.get("allow_write") or [],
                    "token_env": row.get("token_env"),
                    "token_source": source,
                    "issued_tokens": [
                        dict({k: t[k] for k in ("id", "label", "scope", "token_prefix",
                                                "created_at", "revoked_at",
                                                "last_used_at")},
                             subject_type="consumer", subject_id=row["name"],
                             subject_display=row["name"])
                        for t in tokens_here
                    ],
                })
            return {"ok": True, "consumers": out, "source_tokens": source_tokens}

        def _deliveries(self, params):
            limit = self._int_param(params, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
            status = params.get("status")
            rows = store.list_deliveries(limit=limit, status=status)
            return {"ok": True, "deliveries": rows, "limit": limit}

        def _facts(self, params):
            fact_ctx = ctx["fact"]
            if not fact_ctx.get("enabled"):
                return {"ok": True, "enabled": False, "facts": [], "count": 0}
            limit = self._int_param(params, "limit", 20, 1, 50)
            level = params.get("level")
            if level is not None and level not in ("P0", "P1"):
                raise ApiError(400, "BAD_LEVEL", "level 只允许 P0/P1")
            since = params.get("since")
            if since:
                from fact import normalize_since
                try:
                    since = normalize_since(since)
                except (ValueError, TypeError):
                    raise ApiError(400, "BAD_SINCE", "since 必须为带时区的 ISO8601 时间")
            rows, truncated = fact_ctx["ledger"].query(
                source=params.get("source"), level=level, since=since, limit=limit)
            facts = [{
                "id": r["id"], "source": r["source"], "type": r["type"],
                "key": r["key"], "occurred_at": r["occurred_at"], "ts": r["ts"],
                "payload": json.loads(r["payload_json"]),
            } for r in rows]
            return {"ok": True, "enabled": True, "facts": facts,
                    "count": len(facts), "truncated": truncated}

        def _handle_token_issue(self):
            body = self._read_body()
            if ctx["tokens"] is None:
                raise ApiError(503, "TOKENS_UNAVAILABLE", "令牌库未启用")
            subject_type = body.get("subject_type")
            subject_id = body.get("subject_id")
            label = body.get("label") or ""
            # scope（2026-12-20 写控制收进 IH）：read（默认）= 只读取数；write = 额外可调
            # 受控写路由（仍受消费方 allow_write 收窄）。合法性由 TokenStore.issue 把关。
            scope = body.get("scope") or "read"
            if subject_type == "consumer":
                if not any(c["name"] == subject_id for c in cfg["consumers"]):
                    raise ApiError(400, "BAD_SUBJECT", "未知消费方: %s" % subject_id)
            elif subject_type == "source":
                if subject_id not in cfg["sources"]:
                    raise ApiError(400, "BAD_SUBJECT", "未知信息源: %s" % subject_id)
            else:
                raise ApiError(400, "BAD_SUBJECT", "subject_type 只允许 consumer/source")
            try:
                token_id, plaintext = ctx["tokens"].issue(subject_type, subject_id, label,
                                                          scope=scope)
            except tokens_mod.TokenError as exc:
                raise ApiError(400, "BAD_REQUEST", str(exc))
            tokens_mod.write_audit(
                ctx["audit_path"], "token.issue",
                {"id": token_id, "subject_type": subject_type, "subject_id": subject_id,
                 "label": str(label)[:100], "scope": scope})
            return self._send(200, {
                "ok": True,
                "token": {
                    "id": token_id, "token": plaintext,
                    "prefix": plaintext[:10],
                    "subject_type": subject_type, "subject_id": subject_id,
                    "scope": scope,
                    "created_at": now_iso(),
                    "note": "明文只显示这一次，请立即保存",
                },
            })

        def _handle_token_revoke(self, token_id):
            if ctx["tokens"] is None:
                raise ApiError(503, "TOKENS_UNAVAILABLE", "令牌库未启用")
            try:
                token_id_int = int(token_id)
            except (TypeError, ValueError):
                raise ApiError(400, "BAD_REQUEST", "令牌 id 必须是整数")
            row = None
            if ctx["tokens"] is not None:
                for t in ctx["tokens"].list():
                    if t["id"] == token_id_int:
                        row = t
                        break
            if row is None:
                raise ApiError(404, "NOT_FOUND", "令牌不存在: %s" % token_id)
            revoked = ctx["tokens"].revoke(token_id_int)
            tokens_mod.write_audit(
                ctx["audit_path"], "token.revoke",
                {"id": token_id_int, "subject_type": row["subject_type"],
                 "subject_id": row["subject_id"], "already": not revoked},
                ok=True)
            return self._send(200, {"ok": True, "revoked": bool(revoked) or None,
                                    "note": None if revoked else "该令牌已是吊销状态"})

        def _handle_token_update(self, token_id):
            """改令牌（label / scope，2026-12-21 界面修改需求）：明文不变，scope 即时生效。

            - body 只认 label / scope；带其他键（如 subject_id）直接 400——换绑语义上
              等于把令牌交给另一个主体，必须吊销重签，不支持原地改。
            - 审计记录 changes 的 from/to（提权可视）；不含任何明文（本来就没有）。"""
            if ctx["tokens"] is None:
                raise ApiError(503, "TOKENS_UNAVAILABLE", "令牌库未启用")
            try:
                token_id_int = int(token_id)
            except (TypeError, ValueError):
                raise ApiError(400, "BAD_REQUEST", "令牌 id 必须是整数")
            body = self._read_body()
            unknown = set(body.keys()) - {"label", "scope"}
            if unknown:
                raise ApiError(400, "BAD_REQUEST",
                               "令牌只允许改 label/scope；%s 不可改（换绑请吊销后重签）"
                               % "/".join(sorted(unknown)))
            label = body.get("label")
            scope = body.get("scope")
            if label is None and scope is None:
                raise ApiError(400, "BAD_REQUEST", "label 与 scope 至少提供一个")
            try:
                row, changes = ctx["tokens"].update(token_id_int, label=label, scope=scope)
            except tokens_mod.TokenError as exc:
                raise ApiError(400, "BAD_REQUEST", str(exc))
            if row is None:
                raise ApiError(404, "NOT_FOUND", "令牌不存在或已吊销: %s" % token_id_int)
            tokens_mod.write_audit(
                ctx["audit_path"], "token.update",
                {"id": token_id_int, "subject_type": row["subject_type"],
                 "subject_id": row["subject_id"], "changes": changes},
                ok=True)
            return self._send(200, {
                "ok": True, "token": {k: row[k] for k in
                                      ("id", "label", "subject_type", "subject_id",
                                       "scope", "token_prefix", "created_at",
                                       "revoked_at", "last_used_at")},
                "changes": changes,
                "note": "已保存；scope 变更即时生效" if changes else "无变化",
            })

        def _handle_source_update(self, source_id):
            """改信息源显示名称/别名（2026-12-21）：写入配置文件并立即在内存生效。

            - 只认 display_name；空串 = 清空别名（引用处回退内部 ID）。
            - 先写原配置文件（原子替换，保留权限），配置白名单校验通过后才替换并改内存；
              写入失败不改内存，避免「页面显示已改、重启后消失」。
            - 审计记录 from/to；失败也记（do_PATCH 兜底）。"""
            if source_id not in cfg["sources"]:
                raise ApiError(404, "NOT_FOUND", "未知信息源: %s" % source_id)
            body = self._read_body()
            unknown = set(body.keys()) - {"display_name"}
            if unknown:
                raise ApiError(400, "BAD_REQUEST", "信息源只允许改 display_name")
            if "display_name" not in body:
                raise ApiError(400, "BAD_REQUEST", "display_name 必填（空串=清空别名）")
            raw_name = body.get("display_name")
            if not isinstance(raw_name, str):
                raise ApiError(400, "BAD_REQUEST", "display_name 必须是字符串")
            new_name = raw_name.strip()
            if (len(new_name) > MAX_SOURCE_DISPLAY_NAME_LEN
                    or any(ord(ch) < 32 for ch in new_name)):
                raise ApiError(400, "BAD_REQUEST",
                               "display_name 必须是 0..%d 字符的单行文本"
                               % MAX_SOURCE_DISPLAY_NAME_LEN)
            old_display = source_display_name(cfg, source_id)
            with ctx["config_lock"]:
                path = ctx.get("config_path")
                if not path:
                    raise ApiError(503, "CONFIG_PATH_UNKNOWN",
                                   "未记录配置文件路径，无法保存显示名称")
                try:
                    raw = json.loads(Path(path).read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise ApiError(500, "CONFIG_READ_FAILED", "读取配置文件失败: %s" % exc)
                raw_src = (raw.get("sources") or {}).get(source_id) if isinstance(raw, dict) else None
                if not isinstance(raw_src, dict):
                    raise ApiError(404, "NOT_FOUND", "配置文件里找不到信息源: %s" % source_id)
                if new_name:
                    raw_src["display_name"] = new_name
                else:
                    raw_src.pop("display_name", None)
                try:
                    validate_config(raw, str(Path(path).parent))
                except ConfigError as exc:
                    raise ApiError(400, "BAD_CONFIG", "保存后配置校验失败: %s" % exc)
                _atomic_write_json(path, raw)
                src = cfg["sources"][source_id]
                if new_name:
                    src["display_name"] = new_name
                else:
                    src.pop("display_name", None)
                new_display = source_display_name(cfg, source_id)
            changes = {}
            if new_display != old_display:
                changes["display_name"] = {"from": old_display, "to": new_display}
            tokens_mod.write_audit(
                ctx["audit_path"], "source.display_name.update",
                {"source": source_id, "changes": changes}, ok=True)
            return self._send(200, {
                "ok": True,
                "source": {"id": source_id, "display_name": new_display,
                           "custom": bool(cfg["sources"][source_id].get("display_name"))},
                "changes": changes,
                "note": "已保存并立即生效" if changes else "无变化",
            })

    return AdminHandler


def start_admin_server(ctx):
    """起管理监听（127.0.0.1:server.admin_port）；配置缺 admin_port = 管理接口关闭。

    返回 (httpd, thread) 或 None；由 run_server 在主监听旁以守护线程运行。"""
    import threading
    port = (ctx["cfg"].get("server") or {}).get("admin_port")
    if not port:
        return None
    httpd = ThreadingHTTPServer((ADMIN_BIND, int(port)), make_admin_handler(ctx))
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, name="info-hub-admin", daemon=True)
    thread.start()
    sys.stderr.write("[info-hub] admin listening on http://%s:%s (loopback only)\n"
                     % (ADMIN_BIND, port))
    return httpd, thread


# CLI 直跑支持（离线验证用）：python3 admin.py --config ... --check
def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="InfoHub 管理接口（只读）自检")
    parser.add_argument("--config", required=True)
    args = parser.parse_args(argv)
    from info_hub import InfoStore, load_config
    cfg = load_config(args.config)
    store = InfoStore(cfg["db_path"])
    ctx = build_admin_ctx(cfg, store)
    print(json.dumps({"ok": True, "endpoints": list(ADMIN_READ_PATHS),
                      "bind": ADMIN_BIND,
                      "admin_port": (cfg.get("server") or {}).get("admin_port")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
