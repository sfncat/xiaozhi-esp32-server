"""订阅类 kind。目前只有 DailyStack（游标 + jsonl 事件 + 审计）。"""

import json
import os

import adapters

from .base import Kind
from .registry import register


@register
class DailyStackSubscriber(Kind):
    name = "dailystack_subscriber"
    label = "DailyStack 订阅器"
    summary = "调 subscriber.py --status 读游标/事件数；试跑走 --dry-run --once（不写盘）"
    params = {"python": "str", "subscriber_py": "str", "config": "str", "run_dir": "str"}
    actions = {
        "preview": {
            "label": "dry-run 试跑",
            "readonly": True,
            "note": "不写游标、不写事件、不写审计",
        }
    }

    def _status(self, res, ctx):
        spec = res.get("spec") or {}
        python = spec.get("python") or "python3"
        return adapters.run_command(
            [python, spec.get("subscriber_py", ""), "--config", spec.get("config", ""), "--status"],
            timeout=int(spec.get("status_timeout", 15)),
            cfg=ctx["cfg"],
        )

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        spec = res["spec"]
        run_dir = spec.get("run_dir") or ""
        events_path = spec.get("events_file") or os.path.join(run_dir, "events.jsonl")
        audit_path = spec.get("audit_path") or os.path.join(run_dir, "audit.log")

        metrics = []
        sections = []
        state, detail, data = "ok", "", {}

        if not os.path.isfile(spec["config"]) or not os.path.isfile(spec["subscriber_py"]):
            state = "bad"
            detail = "订阅器脚本或配置不存在（部署路径未就位）"
        else:
            proc = self._status(res, ctx)
            if not proc["ok"]:
                state = "bad"
                detail = (proc["stderr"] or proc["stdout"] or "状态读取失败").strip()[:200]
            else:
                try:
                    data = json.loads(proc["stdout"])
                except ValueError:
                    state = "bad"
                    detail = "状态输出不是 JSON"

        cursors = data.get("cursors") or {}
        cursor_bits = []
        for db_name, value in (cursors.items() if isinstance(cursors, dict) else []):
            seq = value.get("seq") if isinstance(value, dict) else value
            cursor_bits.append("{}={}".format(db_name, seq))
        metrics.append(self.metric("事件总数", data.get("event_count", "-"),
                                   "ok" if state == "ok" else "muted"))
        metrics.append(self.metric("游标", " · ".join(cursor_bits) or "-"))
        if data.get("mode"):
            metrics.append(self.metric("通道", data["mode"]))
        if data.get("cursor_updated_at"):
            metrics.append(self.metric("游标时间", data["cursor_updated_at"]))

        if state == "bad" and not detail:
            detail = "状态读取失败"
        elif state == "ok":
            detail = "订阅器状态读取成功"

        sections.append(self.log_section("最近事件", adapters.tail_file(events_path, 25, cfg=ctx["cfg"])))
        sections.append(self.log_section("最近审计", adapters.tail_file(audit_path, 25, cfg=ctx["cfg"])))
        return self.make(res, state=state, detail=detail, metrics=metrics,
                         sections=sections, data=data)

    def action(self, res, action_id, ctx):
        if action_id != "preview":
            return {"ok": False, "error": "不支持的动作"}
        missing = self.missing(res, ("python", "subscriber_py", "config"))
        if missing:
            return {"ok": False, "error": missing}
        spec = res["spec"]
        python = spec.get("python") or "python3"
        proc = adapters.run_command(
            [python, spec["subscriber_py"], "--config", spec["config"], "--dry-run", "--once"],
            timeout=int(spec.get("preview_timeout", 45)),
            cfg=ctx["cfg"],
        )
        proc["notice"] = "dry-run：只拉取并打印，不写游标/事件/审计"
        return proc
