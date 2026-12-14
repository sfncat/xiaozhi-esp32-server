"""his-console 只读适配器。

原则：不建统一事件库、不改小智本体、不回显凭据。
所有外部动作都是只读查询或 dry-run；真实推送/启停不在一期范围。
"""

import ast
import hashlib
import hmac
import json
import os
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

MAX_TEXT = 4000


def load_config(path):
    with open(path, encoding="utf-8") as handle:
        cfg = json.load(handle)
    if not isinstance(cfg, dict):
        raise ValueError("配置文件顶层必须是 JSON 对象")
    return cfg


def redact(text, cfg=None):
    """把已知凭据与常见 token 形状替换掉，避免误回显。"""
    if text is None:
        return ""
    out = str(text)
    names = set()
    access = (cfg or {}).get("access", {}) if isinstance(cfg, dict) else {}
    for name in access.get("credential_envs", []) or []:
        if isinstance(name, str):
            names.add(name)
    for name in ("HIS_CONSOLE_PASSWORD_HASH", "HIS_CONSOLE_SESSION_SECRET", "XIAOZHI_MANAGER_SECRET"):
        names.add(name)
    for name in names:
        value = os.environ.get(name)
        if value and len(value) >= 4:
            out = out.replace(value, "***")
    out = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]+", r"\1***", out)
    out = re.sub(
        r"(?i)((?:token|secret|password|app_secret)\s*[:=]\s*)(?:\"[^\"]+\"|'[^']+'|\S+)",
        r"\1***",
        out,
    )
    return out


def _truncate(text):
    text = redact(text)
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n...(已截断)"


def run_command(argv, timeout=20, cfg=None):
    if not isinstance(argv, (list, tuple)) or not argv:
        return {"ok": False, "rc": -1, "stdout": "", "stderr": "命令为空"}
    try:
        proc = subprocess.run(
            [str(x) for x in argv],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
        )
        return {
            "ok": proc.returncode == 0,
            "rc": proc.returncode,
            "stdout": _truncate(proc.stdout),
            "stderr": _truncate(proc.stderr),
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "rc": -1, "stdout": "", "stderr": "命令超时（{}s）".format(timeout)}
    except OSError as exc:
        return {"ok": False, "rc": -1, "stdout": "", "stderr": redact(exc, cfg)}


def http_get(url, headers=None, timeout=5, cfg=None):
    try:
        req = urllib.request.Request(url, headers=headers or {}, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read(200000).decode("utf-8", "replace")
            return {"ok": True, "status": response.status, "body": _truncate(body)}
    except urllib.error.HTTPError as exc:
        body = exc.read(200000).decode("utf-8", "replace")
        return {"ok": False, "status": exc.code, "body": _truncate(body)}
    except Exception as exc:  # noqa: BLE001 - 网页需要把错误展示出来
        return {"ok": False, "status": 0, "body": redact(exc, cfg)}


def tail_file(path, lines=40, max_bytes=200000):
    if not path or not os.path.isfile(path):
        return []
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            raw = handle.read()
        text = raw.decode("utf-8", "replace")
        return text.splitlines()[-lines:]
    except OSError:
        return []


def probe_tcp(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError, TypeError):
        return False


def extract_plugin_functions(plugin_dir):
    """用 AST 读插件工具名，避免 import 重依赖，也不手抄名单。"""
    names = set()
    if not plugin_dir or not os.path.isdir(plugin_dir):
        return []
    for filename in sorted(os.listdir(plugin_dir)):
        if not filename.endswith(".py"):
            continue
        path = os.path.join(plugin_dir, filename)
        try:
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read(), filename=path)
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                call = decorator if isinstance(decorator, ast.Call) else None
                if call is None:
                    continue
                func = call.func
                is_register = (
                    isinstance(func, ast.Name) and func.id == "register_function"
                ) or (
                    isinstance(func, ast.Attribute) and func.attr == "register_function"
                )
                if not is_register:
                    continue
                value = None
                if call.args:
                    value = call.args[0]
                else:
                    for keyword in call.keywords:
                        if keyword.arg == "name":
                            value = keyword.value
                            break
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    names.add(value.value)
    return sorted(names)


# ---------------------------------------------------------------- subscriptions

def _subscription_status(item, cfg):
    result = {
        "id": item.get("id", ""),
        "name": item.get("name", item.get("id", "")),
        "kind": item.get("kind", ""),
        "enabled": bool(item.get("enabled", False)),
        "state": "disabled",
        "detail": "已在配置中关闭",
        "event_count": None,
        "cursors": {},
        "events_tail": [],
        "audit_tail": [],
        "preview": False,
    }
    if not result["enabled"]:
        return result
    result["preview"] = result["kind"] == "dailystack"

    run_dir = item.get("run_dir") or ""
    result["events_tail"] = tail_file(os.path.join(run_dir, "events.jsonl"), 20)
    result["audit_tail"] = tail_file(os.path.join(run_dir, "audit.log"), 20)

    if result["kind"] != "dailystack":
        result["state"] = "unsupported"
        result["detail"] = "该类订阅暂无适配器"
        return result

    config_path = item.get("config") or ""
    subscriber = item.get("subscriber_py") or ""
    if not os.path.isfile(config_path) or not os.path.isfile(subscriber):
        result["state"] = "error"
        result["detail"] = "配置或订阅器脚本不存在（检查部署路径）"
        return result

    python = item.get("python") or sys.executable
    proc = run_command(
        [python, subscriber, "--config", config_path, "--status"],
        timeout=15,
        cfg=cfg,
    )
    if not proc["ok"]:
        result["state"] = "error"
        result["detail"] = (proc["stderr"] or proc["stdout"] or "状态读取失败").strip()
        return result
    try:
        status = json.loads(proc["stdout"])
    except ValueError:
        result["state"] = "error"
        result["detail"] = "状态输出不是 JSON"
        return result
    result["state"] = "ok"
    result["detail"] = "游标与事件数读取成功"
    result["event_count"] = status.get("event_count")
    result["cursors"] = status.get("cursors", {})
    return result


def get_subscriptions(cfg):
    return [_subscription_status(item, cfg) for item in cfg.get("subscriptions", []) or []]


def preview_subscription(cfg, subscription_id):
    item = next(
        (x for x in cfg.get("subscriptions", []) or [] if x.get("id") == subscription_id), None
    )
    if item is None:
        return {"ok": False, "error": "订阅不存在"}
    if item.get("kind") != "dailystack":
        return {"ok": False, "error": "该类订阅不支持试跑"}
    if not item.get("enabled"):
        return {"ok": False, "error": "订阅已关闭"}
    config_path = item.get("config") or ""
    subscriber = item.get("subscriber_py") or ""
    if not os.path.isfile(config_path) or not os.path.isfile(subscriber):
        return {"ok": False, "error": "配置或订阅器脚本不存在"}
    python = item.get("python") or sys.executable
    proc = run_command(
        [python, subscriber, "--config", config_path, "--dry-run", "--once"],
        timeout=45,
        cfg=cfg,
    )
    proc["notice"] = "dry-run：不写游标、不写事件、不写审计"
    return proc


# --------------------------------------------------------------------- pushers

def build_preview_url(pusher):
    """拼 dry-run URL；任何 push 参数都在这里被剔除。"""
    base = pusher.get("base_url", "").rstrip("/")
    path = pusher.get("path") or ""
    if not base.startswith(("http://", "https://")):
        raise ValueError("base_url 必须是 http(s) 地址")
    query = {}
    for key, value in (pusher.get("params") or {}).items():
        if "push" not in str(key).lower():
            query[str(key)] = str(value)
    url_param = pusher.get("url_param")
    url_value = pusher.get("url_value")
    if url_param and url_value and "push" not in str(url_param).lower():
        query[str(url_param)] = str(url_value)
    # 再过一遍：即使 url_value 里夹带了 push 参数也剔除。
    query = {k: v for k, v in query.items() if "push" not in k.lower()}
    return base + path + ("?" + urllib.parse.urlencode(query) if query else "")


def _pusher_status(item, cfg):
    result = {
        "id": item.get("id", ""),
        "name": item.get("name", item.get("id", "")),
        "kind": item.get("kind", ""),
        "enabled": bool(item.get("enabled", False)),
        "state": "disabled",
        "detail": "已在配置中关闭",
        "log_tail": tail_file(item.get("log"), 30),
    }
    if not result["enabled"]:
        return result
    if item.get("kind") == "gateway":
        base = str(item.get("base_url", "")).rstrip("/")
        resp = http_get(base + "/health", timeout=3, cfg=cfg)
        result["state"] = "ok" if resp["ok"] and resp.get("status") == 200 else "error"
        result["detail"] = resp["body"].strip()[:300] or "无响应"
        try:
            result["preview_url"] = build_preview_url(item)
        except ValueError as exc:
            result["state"] = "error"
            result["detail"] = str(exc)
        return result
    if item.get("kind") == "script":
        argv = item.get("argv") or []
        target = argv[1] if len(argv) > 1 else ""
        result["state"] = "ok" if target and os.path.isfile(target) else "error"
        result["detail"] = "脚本存在，dry-run 可用" if result["state"] == "ok" else "脚本不存在"
        return result
    result["state"] = "unsupported"
    result["detail"] = "该类推送暂无适配器"
    return result


def get_pushers(cfg):
    return [_pusher_status(item, cfg) for item in cfg.get("pushers", []) or []]


def preview_pusher(cfg, pusher_id):
    item = next((x for x in cfg.get("pushers", []) or [] if x.get("id") == pusher_id), None)
    if item is None:
        return {"ok": False, "error": "推送规则不存在"}
    if not item.get("enabled"):
        return {"ok": False, "error": "推送规则已关闭"}
    if item.get("kind") == "gateway":
        try:
            url = build_preview_url(item)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        resp = http_get(url, timeout=20, cfg=cfg)
        return {
            "ok": resp["ok"],
            "url": url,
            "status": resp.get("status"),
            "body": resp["body"],
            "notice": "dry-run：URL 中不含 push 参数，不会真推",
        }
    if item.get("kind") == "script":
        argv = [
            str(x) for x in (item.get("argv") or [])
            if not str(x).lower().startswith("--push")
        ]
        if not argv:
            return {"ok": False, "error": "脚本命令为空"}
        proc = run_command(argv, timeout=45, cfg=cfg)
        proc["notice"] = "dry-run：已剔除 --push，不会真推"
        return proc
    return {"ok": False, "error": "该类推送不支持试跑"}


# ---------------------------------------------------------------------- access

def _mcp_summary(settings_path):
    result = {"configured": False, "servers": [], "error": None}
    if not settings_path or not os.path.isfile(settings_path):
        result["error"] = "MCP 配置不存在"
        return result
    try:
        with open(settings_path, encoding="utf-8") as handle:
            data = json.load(handle)
        servers = data.get("mcpServers", {})
        for key, value in servers.items():
            if not isinstance(value, dict):
                continue
            if "command" in value:
                transport = "stdio"
            elif str(value.get("type", "")).lower() in ("sse", "streamable-http"):
                transport = str(value.get("type", "")).lower()
            else:
                transport = "http"
            result["servers"].append({"name": key, "transport": transport})
        result["configured"] = True
        return result
    except (OSError, ValueError, TypeError) as exc:
        result["error"] = redact(exc)
        return result


def _catalog_summary(access, cfg):
    url = access.get("catalog_url")
    env_name = access.get("catalog_secret_env") or "XIAOZHI_MANAGER_SECRET"
    secret = os.environ.get(env_name)
    if not url or not secret:
        return {"configured": False, "ok": False, "servers": [], "detail": "未配置目录查询凭据"}
    token = hmac.new(secret.encode("utf-8"), b"shared-mcp-catalog:v1", hashlib.sha256).hexdigest()
    resp = http_get(url, headers={"Authorization": "Bearer " + token}, timeout=5, cfg=cfg)
    detail = resp["body"].strip()[:300]
    if not (resp["ok"] and resp.get("status") == 200):
        return {"configured": True, "ok": False, "servers": [], "detail": detail or "查询失败"}
    try:
        servers = json.loads(resp["body"])
        if not isinstance(servers, list):
            raise ValueError("返回不是数组")
        return {"configured": True, "ok": True, "servers": servers, "detail": "查询成功"}
    except (ValueError, TypeError):
        return {"configured": True, "ok": False, "servers": [], "detail": "目录返回不是 JSON 数组"}


def get_access(cfg):
    access = cfg.get("access", {}) or {}
    plugins = extract_plugin_functions(access.get("plugin_dir"))

    disabled = {"available": False, "servers": {}, "note": "未配置文件；如由 manager-api 下发，本页不读数据库"}
    disabled_path = access.get("disabled_tools_file")
    if disabled_path and os.path.isfile(disabled_path):
        try:
            with open(disabled_path, encoding="utf-8") as handle:
                data = json.load(handle)
            disabled = {"available": True, "servers": data if isinstance(data, dict) else {}}
        except (OSError, ValueError):
            disabled = {"available": False, "servers": {}, "note": "禁用工具文件读取失败"}

    ports = []
    for item in access.get("ports", []) or []:
        host = item.get("host")
        port = item.get("port")
        ports.append({
            "name": item.get("name", ""),
            "endpoint": "{}:{}".format(host, port),
            "open": probe_tcp(host, port) if host and port else False,
        })

    credentials = []
    for name in access.get("credential_envs", []) or []:
        if isinstance(name, str):
            credentials.append({"name": name, "present": bool(os.environ.get(name))})

    return {
        "plugins": {"count": len(plugins), "names": plugins,
                    "note": "插件顺序跨进程会变，本页按名称排序"},
        "mcp": _mcp_summary(access.get("mcp_settings")),
        "disabled_tools": disabled,
        "catalog": _catalog_summary(access, cfg),
        "ports": ports,
        "credentials": credentials,
    }


def get_audit(cfg, limit=100):
    result = []
    for name, path in (cfg.get("audit_files") or {}).items():
        result.append({"name": name, "path": path, "lines": tail_file(path, limit)})
    return result
