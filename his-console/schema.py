"""配置层：校验 + 归一化 + 生成视图模型。

配置文件是唯一真相。新增一个业务 = 在 resources 里加一条：

    {"id": "my-biz", "name": "我的业务", "group": "push",
     "kind": "http_endpoint", "spec": {"url": "http://..."}}

不改 Python、不改前端。只有出现「新的一类数据源」时，才需要在 kinds/ 加一个
Kind 子类；那也只是加文件，不是改页面。
"""

import adapters
import kinds.registry as registry

STATE_ORDER = {"bad": 0, "warn": 1, "error": 1, "ok": 2, "muted": 3, "disabled": 4}
DEFAULT_CONSOLE = {
    "bind": "127.0.0.1",
    "port": 10067,
    "session_hours": 8,
    "title": "HIS 管理控制台",
    "subtitle": "配置驱动 · 只读 + dry-run",
    "allow_actions": ["probe", "preview", "dry-run"],
    "allow_write": False,
    "cache_seconds": 8,
    "secret_envs": [],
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
                               "fields", "actions", "note", "description"}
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


def allowed_actions(cfg, resource):
    """动作白名单：kind 声明 + 资源声明 + 全局 allow_actions 三方取交集。"""
    console = cfg.get("console") or {}
    kind = registry.get(resource.get("kind"))
    if kind is None:
        return []
    global_allow = set(console.get("allow_actions") or [])
    allow_write = bool(console.get("allow_write"))
    declared = resource.get("actions")
    ids = declared if isinstance(declared, list) and declared else list(kind.actions)
    result = []
    for action_id in ids:
        meta = kind.actions.get(action_id)
        if meta is None:
            continue
        if action_id not in global_allow:
            continue
        if not meta.get("readonly", True) and not allow_write:
            continue
        result.append({
            "id": action_id,
            "label": meta.get("label", action_id),
            "confirm": bool(meta.get("confirm", False)),
            "note": meta.get("note", ""),
        })
    return result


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
    return _apply_fields(base, resource)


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
        "allow_write": bool((cfg.get("console") or {}).get("allow_write")),
        "groups": group_items,
        "resources": resource_items,
        "kinds": registry.describe(),
        "errors": errors,
    }


def view_payload(cfg, ctx, group=None):
    items = [build_view(cfg, item, ctx)
             for item in resources(cfg, group=group, include_disabled=True)]
    items.sort(key=lambda x: STATE_ORDER.get(x.get("state"), 9))
    summary = {
        "total": len(items),
        "ok": sum(1 for x in items if x.get("state") == "ok"),
        "warn": sum(1 for x in items if x.get("state") in ("warn", "error")),
        "bad": sum(1 for x in items if x.get("state") == "bad"),
        "disabled": sum(1 for x in items if x.get("state") == "disabled"),
    }
    return {"resources": items, "summary": summary, "generated_at": adapters.now_iso()}
