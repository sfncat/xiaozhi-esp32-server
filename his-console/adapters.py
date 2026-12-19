"""his-console 通用工具层。

这一层不认识任何业务：只提供读文件、跑命令、发 HTTP、探端口、脱敏、
按路径取值这些原语。业务差异全部在 config.json 的 resources 里声明，
由 kinds/ 下的适配器 kind 兑现。
"""

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

MAX_TEXT = 4000
DEFAULT_SECRET_ENVS = (
    "HIS_CONSOLE_PASSWORD_HASH",
    "HIS_CONSOLE_SESSION_SECRET",
    "XIAOZHI_MANAGER_SECRET",
)


def load_config(path):
    with open(path, encoding="utf-8") as handle:
        cfg = json.load(handle)
    if not isinstance(cfg, dict):
        raise ValueError("配置文件顶层必须是 JSON 对象")
    return cfg


def secret_envs(cfg):
    names = set(DEFAULT_SECRET_ENVS)
    console = (cfg or {}).get("console", {}) if isinstance(cfg, dict) else {}
    for name in console.get("secret_envs", []) or []:
        if isinstance(name, str) and name:
            names.add(name)
    return sorted(names)


def redact(text, cfg=None):
    """把已知凭据值、Bearer/常见 token 形状替换掉，避免误回显。"""
    if text is None:
        return ""
    out = str(text)
    for name in secret_envs(cfg):
        value = os.environ.get(name)
        if value and len(value) >= 4:
            out = out.replace(value, "***")
    out = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]{4,}", r"\1***", out)
    out = re.sub(
        r"(?i)((?:token|secret|password|app_secret|authorization)\s*[:=]\s*)"
        r"(?:\"[^\"]+\"|'[^']+'|\S+)",
        r"\1***",
        out,
    )
    return out


def _truncate(text, cfg=None, max_text=MAX_TEXT):
    text = redact(text, cfg)
    return text if len(text) <= max_text else text[:max_text] + "\n...(已截断)"


def run_command(argv, timeout=20, cfg=None, allowed=None):
    """跑命令。allowed 只用于错误信息里区分"没配"和"跑失败"。"""
    if not isinstance(argv, (list, tuple)) or not argv:
        return {"ok": False, "rc": -1, "stdout": "", "stderr": "命令为空"}
    started = time.monotonic()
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
            "stdout": _truncate(proc.stdout, cfg),
            "stderr": _truncate(proc.stderr, cfg),
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False, "rc": -1, "stdout": "", "stderr": "命令超时（{}s）".format(timeout),
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
    except OSError as exc:
        return {"ok": False, "rc": -1, "stdout": "", "stderr": redact(exc, cfg), "duration_ms": 0}


def http_get(url, headers=None, timeout=5, cfg=None, expect=None, max_text=MAX_TEXT):
    started = time.monotonic()
    try:
        req = urllib.request.Request(url, headers=headers or {}, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read(200000).decode("utf-8", "replace")
            status = response.status
            return {
                "ok": expect is None or status == int(expect),
                "status": status,
                "body": _truncate(body, cfg, max_text),
                "latency_ms": int((time.monotonic() - started) * 1000),
            }
    except urllib.error.HTTPError as exc:
        body = exc.read(200000).decode("utf-8", "replace")
        return {
            "ok": False,
            "status": exc.code,
            "body": _truncate(body, cfg, max_text),
            "latency_ms": int((time.monotonic() - started) * 1000),
        }
    except Exception as exc:  # noqa: BLE001 - 控制台要看到失败原因
        return {
            "ok": False, "status": 0, "body": redact(exc, cfg),
            "latency_ms": int((time.monotonic() - started) * 1000),
        }


def http_post(url, payload=None, headers=None, timeout=10, cfg=None, max_text=MAX_TEXT):
    """POST 一个 JSON 体；返回形状与 http_get 对齐（body 已脱敏截断）。"""
    started = time.monotonic()
    try:
        body = json.dumps(payload if payload is not None else {}).encode("utf-8")
        merged = {"Content-Type": "application/json; charset=utf-8"}
        merged.update(headers or {})
        req = urllib.request.Request(url, data=body, headers=merged, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read(200000).decode("utf-8", "replace")
            return {
                "ok": 200 <= response.status < 300,
                "status": response.status,
                "body": _truncate(raw, cfg, max_text),
                "latency_ms": int((time.monotonic() - started) * 1000),
            }
    except urllib.error.HTTPError as exc:
        raw = exc.read(200000).decode("utf-8", "replace")
        return {
            "ok": False,
            "status": exc.code,
            "body": _truncate(raw, cfg, max_text),
            "latency_ms": int((time.monotonic() - started) * 1000),
        }
    except Exception as exc:  # noqa: BLE001 - 控制台要看到失败原因
        return {"ok": False, "status": 0, "body": redact(exc, cfg),
                "latency_ms": int((time.monotonic() - started) * 1000)}


def write_json_atomic(path, obj):
    """原子写一个 600 的 JSON 文件（写控制文件等用）；返回 True，失败抛 OSError。"""
    path = str(path)
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".ctl-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return True


def tail_file(path, lines=40, max_bytes=200000, cfg=None):
    if not path or not os.path.isfile(path):
        return []
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            raw = handle.read()
        text = raw.decode("utf-8", "replace")
        return [redact(line, cfg) for line in text.splitlines()[-int(lines):]]
    except (OSError, ValueError):
        return []


def read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def count_lines(path, scan_bytes=4000000):
    """数行数但只读尾部，避免大 jsonl 拖慢页面。"""
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            offset = max(0, size - scan_bytes)
            handle.seek(offset)
            raw = handle.read()
        lines = raw.count(b"\n")
        if offset > 0:
            return lines  # 只给尾部近似值
        return lines + (0 if raw.endswith(b"\n") else 1)
    except OSError:
        return None


def probe_tcp(host, port, timeout=1.0):
    started = time.monotonic()
    try:
        with socket.create_connection((str(host), int(port)), timeout=timeout):
            return True, int((time.monotonic() - started) * 1000)
    except (OSError, ValueError, TypeError):
        return False, int((time.monotonic() - started) * 1000)


def extract_plugin_functions(plugin_dir):
    """用 AST 读插件工具名，避免 import 重依赖，也不手抄名单。"""
    import ast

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
                value = call.args[0] if call.args else None
                if value is None:
                    for keyword in call.keywords:
                        if keyword.arg == "name":
                            value = keyword.value
                            break
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    names.add(value.value)
    return sorted(names)


def strip_forbidden(argv, flags=("--push",)):
    """去掉任何形如 --push / --push=1 的参数；配置给的 argv 不可信。"""
    if not isinstance(argv, (list, tuple)):
        return []
    banned = tuple(str(f).lower().rstrip("=") for f in flags or ("--push",))
    kept = []
    for arg in argv:
        text = str(arg)
        lowered = text.lower()
        if any(lowered == b or lowered.startswith(b + "=") for b in banned):
            continue
        kept.append(text)
    return kept


def path_get(data, path, default=None):
    """按 "a.b.0.c" 取值，取不到返回 default。前端只认这个约定。"""
    if not path:
        return data if data is not None else default
    current = data
    for part in str(path).split("."):
        if part == "":
            continue
        if isinstance(current, dict):
            current = current.get(part, default)
        elif isinstance(current, (list, tuple)):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return default
        else:
            return default
        if current is default:
            return default
    return current


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def clock():
    return time.strftime("%H:%M:%S", time.localtime())
