"""HIS InfoHub 的只读健康/来源卡。

只做只读 GET：
- `/health`（公开）：版本/模式/存活；
- `/api/info/sources`（Bearer 管理令牌 `HIS_INFO_CONSOLE_TOKEN`，只读）：各来源
  freshness / 最近成功 / 有效与总条目数 / 健康备注。
不展示令牌值、不打印请求头；源不可达或令牌缺失降级到 muted/warn/bad，不判成假故障。
"""

from __future__ import annotations

import json
import os
import urllib.parse

import adapters

from .base import Kind
from .registry import register

DEFAULT_TOKEN_ENV = "HIS_INFO_CONSOLE_TOKEN"


@register
class InfoHub(Kind):
    name = "info_hub"
    label = "HIS InfoHub"
    summary = "读 InfoHub 健康 + 来源新鲜度/条目数（只读；不推送/不改数据）"
    params = {"base_url": "str"}
    actions = {}

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        spec = res.get("spec") or {}
        base = str(spec.get("base_url") or "").rstrip("/")
        timeout = int(spec.get("timeout", 5))
        cfg = ctx["cfg"]

        metrics = []
        sections = []
        data = {}
        state = "ok"
        detail = ""

        health_resp = adapters.http_get(
            base + "/health", timeout=timeout, cfg=cfg, expect=200
        )
        health_json = None
        if health_resp.get("ok"):
            try:
                health_json = json.loads(health_resp.get("body") or "")
            except (TypeError, ValueError):
                health_json = None
        if isinstance(health_json, dict):
            metrics.append(self.metric(
                "健康", health_resp.get("status"), "ok",
                "{}ms".format(health_resp.get("latency_ms", "-")),
            ))
            metrics.append(self.metric("版本", health_json.get("version") or "-"))
            mode = health_json.get("mode") or "-"
            metrics.append(self.metric("模式", mode, "warn" if mode == "production" else "muted"))
            detail = "InfoHub {}（{}）".format(
                health_json.get("version") or "-", mode
            )
        else:
            state = "bad"
            detail = "InfoHub 健康检查失败：{}".format(
                health_resp.get("status") or str(health_resp.get("body") or "")[:80]
            )
            metrics.append(self.metric(
                "健康", health_resp.get("status") or "不可达", "bad"
            ))

        token_env = str(spec.get("token_env") or DEFAULT_TOKEN_ENV)
        token = os.environ.get(token_env, "")
        if not token:
            metrics.append(self.metric("令牌", "未配置", "muted", token_env))
            if state == "ok":
                state = "muted"
                detail += " · 未配置令牌（{}），来源未探测".format(token_env)
            sections.append(self.json_section(
                "健康", health_json if isinstance(health_json, dict)
                else {"error": adapters.redact(health_resp.get("body") or "unreachable", cfg)},
                cfg,
            ))
            return self.make(res, state=state, detail=detail, metrics=metrics,
                             sections=sections, data={"health": health_json or {}})

        metrics.append(self.metric("令牌", "已配置", "ok", token_env))
        sources_resp = adapters.http_get(
            base + "/api/info/sources",
            headers={"Authorization": "Bearer " + token},
            timeout=timeout, cfg=cfg, expect=200,
        )
        sources = []
        parse_error = None
        if sources_resp.get("ok"):
            try:
                payload = json.loads(sources_resp.get("body") or "")
            except (TypeError, ValueError):
                payload = None
                parse_error = "源列表不是合法 JSON（或响应被截断）"
            if payload is not None:
                if (isinstance(payload, dict) and payload.get("ok")
                        and isinstance(payload.get("sources"), list)):
                    sources = [s for s in payload["sources"] if isinstance(s, dict)]
                else:
                    parse_error = "源列表响应结构异常"
        else:
            parse_error = "源列表不可达/HTTP {}".format(
                sources_resp.get("status") or 0
            )

        source_counts = {}
        if parse_error:
            metrics.append(self.metric("来源探测", "失败", "warn"))
            if state == "ok":
                state = "warn"
                detail += " · " + parse_error
            sections.append(self.log_section(
                "源列表错误",
                adapters.redact(sources_resp.get("body") or parse_error, cfg),
            ))
        else:
            rows = []
            for src in sources:
                fr = str(src.get("freshness") or "unknown")
                source_counts[fr] = source_counts.get(fr, 0) + 1
                counts = src.get("counts") if isinstance(src.get("counts"), dict) else {}
                item_counts = (
                    "{}/{}".format(counts.get("active", "-"), counts.get("total", "-"))
                    if counts else "-"
                )
                age = src.get("age_s")
                rows.append([
                    src.get("display_name") or src.get("id") or "-",
                    src.get("kind") or "-",
                    src.get("sync_mode") or "-",
                    fr,
                    src.get("last_success_at") or "-",
                    "-" if age is None else age,
                    item_counts,
                    src.get("health_note") or src.get("scope_note") or "",
                ])
            total_sources = len(rows)
            ok_sources = source_counts.get("ok", 0)
            metrics.append(self.metric("来源数", total_sources))
            metrics.append(self.metric(
                "正常来源", ok_sources,
                "ok" if total_sources and ok_sources == total_sources
                else ("muted" if not total_sources else "warn"),
            ))
            others = {k: v for k, v in source_counts.items() if k != "ok"}
            if others:
                metrics.append(self.metric(
                    "待关注",
                    ", ".join("{}={}".format(k, v) for k, v in sorted(others.items())),
                    "warn",
                ))
                if state == "ok":
                    state = "warn"
                    detail += " · 有来源非 ok"
            if not rows and state == "ok":
                state = "warn"
                detail += " · 无可见来源"
            sections.append(self.table_section(
                "来源健康（只读）",
                ("来源", "kind", "同步", "新鲜度", "最近成功", "年龄s", "有效/总条目", "备注"),
                rows,
            ))
        data = {"health": health_json or {}, "sources": sources,
                "source_counts": source_counts}
        return self.make(res, state=state, detail=detail, metrics=metrics,
                         sections=sections, data=data)


@register
class InfoHubItems(Kind):
    name = "info_hub_items"
    label = "InfoHub 条目列表"
    summary = "读取 InfoHub 通用只读列表（管理令牌；最多 50 条，不写/不推）"
    params = {"base_url": "str"}
    actions = {}

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        spec = res.get("spec") or {}
        base = str(spec.get("base_url") or "").rstrip("/")
        token_env = str(spec.get("token_env") or DEFAULT_TOKEN_ENV)
        token = os.environ.get(token_env, "")
        if not token:
            return self.make(res, state="muted", detail="未配置令牌（%s），未查询条目" % token_env,
                             metrics=[self.metric("令牌", "未配置", "muted", token_env)])
        try:
            limit = max(1, min(int(spec.get("limit", 20)), 50))
        except (TypeError, ValueError):
            limit = 20
        params = {"limit": limit, "status": str(spec.get("status") or "active")}
        if spec.get("kind"):
            params["kind"] = str(spec["kind"])
        if spec.get("window"):
            params["window"] = str(spec["window"])
        url = base + "/api/info/query?" + urllib.parse.urlencode(params)
        cfg = ctx["cfg"]
        resp = adapters.http_get(
            url, headers={"Authorization": "Bearer " + token},
            timeout=int(spec.get("timeout", 5)), cfg=cfg, expect=200, max_text=120000,
        )
        if not resp.get("ok"):
            return self.make(res, state="warn",
                             detail="条目查询失败（HTTP %s）" % (resp.get("status") or 0),
                             metrics=[self.metric("条目查询", "失败", "warn")],
                             sections=[self.log_section("错误", adapters.redact(resp.get("body") or "", cfg))])
        try:
            payload = json.loads(resp.get("body") or "")
        except (TypeError, ValueError):
            return self.make(res, state="warn", detail="条目响应不是合法 JSON（或过长）")
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return self.make(res, state="warn", detail="条目响应结构异常")
        rows = []
        for it in items:
            if not isinstance(it, dict):
                continue
            attrs = it.get("attributes") if isinstance(it.get("attributes"), dict) else {}
            rows.append([
                it.get("source") or "-", it.get("kind") or "-",
                it.get("title") or "-", it.get("summary") or "-",
                it.get("status") or "-", it.get("updated_at") or "-",
                ", ".join("%s=%s" % (k, v) for k, v in list(attrs.items())[:6]),
            ])
        truncated = bool(payload.get("truncated")) if isinstance(payload, dict) else False
        metrics = [
            self.metric("条目数", len(rows)),
            self.metric("总数", payload.get("total", len(rows)) if isinstance(payload, dict) else len(rows)),
            self.metric("截断", "是" if truncated else "否", "warn" if truncated else "ok"),
        ]
        sections = [self.table_section(
            "InfoHub 条目（只读）",
            ("来源", "kind", "标题", "摘要", "状态", "更新时间", "属性"), rows)]
        return self.make(res, state="ok", detail="返回 %d 条%s" % (len(rows), "（已截断）" if truncated else ""),
                         metrics=metrics, sections=sections,
                         data={"items": items, "count": len(rows), "truncated": truncated})


@register
class InfoHubFacts(Kind):
    """InfoHub fact 事件历史只读卡（签认单 §4.2：仅管理令牌；since 是筛选不是游标，
    truncated 不称回放；不展示「当前故障」——本卡只列已入库的历史事件）。"""

    name = "info_hub_facts"
    label = "InfoHub fact 历史"
    summary = "读取 InfoHub fact 事件历史（管理令牌只读；最多 50 条；不写/不推/不判当前故障）"
    params = {"base_url": "str"}
    actions = {}

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        spec = res.get("spec") or {}
        base = str(spec.get("base_url") or "").rstrip("/")
        token_env = str(spec.get("token_env") or DEFAULT_TOKEN_ENV)
        token = os.environ.get(token_env, "")
        if not token:
            return self.make(res, state="muted",
                             detail="未配置令牌（%s），未查询 fact 历史" % token_env,
                             metrics=[self.metric("令牌", "未配置", "muted", token_env)])
        try:
            limit = max(1, min(int(spec.get("limit", 20)), 50))
        except (TypeError, ValueError):
            limit = 20
        params = {"limit": limit}
        if spec.get("source"):
            params["source"] = str(spec["source"])
        if spec.get("level"):
            params["level"] = str(spec["level"])
        url = base + "/api/info/facts?" + urllib.parse.urlencode(params)
        cfg = ctx["cfg"]
        resp = adapters.http_get(
            url, headers={"Authorization": "Bearer " + token},
            timeout=int(spec.get("timeout", 5)), cfg=cfg, expect=200, max_text=120000,
        )
        if not resp.get("ok"):
            return self.make(res, state="warn",
                             detail="fact 历史查询失败（HTTP %s）" % (resp.get("status") or 0),
                             metrics=[self.metric("查询", "失败", "warn")],
                             sections=[self.log_section("错误", adapters.redact(resp.get("body") or "", cfg))])
        try:
            payload = json.loads(resp.get("body") or "")
        except (TypeError, ValueError):
            return self.make(res, state="warn", detail="fact 历史响应不是合法 JSON（或过长）")
        facts = payload.get("facts") if isinstance(payload, dict) else None
        if not isinstance(facts, list):
            return self.make(res, state="warn", detail="fact 历史响应结构异常")
        rows = []
        for f in facts:
            if not isinstance(f, dict):
                continue
            pl = f.get("payload") if isinstance(f.get("payload"), dict) else {}
            rows.append([
                f.get("ts") or "-",
                f.get("occurred_at") or "-",
                f.get("source") or "-",
                f.get("type") or "-",
                pl.get("level") or "-",
                pl.get("title") or "-",
                pl.get("node") or "-",
                f.get("id") or "-",
            ])
        truncated = bool(payload.get("truncated")) if isinstance(payload, dict) else False
        metrics = [
            self.metric("事件数", len(rows)),
            self.metric("截断", "是" if truncated else "否", "warn" if truncated else "ok"),
        ]
        filters = [v for v in (params.get("source"), params.get("level")) if v]
        if filters:
            metrics.append(self.metric("筛选", " / ".join(filters), "muted"))
        sections = [self.table_section(
            "fact 事件历史（只读；since 为筛选条件，非回放游标）",
            ("入库", "发生", "来源", "type", "级", "标题", "节点", "id"), rows)]
        return self.make(res, state="ok",
                         detail="返回 %d 条%s" % (len(rows), "（已截断）" if truncated else ""),
                         metrics=metrics, sections=sections,
                         data={"facts": facts, "count": len(rows), "truncated": truncated})


@register
class InfoHubAdmin(Kind):
    """InfoHub 受限来源手动同步（写动作；评审 P0-4 / 方案 §4.3）。

    向 InfoHub 的 `/api/info/admin/sync` 请求同步指定来源（缺省=全部启用源）。
    - 独立令牌（默认 HIS_INFO_SYNC_TOKEN），不复用查询 / fact / 投递凭据；
    - 归属侧默认关闭（admin_sync.enabled），并受 allowed_sources 白名单约束；
    - **不触发任何正式投递**（InfoHub 侧同步只入库，投递走独立闸门）。
    """

    name = "info_hub_admin"
    label = "InfoHub 管理同步"
    summary = "向 InfoHub 请求受限来源的手动同步（写动作；不触发投递）"
    params = {"base_url": "str"}
    actions = {
        "sync": {"label": "手动同步", "readonly": False, "confirm": True,
                  "note": "向 InfoHub 请求同步指定来源；不触发正式投递"},
    }

    def _token(self, spec):
        return os.environ.get(str(spec.get("token_env") or "HIS_INFO_SYNC_TOKEN"), "")

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        spec = res.get("spec") or {}
        base = str(spec.get("base_url") or "").rstrip("/")
        token_env = str(spec.get("token_env") or "HIS_INFO_SYNC_TOKEN")
        token = self._token(spec)
        sources = [str(s) for s in (spec.get("sources") or []) if str(s)]
        metrics = [
            self.metric("入口", base + "/api/info/admin/sync"),
            self.metric("来源", ", ".join(sources) or "全部启用"),
            self.metric("令牌", "已配置" if token else "未配置",
                        "ok" if token else "muted", token_env),
        ]
        if not token:
            return self.make(res, state="muted",
                             detail="未配置同步令牌（%s），无法发起同步" % token_env,
                             metrics=metrics)
        return self.make(res, state="ok", detail="就绪（写动作，需 allow_write 与二次确认）",
                         metrics=metrics)

    def action(self, res, action_id, ctx):
        if action_id != "sync":
            return {"ok": False, "error": "不支持的动作"}
        spec = res.get("spec") or {}
        base = str(spec.get("base_url") or "").rstrip("/")
        token_env = str(spec.get("token_env") or "HIS_INFO_SYNC_TOKEN")
        token = self._token(spec)
        if not token:
            return {"ok": False, "error": "未配置同步令牌（%s）" % token_env}
        payload = {}
        sources = [str(s) for s in (spec.get("sources") or []) if str(s)]
        if sources:
            payload["sources"] = sources
        resp = adapters.http_post(
            base + "/api/info/admin/sync", payload=payload,
            headers={"Authorization": "Bearer " + token},
            timeout=int(spec.get("timeout", 30)), cfg=ctx["cfg"],
        )
        out = {
            "ok": bool(resp.get("ok")),
            "status": resp.get("status"),
            "notice": "已请求 InfoHub 同步；不触发正式投递",
            "output": resp.get("body"),
        }
        if not resp.get("ok"):
            out["error"] = "同步请求失败（HTTP %s）" % (resp.get("status") or 0)
        return out
