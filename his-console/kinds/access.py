"""接入面 kind：插件工具、MCP 配置、共享目录、凭据存在性。"""

import hashlib
import hmac
import json
import os

import adapters

from .base import Kind
from .registry import register


@register
class PluginDir(Kind):
    name = "plugin_dir"
    label = "插件工具目录"
    summary = "AST 扫 register_function，列出插件注册的工具名（不 import）"
    params = {"dir": "str"}
    actions = {}

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        directory = res["spec"]["dir"]
        names = adapters.extract_plugin_functions(directory)
        exists = os.path.isdir(directory)
        sections = []
        limit = int(res["spec"].get("max_list", 80))
        if names:
            sections.append(self.list_section("工具名单（前 {}）".format(limit), names[:limit]))
        return self.make(
            res,
            state="ok" if exists else "warn",
            detail=("{} 个工具".format(len(names)) if exists else "目录不存在"),
            metrics=[self.metric("工具数", len(names), "ok" if names else "muted"),
                     self.metric("目录", "存在" if exists else "缺失",
                                 "ok" if exists else "warn")],
            sections=sections,
            data={"count": len(names), "names": names},
        )


@register
class McpSettings(Kind):
    name = "mcp_settings"
    label = "MCP 配置"
    summary = "读 .mcp_server_settings.json，列出 mcpServers 与传输方式"
    params = {"path": "str"}
    actions = {}

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        path = res["spec"]["path"]
        if not os.path.isfile(path):
            # 文件不存在 = MCP 尚未启用，不是故障；判为「未知」而不是告警。
            return self.make(res, state="muted", detail="未配置（文件不存在）",
                             metrics=[self.metric("服务数", "未启用", "muted")])
        try:
            data = adapters.read_json(path)
        except (OSError, ValueError) as exc:
            return self.make(res, state="bad", detail="解析失败：" + adapters.redact(exc, ctx["cfg"]))
        servers = data.get("mcpServers") or {}
        rows = []
        for name, value in servers.items():
            if not isinstance(value, dict):
                continue
            if "command" in value:
                transport = "stdio"
            elif str(value.get("type", "")).lower() in ("sse", "streamable-http"):
                transport = str(value.get("type")).lower()
            else:
                transport = "http"
            rows.append([name, transport])
        return self.make(
            res,
            state="ok",
            detail="{} 个 MCP 服务".format(len(rows)),
            metrics=[self.metric("MCP 服务", len(rows), "ok" if rows else "muted")],
            sections=[self.table_section("服务", ("name", "transport"), rows)] if rows else [],
            data={"servers": [{"name": n, "transport": t} for n, t in rows]},
        )


@register
class McpCatalog(Kind):
    name = "mcp_catalog"
    label = "共享 MCP 目录"
    summary = "用 manager secret 签 Bearer 查 /internal/shared-mcp/catalog（只读）"
    params = {"url": "str", "secret_env": "str"}
    actions = {"probe": {"label": "查询目录", "readonly": True, "note": "只读 GET"}}

    def _fetch(self, res, ctx):
        spec = res["spec"]
        secret = os.environ.get(spec["secret_env"])
        if not secret:
            # 缺凭据 = 没资格判定，不是「服务坏了」；交给上层显示为未知。
            return {"ok": False, "missing_env": spec["secret_env"]}
        token = hmac.new(secret.encode("utf-8"), b"shared-mcp-catalog:v1",
                         hashlib.sha256).hexdigest()
        resp = adapters.http_get(
            spec["url"], headers={"Authorization": "Bearer " + token},
            timeout=int(spec.get("timeout", 5)), cfg=ctx["cfg"],
        )
        if not resp["ok"]:
            return {"ok": False, "error": (resp["body"] or "查询失败")[:200],
                    "status": resp.get("status")}
        try:
            servers = json.loads(resp["body"])
        except ValueError:
            return {"ok": False, "error": "目录返回不是 JSON"}
        if not isinstance(servers, list):
            return {"ok": False, "error": "目录返回不是数组"}
        return {"ok": True, "servers": servers}

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        result = self._fetch(res, ctx)
        if result.get("missing_env"):
            return self.make(res, state="muted",
                             detail="缺 {}，未探测".format(result["missing_env"]),
                             metrics=[self.metric("共享目录", "未探测", "muted")])
        if not result["ok"]:
            return self.make(res, state="bad", detail=result["error"],
                             metrics=[self.metric("共享目录", "不可用", "bad")])
        servers = result["servers"]
        rows = []
        for item in servers[:40]:
            if isinstance(item, dict):
                rows.append([item.get("name") or item.get("id") or "-",
                             item.get("transport") or item.get("type") or "-"])
            else:
                rows.append([str(item), "-"])
        return self.make(
            res,
            state="ok",
            detail="{} 个共享服务".format(len(servers)),
            metrics=[self.metric("共享 MCP", len(servers), "ok")],
            sections=[self.table_section("共享目录", ("name", "transport"), rows)] if rows else [],
            data={"servers": servers[:40]},
        )

    def action(self, res, action_id, ctx):
        if action_id != "probe":
            return {"ok": False, "error": "不支持的动作"}
        result = self._fetch(res, ctx)
        if result.get("missing_env"):
            return {"ok": False, "error": "缺环境变量 {}，无法探测".format(result["missing_env"])}
        if not result["ok"]:
            return {"ok": False, "error": result["error"]}
        return {"ok": True, "notice": "只读查询", "output": "{} 个共享服务".format(len(result["servers"]))}


@register
class EnvPresence(Kind):
    name = "env_presence"
    label = "凭据存在性"
    summary = "只看环境变量有没有值，永不回显内容"
    params = {"names": "list"}
    actions = {}

    def build(self, res, ctx):
        names = (res.get("spec") or {}).get("names") or []
        rows = [[name, "已配置" if os.environ.get(name) else "缺失"] for name in names]
        present = sum(1 for _, state in rows if state == "已配置")
        missing = [name for name, state in rows if state == "缺失"]
        return self.make(
            res,
            state="ok" if not missing else "warn",
            detail=("{} 个凭据已配置".format(present) if not missing
                    else "缺失 {} 个（不影响页面启动）".format(len(missing))),
            metrics=[self.metric("已配置", "{}/{}".format(present, len(rows)),
                                 "ok" if not missing else "warn")],
            sections=[self.table_section("环境变量", ("name", "状态"), rows)] if rows else [],
            data={"present": present, "total": len(rows), "missing": missing},
        )
