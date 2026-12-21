#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""IH 管理接口只读转调层（重构阶段 1 / R1.2，方案 §3.2）。

- HISC 服务端拿自己的 env `HIS_INFO_ADMIN_TOKEN` 转调 IH 管理接口，
  结果原样回给浏览器；**浏览器永远接触不到 IH 的任何令牌**。
- IH 管理地址写在 HISC 配置 `console.ih_admin_base`（如 http://127.0.0.1:<admin_port>，
  端口按台账登记值填实例配置，不进代码）；未配置 → 503。
- 只放行白名单端点（与 IH admin 读端点同一张表），不接受任意路径转发；
  写转调仅两条固定路径（R2.4 提前落地，2026-12-21）：签发 `POST /api/ih/tokens`、
  吊销 `DELETE /api/ih/tokens/<id>`，body 由本层先做白名单校验再转发；
  IH 管理令牌只出现在服务端 env，签发响应里的新令牌明文只经浏览器显示一次（不落 HISC 审计）。
- 转调失败不吞：IH 不可达 502、超时 504，IH 自己的状态码原样透传。
"""

import json
import os
import re
import urllib.error
import urllib.request

# 只读转调白名单：/api/ih/<name> → IH /api/admin/<name>
IH_PROXY_PATHS = {
    "summary": "/api/admin/summary",
    "config": "/api/admin/config",
    "items": "/api/admin/items",
    "timeline": "/api/admin/timeline",
    "consumers": "/api/admin/consumers",
    "deliveries": "/api/admin/deliveries",
    "facts": "/api/admin/facts",
}
IH_TOKEN_ENV = "HIS_INFO_ADMIN_TOKEN"
DEFAULT_TIMEOUT_S = 10
# 写转调（令牌签发/吊销/修改 + 信息源显示名称）的本层白名单：与 IH 口径一致
ALLOWED_SCOPES = ("read", "write")
ALLOWED_SUBJECT_TYPES = ("consumer", "source")
SOURCE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
MAX_SOURCE_DISPLAY_NAME_LEN = 40
_JSON = "application/json; charset=utf-8"


def _json_bytes(status, obj):
    return status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), _JSON


def ih_settings(console_cfg):
    """从 console 配置节取 IH 管理地址与超时。"""
    return {
        "base": (console_cfg or {}).get("ih_admin_base") or "",
        "timeout": int((console_cfg or {}).get("ih_timeout_s", DEFAULT_TIMEOUT_S)),
    }


def _proxy_request(console_cfg, method, target_path, payload=None, query=""):
    """持 env 令牌对 IH 管理接口发一次请求；返回 (status, body_bytes, content_type)。

    不可达/超时归一成 502（超时语义由调用方不需要区分）；IH 业务错误码原样透传。"""
    settings = ih_settings(console_cfg)
    if not settings["base"]:
        return _json_bytes(503, {"error": "未配置 IH 管理地址（console.ih_admin_base）"})
    token = os.environ.get(IH_TOKEN_ENV, "")
    if not token:
        return _json_bytes(503, {"error": "未配置 %s，无法转调 IH" % IH_TOKEN_ENV})
    url = settings["base"].rstrip("/") + target_path
    if query:
        url += "?" + query
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    if data is not None:
        req.add_header("Content-Type", _JSON)
    try:
        with urllib.request.urlopen(req, timeout=settings["timeout"]) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type") or _JSON
    except urllib.error.HTTPError as exc:
        # IH 的业务错误（401/404/400…）原样透传，给页面展示
        try:
            body = exc.read()
        except OSError:
            body = b"{}"
        return exc.code, body, _JSON
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return _json_bytes(502, {"error": "IH 管理接口不可达：%s" % exc})


def proxy_get(console_cfg, name, query=""):
    """转调一次 GET。返回 (status, body_bytes, content_type)。

    name 必须在 IH_PROXY_PATHS 白名单内；query 是原始查询串（原样透传）。"""
    target_path = IH_PROXY_PATHS.get(name)
    if target_path is None:
        return _json_bytes(404, {"error": "未在只读白名单内：%s" % name})
    return _proxy_request(console_cfg, "GET", target_path, query=query)


def proxy_token_issue(console_cfg, payload):
    """签发令牌转调（R2.4 提前落地）：本层先白名单校验，再转发 IH 签发。

    响应体含新令牌明文（只显示一次），HISC 审计只记 id/主体/scope。"""
    if not isinstance(payload, dict):
        return _json_bytes(400, {"error": "请求体必须是 JSON 对象"})
    subject_type = payload.get("subject_type")
    subject_id = payload.get("subject_id")
    scope = payload.get("scope") or "read"
    label = payload.get("label") or ""
    if subject_type not in ALLOWED_SUBJECT_TYPES:
        return _json_bytes(400, {"error": "subject_type 只允许 consumer/source"})
    if not isinstance(subject_id, str) or not subject_id.strip() or len(subject_id) > 64:
        return _json_bytes(400, {"error": "subject_id 必填且不超过 64 字符"})
    if scope not in ALLOWED_SCOPES:
        return _json_bytes(400, {"error": "scope 只允许 read/write"})
    if not isinstance(label, str) or len(label) > 100:
        return _json_bytes(400, {"error": "label 必须是字符串且不超过 100 字符"})
    return _proxy_request(console_cfg, "POST", "/api/admin/tokens", payload={
        "subject_type": subject_type,
        "subject_id": subject_id.strip(),
        "scope": scope,
        "label": label,
    })


def proxy_token_revoke(console_cfg, token_id):
    """吊销令牌转调：token_id 必须是正整数；幂等语义由 IH 侧保证。"""
    try:
        token_id_int = int(token_id)
    except (TypeError, ValueError):
        return _json_bytes(400, {"error": "令牌 id 必须是整数"})
    if token_id_int <= 0:
        return _json_bytes(400, {"error": "令牌 id 必须是正整数"})
    return _proxy_request(console_cfg, "DELETE", "/api/admin/tokens/%d" % token_id_int)


def proxy_token_update(console_cfg, token_id, payload):
    """修改令牌转调（label / scope，2026-12-21）：本层校验后 PATCH 给 IH。

    - 只允许 label / scope；带 subject 等其他键直接 400（换绑语义 = 吊销重签）。
    - scope 由 read 提到 write 属提权，二次确认由页面负责；审计记 from/to。"""
    try:
        token_id_int = int(token_id)
    except (TypeError, ValueError):
        return _json_bytes(400, {"error": "令牌 id 必须是整数"})
    if token_id_int <= 0:
        return _json_bytes(400, {"error": "令牌 id 必须是正整数"})
    if not isinstance(payload, dict):
        return _json_bytes(400, {"error": "请求体必须是 JSON 对象"})
    unknown = set(payload.keys()) - {"label", "scope"}
    if unknown:
        return _json_bytes(400, {
            "error": "令牌只允许改 label/scope；%s 不可改（换绑请吊销后重签）"
                     % "/".join(sorted(unknown))})
    label = payload.get("label")
    scope = payload.get("scope")
    if label is None and scope is None:
        return _json_bytes(400, {"error": "label 与 scope 至少提供一个"})
    if label is not None and (not isinstance(label, str) or len(label) > 100):
        return _json_bytes(400, {"error": "label 必须是字符串且不超过 100 字符"})
    if scope is not None and scope not in ALLOWED_SCOPES:
        return _json_bytes(400, {"error": "scope 只允许 read/write"})
    clean = {}
    if label is not None:
        clean["label"] = label
    if scope is not None:
        clean["scope"] = scope
    return _proxy_request(console_cfg, "PATCH", "/api/admin/tokens/%d" % token_id_int,
                          payload=clean)


def proxy_source_update(console_cfg, source_id, payload):
    """信息源显示名称修改转调（2026-12-21）：本层校验后 PATCH 给 IH。

    - source_id 走 IH 同一套 ID 规则；body 只允许 display_name（字符串，≤40 字符，
      单行；空串 = 清空别名、回退内部 ID）。
    - 真正落盘/校验/审计在 IH 侧；HISC 只做转调与自己的操作审计。"""
    if not isinstance(source_id, str) or not SOURCE_ID_RE.match(source_id):
        return _json_bytes(400, {"error": "信息源 ID 不合法"})
    if not isinstance(payload, dict):
        return _json_bytes(400, {"error": "请求体必须是 JSON 对象"})
    unknown = set(payload.keys()) - {"display_name"}
    if unknown:
        return _json_bytes(400, {"error": "信息源只允许改 display_name；%s 不可改"
                                          % "/".join(sorted(unknown))})
    if "display_name" not in payload:
        return _json_bytes(400, {"error": "display_name 必填（空串=清空别名）"})
    raw_name = payload.get("display_name")
    if not isinstance(raw_name, str):
        return _json_bytes(400, {"error": "display_name 必须是字符串"})
    name = raw_name.strip()
    if len(name) > MAX_SOURCE_DISPLAY_NAME_LEN or any(ord(ch) < 32 for ch in name):
        return _json_bytes(400, {
            "error": "display_name 必须是 0..%d 字符的单行文本" % MAX_SOURCE_DISPLAY_NAME_LEN})
    return _proxy_request(console_cfg, "PATCH", "/api/admin/sources/%s" % source_id,
                          payload={"display_name": name})
