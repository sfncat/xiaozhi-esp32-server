# -*- coding: utf-8 -*-
"""把解析结果组装成 HomeBrief 通知（v2 双载荷：items[] 富列表 + body 纯文本兜底）并推送。"""
import re
import json
import time
import subprocess
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))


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
            "layout": "list", "accent": "#7C5CFF",
            "items": items,
            "body": body[:280], "url": ""}


def build_games_notice(parsed, source="游戏雷达"):
    n = parsed.get("new_total", 0)
    tools = parsed.get("tools") or []
    items = []
    for x in parsed.get("new", []):
        items.append({"primary": "%s · 共 %d 款" % (x["platform"], x["total"]),
                      "meta": "本次新增 %d" % x["added"]})
    for line in tools[:6]:
        items.append(_tool_item(line))

    if n > 0:
        title = ("新游戏 · %d 款（%s）" % (n, parsed.get("this_update") or ""))[:64]
    elif tools:
        title = ("游戏工具更新（%s）" % (parsed.get("this_update") or ""))[:64]
    else:
        return None

    if n > 0:
        body = "；".join("%s +%d（共%d）" % (x["platform"], x["added"], x["total"]) for x in parsed.get("new", []))
    else:
        body = ""
    if tools:
        body = (body + "｜工具：" if body else "工具：") + "；".join(tools[:2])

    return {"id": "games-update", "title": title, "source": source,
            "subtitle": "更新 %s（上次 %s）" % (parsed.get("this_update") or "", parsed.get("last_update") or ""),
            "layout": "list", "accent": "#22B07D",
            "items": items,
            "body": body[:280], "url": ""}


def _period(start_ms, end_ms):
    def f(ms):
        return datetime.fromtimestamp(ms / 1000, CST).strftime("%Y-%m-%d") if ms else "?"
    return "%s → %s" % (f(start_ms), f(end_ms))


def build_expo_item_notices(parsed, source="展览雷达", accent="#7C5CFF"):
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


def publish(notice, notice_cfg, dry=False):
    notice = dict(notice)
    if "expires_at" not in notice:          # 允许单条指定绝对到期
        ttl = notice.pop("ttl_s", None)     # 或单条相对 TTL；都没有用全局
        notice["expires_at"] = int(time.time() + int(ttl if ttl is not None
                                                   else notice_cfg.get("ttl_s", 259200)))
    ch = notice_cfg.get("channel", "mqtt")
    if dry:
        return {"dry": True, "channel": ch, "payload": notice}
    if ch == "http":
        raise RuntimeError("HTTP 通道未启用（本服务默认走 MQTT）")
    mq = notice_cfg.get("mqtt", {})
    msg = json.dumps(notice, ensure_ascii=False)
    cmd = ["mosquitto_pub", "-h", str(mq["host"]), "-p", str(mq["port"]),
           "-t", mq.get("topic", "homebrief/notice"), "-m", msg]
    r = subprocess.run(cmd, capture_output=True, text=True)
    return {"ok": r.returncode == 0, "stderr": (r.stderr or "").strip(), "payload": notice}
