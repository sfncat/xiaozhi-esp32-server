"""配置层：校验 + 归一化 + 生成视图模型。

配置文件是唯一真相。新增一个业务 = 在 resources 里加一条：

    {"id": "my-biz", "name": "我的业务", "group": "push",
     "kind": "http_endpoint", "spec": {"url": "http://..."}}

不改 Python、不改前端。只有出现「新的一类数据源」时，才需要在 kinds/ 加一个
Kind 子类；那也只是加文件，不是改页面。
"""

import json
import os
import time
from datetime import datetime

import adapters
import kinds.registry as registry

STATE_ORDER = {"bad": 0, "warn": 1, "error": 1, "ok": 2, "muted": 3, "disabled": 4}
DEFAULT_CONSOLE = {
    "bind": "127.0.0.1",
    "port": 10070,
    "session_hours": 8,
    "title": "HIS 业务管理台",
    "subtitle": "配置驱动 · HIS 业务管理台",
    "allow_actions": ["probe", "preview", "dry-run"],
    "allow_write": False,
    "cache_seconds": 8,
    "secret_envs": [],
    # —— A2 只读摘要框架：响应体积与字段暴露面约束（评审 P0-6）——
    # 单条 section 的行数 / 文本上限，整体响应字节上限，超预算时按顺序丢 sections、metrics。
    "max_section_rows": 200,
    "max_section_text": 8000,
    "max_view_bytes": 262144,
    "stale_after_s": 86400,
    # —— B2 操作审计：意图/结果成对落盘，超行数轮转；写不进就不执行 ——
    "operations_max_records": 2000,
    "login_max_failures": 5,
    "login_window_s": 60,
    # —— D2 告警出口：全部飞书；该级别再加送 HB ——
    "alert_hb_level": "high",
    # —— R1.2 IH 信息流只读数据源（转调层）：地址按台账登记的管理端口填实例配置 ——
    "ih_admin_base": "",
    "ih_timeout_s": 10,
}


def load(path):
    cfg = adapters.load_config(path)
    cfg["console"] = {**DEFAULT_CONSOLE, **(cfg.get("console") or {})}
    return cfg


def _stringify(value):
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return "{:.1f}".format(value)
    if isinstance(value, (list, tuple)):
        return ", ".join(_stringify(x) for x in value) if value else "-"
    if isinstance(value, dict):
        return ", ".join("{}={}".format(k, _stringify(v)) for k, v in list(value.items())[:6])
    return str(value)


def validate(cfg):
    """返回问题列表；有问题也能起服务，页面上会显示「配置体检」。"""
    errors = []
    groups = cfg.get("groups")
    if not isinstance(groups, list) or not groups:
        errors.append({"scope": "groups", "message": "至少需要一个分组"})
        groups = []
    group_ids = set()
    for item in groups:
        if not isinstance(item, dict) or not item.get("id"):
            errors.append({"scope": "groups", "message": "分组缺少 id"})
            continue
        if item["id"] in group_ids:
            errors.append({"scope": item["id"], "message": "分组 id 重复"})
        group_ids.add(item["id"])

    resources = cfg.get("resources")
    if not isinstance(resources, list):
        errors.append({"scope": "resources", "message": "resources 必须是数组"})
        resources = []
    seen = set()
    for item in resources:
        rid = item.get("id") if isinstance(item, dict) else None
        if not isinstance(item, dict):
            errors.append({"scope": "resources", "message": "资源必须是对象"})
            continue
        if not rid:
            errors.append({"scope": "resources", "message": "资源缺少 id"})
            continue
        if rid in seen:
            errors.append({"scope": rid, "message": "资源 id 重复"})
        seen.add(rid)
        if not item.get("name"):
            errors.append({"scope": rid, "message": "缺少 name"})
        if item.get("group") not in group_ids:
            errors.append({"scope": rid, "message": "group={} 不存在".format(item.get("group"))})
        kind = registry.get(item.get("kind"))
        if kind is None:
            errors.append({"scope": rid, "message": "未知 kind={}".format(item.get("kind"))})
            continue
        spec = item.get("spec") or {}
        for key in kind.params:
            if spec.get(key) in (None, "", []):
                errors.append({"scope": rid, "message": "spec.{} 未配置".format(key)})
        for action_id in item.get("actions") or []:
            if action_id not in kind.actions:
                errors.append({"scope": rid, "message": "kind 不支持动作 {}".format(action_id)})
        unknown = set(item) - {"id", "name", "group", "kind", "enabled", "tags", "spec",
                               "fields", "data_fields", "actions", "note", "description"}
        if unknown:
            errors.append({"scope": rid, "message": "未知字段 " + ", ".join(sorted(unknown))})
    return errors


def groups(cfg):
    return [g for g in cfg.get("groups") or [] if isinstance(g, dict) and g.get("id")]


def resources(cfg, group=None, include_disabled=False):
    out = []
    for item in cfg.get("resources") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        if group and item.get("group") != group:
            continue
        if not include_disabled and item.get("enabled") is False:
            continue
        out.append(item)
    return out


def find(cfg, resource_id):
    for item in cfg.get("resources") or []:
        if isinstance(item, dict) and item.get("id") == resource_id:
            return item
    return None


def allow_write(console):
    """严格解析 console.allow_write：字符串 "false"/"0" 不得被真值化成 True（评审 P0-2）。"""
    value = (console or {}).get("allow_write", False)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def allowed_actions(cfg, resource):
    """动作白名单：kind 声明 + 资源**显式**声明 + 全局 allow_actions 三方取交集。

    评审 P0-2：资源未声明或显式空 `actions` 时**不再回退**到 kind 的全部动作——
    默认拒绝。写动作还必须全局 `allow_write` 显式打开。
    """
    console = cfg.get("console") or {}
    kind = registry.get(resource.get("kind"))
    if kind is None:
        return []
    if resource.get("enabled") is False:
        return []
    global_allow = set(console.get("allow_actions") or [])
    write_ok = allow_write(console)
    declared = resource.get("actions")
    if not isinstance(declared, list) or not declared:
        return []
    result = []
    for action_id in declared:
        if not isinstance(action_id, str):
            continue
        meta = kind.actions.get(action_id)
        if meta is None:
            continue
        if action_id not in global_allow:
            continue
        if not meta.get("readonly", True) and not write_ok:
            continue
        result.append({
            "id": action_id,
            "label": meta.get("label", action_id),
            "readonly": bool(meta.get("readonly", True)),
            "confirm": bool(meta.get("confirm", False)),
            "params": bool(meta.get("params", False)),
            "note": meta.get("note", ""),
        })
    return result


def action_summary(cfg, resource, action_id):
    """给二次确认用的一句人话摘要：资源名 · 动作名（含 note）。"""
    kind = registry.get(resource.get("kind"))
    meta = (kind.actions.get(action_id) if kind else None) or {}
    text = "{} · {}".format(resource.get("name") or resource.get("id"),
                            meta.get("label", action_id))
    note = meta.get("note") or resource.get("note") or ""
    if note:
        text += "（{}）".format(note)
    return text[:200]


def _apply_fields(view, resource):
    fields = resource.get("fields") or []
    if not fields:
        return view
    metrics = []
    for field in fields:
        if not isinstance(field, dict) or not field.get("label"):
            continue
        value = adapters.path_get(view, field.get("path", ""), None)
        metrics.append({
            "label": field["label"],
            "value": _stringify(value),
            "tone": field.get("tone", "muted"),
            "hint": field.get("hint", ""),
        })
    view["metrics"] = metrics
    return view


def _age_seconds(value):
    """把一个值解释成「距今秒数」：数字当秒；ISO 时间串按与当前的差；否则 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    # naive 串按本地时区解释；aware 串按自身时区。两者都与「现在」相减。
    return max(0.0, datetime.now(moment.tzinfo).timestamp() - moment.timestamp())


def _human_age(seconds):
    seconds = int(seconds)
    if seconds < 60:
        return "{}s".format(seconds)
    if seconds < 3600:
        return "{}m".format(seconds // 60)
    if seconds < 86400:
        return "{}h".format(seconds // 3600)
    return "{}d".format(seconds // 86400)


def _apply_freshness(view, resource):
    """按 resource.spec.freshness_path 生成「新鲜度」指标，并记录 freshness_age_s 供总览聚合。

    纯声明式：不写死任何业务时间字段。阈值默认 1h 告警 / 1d 异常，可被 spec 覆盖。
    """
    spec = resource.get("spec") or {}
    source = spec.get("freshness_source") or "data"
    if source == "mtime":
        # 文件类 kind：新鲜度 = 文件 mtime 距今。spec.path 由各类自己声明。
        file_path = spec.get("path")
        if not file_path:
            return
        try:
            age = max(0.0, time.time() - os.path.getmtime(file_path))
        except OSError:
            return
        hint = "mtime:" + file_path
    else:
        path = spec.get("freshness_path")
        if not path:
            return
        age = _age_seconds(adapters.path_get(view, path, None))
        hint = path
    if age is None:
        return
    warn = int(spec.get("freshness_warn_s", 3600))
    bad = int(spec.get("freshness_bad_s", 86400))
    tone = "ok" if age < warn else ("warn" if age < bad else "bad")
    metrics = view.setdefault("metrics", [])
    metrics.append({"label": "新鲜度", "value": _human_age(age), "tone": tone, "hint": hint})
    view["freshness_age_s"] = int(age)


def project_data(resource, data):
    """API 响应里的 `data` 投影：只放行 resource.data_fields 白名单，未声明则返回空。

    评审 P0-6：通用 JSON kind 此前把整份原文塞进 `data`。前端只认 metrics/sections，
    `data` 仅供服务端 `fields` 取路径，因此出参默认清空，需要哪个字段就显式声明哪个。
    """
    fields = resource.get("data_fields")
    if not isinstance(fields, list) or not fields:
        return {}
    out = {}
    for field in fields:
        if isinstance(field, str) and field:
            out[field] = adapters.path_get(data, field, None)
    return out


def _cap_section(section, max_rows, max_text):
    truncated = False
    rows = section.get("rows")
    if isinstance(rows, list) and len(rows) > max_rows:
        section["rows"] = rows[:max_rows]
        truncated = True
    items = section.get("items")
    if isinstance(items, list) and len(items) > max_rows:
        section["items"] = items[:max_rows]
        truncated = True
    text = section.get("text")
    if isinstance(text, str) and len(text) > max_text:
        section["text"] = text[:max_text] + "\n...(已截断)"
        truncated = True
    return truncated


def cap_view(view, console):
    """给单条资源的 sections 加上限；超预算标 truncated。"""
    truncated = bool(view.get("truncated"))
    max_rows = int((console or {}).get("max_section_rows", 200))
    max_text = int((console or {}).get("max_section_text", 8000))
    for section in view.get("sections") or []:
        if isinstance(section, dict) and _cap_section(section, max_rows, max_text):
            truncated = True
    if truncated:
        view["truncated"] = True
    return view


def build_view(cfg, resource, ctx):
    """调 kind 产视图；单条资源失败不影响整页。"""
    kind = registry.get(resource.get("kind"))
    base = {
        "id": resource.get("id"),
        "name": resource.get("name") or resource.get("id"),
        "group": resource.get("group"),
        "kind": resource.get("kind"),
        "enabled": resource.get("enabled") is not False,
        "tags": resource.get("tags") or [],
        "note": resource.get("note") or "",
        "actions": allowed_actions(cfg, resource),
        "updated_at": adapters.clock(),
    }
    if not base["enabled"]:
        base.update({"state": "disabled", "detail": "配置里已关闭", "metrics": [],
                     "sections": [], "data": {}, "actions": []})
        return base
    if kind is None:
        base.update({"state": "error", "detail": "未知 kind=" + str(resource.get("kind")),
                     "metrics": [], "sections": [], "data": {}})
        return base
    try:
        view = kind.build(resource, ctx)
    except Exception as exc:  # noqa: BLE001 - 单资源异常要显示在卡片上
        base.update({"state": "error", "detail": adapters.redact(exc, cfg),
                     "metrics": [], "sections": [], "data": {}})
        return base
    base.update({
        "state": view.get("state", "ok"),
        "detail": adapters.redact(view.get("detail", ""), cfg),
        "metrics": view.get("metrics") or [],
        "sections": view.get("sections") or [],
        "data": view.get("data") or {},
    })
    view = _apply_fields(base, resource)
    _apply_freshness(view, resource)
    return view


def schema_payload(cfg):
    errors = validate(cfg)
    group_items = []
    all_resources = resources(cfg, include_disabled=True)
    for group in groups(cfg):
        gid = group["id"]
        aggregate = (group.get("kind") or "list") == "summary"
        group_items.append({
            "id": gid,
            "name": group.get("name") or gid,
            "kind": group.get("kind") or "list",
            "note": group.get("note") or "",
            "count": len(all_resources) if aggregate
                     else len(resources(cfg, group=gid, include_disabled=True)),
        })
    resource_items = []
    for item in resources(cfg, include_disabled=True):
        kind = registry.get(item.get("kind"))
        resource_items.append({
            "id": item.get("id"),
            "name": item.get("name") or item.get("id"),
            "group": item.get("group"),
            "kind": item.get("kind"),
            "enabled": item.get("enabled") is not False,
            "tags": item.get("tags") or [],
            "note": item.get("note") or "",
            "kind_label": kind.label if kind else "",
            "actions": allowed_actions(cfg, item),
        })
    return {
        "title": (cfg.get("console") or {}).get("title"),
        "subtitle": (cfg.get("console") or {}).get("subtitle"),
        "allow_write": allow_write(cfg.get("console") or {}),
        "groups": group_items,
        "resources": resource_items,
        "kinds": registry.describe(),
        "errors": errors,
    }


def _enforce_max_bytes(payload, console):
    """整体响应超预算时按顺序丢 sections、metrics，保证不超过 max_view_bytes。"""
    max_bytes = int((console or {}).get("max_view_bytes", 262144))

    def size(obj):
        return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    if size(payload) <= max_bytes:
        return payload
    for item in payload["resources"]:
        item["sections"] = []
    payload["truncated"] = True
    if size(payload) <= max_bytes:
        return payload
    for item in payload["resources"]:
        item["metrics"] = []
        item["detail"] = ""
    return payload


def view_payload(cfg, ctx, group=None):
    console = cfg.get("console") or {}
    items = []
    for resource in resources(cfg, group=group, include_disabled=True):
        view = build_view(cfg, resource, ctx)
        # data 只放行白名单字段（P0-6）；前端只用 metrics/sections，不依赖原始 data。
        view["data"] = project_data(resource, view.get("data") or {})
        cap_view(view, console)
        items.append(view)
    items.sort(key=lambda x: STATE_ORDER.get(x.get("state"), 9))
    ages = [v.get("freshness_age_s") for v in items
            if isinstance(v.get("freshness_age_s"), (int, float))]
    stale_after = int(console.get("stale_after_s", 86400))
    summary = {
        "total": len(items),
        "ok": sum(1 for x in items if x.get("state") == "ok"),
        "warn": sum(1 for x in items if x.get("state") in ("warn", "error")),
        "bad": sum(1 for x in items if x.get("state") == "bad"),
        "muted": sum(1 for x in items if x.get("state") == "muted"),
        "disabled": sum(1 for x in items if x.get("state") == "disabled"),
        "config_errors": len(validate(cfg)),
        "stale": sum(1 for a in ages if a > stale_after),
        "max_age_s": max(ages) if ages else None,
    }
    payload = {"resources": items, "summary": summary, "generated_at": adapters.now_iso()}
    return _enforce_max_bytes(payload, console)
