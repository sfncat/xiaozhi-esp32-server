"""HIS 统一通知出口（feishu_gateway/notifier.py）的只读视图。

不重放 outbox、不真推：这里只看审计、看 outbox 积压、看价目表、探上游可达。
"""

import os

import adapters

from .base import Kind
from .registry import register


@register
class NoticeGateway(Kind):
    name = "notice_gateway"
    label = "HIS 通知出口"
    summary = "读 notifier 的审计/outbox/价目表并可探上游；不做重放、不发通知"
    params = {"audit_path": "str"}
    actions = {
        "probe": {"label": "探上游", "readonly": True, "note": "只 GET 上游只读端点"},
    }

    def _price_rows(self, path):
        if not path or not os.path.isfile(path):
            return [], None
        try:
            data = adapters.read_json(path)
        except (OSError, ValueError):
            return [], "价目表不是合法 JSON"
        rows = []
        slots = data.get("sources") if isinstance(data, dict) and "sources" in data else data
        if isinstance(slots, dict):
            for source, value in slots.items():
                if isinstance(value, (list, tuple, dict)):
                    rows.append([source, len(value), type(value).__name__])
                else:
                    rows.append([source, 1, "scalar"])
        return rows, None

    def build(self, res, ctx):
        spec = res.get("spec") or {}
        audit_path = spec.get("audit_path") or ""
        outbox_path = spec.get("outbox_path") or ""
        prices_path = spec.get("prices_path") or ""
        probe_url = spec.get("probe_url") or ""

        metrics, sections = [], []
        state, detail = "ok", ""

        audit_tail = adapters.tail_file(audit_path, int(spec.get("audit_lines", 30)), cfg=ctx["cfg"])
        audit_count = adapters.count_lines(audit_path)
        if not audit_path or not os.path.isfile(audit_path):
            state = "warn"
            detail = "审计文件不存在（出口可能未部署或尚未推送）"
            metrics.append(self.metric("审计", "缺失", "warn"))
        else:
            metrics.append(self.metric("审计条数", audit_count if audit_count is not None else "-"))
            detail = "审计读取成功"

        outbox_count = adapters.count_lines(outbox_path) if outbox_path else None
        if outbox_path:
            metrics.append(self.metric(
                "待补发(outbox)", outbox_count if outbox_count is not None else 0,
                "warn" if outbox_count else "ok",
                "双通道都失败才会积压" if outbox_count else "",
            ))

        rows, price_error = self._price_rows(prices_path)
        if prices_path:
            metrics.append(self.metric("价目表来源", len(rows), "ok" if rows else "muted", price_error or ""))
            if rows:
                sections.append(self.table_section("价目表（跨源比价槽）",
                                                   ("source", "条目", "类型"), rows))

        if probe_url:
            resp = adapters.http_get(probe_url, timeout=int(spec.get("probe_timeout", 5)), cfg=ctx["cfg"])
            tone = "ok" if resp["ok"] else "bad"
            metrics.append(self.metric("上游", resp.get("status") or "不可达", tone,
                                       "{}ms".format(resp.get("latency_ms", "-"))))
            if not resp["ok"]:
                state = "warn" if state == "ok" else state
                detail = (detail + " · " if detail else "") + "上游不可达"

        sections.append(self.log_section("最近通知审计", audit_tail))
        sections.append(self.log_section(
            "outbox 尾部", adapters.tail_file(outbox_path, 8, cfg=ctx["cfg"]), empty="（空，无积压）"
        ))
        return self.make(res, state=state, detail=detail, metrics=metrics,
                         sections=sections, data={"audit_lines": audit_count,
                                                 "outbox_pending": outbox_count,
                                                 "price_sources": len(rows)})

    def action(self, res, action_id, ctx):
        if action_id != "probe":
            return {"ok": False, "error": "不支持的动作"}
        url = (res.get("spec") or {}).get("probe_url")
        if not url:
            return {"ok": False, "error": "spec.probe_url 未配置"}
        resp = adapters.http_get(url, timeout=int((res.get("spec") or {}).get("probe_timeout", 5)),
                                 cfg=ctx["cfg"])
        return {
            "ok": resp["ok"],
            "notice": "只读探测，不会发通知",
            "data": {"status": resp.get("status"), "latency_ms": resp.get("latency_ms")},
            "output": resp["body"],
        }
