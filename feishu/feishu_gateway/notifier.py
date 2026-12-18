# -*- coding: utf-8 -*-
"""把解析结果组装成 HomeBrief 通知（v2 双载荷：items[] 富列表 + body 纯文本兜底）并推送。

**出口语义（2026-12-14 整改，HIS 唯一出口）**：
主路 `POST /panel/notice`（Bearer `HB_NOTICE_TOKEN`，唯一权威入口）→ 失败则**同 id 全量载荷**
发一次 MQTT `homebrief/notice` 兜底 → 仍失败则落 outbox + 审计，**不丢卡、不静默**。

改这里之前（勿回退）：
- 现象：只走 `mosquitto_pub` CLI，`ch=="http"` 分支显式 `raise RuntimeError`，
  HTTP 通道是**死的**（`feishu/config.example.json` 里 `http.url`+`token_env` 早已写好，代码没接）。
- 实测数据：231 侧 `HB_NOTICE_TOKEN` 原为空值；broker 不可达时飞书推送静默失败（只查 returncode）。
- 为什么这样改：§5 统一分发出口「HB 展示 = POST /panel/notice 唯一权威入口，MQTT 仅作兜底」；
  讨论稿 D1「推送决策归 HIS」；盘点文档 §5 P1。
- 开关名：`notice.channel`（`http` 默认 / `mqtt` 一行回退旧行为）。

**载荷字段以 HB F17 `NoticeRequest` 为准**（`HomeBrief/panel/app/main.py:391-411`）：
`id/title/body/url/source/level/ttl_s/subtitle/layout/accent/items`。
`expires_at` **由 HB 算**（`ttl_s` 换算），HIS 不再自算，避免两边时钟口径分叉。
"""
import os
import re
import json
import time
import subprocess
import sys
from datetime import datetime, timezone, timedelta

# feishu/ 不是包（无 __init__.py）；common.py 在上一级目录，按绝对路径补进 sys.path。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import common  # noqa: E402

CST = timezone(timedelta(hours=8))

# HB `NoticeRequest` 接受的字段（`main.py:391-411`）。MQTT 兜底时必须同 id 全量载荷，
# 否则 HB 侧 `notices.add()` 会因缺 title 直接失败。
_HTTP_FIELDS = ("id", "title", "body", "url", "source", "level", "ttl_s",
                "subtitle", "layout", "accent", "items")
# MQTT 载荷用绝对到期时刻（HB MQTT 通道只认 expires_at，不认 ttl_s）
_MQTT_FIELDS = ("id", "title", "body", "url", "source", "level",
                "subtitle", "layout", "accent", "items", "expires_at")


def _short_period(s):
    """'2026-12-16 ~ 2027-02-28' -> '12-16 → 02-28'（卡上更紧凑）。"""
    if not s:
        return ""
    if "~" in s:
        a, b = [p.strip() for p in s.split("~", 1)]
        a = a[-5:] if len(a) >= 5 else a
        b = b[-5:] if len(b) >= 5 else b
        return "%s → %s" % (a, b)
    return s


def _tool_item(line):
    """'Eglantine v1.0.1（2026-12-11）：首个 stable…' -> {primary, meta, badge}"""
    m = re.match(r"^(.*?)\s*[（(]\s*([0-9]{4}-[0-9]{2}-[0-9]{2})\s*[)）]\s*[：:]\s*(.*)$", line)
    if m:
        return {"primary": m.group(1).strip(),
                "meta": "%s · %s" % (m.group(2), m.group(3).strip()),
                "badge": "新版本"}
    return {"primary": line[:40], "meta": "", "badge": "新版本"}


def build_expo_notice(parsed, source="展览雷达"):
    xs = parsed.get("items") or []
    n = len(xs)
    if n == 0:
        return None
    items = []
    for x in xs[:6]:
        meta = " · ".join([p for p in (x.get("场馆", ""), _short_period(x.get("展期", ""))) if p])
        items.append({"primary": x["事项"], "meta": meta})
    body = "；".join("%s（%s，%s）" % (x["事项"], x.get("场馆", ""), x.get("展期", "")) for x in xs[:8])
    if n > 8:
        body += "；…等 %d 个" % n
    return {"id": "expo-changes",
            "title": ("新增展览 · %d 个（%s）" % (n, parsed.get("batch_date") or ""))[:64],
            "source": source,
            "subtitle": "批次 %s" % (parsed.get("batch_date") or ""),
            "layout": "list", "accent": "purple",
            "items": items,
            "body": body[:280], "url": ""}


def build_games_notice(parsed, source="游戏雷达"):
    n = parsed.get("new_total", 0)
    tools = parsed.get("tools") or []
    added = parsed.get("added_games") or []   # 具体新增游戏（中文名/英文名/日期/状态）
    items = []

    # 有具体名单就逐款列名字；否则回退到平台统计（兼容旧调用/无快照场景）
    if added:
        for g in added[:6]:                    # HB 单卡明细硬上限 8，给工具留余量
            meta = " / ".join(p for p in (g.get("en"), g.get("date"), g.get("status")) if p)
            items.append({"primary": g.get("cn") or g.get("en") or "?", "meta": meta})
    else:
        for x in parsed.get("new", []):
            items.append({"primary": "%s · 共 %d 款" % (x["platform"], x["total"]),
                          "meta": "本次新增 %d" % x["added"]})
    for line in tools[:max(0, 8 - len(items))]:
        items.append(_tool_item(line))

    shown = len(added) if added else n
    if shown > 0:
        title = ("新游戏 · %d 款（%s）" % (shown, parsed.get("this_update") or ""))[:64]
    elif tools:
        title = ("游戏工具更新（%s）" % (parsed.get("this_update") or ""))[:64]
    else:
        return None

    if added:
        names = [g.get("cn") or g.get("en") for g in added]
        body = "新增：" + "、".join(names[:8])
    elif n > 0:
        body = "；".join("%s +%d（共%d）" % (x["platform"], x["added"], x["total"]) for x in parsed.get("new", []))
    else:
        body = ""
    if tools:
        body = (body + "｜工具：" if body else "工具：") + "；".join(tools[:2])

    return {"id": "games-update", "title": title, "source": source,
            "subtitle": "更新 %s（上次 %s）" % (parsed.get("this_update") or "", parsed.get("last_update") or ""),
            "layout": "list", "accent": "green",
            "items": items,
            "body": body[:280], "url": ""}


def _period(start_ms, end_ms):
    def f(ms):
        return datetime.fromtimestamp(ms / 1000, CST).strftime("%Y-%m-%d") if ms else "?"
    return "%s → %s" % (f(start_ms), f(end_ms))


def build_expo_item_notices(parsed, source="展览雷达", accent="purple"):
    """每个展览单独一条通知（端侧可逐卡划掉不感兴趣的）。"""
    notices = []
    for e in parsed.get("items", []):
        period = _period(e.get("start"), e.get("end"))
        venue_city = " · ".join([p for p in (e.get("venue", ""), e.get("city", "")) if p])
        badge = "🆕 新开幕 · " if e.get("open_flag") else "✨ 新收录 · "
        items = [
            {"primary": "📅 展期", "meta": period},
            {"primary": "📍 场馆", "meta": venue_city or "—"},
            {"primary": "🎫 收费", "meta": e.get("fee", "") or "—"},
        ]
        intro = (e.get("intro") or "").strip()
        if intro:
            items.append({"primary": "📝 简介", "meta": intro[:60]})
        body = "%s｜%s｜%s｜%s" % (e.get("name", ""), venue_city, period, e.get("fee", ""))
        if intro:
            body += "｜" + intro[:40]
        notices.append({
            "id": "expo-" + str(e.get("record_id")),
            "title": (badge + e.get("name", ""))[:64],
            "source": source,
            "subtitle": venue_city,
            "layout": "list",
            "accent": accent,
            "level": "yellow" if e.get("open_flag") else "info",
            "items": items,
            "body": body[:280],
            "url": e.get("link", "") or "",
        })
    return notices


def _mqtt_payload(notice, now):
    """MQTT 兜底载荷：同 id **全量**字段 + 绝对 expires_at。

    HB MQTT 通道把载荷整条交给 `notices.add()`（`HomeBrief/panel/app/mqtt.py:120-127`），
    缺 title 会直接失败——所以这里必须带全，不能只发 `{id}`。
    """
    payload = {k: notice[k] for k in _MQTT_FIELDS if k in notice}
    if "expires_at" not in payload:
        ttl = notice.get("ttl_s")
        if ttl is None:
            ttl = 259200
        payload["expires_at"] = now + int(ttl)
    return payload


def _http_payload(notice, now):
    """HTTP 载荷：HB F17 字段；到期一律用 ttl_s 表达（HB 侧换算）。

    **为什么统一成 ttl_s**：HB `NoticeRequest`（`main.py:391-411`）只收 `ttl_s`，
    `expires_at` 由服务端算（`main.py:433-439`）——HIS 自算会在两边时钟不一致时
    把卡算早/算晚。若上游给的是绝对 `expires_at`（如飞书速报「今天/周末」档
    要当日 23:59 作废），这里按 `expires_at - now` 换算成相对 TTL。
    """
    payload = {k: notice[k] for k in _HTTP_FIELDS if k in notice and notice[k] is not None}
    payload.pop("expires_at", None)
    if payload.get("ttl_s") is None:
        exp = notice.get("expires_at")
        if exp is not None:
            # HB 的 ttl_s=0 是「常驻不消失」，不是「已过期」——下限给 60s
            # （HB `NOTICE_MIN_TTL_S` 同值，低于它会被 clamp 上来）。
            payload["ttl_s"] = max(60, int(exp) - now)
        else:
            payload["ttl_s"] = int(notice.get("_default_ttl_s", 259200))
    return payload


def _publish_mqtt(mqtt_cfg, payload):
    """发 MQTT（兜底通道）。返回 (ok, err)。"""
    cmd = ["mosquitto_pub", "-h", str(mqtt_cfg["host"]), "-p", str(mqtt_cfg["port"]),
           "-t", mqtt_cfg.get("topic", "homebrief/notice"), "-m", json.dumps(payload, ensure_ascii=False)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except Exception as e:                          # noqa: BLE001 —— 缺命令/超时
        return False, "%s: %s" % (type(e).__name__, e)
    if r.returncode != 0:
        return False, (r.stderr or "").strip() or "returncode=%d" % r.returncode
    return True, ""


def publish(notice, notice_cfg, dry=False):
    """HIS 唯一出口：HTTP 主路 → MQTT 兜底 → outbox + 审计。

    返回 dict：`{ok, channel, payload, ...}`；`ok` 表示**至少投递成功一次**。
    失败时进程不抛异常（不丢卡、不静默——outbox 与审计里有据可查）。
    """
    notice = dict(notice)
    ch = (notice_cfg.get("channel") or "http").lower()
    now = int(time.time())
    # 全局默认 TTL（配置 notice.ttl_s，缺省 3 天）；单条可用 ttl_s / expires_at 覆盖。
    notice.setdefault("_default_ttl_s", int(notice_cfg.get("ttl_s", 259200)))

    if dry:
        return {"dry": True, "channel": ch, "payload": notice}

    audit_path = notice_cfg.get("audit_log")
    outbox_path = notice_cfg.get("outbox")
    actor = notice_cfg.get("source") or "his-feishu"

    # ---- MQTT-only 回退通道（配置一行切回旧行为）----
    if ch == "mqtt":
        mq = notice_cfg.get("mqtt", {})
        payload = _mqtt_payload(notice, now)
        ok, err = _publish_mqtt(mq, payload)
        res = {"ok": ok, "channel": "mqtt", "payload": payload}
        if not ok:
            res["error"] = err
            if outbox_path:
                common.outbox_append(outbox_path, notice.get("id"), payload, err)
            if audit_path:
                common.audit(audit_path, actor, "notice.publish",
                             {"id": notice.get("id"), "channel": "mqtt"},
                             ok=False, reason=err)
        else:
            if audit_path:
                common.audit(audit_path, actor, "notice.publish",
                             {"id": notice.get("id"), "channel": "mqtt"}, ok=True)
        return res

    # ---- HTTP 主路 ----
    http_cfg = notice_cfg.get("http", {})
    url = http_cfg.get("url")
    payload = _http_payload(notice, now)
    detail = None
    headers = None

    if not url:
        detail = "notice.http.url 未配置"
    else:
        # token 只从环境变量取（凭据走受管位置，不写进 config）
        token_env = http_cfg.get("token_env") or "HB_NOTICE_TOKEN"
        token = os.environ.get(token_env, "")
        if not token:
            # 兜底：600 受管文件。cron 直接跑独立脚本时没有 systemd 注入的
            # 环境变量（网关进程有），走这里取同一个 token，路径写在配置里。
            token_file = http_cfg.get("token_file")
            if token_file:
                try:
                    token = common.load_env(token_file).get(token_env, "")
                except Exception as e:              # noqa: BLE001 —— 读不到就当没 token
                    detail = "读 token 文件失败 %s: %s" % (token_file, e)
        if not token and not detail:
            detail = "缺少 %s（HTTP 主路需要 Bearer token）" % token_env
        else:
            headers = {"Authorization": "Bearer " + token}
            # 重试 1 次（惯例：失败 sleep 1 再试一次）
            ok, detail = common.http_post_json(url, payload, headers=headers, timeout=20)
            if not ok:
                time.sleep(1)
                ok, detail = common.http_post_json(url, payload, headers=headers, timeout=20)
            if ok:
                if audit_path:
                    common.audit(audit_path, actor, "notice.publish",
                                 {"id": notice.get("id"), "channel": "http"}, ok=True)
                return {"ok": True, "channel": "http", "payload": payload}

    # ---- HTTP 不可用/失败 → 同 id 全量载荷发一次 MQTT 兜底 ----
    mq = notice_cfg.get("mqtt", {})
    mq_payload = _mqtt_payload(notice, now)
    mq_ok, mq_err = (False, "未配置 mqtt")
    if mq:
        mq_ok, mq_err = _publish_mqtt(mq, mq_payload)

    res = {"ok": mq_ok, "channel": "http+mqtt", "payload": payload,
           "http_error": detail, "mqtt_ok": mq_ok}
    if not mq_ok:
        res["error"] = "HTTP: %s / MQTT: %s" % (detail, mq_err)
        if outbox_path:
            common.outbox_append(outbox_path, notice.get("id"), mq_payload, res["error"])
    if audit_path:
        common.audit(audit_path, actor, "notice.publish",
                     {"id": notice.get("id"), "channel": "http+mqtt"},
                     ok=mq_ok, reason=None if mq_ok else res.get("error"))
    return res


def publish_via_gate(notice, gate_cfg):
    """把 notice 交给 InfoHub 受控投递闸门（单发送者切流用）。

    仅做传输委托 + 审计；幂等/去重/出口仍由 InfoHub 侧完成。
    返回结构对齐 publish：{ok, channel, gate, ...}；失败 return ok=False 并带 error，
    由调用方决定是否记录（本函数不落 outbox——避免同 id 两头重放，见设计 §3.4）。
    """
    url = gate_cfg.get("url")
    if not url:
        return {"ok": False, "error": "delivery_gate.url 未配置"}
    token_env = gate_cfg.get("token_env") or "HIS_INFO_DELIVERY_TOKEN"
    token = os.environ.get(token_env, "")
    if not token:
        token_file = gate_cfg.get("token_file")
        if token_file:
            try:
                token = common.load_env(token_file).get(token_env, "")
            except Exception as e:              # noqa: BLE001
                return {"ok": False, "error": "读投递令牌失败: %s" % e}
    if not token:
        return {"ok": False, "error": "缺少 %s（投递闸门需要）" % token_env}
    headers = {"Authorization": "Bearer " + token}
    ok, res = common.http_post_json(url, notice, headers=headers,
                                    timeout=int(gate_cfg.get("timeout_s", 15)))
    if not ok:
        return {"ok": False, "channel": "gate", "error": res}
    res = res or {}
    return {"ok": bool(res.get("ok")), "channel": "gate",
            "gate_status": res.get("status"), "fingerprint": res.get("fingerprint"),
            "skipped": bool(res.get("skipped"))}


def gate_id_allowed(notice_id, gate_cfg):
    """闸门接管判定：gate.enabled 且 notice.id 命中 notice_ids（精确或 `前缀*`）。

    语义与 info-hub `notice_id_allowed` 相反：这里的 notice_ids 为空 = 不接管任何 id，
    走本地发送；InfoHub 侧 allowed 为空 = 不限制。两侧配置都会写全量 id。
    """
    ids = (gate_cfg or {}).get("notice_ids") or []
    if not isinstance(notice_id, str) or not notice_id:
        return False
    for entry in ids:
        if not isinstance(entry, str) or not entry:
            continue
        if "*" in entry:
            if entry.strip() == "*":
                continue  # 禁止裸通配
            if notice_id.startswith(entry.split("*", 1)[0]):
                return True
        elif notice_id == entry:
            return True
    return False


def deliver_or_publish(notice, notice_cfg, gate_cfg=None):
    """单发送者统一入口：命中闸门则委托 InfoHub（本进程不再本地发），否则回退唯一出口。

    返回结构对齐 publish，额外带 `via`（infohub-gate / local）便于审计核对。
    gate_cfg 缺省/关闭 → 完全等价于直接 publish（老链路，可回退）。
    """
    gate = gate_cfg or {}
    if gate.get("enabled") and gate_id_allowed(notice.get("id"), gate):
        res = publish_via_gate(notice, gate)
        res["via"] = "infohub-gate"
        return res
    res = publish(notice, notice_cfg)
    res["via"] = "local"
    return res


def replay_outbox(notice_cfg, limit=None):
    """只读重放入口：把 outbox 里的失败载荷重投一次。返回逐条结果。

    **不自动重放**——故障期间的消息在恢复后集中刷屏，所以必须人工触发。
    """
    outbox_path = notice_cfg.get("outbox")
    if not outbox_path:
        return {"ok": False, "error": "notice.outbox 未配置"}
    rows = common.outbox_read(outbox_path)
    if limit:
        rows = rows[-int(limit):]
    results = []
    for row in rows:
        payload = row.get("payload") or {}
        r = publish(payload, notice_cfg)
        results.append({"id": row.get("id"), "ok": r.get("ok"), "error": r.get("error")})
    return {"ok": True, "count": len(results), "results": results}
