#!/usr/bin/env python3
"""HIS 信息中心（InfoHub）——零依赖标准库实现（正式生产，HA 纳管）。

范围（严格按 `docs/design/history/HIS信息中心统一接入与多消费方案-2026-12-17.md` 评审修订版 v2）：
- **正式生产**：统一查询 + 受控投递；SQLite 是局部物化/查询索引（恢复点由 HA datasync 管理）；
- 只读列表契约，有上限 + `truncated` 标记，不做游标分页/模式 C；变更门铃走
  `GET /api/info/events`（SSE，帧只当闹钟，内容一律回拉快照；2026-12-19 新增）；
- 同步语义三选一：`snapshot` / `delta`（首期不实现，配置拒绝）/ `rolling_window`；
- 配置白名单校验 + 版本 + 失败保留上一有效；不执行任意脚本/表达式/SQL/模板；
- 权限按消费方凭据 + source/kind/字段白名单；非管理方不看地址/凭据引用/原始错误；
- 通知只生成影子投递意图（`delivery_intents.status='shadow'`），无任何网络发送；
- fact 事件接入（2026-12-18 签认单冻结契约）：外部推入的写路径，独立路由/令牌/账本，
  不触发任何通知（`fact.py` 实现，本文件只做配置白名单校验）。
"""

from __future__ import annotations

import email.utils
import hashlib
import html
import json
import os
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

HUB_VERSION = "1.6.3"   # 1.6.3：投递去重指纹带投递日（相对 TTL 卡跨天可重推续期）
                        # 1.6.2：流水「发出」带通知类别（notice_type，按 id 前缀推断）
                        # 1.6.0：待办写回内化到写闸门（todo_done 执行器，10101 下线）；1.5.1：令牌修改（PATCH label/scope）
                        # 1.5.0：受控写闸门（写令牌 scope=write + 消费方 allow_write + 透传执行器，需求单 15 修订 v2）
                        # 1.4.0：管理接口（127.0.0.1 独立监听 + 只读端点）+ 页面签发令牌（重构阶段 1）
# 门铃事件默认保留 30 天：events 表只服务续传（没有别的读者），空气 15s 一变时约 17 万行/月
DEFAULT_EVENTS_RETENTION_DAYS = 30

CST = timezone(timedelta(hours=8))

CONNECTORS = (
    "http_json", "rss_atom", "his_air_view", "his_schedule_view", "his_weather_view",
    "feishu_bitable", "feishu_docx_culture", "feishu_docx_games",
)
FEISHU_CONNECTORS = ("feishu_bitable", "feishu_docx_culture", "feishu_docx_games")
MAPPING_CONNECTORS = ("http_json", "feishu_bitable", "feishu_docx_culture", "feishu_docx_games")
SYNC_MODES = ("snapshot", "delta", "rolling_window")
STATUSES = ("active", "expired", "cancelled", "tombstone")
CORE_ITEM_FIELDS = (
    "source", "kind", "id", "title", "summary", "status",
    "start_at", "end_at", "published_at", "updated_at", "observed_at",
    "expires_at", "tags", "attributes", "url",
)
SORTABLE_FIELDS = (
    "id", "source", "kind", "title", "start_at", "end_at",
    "published_at", "updated_at", "observed_at", "expires_at",
)
WINDOW_RE = re.compile(r"^(upcoming|recent)_([1-9][0-9]?)d$")
ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_.]+)\}")
ALLOWED_TOP_KEYS = {
    "config_version", "timezone", "db_path", "server", "kinds",
    "sources", "presets", "consumers", "description", "delivery", "fact",
    "admin_sync", "write",
}
# 受控投递闸门（单发送者切流）：默认不存在=关闭；开启时由 endpoint 走唯一出口。
ALLOWED_DELIVERY_KEYS = {
    "enabled", "token_env", "token_file", "notice_config",
    "allowed_notice_ids", "audit_log", "description", "source",
}
# fact 事件接入（签认单冻结契约）：独立路由/令牌/账本，不触发通知。
ALLOWED_FACT_KEYS = {
    "enabled", "sources", "rate_limit_per_min", "audit_log", "retain_days", "description",
}
ALLOWED_FACT_SOURCE_KEYS = {"token_env", "types", "href_prefixes", "description"}
# 管理同步（评审 P0-4）：归属组件接收「受限来源」的手动同步请求；默认关闭，
# 独立令牌（不复用查询 / fact / 投递凭据），与后台调度共享「抓取→提交」串行锁。
ALLOWED_ADMIN_SYNC_KEYS = {
    "enabled", "token_env", "allowed_sources", "audit_log", "description",
}
# 受控写闸门（2026-12-20 写控制收进 IH，需求单 15 修订）：IH 验令牌 + 消费方 allow_write
# 双重授权 + 审计，放行后交执行器。两种执行器：
#   - 内化（executor="todo_done"）：IH 进程内直接写 DS（2026-12-21 起，10101 已下线）——
#     DS 写令牌走 IH 进程受管 env（ds_token_env），control_file 触发订阅器 pull；
#   - HTTP 透传（无 executor 字段，旧形态）：body 原样转 backend_url，后端令牌走
#     backend_token_env。保留兼容其它潜在路由，待办写回已切内化。
# 路由名 = URL 里的动作名，段内小写字母数字下划线。
ALLOWED_WRITE_KEYS = {"enabled", "routes", "audit_log", "description"}
ALLOWED_WRITE_ROUTE_KEYS = {
    "executor", "ds_base_url", "ds_token_env", "control_file",
    "database_id", "device_id", "max_pull_pages",
    "backend_url", "backend_token_env", "max_body_bytes", "timeout_s", "description",
}
WRITE_ROUTE_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(/[a-z][a-z0-9_]*)?$")
ALLOWED_SERVER_KEYS = {"bind", "port", "events_retention_days",
                       "admin_port", "admin_audit_log"}
ALLOWED_KIND_KEYS = {
    "display_name", "required", "fields", "time", "aliases",
    "default_query", "voice_template", "card_fields", "shadow_rule",
}
ALLOWED_FIELD_SPEC_KEYS = {"label", "type", "unit"}
ALLOWED_KIND_TIME_KEYS = {"mode", "field", "alternate_fields", "start_field", "end_field"}
ALLOWED_KIND_QUERY_KEYS = {"window", "sort", "order", "limit", "status", "time_field"}
ALLOWED_SHADOW_KEYS = {"trigger", "level", "ttl_seconds", "body_template"}
ALLOWED_SOURCE_KEYS = {
    "display_name", "kind", "connector", "sync_mode", "enabled", "path", "url", "scope",
    "mapping", "identity", "poll_every_s", "retention_days", "timeout_s",
    "shadow_notice", "token_env", "projection", "wake",
    "app_token", "table_id", "doc_token", "app_id_env", "app_secret_env", "api_base",
}
# 信息源显示名称/别名（2026-12-21 界面可编辑）：引用处显示它，内部 ID 仍做键
MAX_SOURCE_DISPLAY_NAME_LEN = 40
# 变更订阅（source.wake）：上游 SSE 只当闹钟，触发立刻拉快照；轮询仍是兜底。
ALLOWED_WAKE_KEYS = {"url", "token_env"}
ALLOWED_MAPPING_KEYS = {
    "items_path", "id", "title", "summary", "updated_at", "status",
    "start_at", "end_at", "published_at", "expires_at", "tags", "url",
    "attributes", "pagination",
}
ALLOWED_FIELD_SPEC_MAP_KEYS = {"path", "type", "format", "default", "map", "fallback", "epoch_unit"}
ALLOWED_PAGINATION_KEYS = {
    "type", "page_param", "size_param", "start_page", "page_size",
    "max_pages", "has_more_path", "total_pages_path",
}
ALLOWED_PRESET_KEYS = {"kind", "source", "window", "time_field", "sort", "order", "limit", "status"}
ALLOWED_CONSUMER_KEYS = {"name", "token_env", "admin", "kinds", "sources", "fields", "allow_write"}

FIELD_TYPES = ("string", "number", "bool", "datetime", "money")
SHADOW_TRIGGERS = ("new_item",)


class ConfigError(ValueError):
    pass


class IngestError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


# ---------------------------------------------------------------- 时间 -----

def now_dt():
    return datetime.now(CST)


def now_iso():
    return now_dt().isoformat(timespec="seconds")


def parse_tz(value):
    if value in (None, "", "CST", "+08:00"):
        return CST
    if value == "UTC":
        return timezone.utc
    m = re.match(r"^([+-])(\d{2}):(\d{2})$", str(value))
    if not m:
        raise ConfigError("timezone 只支持 UTC 或 ±HH:MM（如 +08:00）")
    sign = 1 if m.group(1) == "+" else -1
    return timezone(sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3))))


def parse_dt(value, fmt=None, tz=CST):
    """把源值归一成带时区的 ISO8601（统一转到家用时区 tz，便于 SQL 字符串比较）。"""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # epoch seconds
        dt = datetime.fromtimestamp(float(value), tz)
        return dt.astimezone(tz).isoformat(timespec="seconds")
    text = str(value).strip()
    if not text:
        return None
    try:
        if fmt:
            dt = datetime.strptime(text, fmt)
        else:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if isinstance(dt, date) and not isinstance(dt, datetime):
                dt = datetime.combine(dt, time.min)
    except ValueError as exc:
        raise IngestError("BAD_TIME", "时间格式无法解析: %r (%s)" % (value, exc))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(tz).isoformat(timespec="seconds")


def _dt_from_iso(value):
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CST)
    return dt


# ---------------------------------------------------------------- 配置 -----

def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as exc:
        raise ConfigError("读取配置失败 %s: %s" % (path, exc))


def _resolve(base, p):
    if not isinstance(p, str) or not p:
        return p
    pp = Path(p)
    return str(pp if pp.is_absolute() else (Path(base) / pp))


def _check_keys(obj, allowed, where, errors):
    if not isinstance(obj, dict):
        errors.append("%s 必须是对象" % where)
        return False
    extra = sorted(set(obj) - set(allowed))
    if extra:
        errors.append("%s 含未在配置白名单中的键: %s" % (where, extra))
        return False
    return True


def _validate_path_fields(kind_id, kind, errors):
    allowed_paths = set(CORE_ITEM_FIELDS) | {"attributes.%s" % k for k in (kind.get("fields") or {})}
    for key in ("voice_template",):
        tpl = kind.get(key)
        if tpl is None:
            continue
        if not isinstance(tpl, str):
            errors.append("kind %s.%s 必须是字符串" % (kind_id, key))
            continue
        for ph in PLACEHOLDER_RE.findall(tpl):
            if ph not in allowed_paths and ph not in ("attributes",):
                errors.append("kind %s.%s 引用了未知占位符 {%s}" % (kind_id, key, ph))
    for key in ("card_fields",):
        vals = kind.get(key)
        if vals is None:
            continue
        if not isinstance(vals, list) or not all(isinstance(x, str) for x in vals):
            errors.append("kind %s.%s 必须是字符串列表" % (kind_id, key))
            continue
        for v in vals:
            if v not in allowed_paths:
                errors.append("kind %s.%s 引用了未知字段 %s" % (kind_id, key, v))


def _validate_field_spec(spec, where, errors):
    if isinstance(spec, str):
        if not spec:
            errors.append("%s 字段路径不能为空" % where)
        return
    if not isinstance(spec, dict):
        errors.append("%s 必须是字符串路径或对象" % where)
        return
    if not _check_keys(spec, ALLOWED_FIELD_SPEC_MAP_KEYS, where, errors):
        return
    if not isinstance(spec.get("path"), str) or not spec.get("path"):
        if "default" not in spec:
            errors.append("%s 缺少 path（或 default）" % where)
    typ = spec.get("type", "string")
    if typ not in FIELD_TYPES:
        errors.append("%s.type 只能是 %s" % (where, "/".join(FIELD_TYPES)))
    if "format" in spec and not isinstance(spec["format"], str):
        errors.append("%s.format 必须是字符串" % where)
    if "map" in spec:
        mp = spec["map"]
        if not isinstance(mp, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in mp.items()):
            errors.append("%s.map 必须是字符串到字符串的对象" % where)
    if "fallback" in spec and not isinstance(spec["fallback"], str):
        errors.append("%s.fallback 必须是字符串" % where)
    if "epoch_unit" in spec and spec["epoch_unit"] not in ("s", "ms"):
        errors.append("%s.epoch_unit 只能是 s/ms" % where)


def validate_config(raw, base_dir):
    """返回规范化配置；任何白名单/能力/引用错误都抛 ConfigError（不做宽松放行）。"""
    errors = []
    if not isinstance(raw, dict):
        raise ConfigError("配置顶层必须是 JSON 对象")
    _check_keys(raw, ALLOWED_TOP_KEYS, "配置顶层", errors)
    if raw.get("config_version") != 1:
        errors.append("config_version 必须为 1")
    tz = parse_tz(raw.get("timezone", "+08:00"))
    if not isinstance(raw.get("db_path"), str) or not raw.get("db_path"):
        errors.append("缺少 db_path")
    server = raw.get("server") or {}
    if _check_keys(server, ALLOWED_SERVER_KEYS, "server", errors):
        if not isinstance(server.get("bind", "127.0.0.1"), str):
            errors.append("server.bind 必须是字符串")
        port = server.get("port", 10098)
        if not isinstance(port, int) or not (1 <= port <= 65535):
            errors.append("server.port 必须在 1..65535")
        # 门铃事件保留期（天）：events 只服务续传，过期即删；0 = 不清理
        retain = server.get("events_retention_days", DEFAULT_EVENTS_RETENTION_DAYS)
        if not isinstance(retain, int) or isinstance(retain, bool) or retain < 0:
            errors.append("server.events_retention_days 必须是非负整数")
        # 管理接口（重构阶段 1）：独立端口（需重启生效）+ 管理审计路径；
        # 监听地址写死 127.0.0.1（admin.ADMIN_BIND），配置里只有端口
        if "admin_port" in server:
            admin_port = server.get("admin_port")
            if not isinstance(admin_port, int) or isinstance(admin_port, bool) \
                    or not (1 <= admin_port <= 65535):
                errors.append("server.admin_port 必须在 1..65535")
        if server.get("admin_audit_log") is not None and not isinstance(
                server.get("admin_audit_log"), str):
            errors.append("server.admin_audit_log 必须是字符串")

    kinds = raw.get("kinds")
    if not isinstance(kinds, dict) or not kinds:
        errors.append("kinds 必须是非空对象")
        kinds = {}
    for kid, k in kinds.items():
        where = "kind %s" % kid
        if not ID_RE.match(str(kid)):
            errors.append("%s id 不合法" % where)
        if not _check_keys(k, ALLOWED_KIND_KEYS, where, errors):
            continue
        if not isinstance(k.get("display_name"), str) or not k.get("display_name"):
            errors.append("%s 缺少 display_name" % where)
        fields = k.get("fields") or {}
        if not isinstance(fields, dict):
            errors.append("%s.fields 必须是对象" % where)
            fields = {}
        for fk, fv in fields.items():
            if not _check_keys(fv, ALLOWED_FIELD_SPEC_KEYS, "%s.fields.%s" % (where, fk), errors):
                continue
            if fv.get("type", "string") not in FIELD_TYPES:
                errors.append("%s.fields.%s.type 不支持" % (where, fk))
        req = k.get("required")
        if req is not None and (not isinstance(req, list) or not all(isinstance(x, str) for x in req)):
            errors.append("%s.required 必须是字符串列表" % where)
        t = k.get("time") or {}
        if not isinstance(t, dict):
            errors.append("%s.time 必须是对象" % where)
        else:
            if t.get("mode") not in ("overlap", "point"):
                errors.append("%s.time.mode 必须是 overlap/point" % where)
            if t.get("mode") == "overlap":
                if not isinstance(t.get("start_field"), str) or not isinstance(t.get("end_field"), str):
                    errors.append("%s.time overlap 需要 start_field/end_field" % where)
            elif t.get("mode") == "point":
                if not isinstance(t.get("field"), str):
                    errors.append("%s.time point 需要 field" % where)
            extra_t = sorted(set(t) - ALLOWED_KIND_TIME_KEYS)
            if extra_t:
                errors.append("%s.time 含未在白名单中的键: %s" % (where, extra_t))
        if k.get("aliases") is not None and (
            not isinstance(k["aliases"], list) or not all(isinstance(x, str) for x in k["aliases"])
        ):
            errors.append("%s.aliases 必须是字符串列表" % where)
        dq = k.get("default_query")
        if dq is not None:
            if _check_keys(dq, ALLOWED_KIND_QUERY_KEYS, where + ".default_query", errors):
                _validate_query_core(dq, where + ".default_query", errors, kind_cfg=k)
        _validate_path_fields(kid, k, errors)
        sr = k.get("shadow_rule")
        if sr is not None:
            if _check_keys(sr, ALLOWED_SHADOW_KEYS, where + ".shadow_rule", errors):
                if sr.get("trigger") not in SHADOW_TRIGGERS:
                    errors.append("%s.shadow_rule.trigger 只允许 %s" % (where, SHADOW_TRIGGERS))
                if sr.get("level", "info") not in ("info", "yellow", "red"):
                    errors.append("%s.shadow_rule.level 只能是 info/yellow/red" % where)
                if not isinstance(sr.get("ttl_seconds", 604800), int) or sr.get("ttl_seconds", 0) < 0:
                    errors.append("%s.shadow_rule.ttl_seconds 必须是非负整数" % where)

    sources = raw.get("sources")
    if not isinstance(sources, dict) or not sources:
        errors.append("sources 必须是非空对象")
        sources = {}
    for sid, s in sources.items():
        where = "source %s" % sid
        if not ID_RE.match(str(sid)):
            errors.append("%s id 不合法" % where)
        if not _check_keys(s, ALLOWED_SOURCE_KEYS, where, errors):
            continue
        if "display_name" in s:
            dn = s.get("display_name")
            if (not isinstance(dn, str) or not dn.strip()
                    or len(dn.strip()) > MAX_SOURCE_DISPLAY_NAME_LEN
                    or any(ord(ch) < 32 for ch in dn)):
                errors.append("%s.display_name 必须是 1..%d 字符的单行文本"
                              % (where, MAX_SOURCE_DISPLAY_NAME_LEN))
        k = s.get("kind")
        if k not in kinds:
            errors.append("%s.kind 未注册: %s" % (where, k))
        conn = s.get("connector")
        if conn not in CONNECTORS:
            errors.append("%s.connector 只允许 %s" % (where, CONNECTORS))
        mode = s.get("sync_mode")
        if mode not in SYNC_MODES:
            errors.append("%s.sync_mode 只允许 %s" % (where, SYNC_MODES))
        if mode == "delta":
            errors.append("%s.sync_mode=delta 首期未实现，配置拒绝（不可用契约占位）" % where)
        if conn == "rss_atom":
            if mode != "rolling_window":
                errors.append("%s rss_atom 只支持 rolling_window" % where)
            if s.get("identity") not in (None, "feed_id_then_stable_link"):
                errors.append("%s.identity 只支持 feed_id_then_stable_link" % where)
        if conn == "http_json" and mode != "snapshot":
            errors.append("%s http_json 首期只支持 snapshot" % where)
        if conn in FEISHU_CONNECTORS and mode != "snapshot":
            errors.append("%s %s 只支持 snapshot" % (where, conn))
        if conn in ("his_air_view", "his_schedule_view", "his_weather_view"):
            if mode != "snapshot":
                errors.append("%s %s 只支持 snapshot" % (where, conn))
            if not isinstance(s.get("url"), str) or not s.get("url"):
                errors.append("%s %s 需要 url" % (where, conn))
            if s.get("path"):
                errors.append("%s %s 不支持 path，只支持 url" % (where, conn))
            if "token_env" in s and (not isinstance(s.get("token_env"), str) or not s.get("token_env")):
                errors.append("%s.token_env 必须是非空环境变量名" % where)
            if "projection" in s and not isinstance(s.get("projection"), bool):
                errors.append("%s.projection 必须是布尔值" % where)
        if conn in FEISHU_CONNECTORS:
            if s.get("path") or s.get("url"):
                errors.append("%s %s 使用飞书资源 ID，不支持 path/url" % (where, conn))
            for env_key in ("app_id_env", "app_secret_env"):
                if env_key in s and (not isinstance(s.get(env_key), str) or not s.get(env_key)):
                    errors.append("%s.%s 必须是非空环境变量名" % (where, env_key))
            if "api_base" in s and (not isinstance(s.get("api_base"), str) or not s.get("api_base")):
                errors.append("%s.api_base 必须是非空字符串" % where)
            if conn == "feishu_bitable":
                for req_key in ("app_token", "table_id"):
                    if not isinstance(s.get(req_key), str) or not s.get(req_key):
                        errors.append("%s %s 需要 %s" % (where, conn, req_key))
            else:
                if not isinstance(s.get("doc_token"), str) or not s.get("doc_token"):
                    errors.append("%s %s 需要 doc_token" % (where, conn))
        else:
            if not isinstance(s.get("path"), str) and not isinstance(s.get("url"), str):
                errors.append("%s 需要 path 或 url 之一" % where)
            if s.get("path") and s.get("url"):
                errors.append("%s path 与 url 只能给一个" % where)
        if s.get("wake") is not None:
            w = s["wake"]
            if _check_keys(w, ALLOWED_WAKE_KEYS, where + ".wake", errors):
                if not isinstance(w.get("url"), str) or not w["url"].startswith(("http://", "https://")):
                    errors.append("%s.wake.url 必须是 http(s) 地址" % where)
                if "token_env" in w and (not isinstance(w.get("token_env"), str) or not w["token_env"]):
                    errors.append("%s.wake.token_env 必须是非空环境变量名" % where)
        if mode == "snapshot" and (not isinstance(s.get("scope"), str) or not s.get("scope")):
            errors.append("%s snapshot 必须声明 scope" % where)
        if not isinstance(s.get("enabled", True), bool):
            errors.append("%s.enabled 必须是布尔值" % where)
        if not isinstance(s.get("shadow_notice", False), bool):
            errors.append("%s.shadow_notice 必须是布尔值" % where)
        if "poll_every_s" in s and (
            not isinstance(s.get("poll_every_s"), int) or isinstance(s.get("poll_every_s"), bool)
            or not (10 <= s["poll_every_s"] <= 604800)
        ):
            errors.append("%s.poll_every_s 必须是 10..604800 的整数" % where)
        if conn in MAPPING_CONNECTORS:
            mp = s.get("mapping")
            if not _check_keys(mp, ALLOWED_MAPPING_KEYS, where + ".mapping", errors):
                continue
            if conn == "http_json" and not isinstance(mp.get("items_path"), str):
                errors.append("%s.mapping.items_path 必须是字符串" % where)
            if conn != "http_json" and mp.get("items_path") is not None:
                errors.append("%s %s 不需要 mapping.items_path" % (where, conn))
            for req_key in ("id", "title", "summary", "updated_at"):
                if req_key not in mp:
                    errors.append("%s.mapping 缺少必填映射 %s" % (where, req_key))
            for key in ("id", "title", "summary", "updated_at", "status", "start_at",
                        "end_at", "published_at", "expires_at", "tags", "url"):
                if key in mp:
                    _validate_field_spec(mp[key], "%s.mapping.%s" % (where, key), errors)
            attrs = mp.get("attributes") or {}
            if not isinstance(attrs, dict):
                errors.append("%s.mapping.attributes 必须是对象" % where)
            else:
                for ak, av in attrs.items():
                    _validate_field_spec(av, "%s.mapping.attributes.%s" % (where, ak), errors)
            pag = mp.get("pagination")
            if pag is not None:
                if not _check_keys(pag, ALLOWED_PAGINATION_KEYS, where + ".mapping.pagination", errors):
                    pass
                else:
                    ptype = pag.get("type")
                    if ptype not in ("none", "page"):
                        errors.append("%s.mapping.pagination.type 只允许 none/page" % where)
                    if ptype == "page":
                        if conn != "http_json":
                            errors.append("%s 只有 http_json 支持 mapping.pagination=page" % where)
                        if not isinstance(pag.get("page_param"), str) or not pag.get("page_param"):
                            errors.append("%s.mapping.pagination.page 需要 page_param" % where)
                        if not isinstance(pag.get("page_size"), int) or not (1 <= pag["page_size"] <= 1000):
                            errors.append("%s.mapping.pagination.page_size 必须 1..1000" % where)
                        if not isinstance(pag.get("max_pages", 20), int) or not (1 <= pag.get("max_pages", 20) <= 100):
                            errors.append("%s.mapping.pagination.max_pages 必须 1..100" % where)
                        if not s.get("url"):
                            errors.append("%s.mapping.pagination=page 需要 url（file 不支持分页）" % where)
                        if not (pag.get("has_more_path") or pag.get("total_pages_path")):
                            errors.append("%s.mapping.pagination=page 需声明 has_more_path 或 total_pages_path 以确认完整" % where)
        if mode == "snapshot" and conn in MAPPING_CONNECTORS:
            kt = (kinds.get(k) or {}).get("time") or {}
            if kt.get("mode") == "overlap":
                mp = s.get("mapping") or {}
                if "start_at" not in mp or "end_at" not in mp:
                    errors.append("%s 的 kind 是 overlap 时间型，mapping 需要 start_at/end_at" % where)

    presets = raw.get("presets") or {}
    if not isinstance(presets, dict):
        errors.append("presets 必须是对象")
        presets = {}
    for pname, p in presets.items():
        where = "preset %s" % pname
        if not ID_RE.match(str(pname)):
            errors.append("%s 名称不合法" % where)
        if not _check_keys(p, ALLOWED_PRESET_KEYS, where, errors):
            continue
        _validate_query_core(p, where, errors, kind_cfg=kinds.get(p.get("kind")), kinds=kinds)
        if p.get("kind") not in kinds:
            errors.append("%s.kind 未注册: %s" % (where, p.get("kind")))

    # write：受控写闸门（2026-12-20 写控制收进 IH；IH 只做门，执行器另配后端）
    # 校验先于 consumers，消费方 allow_write 要交叉引用这里登记的路由名
    write_block = raw.get("write")
    write_routes = set()
    if write_block is not None:
        if not isinstance(write_block, dict):
            errors.append("write 必须是对象")
        elif _check_keys(write_block, ALLOWED_WRITE_KEYS, "write", errors):
            if not isinstance(write_block.get("enabled", False), bool):
                errors.append("write.enabled 必须是布尔值")
            if write_block.get("audit_log") is not None and not isinstance(
                    write_block.get("audit_log"), str):
                errors.append("write.audit_log 必须是字符串")
            wroutes = write_block.get("routes") or {}
            if not isinstance(wroutes, dict):
                errors.append("write.routes 必须是对象")
            else:
                for rid, r in wroutes.items():
                    rwhere = "write.routes.%s" % rid
                    if not WRITE_ROUTE_ID_RE.match(str(rid)):
                        errors.append("%s 路由名不合法（小写段 [a-z0-9_]，可用 / 分段）" % rwhere)
                        continue
                    if not isinstance(r, dict) or not _check_keys(
                            r, ALLOWED_WRITE_ROUTE_KEYS, rwhere, errors):
                        continue
                    executor = r.get("executor")
                    if executor is not None and executor != "todo_done":
                        errors.append("%s.executor 只支持 todo_done（或省略=HTTP 透传旧形态）" % rwhere)
                    if executor == "todo_done":
                        # 内化执行器（2026-12-21）：IH 进程内直接写 DS。
                        ds_url = r.get("ds_base_url")
                        if not isinstance(ds_url, str) or not ds_url.startswith(("http://", "https://")):
                            errors.append("%s.ds_base_url 必须是 http(s) 地址" % rwhere)
                        if not isinstance(r.get("ds_token_env"), str) or not r["ds_token_env"]:
                            errors.append("%s 必须配置 ds_token_env（只写环境变量名）" % rwhere)
                        if not isinstance(r.get("control_file"), str) or not r["control_file"]:
                            errors.append("%s 必须配置 control_file（订阅器 pull 控制文件）" % rwhere)
                    else:
                        # 旧形态：HTTP 透传后端执行器（保留兼容，10101 已下线不再使用）
                        url = r.get("backend_url")
                        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                            errors.append("%s.backend_url 必须是 http(s) 地址" % rwhere)
                        if not isinstance(r.get("backend_token_env"), str) or not r["backend_token_env"]:
                            errors.append("%s 必须配置 backend_token_env（只写环境变量名）" % rwhere)
                    mb = r.get("max_body_bytes", 4096)
                    if not isinstance(mb, int) or isinstance(mb, bool) or not (1 <= mb <= 65536):
                        errors.append("%s.max_body_bytes 必须在 1..65536" % rwhere)
                    wt = r.get("timeout_s", 5)
                    if not isinstance(wt, (int, float)) or isinstance(wt, bool) \
                            or not (0 < wt <= 30):
                        errors.append("%s.timeout_s 必须在 (0,30]" % rwhere)
                    write_routes.add(rid)

    consumers = raw.get("consumers")
    if not isinstance(consumers, list) or not consumers:
        errors.append("consumers 必须是非空列表")
        consumers = []
    names = set()
    env_names = set()
    for idx, c in enumerate(consumers):
        where = "consumers[%d]" % idx
        if not _check_keys(c, ALLOWED_CONSUMER_KEYS, where, errors):
            continue
        name = c.get("name")
        if not isinstance(name, str) or not name:
            errors.append("%s.name 必填" % where)
        elif name in names:
            errors.append("%s.name 重复: %s" % (where, name))
        names.add(name)
        env = c.get("token_env")
        if env is not None and (not isinstance(env, str) or not env):
            # token_env 可省略 = 该消费方只用页面签发令牌（R1.5，与 token_env 并存的另一形态）
            errors.append("%s.token_env 必须是非空环境变量名" % where)
        elif env:
            if env in env_names:
                errors.append("%s.token_env 重复: %s" % (where, env))
            env_names.add(env)
        if not isinstance(c.get("admin", False), bool):
            errors.append("%s.admin 必须是布尔值" % where)
        if not c.get("admin", False):
            for key in ("kinds", "sources", "fields"):
                vals = c.get(key)
                if not isinstance(vals, list) or not vals or not all(isinstance(x, str) and x for x in vals):
                    errors.append("%s 非管理消费方必须显式配置非空 %s 白名单" % (where, key))
            for kk in c.get("kinds") or []:
                if kk not in kinds:
                    errors.append("%s.kinds 引用未知 kind %s" % (where, kk))
            for ss in c.get("sources") or []:
                if ss not in sources:
                    errors.append("%s.sources 引用未知 source %s" % (where, ss))
            for ff in c.get("fields") or []:
                if ff not in CORE_ITEM_FIELDS and not ff.startswith("attributes."):
                    errors.append("%s.fields 只允许公共字段或 attributes.<key>: %s" % (where, ff))
        aw = c.get("allow_write")
        if aw is not None:
            # allow_write 是消费方的「写路由」白名单（缺省 = 只读）；与 write.routes 交叉引用，
            # 引用未登记路由视为配置错误（fail-fast，不许配置里悄悄写通）
            if not isinstance(aw, list) or not aw or not all(isinstance(x, str) and x for x in aw):
                errors.append("%s.allow_write 必须是非空字符串列表" % where)
            else:
                for rid in aw:
                    if rid not in write_routes:
                        errors.append("%s.allow_write 引用未登记写路由 %s（write.routes）" % (where, rid))

    # delivery：受控投递闸门（默认关闭；开启要求显式令牌 env + 通知配置路径）
    delivery = raw.get("delivery")
    if delivery is not None:
        if not isinstance(delivery, dict):
            errors.append("delivery 必须是对象")
        else:
            if not _check_keys(delivery, ALLOWED_DELIVERY_KEYS, "delivery", errors):
                pass
            if not isinstance(delivery.get("enabled", False), bool):
                errors.append("delivery.enabled 必须是布尔值")
            if delivery.get("enabled"):
                if not isinstance(delivery.get("token_env"), str) or not delivery["token_env"]:
                    errors.append("delivery.enabled=true 时必须配置 token_env（只写环境变量名）")
                if not isinstance(delivery.get("notice_config"), str) or not delivery["notice_config"]:
                    errors.append("delivery.enabled=true 时必须配置 notice_config（唯一出口配置路径）")
            allowed = delivery.get("allowed_notice_ids")
            if allowed is not None and (
                not isinstance(allowed, list) or not all(isinstance(x, str) and x for x in allowed)
            ):
                errors.append("delivery.allowed_notice_ids 必须是非空字符串数组")
            elif isinstance(allowed, list) and any(x.strip() == "*" for x in allowed):
                errors.append("delivery.allowed_notice_ids 禁止裸 * 全开（须用前缀*，如 expo-*）")
            for ek in ("token_env", "token_file"):
                if delivery.get(ek) is not None and not isinstance(delivery.get(ek), str):
                    errors.append("delivery.%s 必须是字符串" % ek)

    # fact：事件接入（签认单冻结契约；独立路由/令牌/账本，默认关闭）
    fact = raw.get("fact")
    if fact is not None:
        if not isinstance(fact, dict):
            errors.append("fact 必须是对象")
        else:
            if not _check_keys(fact, ALLOWED_FACT_KEYS, "fact", errors):
                pass
            if not isinstance(fact.get("enabled", False), bool):
                errors.append("fact.enabled 必须是布尔值")
            if fact.get("enabled"):
                sources = fact.get("sources")
                if not isinstance(sources, dict) or not sources:
                    errors.append("fact.enabled=true 时必须配置非空 sources")
                else:
                    for fname, fsrc in sources.items():
                        if not isinstance(fsrc, dict) or not _check_keys(
                                fsrc, ALLOWED_FACT_SOURCE_KEYS, "fact.sources.%s" % fname, errors):
                            continue
                        if not isinstance(fsrc.get("token_env"), str) or not fsrc["token_env"]:
                            errors.append("fact.sources.%s 必须配置 token_env（只写环境变量名）" % fname)
                        types = fsrc.get("types")
                        if not isinstance(types, list) or not types or not all(
                                isinstance(x, str) and x for x in types):
                            errors.append("fact.sources.%s.types 必须是非空字符串数组" % fname)
                        prefixes = fsrc.get("href_prefixes")
                        if prefixes is not None and (
                            not isinstance(prefixes, list)
                            or not all(isinstance(x, str) and x for x in prefixes)
                        ):
                            errors.append("fact.sources.%s.href_prefixes 必须是非空字符串数组" % fname)
            rlm = fact.get("rate_limit_per_min")
            if rlm is not None and (not isinstance(rlm, int) or isinstance(rlm, bool)
                                    or not (1 <= rlm <= 60000)):
                errors.append("fact.rate_limit_per_min 必须是 1..60000 的整数")
            rdays = fact.get("retain_days")
            if rdays is not None and (not isinstance(rdays, int) or isinstance(rdays, bool)
                                      or not (1 <= rdays <= 3650)):
                errors.append("fact.retain_days 必须是 1..3650 的整数")
            if fact.get("audit_log") is not None and not isinstance(fact.get("audit_log"), str):
                errors.append("fact.audit_log 必须是字符串")

    # admin_sync：管理同步（默认关闭；独立令牌 + 来源白名单）
    admin_sync = raw.get("admin_sync")
    if admin_sync is not None:
        if not isinstance(admin_sync, dict):
            errors.append("admin_sync 必须是对象")
        else:
            if not _check_keys(admin_sync, ALLOWED_ADMIN_SYNC_KEYS, "admin_sync", errors):
                pass
            if not isinstance(admin_sync.get("enabled", False), bool):
                errors.append("admin_sync.enabled 必须是布尔值")
            if admin_sync.get("enabled"):
                if (not isinstance(admin_sync.get("token_env"), str)
                        or not admin_sync["token_env"]):
                    errors.append("admin_sync.enabled=true 时必须配置 token_env（只写环境变量名）")
                allowed = admin_sync.get("allowed_sources")
                if allowed is not None and (
                    not isinstance(allowed, list)
                    or not all(isinstance(x, str) and x for x in allowed)
                ):
                    errors.append("admin_sync.allowed_sources 必须是非空字符串数组")
            if admin_sync.get("audit_log") is not None and not isinstance(
                    admin_sync.get("audit_log"), str):
                errors.append("admin_sync.audit_log 必须是字符串")

    if errors:
        raise ConfigError("；".join(errors))

    cfg = json.loads(json.dumps(raw, ensure_ascii=False))
    cfg["_base_dir"] = str(Path(base_dir).resolve())
    cfg["_tz"] = tz
    cfg["timezone"] = raw.get("timezone", "+08:00")
    cfg["db_path"] = _resolve(base_dir, cfg["db_path"])
    cfg.setdefault("server", {"bind": "127.0.0.1", "port": 10098})
    cfg["server"].setdefault("bind", "127.0.0.1")
    cfg["server"].setdefault("port", 10098)
    cfg["server"].setdefault("events_retention_days", DEFAULT_EVENTS_RETENTION_DAYS)
    for s in cfg["sources"].values():
        s.setdefault("enabled", True)
        s.setdefault("shadow_notice", False)
        s.setdefault("timeout_s", 8)
        if s.get("path"):
            s["path"] = _resolve(base_dir, s["path"])
        s.setdefault("mapping", {})
        s["mapping"].setdefault("pagination", {"type": "none"})
    if delivery is not None and cfg.get("delivery"):
        d = cfg["delivery"]
        d.setdefault("enabled", False)
        d.setdefault("allowed_notice_ids", [])
        if d.get("notice_config"):
            d["notice_config"] = _resolve(base_dir, d["notice_config"])
    if fact is not None and cfg.get("fact"):
        f = cfg["fact"]
        f.setdefault("enabled", False)
        f.setdefault("rate_limit_per_min", 60)
        f.setdefault("retain_days", 90)
        if f.get("audit_log"):
            f["audit_log"] = _resolve(base_dir, f["audit_log"])
    if write_block is not None and cfg.get("write"):
        w = cfg["write"]
        # 审计路径与其他审计一致按 config 目录解析（否则落进程 CWD，2026-12-21 冒烟实测踩过）
        if w.get("audit_log"):
            w["audit_log"] = _resolve(base_dir, w["audit_log"])
    return cfg


def load_config(path):
    raw = _load_json(path)
    cfg = validate_config(raw, Path(path).resolve().parent)
    cfg["_config_path"] = str(Path(path).resolve())
    return cfg


def resolve_kind_id(cfg, value):
    if not isinstance(value, str) or not value:
        raise ApiError(400, "BAD_KIND", "kind 不能为空")
    if value in cfg["kinds"]:
        return value
    for kid, k in cfg["kinds"].items():
        if value == k.get("display_name") or value in (k.get("aliases") or []):
            return kid
    raise ApiError(400, "BAD_KIND", "未知 kind: %s" % value)


def _validate_query_core(q, where, errors, kind_cfg=None, kinds=None):
    if "window" in q:
        w = q["window"]
        if w != "all" and w != "today" and not WINDOW_RE.match(str(w)):
            errors.append("%s.window 不支持: %s" % (where, w))
    if "sort" in q and q["sort"] not in SORTABLE_FIELDS:
        errors.append("%s.sort 只允许 %s" % (where, "/".join(SORTABLE_FIELDS)))
    if "order" in q and q["order"] not in ("asc", "desc"):
        errors.append("%s.order 只能是 asc/desc" % where)
    if "limit" in q and (not isinstance(q["limit"], int) or not (1 <= q["limit"] <= 50)):
        errors.append("%s.limit 必须 1..50" % where)
    if "status" in q:
        st = q["status"]
        vals = st if isinstance(st, list) else str(st).split(",")
        if not vals or any(x not in STATUSES for x in vals):
            errors.append("%s.status 只允许 %s" % (where, "/".join(STATUSES)))
    if "time_field" in q:
        if not kind_cfg:
            errors.append("%s.time_field 需要 kind" % where)
        else:
            t = (kind_cfg.get("time") or {})
            allowed = [t.get("field")] + list(t.get("alternate_fields") or [])
            if t.get("mode") != "point" or q["time_field"] not in allowed:
                errors.append("%s.time_field 不被 kind 允许: %s" % (where, q["time_field"]))


# ---------------------------------------------------------------- 值映射 ---

def _get_path(obj, path):
    if path is None or path == "":
        return None
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, dict):
            if part not in cur:
                return None
            cur = cur[part]
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return cur


def _plain_text(value):
    """飞书富文本/链接字段可能是 dict/list；提取可读文本（不把 repr 写进结果）。"""
    if isinstance(value, dict):
        for key in ("link", "text", "value"):
            if value.get(key) not in (None, ""):
                return _plain_text(value.get(key))
        return ""
    if isinstance(value, list):
        return " ".join(x for x in (_plain_text(v) for v in value) if x).strip()
    return str(value).strip()


def _apply_value_map(text, spec):
    mapping = spec.get("map")
    if isinstance(mapping, dict) and text in mapping:
        return str(mapping[text])
    if isinstance(mapping, dict) and "fallback" in spec:
        return str(spec.get("fallback"))
    return text


def _convert_value(raw, spec, tz):
    if isinstance(spec, str):
        spec = {"path": spec}
    value = _get_path(raw, spec.get("path")) if spec.get("path") else None
    if value is None or (isinstance(value, str) and not value.strip()):
        value = spec.get("default")
    if value is None:
        return None
    typ = spec.get("type", "string")
    if typ == "string":
        return _apply_value_map(_plain_text(value), spec)
    if typ == "number":
        if isinstance(value, bool):
            raise IngestError("BAD_VALUE", "数值字段不能是布尔: %r" % (value,))
        try:
            num = float(value)
        except (TypeError, ValueError):
            raise IngestError("BAD_VALUE", "数值字段解析失败: %r" % (value,))
        return int(num) if num.is_integer() else num
    if typ == "money":
        return _apply_value_map(_plain_text(value), spec)
    if typ == "bool":
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "y", "on")
    if typ == "datetime":
        if spec.get("epoch_unit") == "ms" and isinstance(value, (int, float)) and not isinstance(value, bool):
            value = float(value) / 1000.0
        return parse_dt(value, fmt=spec.get("format"), tz=tz)
    raise IngestError("BAD_VALUE", "未知字段类型 %s" % typ)


def _summary(text, limit=120):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text[:limit - 1] + "…" if len(text) > limit else text


def _signature(item):
    subset = {k: item.get(k) for k in (
        "title", "summary", "status", "start_at", "end_at", "published_at",
        "updated_at", "expires_at", "tags", "attributes", "url",
    )}
    return hashlib.sha256(json.dumps(subset, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def map_item(raw, source_cfg, kind_cfg, cfg, observed_at=None):
    if not isinstance(raw, dict):
        raise IngestError("INVALID_ITEM", "条目不是对象")
    observed_at = observed_at or now_iso()
    tz = cfg["_tz"]
    mapping = source_cfg["mapping"]
    out = {
        "source": source_cfg.get("_id") or source_cfg.get("id"),
        "kind": source_cfg["kind"],
        "observed_at": observed_at,
    }
    for key in ("id", "title", "summary", "updated_at", "status",
                "start_at", "end_at", "published_at", "expires_at", "tags", "url"):
        if key in mapping:
            if key == "tags":
                spec = mapping[key] if isinstance(mapping[key], dict) else {"path": mapping[key]}
                raw_val = _get_path(raw, spec.get("path")) if spec.get("path") else spec.get("default")
                if raw_val is None:
                    val = []
                elif isinstance(raw_val, list):
                    val = [str(x).strip() for x in raw_val if str(x).strip()]
                else:
                    val = [x.strip() for x in str(raw_val).split(",") if x.strip()]
                out[key] = val
                continue
            val = _convert_value(raw, mapping[key], tz)
            out[key] = val
        else:
            out[key] = None
    if "status" not in mapping or not out.get("status"):
        out["status"] = "active"
    out["status"] = str(out["status"]).strip()
    for key in ("id", "title", "summary", "updated_at"):
        if out.get(key) in (None, ""):
            raise IngestError("INVALID_ITEM", "条目缺少必填字段 %s" % key)
    out["id"] = str(out["id"]).strip()
    out["title"] = str(out["title"]).strip()
    out["summary"] = _summary(out["summary"])
    out["updated_at"] = parse_dt(out["updated_at"], tz=tz)
    if out["status"] not in STATUSES:
        raise IngestError("INVALID_ITEM", "非法 status: %s" % out["status"])
    for key in ("start_at", "end_at", "published_at", "expires_at"):
        if out.get(key) not in (None, ""):
            out[key] = parse_dt(out[key], tz=tz)
        else:
            out[key] = None
    if out.get("start_at") and out.get("end_at") and out["start_at"] > out["end_at"]:
        raise IngestError("INVALID_ITEM", "start_at 晚于 end_at: %s" % out["id"])
    attrs = {}
    for ak, av in (mapping.get("attributes") or {}).items():
        val = _convert_value(raw, av, tz)
        if val is not None:
            attrs[ak] = val
    out["attributes"] = attrs
    out["tags"] = out.get("tags") or []
    out["url"] = out.get("url") or None
    # kind 必填字段（支持公共字段与 attributes.<key>）
    def value_of(path):
        if path.startswith("attributes."):
            return attrs.get(path.split(".", 1)[1])
        return out.get(path)
    for req in (kind_cfg.get("required") or []):
        if value_of(req) in (None, ""):
            raise IngestError("INVALID_ITEM", "条目 %s 缺少必填字段 %s" % (out["id"], req))
    t = kind_cfg.get("time") or {}
    if t.get("mode") == "overlap":
        if not out.get("start_at") or not out.get("end_at"):
            raise IngestError("INVALID_ITEM", "条目 %s 缺少起止时间" % out["id"])
    return out


# ---------------------------------------------------------------- HTTP/JSON

def _http_get(url, timeout=8, headers=None):
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return 304, b"", dict(exc.headers or {})
        raise IngestError("HTTP_ERROR", "HTTP %s: %s" % (exc.code, url))
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise IngestError("HTTP_ERROR", "请求失败 %s: %s" % (url, exc))


def _json_from_source(source_cfg, timeout):
    if source_cfg.get("path"):
        try:
            with open(source_cfg["path"], encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError) as exc:
            raise IngestError("FETCH_ERROR", "读取 JSON 文件失败: %s" % exc)
    status, body, _ = _http_get(source_cfg["url"], timeout=timeout)
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise IngestError("PARSE_ERROR", "JSON 解析失败: %s" % exc)


def fetch_json_snapshot(source_cfg, timeout=8):
    """按 source.mapping 抓取（支持固定 page 分页）并确认完整后才返回。"""
    mapping = source_cfg["mapping"]
    pag = mapping.get("pagination") or {"type": "none"}
    ptype = pag.get("type", "none")
    if ptype == "none":
        payload = _json_from_source(source_cfg, timeout)
        items = _get_path(payload, mapping["items_path"])
        if not isinstance(items, list):
            raise IngestError("PARSE_ERROR", "items_path 不是列表: %s" % mapping["items_path"])
        return items
    if ptype == "page":
        if not source_cfg.get("url"):
            raise IngestError("CONFIG", "page 分页需要 url")
        start = int(pag.get("start_page", 1))
        page_size = int(pag["page_size"])
        max_pages = int(pag.get("max_pages", 20))
        all_items = []
        page = start
        pages = 0
        while True:
            if pages >= max_pages:
                raise IngestError("INCOMPLETE_SNAPSHOT", "分页超过 max_pages=%d，未确认完整，拒收" % max_pages)
            params = {pag["page_param"]: page}
            if pag.get("size_param"):
                params[pag["size_param"]] = page_size
            sep = "&" if "?" in source_cfg["url"] else "?"
            url = source_cfg["url"] + sep + urllib.parse.urlencode(params)
            status, body, _ = _http_get(url, timeout=timeout)
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise IngestError("PARSE_ERROR", "分页 JSON 解析失败: %s" % exc)
            items = _get_path(payload, mapping["items_path"])
            if not isinstance(items, list):
                raise IngestError("PARSE_ERROR", "分页 items_path 不是列表")
            all_items.extend(items)
            pages += 1
            if pag.get("has_more_path"):
                more = bool(_get_path(payload, pag["has_more_path"]))
                if not more:
                    return all_items
                page += 1
            elif pag.get("total_pages_path"):
                try:
                    total_pages = int(_get_path(payload, pag["total_pages_path"]))
                except (TypeError, ValueError):
                    raise IngestError("INCOMPLETE_SNAPSHOT", "total_pages 无法解析，未确认完整")
                if page >= total_pages:
                    return all_items
                if total_pages > max_pages:
                    raise IngestError("INCOMPLETE_SNAPSHOT", "total_pages=%s 超过 max_pages=%s" % (total_pages, max_pages))
                page += 1
            elif len(items) < page_size:
                return all_items
            else:
                # 无显式完整性指示且满页：下一页；到 max_pages 仍满页会被上面拒收
                page += 1


# ---------------------------------------------------------------- 存储 -----

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  connector TEXT NOT NULL,
  sync_mode TEXT NOT NULL,
  scope_key TEXT,
  last_attempt_at TEXT,
  last_success_at TEXT,
  last_error TEXT,
  health_note TEXT,
  cursor_json TEXT,
  etag TEXT,
  last_modified TEXT,
  commit_seq INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS items (
  source TEXT NOT NULL,
  kind TEXT NOT NULL,
  id TEXT NOT NULL,
  title TEXT NOT NULL,
  summary TEXT NOT NULL,
  status TEXT NOT NULL,
  start_at TEXT,
  end_at TEXT,
  published_at TEXT,
  updated_at TEXT NOT NULL,
  observed_at TEXT NOT NULL,
  expires_at TEXT,
  tags_json TEXT NOT NULL DEFAULT '[]',
  attributes_json TEXT NOT NULL DEFAULT '{}',
  url TEXT,
  content_sig TEXT NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (source, kind, id)
);
CREATE INDEX IF NOT EXISTS idx_items_kind_status ON items(kind, status);
CREATE INDEX IF NOT EXISTS idx_items_source ON items(source);
CREATE INDEX IF NOT EXISTS idx_items_start ON items(start_at);
CREATE INDEX IF NOT EXISTS idx_items_end ON items(end_at);
CREATE INDEX IF NOT EXISTS idx_items_published ON items(published_at);
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  kind TEXT NOT NULL,
  item_id TEXT NOT NULL,
  op TEXT NOT NULL,
  observed_at TEXT NOT NULL,
  payload_json TEXT NOT NULL
);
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
);
"""


class InfoStore:
    def __init__(self, db_path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def _conn(self):
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def init_schema(self):
        conn = self._conn()
        try:
            with conn:
                conn.executescript(SCHEMA)
        finally:
            conn.close()

    def ensure_source(self, cfg, source_id):
        s = cfg["sources"][source_id]
        conn = self._conn()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO sources(id, kind, connector, sync_mode, scope_key) "
                    "VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                    "kind=excluded.kind, connector=excluded.connector, sync_mode=excluded.sync_mode",
                    (source_id, s["kind"], s["connector"], s["sync_mode"], s.get("scope")),
                )
        finally:
            conn.close()

    def get_source_state(self, source_id):
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def latest_seq(self):
        """全局事件水位（MAX(seq)，空表为 0）。

        不按消费方过滤：快照 `latest_seq` 与门铃 `since` 用同一把尺子，否则白名单窄的
        消费方会拿「别人家的水位」来对账。快照侧必须先读水位再读条目——之后提交的
        变更一定落在水位之后，门铃会重放，至多多拉一次快照，不会漏。
        """
        conn = self._conn()
        try:
            row = conn.execute("SELECT MAX(seq) AS m FROM events").fetchone()
            return int(row["m"] or 0)
        finally:
            conn.close()

    def first_seq(self):
        """现存最早的事件 seq（空表为 0）。`since + 1 < first_seq` = 续传区间已被保留期清掉。"""
        conn = self._conn()
        try:
            row = conn.execute("SELECT MIN(seq) AS m FROM events").fetchone()
            return int(row["m"] or 0)
        finally:
            conn.close()

    def purge_events_before(self, cutoff_iso):
        """删掉 observed_at 早于 cutoff 的事件（observed_at 一律是带偏移的 ISO 串，按字典序比）。"""
        conn = self._conn()
        try:
            with conn:
                cur = conn.execute("DELETE FROM events WHERE observed_at < ?", (cutoff_iso,))
                return cur.rowcount
        finally:
            conn.close()

    def events_after(self, seq, limit=257, sources=None, kinds=None):
        """seq 之后的事件（升序），供变更门铃 replay/tail。

        - sources/kinds 是消费方可见性过滤（None=不过滤，空集=什么都看不到）；
        - 只回 seq/source/kind/op/observed_at：门铃只说「哪个源的哪类东西变了」，
          不带 item_id/标题，内容一律回拉快照（快照侧另有字段白名单）。
        """
        sources = None if sources is None else sorted(sources)
        kinds = None if kinds is None else sorted(kinds)
        if (sources is not None and not sources) or (kinds is not None and not kinds):
            return []
        clauses = ["seq > ?"]
        params = [int(seq)]
        if sources is not None:
            clauses.append("source IN (%s)" % ",".join("?" * len(sources)))
            params.extend(sources)
        if kinds is not None:
            clauses.append("kind IN (%s)" % ",".join("?" * len(kinds)))
            params.extend(kinds)
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT seq, source, kind, op, observed_at FROM events WHERE %s "
                "ORDER BY seq LIMIT ?" % " AND ".join(clauses),
                params + [int(limit)]).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def _mark_failure(self, source_id, error, attempted_at):
        conn = self._conn()
        try:
            with conn:
                conn.execute(
                    "UPDATE sources SET last_attempt_at=?, last_error=?, health_note=NULL WHERE id=?",
                    (attempted_at, str(error)[:500], source_id),
                )
        finally:
            conn.close()

    def _insert_event(self, conn, source, kind, item_id, op, observed_at, payload):
        cur = conn.execute(
            "INSERT INTO events(source, kind, item_id, op, observed_at, payload_json) "
            "VALUES (?,?,?,?,?,?)",
            (source, kind, item_id, op, observed_at,
             json.dumps(payload, ensure_ascii=False, sort_keys=True)),
        )
        return cur.lastrowid

    def _shadow_rule(self, cfg, source_id, kind_id):
        s = cfg["sources"][source_id]
        if not s.get("shadow_notice"):
            return None
        rule = (cfg["kinds"][kind_id].get("shadow_rule") or {})
        if rule.get("trigger") != "new_item":
            return None
        return rule

    def _insert_shadow(self, conn, source, kind, item, rule, created_at):
        notice_id = "shadow:new_item:%s:%s:%s" % (source, kind, item["id"])
        ttl = int(rule.get("ttl_seconds", 604800))
        expires_at = item.get("expires_at")
        if expires_at and expires_at <= created_at:
            # 过期/已结束条目不再新发（评审 P0-2）
            return None
        if not expires_at and ttl >= 0 and ttl > 0:
            base = _dt_from_iso(created_at)
            expires_at = (base + timedelta(seconds=ttl)).isoformat(timespec="seconds")
        level = rule.get("level", "info")
        payload = {
            "id": notice_id, "status": "shadow", "source": source, "kind": kind,
            "item_id": item["id"], "title": item["title"], "body": item["summary"],
            "level": level, "ttl_seconds": ttl, "expires_at": expires_at,
            "created_at": created_at,
        }
        conn.execute(
            "INSERT OR IGNORE INTO delivery_intents"
            "(notice_id, source, kind, item_id, title, body, level, ttl_seconds, "
            " expires_at, status, payload_json, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (notice_id, source, kind, item["id"], item["title"], item["summary"],
             level, ttl, expires_at, "shadow",
             json.dumps(payload, ensure_ascii=False, sort_keys=True), created_at),
        )
        return notice_id

    def _upsert_item(self, conn, source, kind, item, observed_at, shadow_rule, op_override=None):
        old = conn.execute(
            "SELECT * FROM items WHERE source=? AND kind=? AND id=?",
            (source, kind, item["id"]),
        ).fetchone()
        sig = _signature(item)
        tags_json = json.dumps(item.get("tags") or [], ensure_ascii=False, sort_keys=True)
        attrs_json = json.dumps(item.get("attributes") or {}, ensure_ascii=False, sort_keys=True)
        deleted = 1 if item["status"] == "tombstone" else 0
        if old is None:
            conn.execute(
                "INSERT INTO items(source,kind,id,title,summary,status,start_at,end_at,"
                "published_at,updated_at,observed_at,expires_at,tags_json,attributes_json,"
                "url,content_sig,deleted) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (source, kind, item["id"], item["title"], item["summary"], item["status"],
                 item.get("start_at"), item.get("end_at"), item.get("published_at"),
                 item["updated_at"], observed_at, item.get("expires_at"), tags_json,
                 attrs_json, item.get("url"), sig, deleted),
            )
            if deleted:
                self._insert_event(conn, source, kind, item["id"],
                                   op_override or "tombstone", observed_at,
                                   {"status": "tombstone"})
                return "tombstoned", False
            self._insert_event(conn, source, kind, item["id"], "created", observed_at,
                               {"title": item["title"]})
            if shadow_rule:
                self._insert_shadow(conn, source, kind, item, shadow_rule, observed_at)
            return "inserted", True
        if old["content_sig"] == sig:
            return "unchanged", False
        # 保留首次 observed_at；updated_at 来自源
        conn.execute(
            "UPDATE items SET title=?, summary=?, status=?, start_at=?, end_at=?, "
            "published_at=?, updated_at=?, expires_at=?, tags_json=?, attributes_json=?, "
            "url=?, content_sig=?, deleted=? WHERE source=? AND kind=? AND id=?",
            (item["title"], item["summary"], item["status"], item.get("start_at"),
             item.get("end_at"), item.get("published_at"), item["updated_at"],
             item.get("expires_at"), tags_json, attrs_json, item.get("url"), sig, deleted,
             source, kind, item["id"]),
        )
        op = op_override or ("tombstone" if item["status"] == "tombstone" else "updated")
        self._insert_event(conn, source, kind, item["id"], op, observed_at,
                           {"title": item["title"], "status": item["status"]})
        return ("tombstoned" if deleted else "updated"), False

    def ingest_snapshot(self, cfg, source_id, mapped_items, observed_at=None, complete=True,
                        exit_op=None, source_meta=None):
        """统一写入路径：同一事务写入 item + event + 源水位/提交序号；失败保留旧快照。"""
        source_cfg = cfg["sources"][source_id]
        kind_id = source_cfg["kind"]
        kind_cfg = cfg["kinds"][kind_id]
        attempted_at = observed_at or now_iso()
        summary = {
            "ok": False, "source": source_id, "kind": kind_id, "sync_mode": "snapshot",
            "inserted": 0, "updated": 0, "tombstoned": 0, "unchanged": 0,
            "events": 0, "shadow_notices": [], "error": None,
        }
        try:
            if source_cfg["sync_mode"] != "snapshot":
                raise IngestError("BAD_MODE", "source 不是 snapshot 模式")
            if not complete:
                raise IngestError("INCOMPLETE_SNAPSHOT", "快照不完整/分页未确认，拒收")
            scope_key = source_cfg.get("scope")
            if not scope_key:
                raise IngestError("CONFIG", "snapshot 缺少 scope")
            by_id = {}
            for it in mapped_items:
                if it["id"] in by_id:
                    raise IngestError("DUPLICATE_ID", "快照内重复 id: %s" % it["id"])
                by_id[it["id"]] = it
            self.ensure_source(cfg, source_id)
            conn = self._conn()
            try:
                # BEGIN IMMEDIATE 串行化写批次
                conn.execute("BEGIN IMMEDIATE")
                state = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
                if state and state["scope_key"] and state["scope_key"] != scope_key:
                    raise IngestError("SCOPE_MISMATCH",
                                      "权威范围不一致（本地 %s / 本次 %s），拒收" % (state["scope_key"], scope_key))
                existing = {
                    row["id"]: row for row in conn.execute(
                        "SELECT * FROM items WHERE source=? AND kind=?", (source_id, kind_id)
                    ).fetchall()
                }
                shadow_rule = self._shadow_rule(cfg, source_id, kind_id)
                before_events = conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
                for iid, item in by_id.items():
                    res, created = self._upsert_item(conn, source_id, kind_id, item,
                                                     attempted_at, shadow_rule)
                    if res in summary:
                        summary[res] += 1
                    if created:
                        pass
                # 只有完整且同 scope 的权威全量才允许把缺失判为 tombstone
                for iid, old in existing.items():
                    if iid in by_id or old["status"] == "tombstone":
                        continue
                    tomb = self._row_to_item(dict(old))
                    tomb["status"] = "tombstone"
                    tomb["updated_at"] = attempted_at
                    res, _ = self._upsert_item(conn, source_id, kind_id, tomb,
                                               attempted_at, None, op_override=exit_op)
                    if res in summary:
                        summary[res] += 1
                after_events = conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
                summary["events"] = after_events - before_events
                summary["shadow_notices"] = [
                    r["notice_id"] for r in conn.execute(
                        "SELECT notice_id FROM delivery_intents WHERE source=? AND kind=? AND status='shadow' ORDER BY id",
                        (source_id, kind_id),
                    ).fetchall()
                ]
                commit_seq = (state["commit_seq"] if state else 0) + 1
                cursor = {"scope": scope_key, "count": len(by_id), "complete": True}
                if isinstance(source_meta, dict):
                    cursor.update(source_meta)
                conn.execute(
                    "UPDATE sources SET scope_key=?, last_attempt_at=?, last_success_at=?, "
                    "last_error=NULL, health_note=NULL, cursor_json=?, commit_seq=? WHERE id=?",
                    (scope_key, attempted_at, attempted_at,
                     json.dumps(cursor, ensure_ascii=False, sort_keys=True), commit_seq, source_id),
                )
                conn.commit()
                summary["ok"] = True
                summary["commit_seq"] = commit_seq
                return summary
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        except IngestError as exc:
            self._mark_failure(source_id, "%s: %s" % (exc.code, exc.message), attempted_at)
            summary["error"] = "%s: %s" % (exc.code, exc.message)
            return summary
        except Exception as exc:  # noqa: BLE001 —— 隔离坏源，保留旧快照
            self._mark_failure(source_id, "INTERNAL: %s" % exc, attempted_at)
            summary["error"] = "INTERNAL: %s" % exc
            return summary

    def _row_to_item(self, row):
        return {
            "source": row["source"], "kind": row["kind"], "id": row["id"],
            "title": row["title"], "summary": row["summary"], "status": row["status"],
            "start_at": row["start_at"], "end_at": row["end_at"],
            "published_at": row["published_at"], "updated_at": row["updated_at"],
            "observed_at": row["observed_at"], "expires_at": row["expires_at"],
            "tags": json.loads(row["tags_json"] or "[]"),
            "attributes": json.loads(row["attributes_json"] or "{}"),
            "url": row["url"],
        }

    def ingest_rolling(self, cfg, source_id, entries, observed_at=None,
                       http_304=False, etag=None, last_modified=None,
                       health_note=None):
        """rolling_window 写入：按稳定键合并已观察条目；滚出不删除；304 不改数据/时间。"""
        source_cfg = cfg["sources"][source_id]
        kind_id = source_cfg["kind"]
        kind_cfg = cfg["kinds"][kind_id]
        attempted_at = observed_at or now_iso()
        summary = {
            "ok": False, "source": source_id, "kind": kind_id, "sync_mode": "rolling_window",
            "inserted": 0, "updated": 0, "unchanged": 0, "quarantined": 0,
            "events": 0, "shadow_notices": [], "not_modified": False, "error": None,
        }
        self.ensure_source(cfg, source_id)
        try:
            conn = self._conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                state = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
                if http_304:
                    commit_seq = (state["commit_seq"] if state else 0) + 1
                    conn.execute(
                        "UPDATE sources SET last_attempt_at=?, last_success_at=?, last_error=NULL, "
                        "health_note=NULL, etag=COALESCE(?, etag), last_modified=COALESCE(?, last_modified), "
                        "commit_seq=? WHERE id=?",
                        (attempted_at, attempted_at, etag, last_modified, commit_seq, source_id),
                    )
                    conn.commit()
                    summary["ok"] = True
                    summary["not_modified"] = True
                    summary["commit_seq"] = commit_seq
                    return summary
                before_events = conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
                shadow_rule = self._shadow_rule(cfg, source_id, kind_id)
                for entry in entries:
                    if entry.get("quarantined") or not entry.get("key"):
                        summary["quarantined"] += 1
                        continue
                    published = entry.get("published_at")
                    updated = entry.get("updated_at") or published or attempted_at
                    item = {
                        "source": source_id, "kind": kind_id, "id": entry["key"],
                        "title": entry["title"],
                        "summary": _summary(entry.get("summary") or entry["title"]),
                        "status": "active",
                        "start_at": None, "end_at": None,
                        "published_at": published,
                        "updated_at": updated,
                        "observed_at": attempted_at,
                        "expires_at": None,
                        "tags": entry.get("tags") or [],
                        "attributes": entry.get("attributes") or {},
                        "url": entry.get("url"),
                    }
                    t = kind_cfg.get("time") or {}
                    if t.get("mode") == "point" and t.get("field") and t["field"] not in (
                        "published_at", "updated_at", "observed_at"
                    ):
                        item[t["field"]] = entry.get(t["field"])
                    res, _created = self._upsert_item(conn, source_id, kind_id, item,
                                                      attempted_at, shadow_rule)
                    if res in summary:
                        summary[res] += 1
                after_events = conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
                summary["events"] = after_events - before_events
                summary["shadow_notices"] = [
                    r["notice_id"] for r in conn.execute(
                        "SELECT notice_id FROM delivery_intents WHERE source=? AND kind=? AND status='shadow' ORDER BY id",
                        (source_id, kind_id),
                    ).fetchall()
                ]
                note = health_note
                if summary["quarantined"]:
                    note = "quarantined %d item(s) without stable identity" % summary["quarantined"]
                commit_seq = (state["commit_seq"] if state else 0) + 1
                cursor = {"mode": "rolling_window", "collected_only": True,
                          "last_observed_count": len(entries)}
                conn.execute(
                    "UPDATE sources SET last_attempt_at=?, last_success_at=?, last_error=NULL, "
                    "health_note=?, cursor_json=?, etag=COALESCE(?, etag), "
                    "last_modified=COALESCE(?, last_modified), commit_seq=? WHERE id=?",
                    (attempted_at, attempted_at, note,
                     json.dumps(cursor, ensure_ascii=False, sort_keys=True),
                     etag, last_modified, commit_seq, source_id),
                )
                conn.commit()
                summary["ok"] = True
                summary["commit_seq"] = commit_seq
                return summary
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            self._mark_failure(source_id, "INGEST: %s" % exc, attempted_at)
            summary["error"] = str(exc)
            return summary

    def record_source_failure(self, source_id, message, attempted_at=None):
        self._mark_failure(source_id, message, attempted_at or now_iso())

    # ---------- 查询/输出 ----------

    def freshness(self, cfg, source_id, now=None):
        now = now or now_iso()
        st = self.get_source_state(source_id) or {}
        last_success = st.get("last_success_at")
        last_error = st.get("last_error")
        if last_success:
            state = "stale" if last_error else "ok"
        else:
            state = "error" if last_error else "never_synced"
        age_s = None
        if last_success:
            try:
                age_s = max(0, int((_dt_from_iso(now) - _dt_from_iso(last_success)).total_seconds()))
            except ValueError:
                age_s = None
        return {
            "state": state,
            "last_success_at": last_success,
            "last_attempt_at": st.get("last_attempt_at"),
            "age_s": age_s,
            "health_note": st.get("health_note"),
            "sync_mode": st.get("sync_mode") or cfg["sources"][source_id]["sync_mode"],
            "kind": st.get("kind") or cfg["sources"][source_id]["kind"],
            "last_error": last_error,
        }

    def source_counts(self, source_id, now=None):
        """管理/console 用：当前来源条目数（active=未过期有效条目，total=含 tombstone/过期）。"""
        now = now or now_iso()
        conn = self._conn()
        try:
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM items WHERE source=?", (source_id,)
            ).fetchone()["n"]
            active = conn.execute(
                "SELECT COUNT(*) AS n FROM items WHERE source=? AND status='active' "
                "AND (expires_at IS NULL OR expires_at > ?)",
                (source_id, now),
            ).fetchone()["n"]
            return {"active": active, "total": total}
        finally:
            conn.close()

    def list_shadow_notices(self, source=None):
        conn = self._conn()
        try:
            if source:
                rows = conn.execute(
                    "SELECT * FROM delivery_intents WHERE status='shadow' AND source=? ORDER BY id",
                    (source,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM delivery_intents WHERE status='shadow' ORDER BY id"
                ).fetchall()
            out = []
            for r in rows:
                out.append({
                    "id": r["id"], "notice_id": r["notice_id"], "status": r["status"],
                    "source": r["source"], "kind": r["kind"], "item_id": r["item_id"],
                    "title": r["title"], "body": r["body"], "level": r["level"],
                    "ttl_seconds": r["ttl_seconds"], "expires_at": r["expires_at"],
                    "created_at": r["created_at"],
                })
            return out
        finally:
            conn.close()

    def query_rows(self, where_sql, params, sort, order, limit, offset=0):
        conn = self._conn()
        try:
            sql = "SELECT * FROM items WHERE " + where_sql
            sql += " ORDER BY (%s IS NULL) ASC, %s %s, source ASC, kind ASC, id ASC" % (
                sort, sort, order.upper()
            )
            sql += " LIMIT ? OFFSET ?"
            rows = conn.execute(sql, list(params) + [limit, offset]).fetchall()
            count_sql = "SELECT COUNT(*) AS n FROM items WHERE " + where_sql
            total = conn.execute(count_sql, list(params)).fetchone()["n"]
            return [self._row_to_item(dict(r)) for r in rows], total
        finally:
            conn.close()

    # ---------- 管理接口（admin.py / 阶段 1 只读）用 ----------

    def status_counts(self):
        """全库条目按 status 计数（管理总览用；不看 expires，粗口径）。"""
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM items GROUP BY status").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def kind_counts(self, now=None):
        """每个 kind 的条目数（active=未过期有效，total=含 tombstone/过期）。"""
        now = now or now_iso()
        conn = self._conn()
        try:
            rows = []
            for r in conn.execute(
                "SELECT kind, COUNT(*) AS total FROM items GROUP BY kind ORDER BY kind"
            ).fetchall():
                active = conn.execute(
                    "SELECT COUNT(*) AS n FROM items WHERE kind=? AND status='active' "
                    "AND (expires_at IS NULL OR expires_at > ?)",
                    (r["kind"], now),
                ).fetchone()["n"]
                rows.append({"kind": r["kind"], "total": r["total"], "active": active})
            return rows
        finally:
            conn.close()

    def admin_items(self, clauses, params, limit=50, offset=0):
        """管理条目列表（全字段、管理口径，无消费方白名单；admin.py 专用）。"""
        where_sql = " AND ".join(clauses) if clauses else "1=1"
        conn = self._conn()
        try:
            sql = ("SELECT * FROM items WHERE %s "
                   "ORDER BY observed_at DESC, source ASC, kind ASC, id ASC "
                   "LIMIT ? OFFSET ?" % where_sql)
            rows = conn.execute(sql, list(params) + [int(limit), int(offset)]).fetchall()
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM items WHERE %s" % where_sql,
                list(params)).fetchone()["n"]
            return [self._row_to_item(dict(r)) for r in rows], total
        finally:
            conn.close()

    def events_recent(self, limit=50, offset=0):
        """最新事件（倒序，供管理流水「进入」栏）。payload 里的 title 提出来给人看。"""
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT seq, source, kind, item_id, op, observed_at, payload_json "
                "FROM events ORDER BY seq DESC LIMIT ? OFFSET ?",
                (int(limit), int(offset)),
            ).fetchall()
            total = conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
            out = []
            for r in rows:
                try:
                    payload = json.loads(r["payload_json"] or "{}")
                except ValueError:
                    payload = {}
                out.append({
                    "seq": r["seq"], "source": r["source"], "kind": r["kind"],
                    "item_id": r["item_id"], "op": r["op"], "observed_at": r["observed_at"],
                    "title": payload.get("title"),
                    "status": payload.get("status"),
                })
            return out, total
        finally:
            conn.close()

    def list_deliveries(self, limit=50, status=None):
        """发送账本最近记录（kind='delivery' 的真实发送；影子意图不在此列）。"""
        conn = self._conn()
        try:
            if status:
                rows = conn.execute(
                    "SELECT notice_id, title, level, status, expires_at, created_at, "
                    "payload_json FROM delivery_intents WHERE kind='delivery' AND status=? "
                    "ORDER BY id DESC LIMIT ?",
                    (status, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT notice_id, title, level, status, expires_at, created_at, "
                    "payload_json FROM delivery_intents WHERE kind='delivery' "
                    "ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            out = []
            for r in rows:
                try:
                    payload = json.loads(r["payload_json"] or "{}")
                except ValueError:
                    payload = {}
                out.append({
                    "notice_id": r["notice_id"], "title": r["title"], "level": r["level"],
                    "status": r["status"], "expires_at": r["expires_at"],
                    "created_at": r["created_at"],
                    "last_error": payload.get("last_error"),
                })
            return out
        finally:
            conn.close()


# ---------------------------------------------------------------- 连接器 ----

def ingest_json_payload(store, cfg, source_id, payload, now=None, complete=True):
    """把已取回的 JSON 快照按 source.mapping 归一后走统一 snapshot 写入路径。"""
    s = cfg["sources"][source_id]
    attempted_at = now or now_iso()
    store.ensure_source(cfg, source_id)
    try:
        raw_items = _get_path(payload, s["mapping"]["items_path"])
        if not isinstance(raw_items, list):
            raise IngestError("PARSE_ERROR", "items_path 不是列表: %s" % s["mapping"]["items_path"])
        kind_cfg = cfg["kinds"][s["kind"]]
        mapped = []
        source_cfg = dict(s, _id=source_id)
        for raw in raw_items:
            if not isinstance(raw, dict):
                raise IngestError("INVALID_ITEM", "快照条目不是对象")
            mapped.append(map_item(dict(raw), source_cfg, kind_cfg, cfg, attempted_at))
        return store.ingest_snapshot(cfg, source_id, mapped, observed_at=attempted_at,
                                     complete=complete)
    except IngestError as exc:
        store.record_source_failure(source_id, "%s: %s" % (exc.code, exc.message), attempted_at)
        return {"ok": False, "source": source_id, "error": "%s: %s" % (exc.code, exc.message)}


def sync_json_source(store, cfg, source_id, now=None):
    s = cfg["sources"][source_id]
    attempted_at = now or now_iso()
    store.ensure_source(cfg, source_id)
    try:
        raw_items = fetch_json_snapshot(s, timeout=int(s.get("timeout_s", 8)))
        kind_cfg = cfg["kinds"][s["kind"]]
        mapped = []
        source_cfg = dict(s, _id=source_id)
        for raw in raw_items:
            if not isinstance(raw, dict):
                raise IngestError("INVALID_ITEM", "快照条目不是对象")
            mapped.append(map_item(dict(raw), source_cfg, kind_cfg, cfg, attempted_at))
        return store.ingest_snapshot(cfg, source_id, mapped, observed_at=attempted_at, complete=True)
    except IngestError as exc:
        store.record_source_failure(source_id, "%s: %s" % (exc.code, exc.message), attempted_at)
        return {"ok": False, "source": source_id, "error": "%s: %s" % (exc.code, exc.message)}


def _fetch_his_view_json(source_cfg, default_token_env, timeout=8):
    token_env = source_cfg.get("token_env") or default_token_env
    token = os.environ.get(token_env, "")
    if not token:
        raise IngestError("NO_TOKEN", "缺少令牌环境变量 %s" % token_env)
    status, body, _ = _http_get(
        source_cfg["url"], timeout=timeout,
        headers={"Authorization": "Bearer " + token},
    )
    if status != 200:
        raise IngestError("HTTP_ERROR", "HTTP %s" % status)
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise IngestError("PARSE_ERROR", "JSON 解析失败: %s" % exc)
    if not isinstance(data, dict):
        raise IngestError("PARSE_ERROR", "响应不是 JSON 对象")
    return data


def sync_his_air_view(store, cfg, source_id, now=None, payload=None):
    """Read-only projection from his-airmonitor-view `/api/view`.

    房间读数 + 上游 level/advice；`air.linkage` 原样透传到 `attributes.linkage`
    （开窗高亮 ventilation / reasons / 室外天气角标都在里面），不重算、不裁剪。"""
    s = cfg["sources"][source_id]
    attempted_at = now or now_iso()
    store.ensure_source(cfg, source_id)
    try:
        data = payload if payload is not None else _fetch_his_view_json(
            s, "HIS_AM_TOKEN", timeout=int(s.get("timeout_s", 8)))
        if not isinstance(data, dict):
            raise IngestError("PARSE_ERROR", "air 视图响应不是对象")
        air = data.get("air")
        if not isinstance(air, dict):
            raise IngestError("NO_DATA", "air 视图缺少 air（不编造快照）")
        linkage = air.get("linkage") if isinstance(air.get("linkage"), dict) else {}
        updated = attempted_at
        if isinstance(air.get("source_ts"), (int, float)):
            try:
                updated = parse_dt(air.get("source_ts"))
            except IngestError:
                updated = attempted_at
        items = []
        for room, vals in air.items():
            if room in ("source", "source_ts", "linkage") or not isinstance(vals, dict):
                continue
            metrics = {k: vals[k] for k in ("co2", "pm25", "temp", "level") if vals.get(k) is not None}
            if not metrics:
                continue
            label = {"bedroom": "卧室"}.get(room, room)
            parts = []
            if "co2" in metrics: parts.append("CO2 %s" % metrics["co2"])
            if "pm25" in metrics: parts.append("PM2.5 %s" % metrics["pm25"])
            if "temp" in metrics: parts.append("温度 %s℃" % metrics["temp"])
            if "level" in metrics: parts.append("等级 %s" % metrics["level"])
            advice = linkage.get("advice")
            if isinstance(advice, str) and advice.strip():
                parts.append(advice.strip())
            attrs = {"room": room, **metrics}
            if isinstance(advice, str) and advice.strip():
                attrs["advice"] = advice.strip()
            if linkage:
                # 开窗联动整体透传：屏端不必因为走 IH 就退化成只剩一句建议文本
                attrs["linkage"] = linkage
            items.append({
                "source": source_id, "kind": s["kind"], "id": str(room),
                "title": "%s空气" % label, "summary": "，".join(parts)[:120],
                "status": "active", "start_at": None, "end_at": None,
                "published_at": None, "updated_at": updated, "observed_at": attempted_at,
                "expires_at": None, "tags": [], "attributes": attrs, "url": None,
            })
        if not items:
            raise IngestError("NO_DATA", "air 视图无可用房间读数")
        return store.ingest_snapshot(cfg, source_id, items, observed_at=attempted_at,
                                     complete=True, exit_op="view_exit" if s.get("projection") else None)
    except IngestError as exc:
        store.record_source_failure(source_id, "%s: %s" % (exc.code, exc.message), attempted_at)
        return {"ok": False, "source": source_id, "error": "%s: %s" % (exc.code, exc.message)}


def sync_his_schedule_view(store, cfg, source_id, now=None, payload=None):
    """Read-only projection from schedule-view `/api/schedule` (preserves view scope/semantics)."""
    s = cfg["sources"][source_id]
    attempted_at = now or now_iso()
    store.ensure_source(cfg, source_id)
    try:
        data = payload if payload is not None else _fetch_his_view_json(
            s, "HIS_VIEW_TOKEN", timeout=int(s.get("timeout_s", 8)))
        raw_items = data.get("items")
        if not isinstance(raw_items, list):
            raise IngestError("PARSE_ERROR", "schedule 视图缺少 items 列表")
        items = []
        seen = set()
        for raw in raw_items:
            if not isinstance(raw, dict):
                raise IngestError("INVALID_ITEM", "schedule 条目不是对象")
            iid = str(raw.get("id") or "").strip()
            title = str(raw.get("title") or "").strip()
            if not iid or not title:
                raise IngestError("INVALID_ITEM", "schedule 条目缺少 id/title")
            if iid in seen:
                raise IngestError("DUPLICATE_ID", "schedule 重复 id: %s" % iid)
            seen.add(iid)
            date_s = str(raw.get("date") or "").strip()
            updated = attempted_at
            if raw.get("updated_at"):
                try:
                    updated = parse_dt(raw.get("updated_at"))
                except IngestError:
                    updated = attempted_at
            attrs = {k: raw[k] for k in ("date", "list", "status", "item_kind", "done")
                     if raw.get(k) is not None}
            summary = ("%s %s" % (date_s, title)).strip()[:120]
            items.append({
                "source": source_id, "kind": s["kind"], "id": iid,
                "title": title, "summary": summary, "status": "active",
                "start_at": None, "end_at": None, "published_at": None,
                "updated_at": updated, "observed_at": attempted_at,
                "expires_at": None, "tags": [], "attributes": attrs, "url": None,
            })
        meta = {}
        if data.get("latest_seq") is not None:
            meta["latest_seq"] = data.get("latest_seq")
        return store.ingest_snapshot(cfg, source_id, items, observed_at=attempted_at,
                                     complete=True,
                                     exit_op="view_exit" if s.get("projection") else None,
                                     source_meta=meta or None)
    except IngestError as exc:
        store.record_source_failure(source_id, "%s: %s" % (exc.code, exc.message), attempted_at)
        return {"ok": False, "source": source_id, "error": "%s: %s" % (exc.code, exc.message)}


def _weather_summary(item):
    """今明两天预报 → 一句摘要（`今天 多云 12~21℃ 降水概率 10%；明天 …`），缺项跳过不编。"""
    def day(label, d):
        if not isinstance(d, dict):
            return ""
        bits = [label]
        if d.get("text"):
            bits.append(str(d["text"]))
        high, low = d.get("high"), d.get("low")
        if high is not None and low is not None:
            bits.append("%s~%s℃" % (low, high))
        elif high is not None:
            bits.append("最高 %s℃" % high)
        if d.get("precip") is not None:
            bits.append("降水概率 %s%%" % d["precip"])
        return " ".join(bits)

    parts = [p for p in (day("今天", item.get("today")), day("明天", item.get("tomorrow"))) if p]
    return "；".join(parts)[:120]


def sync_his_weather_view(store, cfg, source_id, now=None, payload=None):
    """Read-only projection from his-airmonitor-view `/api/weather`（今明两天预报）。

    `today` / `tomorrow`（date/high/low/text/precip/precip_mm）与 `source` **原样透传**到
    `attributes`，形状与视图一致（屏端从直读视图改读 IH 不用换解析）；视图降级时带的
    `stale: true` 一并透传，让消费方知道这是最后一次成功值。单独成源（不并进空气条目）：
    天气预报挂了只标这一个源 stale，房间读数照常。"""
    s = cfg["sources"][source_id]
    attempted_at = now or now_iso()
    store.ensure_source(cfg, source_id)
    try:
        data = payload if payload is not None else _fetch_his_view_json(
            s, "HIS_AM_TOKEN", timeout=int(s.get("timeout_s", 8)))
        if not isinstance(data, dict):
            raise IngestError("PARSE_ERROR", "weather 视图响应不是对象")
        item = data.get("item")
        if not isinstance(item, dict) or not isinstance(item.get("today"), dict):
            raise IngestError("NO_DATA", "weather 视图缺少今日预报（不编造快照）")
        updated = attempted_at
        if isinstance(item.get("source_ts"), (int, float)):
            try:
                updated = parse_dt(item.get("source_ts"))
            except IngestError:
                updated = attempted_at
        attrs = {k: item[k] for k in ("today", "tomorrow", "source") if item.get(k) is not None}
        if item.get("stale"):
            attrs["stale"] = True
        items = [{
            "source": source_id, "kind": s["kind"], "id": "forecast",
            "title": "天气预报", "summary": _weather_summary(item), "status": "active",
            "start_at": None, "end_at": None, "published_at": None,
            "updated_at": updated, "observed_at": attempted_at, "expires_at": None,
            "tags": [], "attributes": attrs, "url": None,
        }]
        return store.ingest_snapshot(cfg, source_id, items, observed_at=attempted_at, complete=True)
    except IngestError as exc:
        store.record_source_failure(source_id, "%s: %s" % (exc.code, exc.message), attempted_at)
        return {"ok": False, "source": source_id, "error": "%s: %s" % (exc.code, exc.message)}


# --------------------------------------------------------------- 飞书源 ----

FEISHU_DEFAULT_API_BASE = "https://open.feishu.cn"
CULTURE_SECTIONS = (
    ("今天/本周速览", "today"), ("未来两周演出", "twoweeks"),
    ("中高票价", "mid"), ("预售", "presale"), ("免费展览", "free"),
)
CULTURE_HEADERS = {"#", "活动名称", "时间", "演出时间", "展期", "地点", "票价", "备注",
                   "亮点", "开票状态"}
CULTURE_STOPS = ("场馆位置参考", "购票渠道", "更新记录")
_GAME_TID_RE = re.compile(r"^[0-9A-F]{16}$")
_GAME_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _http_post_json(url, payload, timeout=8, headers=None):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json; charset=utf-8", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        raise IngestError("HTTP_ERROR", "POST HTTP %s" % exc.code)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise IngestError("HTTP_ERROR", "POST 请求失败: %s" % exc)


def _feishu_api_base(source_cfg):
    return (source_cfg.get("api_base") or FEISHU_DEFAULT_API_BASE).rstrip("/")


def _feishu_tenant_token(source_cfg, timeout=8):
    app_env = source_cfg.get("app_id_env") or "FEISHU_APP_ID"
    secret_env = source_cfg.get("app_secret_env") or "FEISHU_APP_SECRET"
    app_id = os.environ.get(app_env, "").strip()
    secret = os.environ.get(secret_env, "").strip()
    if not app_id or not secret:
        raise IngestError("NO_TOKEN", "缺少飞书应用凭据环境变量 %s/%s" % (app_env, secret_env))
    url = _feishu_api_base(source_cfg) + "/open-apis/auth/v3/tenant_access_token/internal"
    try:
        status, body, _ = _http_post_json(url, {"app_id": app_id, "app_secret": secret}, timeout)
    except IngestError as exc:
        raise IngestError("UPSTREAM_ERROR", "飞书认证请求失败: %s" % exc.message)
    if status != 200:
        raise IngestError("UPSTREAM_ERROR", "飞书认证 HTTP %s" % status)
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise IngestError("PARSE_ERROR", "飞书认证响应不是 JSON: %s" % exc)
    if not isinstance(data, dict) or data.get("code") != 0:
        raise IngestError("UPSTREAM_ERROR", "飞书认证失败 code=%s" % (data or {}).get("code"))
    token = data.get("tenant_access_token") or (data.get("data") or {}).get("tenant_access_token")
    if not isinstance(token, str) or not token:
        raise IngestError("PARSE_ERROR", "飞书认证响应缺少 tenant_access_token")
    return token


def _feishu_get_json(source_cfg, path, token, timeout=8):
    url = _feishu_api_base(source_cfg) + path
    try:
        status, body, _ = _http_get(url, timeout=timeout,
                                     headers={"Authorization": "Bearer " + token})
    except IngestError:
        # 不回显带资源 ID 的 URL
        raise IngestError("UPSTREAM_ERROR", "飞书接口请求失败")
    if status != 200:
        raise IngestError("UPSTREAM_ERROR", "飞书接口 HTTP %s" % status)
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise IngestError("PARSE_ERROR", "飞书接口响应不是 JSON: %s" % exc)
    if not isinstance(data, dict):
        raise IngestError("PARSE_ERROR", "飞书接口响应不是对象")
    if data.get("code") != 0:
        raise IngestError("UPSTREAM_ERROR", "飞书接口返回 code=%s msg=%s" % (
            data.get("code"), str(data.get("msg") or "")[:80]))
    return data


def fetch_feishu_bitable_records(source_cfg, timeout=8):
    """飞书多维表全量记录：按 page_token 翻完所有页，并用 total 二次确认完整。"""
    token = _feishu_tenant_token(source_cfg, timeout=timeout)
    app_token = str(source_cfg.get("app_token") or "")
    table_id = str(source_cfg.get("table_id") or "")
    items = []
    page_token = None
    seen_tokens = set()
    total = None
    max_pages = 100
    for _page in range(max_pages):
        params = {"page_size": 200}
        if page_token:
            params["page_token"] = page_token
        path = "/open-apis/bitable/v1/apps/%s/tables/%s/records?%s" % (
            urllib.parse.quote(app_token, safe=""), urllib.parse.quote(table_id, safe=""),
            urllib.parse.urlencode(params),
        )
        payload = _feishu_get_json(source_cfg, path, token, timeout=timeout)
        data = payload.get("data")
        if not isinstance(data, dict):
            raise IngestError("PARSE_ERROR", "飞书多维表响应缺少 data")
        page_items = data.get("items")
        if not isinstance(page_items, list):
            raise IngestError("PARSE_ERROR", "飞书多维表响应 items 不是列表")
        if not all(isinstance(x, dict) for x in page_items):
            raise IngestError("INVALID_ITEM", "飞书多维表条目不是对象")
        items.extend(page_items)
        if data.get("total") is not None:
            if not isinstance(data.get("total"), int):
                raise IngestError("INCOMPLETE_SNAPSHOT", "飞书多维表 total 无法确认")
            total = data["total"]
        if not data.get("has_more"):
            break
        page_token = data.get("page_token")
        if not isinstance(page_token, str) or not page_token:
            raise IngestError("INCOMPLETE_SNAPSHOT", "飞书多维表 has_more 但缺少 page_token")
        if page_token in seen_tokens:
            raise IngestError("INCOMPLETE_SNAPSHOT", "飞书多维表分页 page_token 循环")
        seen_tokens.add(page_token)
    else:
        raise IngestError("INCOMPLETE_SNAPSHOT", "飞书多维表超过 max_pages=%d，未确认完整" % max_pages)
    if total is None:
        raise IngestError("INCOMPLETE_SNAPSHOT", "飞书多维表缺少 total，未确认完整")
    if len(items) != total:
        raise IngestError("INCOMPLETE_SNAPSHOT", "飞书多维表条数不一致: 取到 %d / total %d" % (len(items), total))
    return items


def fetch_feishu_docx_content(source_cfg, timeout=8):
    token = _feishu_tenant_token(source_cfg, timeout=timeout)
    doc_token = str(source_cfg.get("doc_token") or "")
    path = "/open-apis/docx/v1/documents/%s/raw_content" % urllib.parse.quote(doc_token, safe="")
    payload = _feishu_get_json(source_cfg, path, token, timeout=timeout)
    data = payload.get("data")
    content = (data or {}).get("content") if isinstance(data, dict) else None
    if not isinstance(content, str):
        raise IngestError("PARSE_ERROR", "飞书文档响应缺少 raw_content")
    return content


def _ingest_mapped_raw_items(store, cfg, source_id, raw_items, attempted_at):
    s = cfg["sources"][source_id]
    kind_cfg = cfg["kinds"][s["kind"]]
    source_cfg = dict(s, _id=source_id)
    mapped = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise IngestError("INVALID_ITEM", "快照条目不是对象")
        mapped.append(map_item(dict(raw), source_cfg, kind_cfg, cfg, attempted_at))
    return store.ingest_snapshot(cfg, source_id, mapped, observed_at=attempted_at, complete=True)


def sync_feishu_bitable(store, cfg, source_id, now=None, records=None):
    """飞书多维表全量快照（完整分页 + total 核对；出错保留旧数据标 stale）。"""
    s = cfg["sources"][source_id]
    attempted_at = now or now_iso()
    store.ensure_source(cfg, source_id)
    try:
        raw_items = records if records is not None else fetch_feishu_bitable_records(
            s, timeout=int(s.get("timeout_s", 8)))
        return _ingest_mapped_raw_items(store, cfg, source_id, raw_items, attempted_at)
    except IngestError as exc:
        store.record_source_failure(source_id, "%s: %s" % (exc.code, exc.message), attempted_at)
        return {"ok": False, "source": source_id, "error": "%s: %s" % (exc.code, exc.message)}
    except Exception as exc:  # noqa: BLE001
        store.record_source_failure(source_id, "INTERNAL: %s" % exc, attempted_at)
        return {"ok": False, "source": source_id, "error": "INTERNAL: %s" % exc}


def parse_culture_document(content):
    """解析「活动速报」docx 纯文本（沿用 feishu/culture_push.py 的表头/行结构）。"""
    toks = [l.strip() for l in str(content or "").split("\n")]
    toks = [t for t in toks if t]
    secs = {tag: [] for _, tag in CULTURE_SECTIONS}
    cur = None
    ev = None
    hdrs = []
    in_data = False
    matched_sections = 0
    for tk in toks:
        if tk.startswith(CULTURE_STOPS):
            break
        hit = None
        for key, tag in CULTURE_SECTIONS:
            if tk.startswith(key):
                hit = tag
                break
        if hit:
            cur, ev, hdrs, in_data = hit, None, [], False
            matched_sections += 1
            continue
        if tk == "#":
            continue
        if tk in CULTURE_HEADERS:
            if in_data:
                hdrs, in_data = [], False
            if tk not in hdrs:
                hdrs.append(tk)
            continue
        if tk.isdigit() and len(tk) <= 3:
            ev = {"n": int(tk), "f": [], "h": list(hdrs)}
            in_data = True
            if cur:
                secs[cur].append(ev)
            continue
        if ev is not None:
            ev["f"].append(tk)
    if matched_sections == 0:
        raise IngestError("PARSE_ERROR", "活动速报文档未识别到任何板块（格式可能变化）")
    out = {}
    total = 0
    for tag, evs in secs.items():
        rows = []
        for e in evs:
            if not e["f"]:
                continue
            h = e.get("h") or []
            fields = {h[i]: v for i, v in enumerate(e["f"]) if i < len(h)}
            # 表头出现前已开始的数据行用字段名兜底（活动名总在首列）
            if not fields and e["f"]:
                fields = {"活动名称": e["f"][0]}
            rows.append({
                "n": e["n"], "name": e["f"][0],
                "meta": " · ".join(e["f"][1:]),
                "fields": fields,
            })
        total += len(rows)
        out[tag] = rows
    if total == 0:
        raise IngestError("NO_DATA", "活动速报文档没有解析到条目")
    return out


def _parse_culture_dates(fields, ref_date):
    """从「时间/演出时间/展期」提取日期；支持 YYYY/M/D、M/D、M/D-D 范围。

    月日没有年份时按参考日推断：当年已过去 60 天以上视为下一年（处理跨年）。
    """
    dates = []
    for key in ("时间", "演出时间", "展期"):
        text = str((fields or {}).get(key) or "")
        if not text:
            continue
        def full_replace(m):
            try:
                dates.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
            except ValueError:
                pass
            return " "
        rest = re.sub(r"(\d{4})[/.\-](\d{1,2})[/.\-](\d{1,2})", full_replace, text)
        # 范围 M/D-D（后半只有日）
        def range_replace(m):
            month, day, end_day = int(m.group(1)), int(m.group(2)), int(m.group(3))
            try:
                start_d = date(ref_date.year, month, day)
                if start_d < ref_date - timedelta(days=60):
                    start_d = date(ref_date.year + 1, month, day)
            except ValueError:
                return " "
            if end_day < day:
                try:
                    end_d = (start_d.replace(day=1) + timedelta(days=32)).replace(day=end_day)
                except ValueError:
                    return " "
            else:
                try:
                    end_d = start_d.replace(day=end_day)
                except ValueError:
                    return " "
            dates.extend([start_d, end_d])
            return " "
        rest = re.sub(r"(\d{1,2})/(\d{1,2})\s*[-~—至]\s*(\d{1,2})(?!\d|/|\.)", range_replace, rest)
        def md_replace(m):
            month, day = int(m.group(1)), int(m.group(2))
            try:
                d = date(ref_date.year, month, day)
                if d < ref_date - timedelta(days=60):
                    d = date(ref_date.year + 1, month, day)
                dates.append(d)
            except ValueError:
                pass
            return " "
        re.sub(r"(\d{1,2})/(\d{1,2})", md_replace, rest)
    if not dates:
        return None, None
    return min(dates), max(dates)


def _culture_raw_items(content, attempted_at, cfg_tz=None):
    secs = parse_culture_document(content)
    ref_date = _dt_from_iso(attempted_at).date()
    m = re.search(r"时间窗口[：:]\s*(\d{4}-\d{2}-\d{2})", str(content or ""))
    if m:
        try:
            updated = parse_dt(m.group(1), tz=cfg_tz or CST)
        except IngestError:
            updated = attempted_at
    else:
        updated = attempted_at
    items = []
    seen = set()
    for tag, rows in secs.items():
        for row in rows:
            name = str(row.get("name") or "").strip()
            if not name:
                continue
            iid = "culture-" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
            if iid in seen:
                continue
            seen.add(iid)
            fields = row.get("fields") or {}
            date_text = next((str(fields.get(k) or "").strip()
                              for k in ("时间", "演出时间", "展期") if fields.get(k)), "")
            venue = str(fields.get("地点") or "").strip()
            price = str(fields.get("票价") or "").strip()
            note = "；".join(str(fields.get(k) or "").strip() for k in ("亮点", "备注", "开票状态")
                            if fields.get(k))
            _start, end_date = _parse_culture_dates(fields, ref_date)
            expired = bool(end_date and end_date < ref_date)
            expires_at = None
            if end_date:
                expires_at = datetime.combine(end_date, time(23, 59, 59), tzinfo=CST).isoformat(timespec="seconds")
            summary = row.get("meta") or " · ".join(x for x in (date_text, venue, price) if x) or name
            items.append({
                "id": iid, "title": name, "summary": summary,
                "updated_at": updated, "status": "expired" if expired else "active",
                "expires_at": expires_at, "tags": [tag],
                "url": None,
                "attributes": {
                    "date_text": date_text, "venue": venue, "price": price,
                    "note": note, "section": tag,
                },
            })
    if not items:
        raise IngestError("NO_DATA", "活动速报文档没有可用条目")
    return items


def sync_feishu_docx_culture(store, cfg, source_id, now=None, content=None):
    """飞书「活动速报」docx 薄适配器（非标准表格式文档，按已测解析规则归一）。"""
    s = cfg["sources"][source_id]
    attempted_at = now or now_iso()
    store.ensure_source(cfg, source_id)
    try:
        raw_content = content if content is not None else fetch_feishu_docx_content(
            s, timeout=int(s.get("timeout_s", 8)))
        raw_items = _culture_raw_items(raw_content, attempted_at, cfg.get("_tz"))
        return _ingest_mapped_raw_items(store, cfg, source_id, raw_items, attempted_at)
    except IngestError as exc:
        store.record_source_failure(source_id, "%s: %s" % (exc.code, exc.message), attempted_at)
        return {"ok": False, "source": source_id, "error": "%s: %s" % (exc.code, exc.message)}
    except Exception as exc:  # noqa: BLE001
        store.record_source_failure(source_id, "INTERNAL: %s" % exc, attempted_at)
        return {"ok": False, "source": source_id, "error": "INTERNAL: %s" % exc}


def parse_game_catalog(content):
    """从「nx2android 支持游戏列表」docx 解析全表（TitleID 定位，往前 5 行）。"""
    lines = [x.strip() for x in str(content or "").split("\n") if x.strip()]
    games = []
    for i, ln in enumerate(lines):
        if _GAME_TID_RE.match(ln) and i >= 5:
            prev = lines[i - 5:i]
            if _GAME_DATE_RE.match(prev[2]):
                games.append({"cn": prev[0], "en": prev[1], "date": prev[2],
                              "type": prev[3], "status": prev[4], "tid": ln})
    if not games:
        raise IngestError("PARSE_ERROR", "未解析到游戏列表（文档格式可能变化）")
    return games


def _games_raw_items(content):
    games = parse_game_catalog(content)
    items = []
    for g in games:
        title = g["cn"] or g["en"]
        summary = " · ".join(x for x in (g["en"], g["type"], g["status"]) if x) or title
        items.append({
            "id": g["tid"], "title": title, "summary": summary,
            "updated_at": g["date"], "status": "active",
            "tags": [x for x in (g["type"], g["status"]) if x],
            "url": None,
            "attributes": {
                "en": g["en"], "type": g["type"],
                "support_status": g["status"], "support_date": g["date"],
            },
        })
    return items


def sync_feishu_docx_games(store, cfg, source_id, now=None, content=None):
    """飞书「nx2android 支持游戏列表」全表快照（稳定键 TitleID，全量可 tombstone）。"""
    s = cfg["sources"][source_id]
    attempted_at = now or now_iso()
    store.ensure_source(cfg, source_id)
    try:
        raw_content = content if content is not None else fetch_feishu_docx_content(
            s, timeout=int(s.get("timeout_s", 8)))
        raw_items = _games_raw_items(raw_content)
        return _ingest_mapped_raw_items(store, cfg, source_id, raw_items, attempted_at)
    except IngestError as exc:
        store.record_source_failure(source_id, "%s: %s" % (exc.code, exc.message), attempted_at)
        return {"ok": False, "source": source_id, "error": "%s: %s" % (exc.code, exc.message)}
    except Exception as exc:  # noqa: BLE001
        store.record_source_failure(source_id, "INTERNAL: %s" % exc, attempted_at)
        return {"ok": False, "source": source_id, "error": "INTERNAL: %s" % exc}


def _tag_name(tag):
    return tag.rsplit("}", 1)[-1]


def _strip_html(text):
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", str(text))
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def parse_feed_xml(data):
    """严格解析 RSS2.0 / Atom；禁用 DTD/ENTITY；返回条目（含隔离标记）。"""
    if isinstance(data, bytes):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise IngestError("PARSE_ERROR", "XML 不是 UTF-8: %s" % exc)
    else:
        text = str(data)
    if re.search(r"<!\s*(DOCTYPE|ENTITY)", text, re.IGNORECASE):
        raise IngestError("UNSAFE_XML", "拒绝含 DTD/ENTITY 的 XML")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise IngestError("PARSE_ERROR", "XML 解析失败: %s" % exc)
    rtag = _tag_name(root.tag)
    entries = []
    if rtag == "rss":
        channel = next((c for c in root if _tag_name(c.tag) == "channel"), None)
        if channel is None:
            raise IngestError("PARSE_ERROR", "RSS 缺少 channel")
        for item in [c for c in channel if _tag_name(c.tag) == "item"]:
            def child(*names):
                for c in item:
                    if _tag_name(c.tag) in names and c.text:
                        return c.text
                return ""
            guid = child("guid")
            link = child("link")
            key = (guid or "").strip() or (link or "").strip()
            title = _strip_html(child("title"))
            desc = child("description", "encoded", "summary", "content")
            summary = _strip_html(desc) or title
            pub = child("pubDate")
            published_at = None
            if pub:
                try:
                    dt = email.utils.parsedate_to_datetime(pub)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    published_at = dt.astimezone(CST).isoformat(timespec="seconds")
                except (TypeError, ValueError):
                    published_at = None
            entries.append({
                "key": key or None, "quarantined": not key,
                "title": title or "(无标题)", "summary": summary,
                "published_at": published_at, "updated_at": published_at,
                "url": link or None,
                "attributes": {},
            })
    elif rtag == "feed":
        for entry in [c for c in root if _tag_name(c.tag) == "entry"]:
            def echild(*names):
                for c in entry:
                    if _tag_name(c.tag) in names:
                        return (_strip_html(c.text) if c.text else "")
                return ""
            eid = str(echild("id") or "").strip()
            link = None
            for c in entry:
                if _tag_name(c.tag) == "link":
                    rel = c.attrib.get("rel", "alternate")
                    href = c.attrib.get("href")
                    if href and rel == "alternate":
                        link = href
                        break
                    if href and link is None:
                        link = href
            key = eid or link or ""
            title = echild("title") or "(无标题)"
            summary = echild("summary", "content") or title
            published = echild("published") or echild("updated") or ""
            updated = echild("updated") or published
            try:
                pub_iso = parse_dt(published) if published else None
            except IngestError:
                pub_iso = None
            try:
                upd_iso = parse_dt(updated) if updated else None
            except IngestError:
                upd_iso = None
            entries.append({
                "key": key or None, "quarantined": not key,
                "title": title, "summary": summary,
                "published_at": pub_iso, "updated_at": upd_iso,
                "url": link, "attributes": {},
            })
    else:
        raise IngestError("PARSE_ERROR", "不支持的 feed 根节点: %s" % rtag)
    return entries


def _fetch_feed(source_cfg, etag=None, last_modified=None, timeout=8):
    if source_cfg.get("path"):
        try:
            with open(source_cfg["path"], "rb") as f:
                return 200, f.read(), None, None
        except OSError as exc:
            raise IngestError("FETCH_ERROR", "读取 feed 文件失败: %s" % exc)
    headers = {}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    status, body, hdrs = _http_get(source_cfg["url"], timeout=timeout, headers=headers)
    new_etag = hdrs.get("ETag") or hdrs.get("etag")
    new_lm = hdrs.get("Last-Modified") or hdrs.get("last-modified")
    return status, body, new_etag, new_lm


def sync_rss_source(store, cfg, source_id, now=None, feed_override=None):
    s = cfg["sources"][source_id]
    attempted_at = now or now_iso()
    store.ensure_source(cfg, source_id)
    state = store.get_source_state(source_id) or {}
    try:
        if feed_override is not None:
            if isinstance(feed_override, dict):
                status = feed_override.get("status", 200)
                body = feed_override.get("body", b"")
                etag = feed_override.get("etag")
                lm = feed_override.get("last_modified")
            else:
                status, body, etag, lm = 200, feed_override, None, None
        else:
            status, body, etag, lm = _fetch_feed(
                s, state.get("etag"), state.get("last_modified"),
                timeout=int(s.get("timeout_s", 8)),
            )
        if status == 304:
            return store.ingest_rolling(cfg, source_id, [], observed_at=attempted_at,
                                        http_304=True, etag=etag, last_modified=lm)
        entries = parse_feed_xml(body)
        return store.ingest_rolling(cfg, source_id, entries, observed_at=attempted_at,
                                    etag=etag, last_modified=lm)
    except IngestError as exc:
        store.record_source_failure(source_id, "%s: %s" % (exc.code, exc.message), attempted_at)
        return {"ok": False, "source": source_id, "error": "%s: %s" % (exc.code, exc.message)}
    except Exception as exc:  # noqa: BLE001
        store.record_source_failure(source_id, "INTERNAL: %s" % exc, attempted_at)
        return {"ok": False, "source": source_id, "error": "INTERNAL: %s" % exc}


def sync_source(store, cfg, source_id, now=None):
    s = cfg["sources"][source_id]
    if s["connector"] == "http_json":
        return sync_json_source(store, cfg, source_id, now=now)
    if s["connector"] == "rss_atom":
        return sync_rss_source(store, cfg, source_id, now=now)
    if s["connector"] == "his_air_view":
        return sync_his_air_view(store, cfg, source_id, now=now)
    if s["connector"] == "his_schedule_view":
        return sync_his_schedule_view(store, cfg, source_id, now=now)
    if s["connector"] == "his_weather_view":
        return sync_his_weather_view(store, cfg, source_id, now=now)
    if s["connector"] == "feishu_bitable":
        return sync_feishu_bitable(store, cfg, source_id, now=now)
    if s["connector"] == "feishu_docx_culture":
        return sync_feishu_docx_culture(store, cfg, source_id, now=now)
    if s["connector"] == "feishu_docx_games":
        return sync_feishu_docx_games(store, cfg, source_id, now=now)
    raise IngestError("CONFIG", "未知 connector %s" % s["connector"])


def sync_all(store, cfg, now=None):
    results = []
    for sid, s in cfg["sources"].items():
        if not s.get("enabled", True):
            continue
        results.append(sync_source(store, cfg, sid, now=now))
    return results


def sync_due_sources(store, cfg, due_map, now_mono, now=None, force=None):
    """按 source.poll_every_s（默认 900s）决定本轮该同步哪些源；供服务后台调度与离线测试用。

    due_map 由调用方持有：缺失/<= now_mono 表示到期；同步后写回 now_mono + poll_every_s。
    force 里的源不看到期时间、本轮必同步（上游变更订阅叫醒），同步后同样重新计轮询周期。
    """
    force = force or ()
    results = []
    for sid, s in cfg["sources"].items():
        if not s.get("enabled", True):
            continue
        if sid in due_map and due_map[sid] > now_mono and sid not in force:
            continue
        results.append(sync_source(store, cfg, sid, now=now))
        due_map[sid] = now_mono + int(s.get("poll_every_s", 900))
    return results


# ---------------------------------------------------------------- 权限/查询 --

class Consumer:
    def __init__(self, cfg, row, token_env):
        self.name = row["name"]
        self.admin = bool(row.get("admin", False))
        self.kinds = set(row.get("kinds") or [])
        self.sources = set(row.get("sources") or [])
        self.fields = list(row.get("fields") or [])
        self.token_env = token_env

    def allows_kind(self, kind_id):
        return self.admin or kind_id in self.kinds

    def allows_source(self, source_id):
        return self.admin or source_id in self.sources

    def filter_item(self, item):
        if self.admin:
            return item
        out = {}
        attr_allow = None
        for f in self.fields:
            if f == "attributes":
                attr_allow = None
                out["attributes"] = item.get("attributes") or {}
                out["_all_attrs"] = True
            elif f.startswith("attributes."):
                key = f.split(".", 1)[1]
                if item.get("attributes") and key in item["attributes"]:
                    out.setdefault("attributes", {})[key] = item["attributes"][key]
            elif f in CORE_ITEM_FIELDS:
                out[f] = item.get(f)
        out.pop("_all_attrs", None)
        return out


def consumer_from_token(cfg, token):
    if not token:
        return None
    import hmac
    for row in cfg["consumers"]:
        expected = os.environ.get(row.get("token_env") or "", "")
        if expected and hmac.compare_digest(expected, token):
            return Consumer(cfg, row, row.get("token_env") or "issued-token")
    return None


def consumer_from_config_row(cfg, row):
    """按配置行直接构造 Consumer（页面签发令牌命中后用，不再比对 env）。"""
    return Consumer(cfg, row, row.get("token_env") or "issued-token")


def _window_bounds(window, kind_cfg, time_field, now_dt_obj):
    if not window or window == "all":
        return None
    if window == "today":
        start = datetime.combine(now_dt_obj.astimezone(CST).date(), time.min, tzinfo=CST)
        end = datetime.combine(now_dt_obj.astimezone(CST).date(), time.max, tzinfo=CST)
        return start, end
    m = WINDOW_RE.match(window)
    if not m:
        raise ApiError(400, "BAD_WINDOW", "不支持的 window: %s" % window)
    direction, n = m.group(1), int(m.group(2))
    if direction == "upcoming":
        return now_dt_obj, now_dt_obj + timedelta(days=n)
    return now_dt_obj - timedelta(days=n), now_dt_obj


def _format_voice_value(value):
    if isinstance(value, str):
        s = value.strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$", s):
            try:
                dt = datetime.fromisoformat(s)
                hm = "" if (dt.hour == 0 and dt.minute == 0) else " %02d:%02d" % (dt.hour, dt.minute)
                return "%d月%d日%s" % (dt.month, dt.day, hm)
            except ValueError:
                pass
        elif re.match(r"^\d{4}-\d{2}-\d{2}$", s):
            try:
                d = date.fromisoformat(s)
                return "%d月%d日" % (d.month, d.day)
            except ValueError:
                pass
    return str(value)


def _render_template(template, item):
    if not template:
        return ""
    def repl(match):
        path = match.group(1)
        val = _get_item_path(item, path)
        if val is None:
            return ""
        return _format_voice_value(val)
    out = PLACEHOLDER_RE.sub(repl, template)
    out = re.sub(r"[，,；;]{2,}", "，", out)
    out = re.sub(r"^(，|,|；|;)+|(，|,|；|;)+$", "", out)
    return re.sub(r"\s+", " ", out).strip()


def _get_item_path(item, path):
    if path.startswith("attributes."):
        return (item.get("attributes") or {}).get(path.split(".", 1)[1])
    return item.get(path)


def _parse_query_params(cfg, consumer, raw_params, preset_name=None):
    params = {}
    if preset_name:
        p = cfg.get("presets", {}).get(preset_name)
        if p is None:
            raise ApiError(404, "NOT_FOUND", "未知预设: %s" % preset_name)
        params.update({k: v for k, v in p.items() if v is not None})
    for key in ("kind", "source", "q", "window", "time_field", "sort", "order", "status", "limit"):
        if key in raw_params and raw_params[key] not in (None, ""):
            params[key] = raw_params[key]
    kind_id = None
    if params.get("kind"):
        kind_id = resolve_kind_id(cfg, params["kind"])
        if not consumer.allows_kind(kind_id):
            raise ApiError(403, "FORBIDDEN", "当前消费方无权访问该 kind")
        params["kind"] = kind_id
    source_id = params.get("source")
    if source_id:
        if source_id not in cfg["sources"]:
            raise ApiError(400, "BAD_SOURCE", "未知 source: %s" % source_id)
        if not consumer.allows_source(source_id):
            raise ApiError(403, "FORBIDDEN", "当前消费方无权访问该 source")
    kind_cfg = cfg["kinds"].get(kind_id) if kind_id else None
    # default query from kind if not preset
    if kind_cfg and not preset_name:
        dq = kind_cfg.get("default_query") or {}
        explicit_status = "status" in params
        for key in ("window", "sort", "order", "limit", "status", "time_field"):
            if key in params or key not in dq:
                continue
            # 显式查 tombstone/expired 等状态时，默认窗口不应把它们藏掉
            if key == "window" and explicit_status:
                continue
            params[key] = dq[key]
    limit = params.get("limit", 20)
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        raise ApiError(400, "BAD_LIMIT", "limit 必须是整数")
    if not (1 <= limit <= 50):
        raise ApiError(400, "BAD_LIMIT", "limit 需在 1..50")
    params["limit"] = limit
    sort = params.get("sort", "id")
    if sort not in SORTABLE_FIELDS:
        raise ApiError(400, "BAD_SORT", "不支持的排序字段: %s" % sort)
    params["sort"] = sort
    order = params.get("order", "asc")
    if order not in ("asc", "desc"):
        raise ApiError(400, "BAD_ORDER", "order 只能是 asc/desc")
    params["order"] = order
    status_raw = params.get("status", "active")
    if isinstance(status_raw, list):
        statuses = status_raw
    else:
        statuses = [x.strip() for x in str(status_raw).split(",") if x.strip()]
    if not statuses or any(x not in STATUSES for x in statuses):
        raise ApiError(400, "BAD_STATUS", "status 只允许 %s" % "/".join(STATUSES))
    params["statuses"] = statuses
    window = params.get("window", "all")
    if window != "all":
        if not window == "today" and not WINDOW_RE.match(str(window)):
            raise ApiError(400, "BAD_WINDOW", "不支持的 window: %s" % window)
        if kind_id is None:
            raise ApiError(400, "KIND_REQUIRED", "带时间窗口查询必须指定 kind（或使用预设）")
    time_field = None
    if kind_id:
        t = cfg["kinds"][kind_id].get("time") or {}
        if t.get("mode") == "point":
            allowed = [t.get("field")] + list(t.get("alternate_fields") or [])
            time_field = params.get("time_field") or t.get("field")
            if time_field not in allowed:
                raise ApiError(400, "BAD_TIME_FIELD", "kind 不支持该 time_field: %s" % time_field)
        else:
            if params.get("time_field"):
                raise ApiError(400, "BAD_TIME_FIELD", "overlap 时间型不支持 time_field")
    params["window"] = window
    params["time_field"] = time_field
    return params


def query_items(store, cfg, consumer, raw_params=None, preset_name=None, now=None):
    now = now or now_iso()
    now_obj = _dt_from_iso(now)
    raw_params = dict(raw_params or {})
    params = _parse_query_params(cfg, consumer, raw_params, preset_name=preset_name)
    kind_id = params.get("kind")
    source_id = params.get("source")
    clauses = []
    sql_params = []
    # 权限过滤
    if not consumer.admin:
        if not consumer.kinds or not consumer.sources:
            clauses.append("0=1")
        else:
            clauses.append("kind IN (%s)" % ",".join("?" * len(consumer.kinds)))
            sql_params.extend(sorted(consumer.kinds))
            clauses.append("source IN (%s)" % ",".join("?" * len(consumer.sources)))
            sql_params.extend(sorted(consumer.sources))
    if kind_id:
        clauses.append("kind = ?")
        sql_params.append(kind_id)
    if source_id:
        clauses.append("source = ?")
        sql_params.append(source_id)
    statuses = params["statuses"]
    clauses.append("status IN (%s)" % ",".join("?" * len(statuses)))
    sql_params.extend(statuses)
    if "active" in statuses:
        clauses.append("(status != 'active' OR expires_at IS NULL OR expires_at > ?)")
        sql_params.append(now)
    q = params.get("q")
    if q:
        pat = "%" + str(q).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        clauses.append("(title LIKE ? ESCAPE '\\' OR summary LIKE ? ESCAPE '\\')")
        sql_params.extend([pat, pat])
    window_info = None
    if params["window"] != "all":
        kind_cfg = cfg["kinds"][kind_id]
        t = kind_cfg.get("time") or {}
        start_dt, end_dt = _window_bounds(params["window"], kind_cfg, params.get("time_field"), now_obj)
        if t.get("mode") == "overlap":
            sf, ef = t["start_field"], t["end_field"]
            if sf not in ("start_at", "end_at") or ef not in ("start_at", "end_at"):
                raise ApiError(500, "CONFIG_ERROR", "overlap 时间字段未支持")
            clauses.append("%s IS NOT NULL AND %s IS NOT NULL" % (sf, ef))
            clauses.append("%s >= ? AND %s <= ?" % (ef, sf))
            sql_params.extend([start_dt.astimezone(CST).isoformat(timespec="seconds"),
                               end_dt.astimezone(CST).isoformat(timespec="seconds")])
            window_info = {"mode": "overlap", "start_field": sf, "end_field": ef,
                           "from": start_dt.isoformat(timespec="seconds"),
                           "to": end_dt.isoformat(timespec="seconds")}
        else:
            tf = params.get("time_field") or t.get("field")
            cl = {"published_at": "published_at", "updated_at": "updated_at",
                  "observed_at": "observed_at"}.get(tf)
            if not cl:
                raise ApiError(500, "CONFIG_ERROR", "point 时间字段未支持: %s" % tf)
            clauses.append("%s IS NOT NULL AND %s >= ? AND %s <= ?" % (cl, cl, cl))
            sql_params.extend([start_dt.astimezone(CST).isoformat(timespec="seconds"),
                               end_dt.astimezone(CST).isoformat(timespec="seconds")])
            window_info = {"mode": "point", "time_field": tf,
                           "from": start_dt.isoformat(timespec="seconds"),
                           "to": end_dt.isoformat(timespec="seconds")}
    where_sql = " AND ".join(clauses) if clauses else "1=1"
    # 水位先于条目读（见 InfoStore.latest_seq）：门铃至少一次语义，宁多拉不漏
    latest_seq = store.latest_seq()
    rows, total = store.query_rows(
        where_sql, sql_params, params["sort"], params["order"],
        limit=params["limit"] + 1,
    )
    truncated = len(rows) > params["limit"]
    rows = rows[:params["limit"]]
    # 字段白名单
    items = []
    for it in rows:
        filt = consumer.filter_item(it) if not consumer.admin else dict(it)
        # 对外不暴露内部 freshness 字段；sources 统一给
        items.append(filt)
    # source 新鲜度（受消费方 source 白名单限制；不够权限不返回）
    sources_out = {}
    vis_sources = [sid for sid in cfg["sources"] if consumer.allows_source(sid)]
    if source_id:
        vis_sources = [s for s in vis_sources if s == source_id]
    for sid in vis_sources:
        fr = store.freshness(cfg, sid, now=now)
        row = {
            "state": fr["state"],
            "last_success_at": fr["last_success_at"],
            "last_attempt_at": fr["last_attempt_at"],
            "age_s": fr["age_s"],
            "health_note": fr["health_note"],
            "sync_mode": fr["sync_mode"],
            "kind": fr["kind"],
        }
        if consumer.admin:
            row["last_error"] = fr["last_error"]
        if row["sync_mode"] == "rolling_window":
            row["scope_note"] = "已采集的最近条目，不等于完整目录；滚出窗口不代表上游删除"
        row["no_data"] = fr["state"] == "ok" and not any(
            it.get("source") == sid for it in items
        )
        sources_out[sid] = row
    return {
        "ok": True,
        "server_time": now,
        "query": {
            "preset": preset_name,
            "kind": kind_id,
            "source": source_id,
            "q": q,
            "status": statuses,
            "window": params["window"],
            "window_info": window_info,
            "sort": params["sort"],
            "order": params["order"],
            "limit": params["limit"],
        },
        "items": items,
        "count": len(items),
        "total": total,
        "truncated": truncated,
        "sources": sources_out,
        "latest_seq": latest_seq,
    }


def render_voice_answer(store, cfg, consumer, raw_params=None, preset_name=None, now=None,
                        max_items=3, max_chars=500):
    res = query_items(store, cfg, consumer, raw_params=raw_params,
                      preset_name=preset_name, now=now)
    if not res["items"]:
        return {"ok": True, "answer": "没有找到相关内容。", "count": 0,
                "truncated": False, "sources": res["sources"]}
    parts = []
    for it in res["items"][:max_items]:
        kind_id = it.get("kind")
        kcfg = cfg["kinds"].get(kind_id, {})
        line = _render_template(kcfg.get("voice_template") or "{title}：{summary}", it)
        if line:
            parts.append(line)
    extra = res["total"] - len(parts)
    answer = "；".join(parts)
    if extra > 0:
        answer += "（共 %d 条，这里列出前 %d 条）" % (res["total"], len(parts))
    if len(answer) > max_chars:
        answer = answer[:max_chars - 1] + "…"
    return {"ok": True, "answer": answer, "count": len(parts),
            "total": res["total"], "truncated": res["truncated"] or extra > 0,
            "sources": res["sources"]}
