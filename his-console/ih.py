#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""IH 管理接口只读转调层（重构阶段 1 / R1.2，方案 §3.2）。

- HISC 服务端拿自己的 env `HIS_INFO_ADMIN_TOKEN` 转调 IH 管理接口，
  结果原样回给浏览器；**浏览器永远接触不到 IH 的任何令牌**。
- IH 管理地址写在 HISC 配置 `console.ih_admin_base`（如 http://127.0.0.1:<admin_port>，
  端口按台账登记值填实例配置，不进代码）；未配置 → 503。
- 只放行只读端点白名单（与 IH admin.ADMIN_READ_PATHS 同一张表），不接受任意路径转发；
  阶段 2 的写操作（PUT/DELETE/POST 配置）在 R2.4 按同一模式另行加白。
- 转调失败不吞：IH 不可达 502、超时 504，IH 自己的状态码原样透传。
"""

import json
import os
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


def ih_settings(console_cfg):
    """从 console 配置节取 IH 管理地址与超时。"""
    return {
        "base": (console_cfg or {}).get("ih_admin_base") or "",
        "timeout": int((console_cfg or {}).get("ih_timeout_s", DEFAULT_TIMEOUT_S)),
    }


def proxy_get(console_cfg, name, query=""):
    """转调一次 GET。返回 (status, body_bytes, content_type)。

    name 必须在 IH_PROXY_PATHS 白名单内；query 是原始查询串（原样透传）。"""
    target_path = IH_PROXY_PATHS.get(name)
    if target_path is None:
        return 404, json.dumps({"error": "未在只读白名单内：%s" % name},
                               ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8"
    settings = ih_settings(console_cfg)
    if not settings["base"]:
        return 503, json.dumps({"error": "未配置 IH 管理地址（console.ih_admin_base）"},
                               ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8"
    token = os.environ.get(IH_TOKEN_ENV, "")
    if not token:
        return 503, json.dumps({"error": "未配置 %s，无法转调 IH" % IH_TOKEN_ENV},
                               ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8"
    url = settings["base"].rstrip("/") + target_path
    if query:
        url += "?" + query
    req = urllib.request.Request(url, method="GET")
    req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=settings["timeout"]) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type") or \
                "application/json; charset=utf-8"
    except urllib.error.HTTPError as exc:
        # IH 的业务错误（401/404/400…）原样透传，给页面展示
        try:
            body = exc.read()
        except OSError:
            body = b"{}"
        return exc.code, body, "application/json; charset=utf-8"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 502, json.dumps({"error": "IH 管理接口不可达：%s" % exc},
                               ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8"
