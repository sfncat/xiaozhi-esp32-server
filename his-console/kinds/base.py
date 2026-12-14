"""适配器基类：把「一类数据源」抽象成一个 kind。

约定
----
- kind 只负责：读自己的 spec、产出一个**统一的视图模型**、执行自己声明过的动作。
- kind 不认识业务名、不认识分组、不认识前端。同一 kind 可以被任意多条
  resource 复用（例如 10 个 HTTP 健康检查都用 kind=http_endpoint）。
- 视图模型字段固定：state / detail / metrics / sections / data。
"""

import json

import adapters

STATE_TONES = ("ok", "warn", "bad", "muted")


class Kind:
    name = ""          # 配置里的 kind 值
    label = ""         # 给人看的名字，/api/schema 会带出来
    params = {}        # 必填 spec 键 -> 类型名（str/int/list/bool）
    actions = {}       # 动作 id -> {label, readonly, confirm, note}
    summary = ""       # 一句话说明这个 kind 能接什么

    # ------------------------------------------------------------ lifecycle
    def build(self, res, ctx):
        raise NotImplementedError

    def action(self, res, action_id, ctx):
        return {"ok": False, "error": "该动作未实现"}

    # --------------------------------------------------------------- helpers
    def spec(self, res, key, default=None):
        return (res.get("spec") or {}).get(key, default)

    def make(self, res, state="ok", detail="", metrics=None, sections=None, data=None):
        return {
            "state": state,
            "detail": detail,
            "metrics": metrics or [],
            "sections": sections or [],
            "data": data or {},
        }

    def metric(self, label, value, tone="muted", hint=""):
        return {"label": label, "value": value, "tone": tone, "hint": hint}

    def log_section(self, title, lines, empty="（空）"):
        if isinstance(lines, (list, tuple)):
            text = "\n".join(str(x) for x in lines) if lines else empty
        else:
            text = str(lines or empty)
        return {"title": title, "type": "log", "text": text}

    def json_section(self, title, payload, cfg=None):
        try:
            text = json.dumps(payload, ensure_ascii=False, indent=2)
        except (TypeError, ValueError):
            text = str(payload)
        return {"title": title, "type": "json", "text": adapters.redact(text, cfg)}

    def table_section(self, title, columns, rows):
        return {
            "title": title,
            "type": "table",
            "columns": list(columns),
            "rows": [[("" if cell is None else str(cell)) for cell in row] for row in rows],
        }

    def kv_section(self, title, pairs):
        return {
            "title": title,
            "type": "kv",
            "rows": [[str(k), "" if v is None else str(v)] for k, v in pairs],
        }

    def list_section(self, title, items):
        return {"title": title, "type": "list", "items": [str(x) for x in items]}

    def missing(self, res, keys):
        """检查 spec 必填项；返回错误串或 None。"""
        errors = []
        for key in keys:
            if (res.get("spec") or {}).get(key) in (None, ""):
                errors.append("spec.{} 未配置".format(key))
        if errors:
            return "配置不完整：" + "；".join(errors)
        return None
