#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读取「活动速报」docx，按板块拆成 HomeBrief 通知推送（默认 dry，--push 才真推）。

用法:
  culture_push.py [--doc <docx_token>] [--env-file <env>] [--notice-config <gateway config.json>] [--push]
"""
import sys
import os
import re
import json
import argparse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import load_env, tenant_token as _tenant_token
from datetime import date, datetime, timedelta

BASE = "https://open.feishu.cn"
HEADERS = {"#", "活动名称", "时间", "演出时间", "展期", "地点", "票价", "备注", "亮点", "开票状态"}
SECTIONS = [("今天/本周速览", "today"), ("未来两周演出", "twoweeks"),
            ("中高票价", "mid"), ("预售", "presale"), ("免费展览", "free")]
STOPS = ("场馆位置参考", "购票渠道", "更新记录")


def token_of(env_file):
    """取 tenant token（收敛到 common.tenant_token）。"""
    e = load_env(env_file)
    return _tenant_token(e["FEISHU_APP_ID"], e["FEISHU_APP_SECRET"], timeout=15)


def doc_content(token, doc):
    r = json.loads(urllib.request.urlopen(urllib.request.Request(
        BASE + "/open-apis/docx/v1/documents/%s/raw_content" % doc,
        headers={"Authorization": "Bearer " + token}), timeout=30).read())
    return (r.get("data") or {}).get("content", "")


def is_int(s):
    return s.isdigit() and len(s) <= 3


def parse(content):
    toks = [l.strip() for l in content.split("\n")]
    toks = [t for t in toks if t]
    secs = {tag: [] for _, tag in SECTIONS}
    cur = None
    ev = None
    hdrs = []          # 当前表格的表头顺序（用于字段对齐）
    in_data = False
    for tk in toks:
        if tk.startswith(STOPS):
            break
        hit = None
        for key, tag in SECTIONS:
            if tk.startswith(key):
                hit = tag
                break
        if hit:
            cur, ev, hdrs, in_data = hit, None, [], False
            continue
        if tk == "#":              # 行号列，不参与字段对齐
            continue
        if tk in HEADERS:
            if in_data:            # 上一张表数据已结束，新表头开始
                hdrs, in_data = [], False
            if tk not in hdrs:
                hdrs.append(tk)
            continue
        if is_int(tk):
            ev = {"n": int(tk), "f": [], "h": list(hdrs)}
            in_data = True
            if cur:
                secs[cur].append(ev)
            continue
        if ev is not None:
            ev["f"].append(tk)
    out = {}
    for tag, evs in secs.items():
        rows = []
        for e in evs:
            if not e["f"]:
                continue
            h = e.get("h") or []
            rows.append({"n": e["n"],
                         "name": e["f"][0],
                         "meta": " · ".join(e["f"][1:]),
                         "fields": {h[i]: v for i, v in enumerate(e["f"]) if i < len(h)}})
        out[tag] = rows
    return out


def _dates():
    """动态日期：today/周末尾，两周窗口。"""
    now = datetime.now()
    md = lambda d: "%d/%d" % (d.month, d.day)
    sunday = now + timedelta(days=(6 - now.weekday()) % 7)   # 本周日；周日当天即今天
    return {"today": md(now), "weekend_end": md(sunday),
            "up_from": md(now + timedelta(days=1)), "up_to": md(now + timedelta(days=16))}


def _event_dates(fields):
    """活动字段里抽日期（`M/D` 或 `M-D`）。取自「时间 / 演出时间 / 展期」。"""
    ds = []
    for k in ("时间", "演出时间", "展期"):
        v = (fields or {}).get(k) or ""
        for m, d in re.findall(r"(\d{1,2})\s*[/-]\s*(\d{1,2})", v):
            ds.append((int(m), int(d)))
    return ds


def _event_dates_resolved(fields, today=None):
    """把 `_event_dates` 的 (月, 日) 按跨年推断解析成 date 列表；非法月日返回 None。

    月日无年份时：若按今年构造的日期早于 `today - 60 天`，视为下一年
    （对齐 IH 侧 `_parse_culture_dates` 的跨年口径，避免 1 月场次在 12 月被误判过期）。
    """
    today = today or date.today()
    out = []
    for m, d in _event_dates(fields):
        try:
            dt = date(today.year, m, d)
            if dt < today - timedelta(days=60):
                dt = date(today.year + 1, m, d)
        except ValueError:
            return None
        out.append(dt)
    return out


def is_today_event(fields, today=None):
    """活动日期区间是否覆盖今天（今天要举行的场）。无日期/非法 → False。"""
    today = today or date.today()
    ds = _event_dates_resolved(fields, today)
    if not ds:
        return False
    return min(ds) <= today <= max(ds)


def is_expired(fields, today=None):
    """这场活动是否已经结束（口径与 HomeBrief 的活动过期兜底一致）。

    **为什么推送方要自己判**：HomeBrief `active()` 里有活动过期兜底
    （`HomeBrief/panel/app/notices.py` `_activity_passed`）—— 只要一条明细的
    活动日期早于今天，**整条通知**就不下发。而推送方收到的是 `ok: true`，
    屏上却什么都没有（静默失配，2026-12-14 生产实测：6 张「今天/周末」卡
    因 meta 里写着 12/12、12/13 被静默剔除）。

    口径对齐：取字段里**最晚**的日期，`< 今天` 才算结束；月日非法 → 不算结束
    （与 HB 的 `except ValueError: return False` 一致）；日期做跨年推断。
    """
    today = today or date.today()
    ds = _event_dates_resolved(fields, today)
    if not ds:
        return False
    return max(ds) < today


def filter_expired(secs, today=None):
    """剔除各板块里已结束的活动。返回 (新 secs, 被剔除的场名列表)。"""
    today = today or date.today()
    dropped = []
    out = {}
    for tag, evs in secs.items():
        keep = []
        for e in evs:
            if is_expired(e.get("fields"), today):
                dropped.append(e.get("name", ""))
                continue
            keep.append(e)
        out[tag] = keep
    return out, dropped


def _items(evs, cap=8):
    return [{"primary": e["name"][:40], "meta": e["meta"][:60]} for e in evs[:cap]]


# 板块 → (角标, 强调色, 等级, TTL秒; None=到今天 23:59:59)
# 板块 → (角标, 强调色, 等级, TTL秒; None=到今天 23:59:59)
# **accent 必须是 HB 色板名**（`HomeBrief/panel/app/models.py:191`：`blue/purple/green/teal`），
# 传 `#RRGGBB` 会被静默丢弃、回落主题色（2026-12-14 修正）。
SEC_META = {
    "today": ("🎭 今天/周末 · ", "teal", "red", None),
    "presale": ("🎫 预售 · ", "green", "yellow", 86400),
    "twoweeks": ("🎭 两周内 · ", "blue", "info", 259200),
    "mid": ("🎭 中高票价 · ", "purple", "info", 259200),
    "free": ("🆓 免费 · ", "green", "info", 259200),
}


def _end_of_today():
    n = datetime.now().replace(hour=23, minute=59, second=59, microsecond=0)
    return int(n.timestamp())
FIELD_LABEL = {"时间": "🕒 时间", "演出时间": "🕒 时间", "展期": "📅 展期",
               "地点": "📍 地点", "票价": "🎫 票价",
               "购票/备注": "📝 备注", "备注": "📝 备注", "亮点": "⭐ 亮点",
               "开票状态": "🎟 开票", "活动名称": ""}


def _event_id(name):
    import hashlib
    return "culture-" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]


_OPEN_TODAY_RE = re.compile(r"(今天|今日|今晚|今早|当日)")


def opens_today(fields):
    """开票状态字段写明「今天开票」（如「今天 10:00 开票」「今日开票」）→ True。"""
    status = str((fields or {}).get("开票状态") or "")
    return "开票" in status and bool(_OPEN_TODAY_RE.search(status))


def build_event_notices(secs, cap_other=0, caps=None, today=None):
    """每场活动单独一张卡（端侧可逐卡划掉）；id 按活动名哈希，跨板块稳定不重复。

    cap_other: 除「今天/本周速览」外每个板块最多推几张（0=不限）。
    优先级：「今天/本周速览」板块中**今天举行**的场 red（当日 23:59:59 到期），
    本周其余场降 yellow（避免 9 张同到期 red 把今天场从 red 配额(6)里挤掉）；
    开票状态写明「今天开票」的卡也升 red 并排在同板块最前；预售 yellow；两周内 info。
    """
    today = today or date.today()
    notices, seen = [], set()
    for tag, (badge, accent, level, ttl) in SEC_META.items():
        rows = secs.get(tag, [])
        rows = sorted(rows, key=lambda e: (
            0 if opens_today(e.get("fields")) else
            (1 if (tag == "today" and is_today_event(e.get("fields"), today)) else 2)))
        lim = (caps or {}).get(tag, cap_other)
        if lim is not None:
            rows = rows[:lim]
        for e in rows:
            name = (e.get("name") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            opened_today = opens_today(e.get("fields"))
            # 今天/本周速览板块分档：今天场 red，本周其余降 yellow
            row_badge, row_level, row_ttl = badge, level, ttl
            if tag == "today":
                if is_today_event(e.get("fields"), today):
                    row_badge, row_level, row_ttl = "🎭 今天 · ", "red", None
                else:
                    row_badge, row_level, row_ttl = "🎭 本周 · ", "yellow", 86400
            items, parts = [], [name]
            for k, v in (e.get("fields") or {}).items():
                label = FIELD_LABEL.get(k, "· " + k)
                if not label or not v or v == name:
                    continue
                items.append({"primary": label, "meta": v[:80]})
                parts.append(v)
            notice = {
                "id": _event_id(name),
                "title": (("🎟 今日开票 · " + name) if opened_today
                          else (row_badge + name))[:64],
                "source": "活动速报",
                "subtitle": (e.get("fields", {}).get("时间")
                             or e.get("fields", {}).get("演出时间")
                             or e.get("fields", {}).get("展期") or "")[:40],
                "layout": "list", "accent": accent,
                "level": "red" if opened_today else row_level,
                "items": items,
                "body": "｜".join(parts)[:280],
                "url": "",
            }
            if row_ttl is None:           # 今天场：当日 23:59:59 作废
                notice["expires_at"] = _end_of_today()
            else:
                notice["ttl_s"] = row_ttl
            notices.append(notice)
    return notices


def build_notices(secs):
    D = _dates()
    notices = []
    today = secs.get("today", [])
    if today:
        notices.append({
            "id": "culture-today", "source": "活动速报",
            "title": "🎭 今日/周末速览 · %d 场（还能冲）" % len(today),
            "subtitle": "坂田/龙华/福田北部 · %s–%s" % (D["today"], D["weekend_end"]),
            "layout": "list", "accent": "#E4572E", "items": _items(today),
            "body": "；".join(e["name"] for e in today[:8]), "url": ""})
    up = secs.get("twoweeks", []) + secs.get("mid", []) + secs.get("presale", [])
    if up:
        notices.append({
            "id": "culture-upcoming", "source": "活动速报",
            "title": "🎭 两周内演出 · %d 场（≤¥200/有看点）" % len(up),
            "subtitle": "%s–%s · 预售/中高价另见" % (D["up_from"], D["up_to"]),
            "layout": "list", "accent": "#4C8DFF", "items": _items(up),
            "body": "；".join(e["name"] for e in up[:8]), "url": ""})
    free = secs.get("free", [])
    if free:
        notices.append({
            "id": "culture-free", "source": "活动速报",
            "title": "🆓 免费展览 / 公益 · %d 项" % len(free),
            "subtitle": "持续中 · 免费",
            "layout": "list", "accent": "#22B07D", "items": _items(free),
            "body": "；".join(e["name"] for e in free[:8]), "url": ""})
    for n in notices:
        n["url"] = "https://ccnku63d6gcn.feishu.cn/docx/%s" % n.get("_doc", "") if n.get("_doc") else n.get("url", "")
    return notices


def load_notice_cfg(path):
    try:
        c = json.load(open(path))
        return c.get("notice") or c
    except Exception:
        return {"channel": "mqtt", "ttl_s": 259200,
                "mqtt": {"host": os.environ.get("HB_MQTT_HOST", "192.168.5.100"),
                         "port": int(os.environ.get("HB_MQTT_PORT", "10066")),
                         "topic": os.environ.get("HB_MQTT_TOPIC", "homebrief/notice")}}


def load_gate_cfg(path):
    """读网关 config 顶层的 delivery_gate（单发送者闸门）；缺省=关闭。"""
    try:
        c = json.load(open(path, encoding="utf-8"))
        return c.get("delivery_gate") or {}
    except Exception:
        return {}


def record_prices(secs, prices_path):
    """把飞书速报里各场的最低票价写进价目表（供摩天轮侧跨源比价）。

    **跨源去重口径（2026-12-14 拍板：谁便宜谁做主）**：摩天轮与飞书速报都推深圳演出，
    实测 3 条完全同名。两边都报得出最低票价时价低者做主；一方无价（待查/免费）不参与裁决。
    价目表落持久路径（禁 /tmp），带 `updated_at`，超期视为过期 —— 因此与两个 cron 的执行顺序无关。

    **按源分槽**（`common.PriceTable`）：同名演出两个源都报过价时互不覆盖，
    否则后写的源会冲掉先写的源的价，裁决必然失效。
    """
    if not prices_path:
        return 0
    from common import PriceTable, normalize_name, parse_price, SOURCE_FEISHU
    table = PriceTable(prices_path)
    n = 0
    for tag, evs in secs.items():
        for e in evs:
            name = (e.get("name") or "").strip()
            if not name:
                continue
            price = parse_price((e.get("fields") or {}).get("票价"))
            table.put(normalize_name(name), price, SOURCE_FEISHU)
            n += 1
    table.save()
    return n


def filter_by_peer_price(secs, prices_path):
    """对称裁决：对方源（摩天轮）更便宜 → 本源让位（不推该场）。

    **为什么飞书侧也要裁决**：拍板口径是「谁便宜谁做主」，若只有摩天轮侧让位，
    飞书侧仍会把贵的那张推上屏 —— 等于没去重。两侧对称执行才成立。

    `secs` 是板块字典；返回 (保留的 secs, 被让位的演出名列表)。
    """
    if not prices_path or not os.path.exists(prices_path):
        return secs, []
    from common import PriceTable, normalize_name, parse_price, should_yield, SOURCE_MOTIANLUN
    table = PriceTable(prices_path)
    kept, yielded = {}, []
    for tag, evs in secs.items():
        rows = []
        for e in evs:
            name = (e.get("name") or "").strip()
            norm = normalize_name(name) if name else ""
            mine = parse_price((e.get("fields") or {}).get("票价"))
            theirs = table.get(norm, SOURCE_MOTIANLUN) if norm else None
            if should_yield(mine, theirs):
                yielded.append(name)
                continue
            rows.append(e)
        kept[tag] = rows
    return kept, yielded


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", default="EUZwd8qtDoLD9ZxeYG6cGjX1nab")
    ap.add_argument("--env-file", default="/home/kali/.hermes/.env")
    ap.add_argument("--notice-config", default="/home/kali/t2/testspace/feishu-gateway/config.json")
    ap.add_argument("--prices", default=None,
                    help="价目表路径（默认 <notice-config 同目录>/run/show-prices.json，供摩天轮跨源比价）")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--caps", default="today=-1,presale=3,twoweeks=3,mid=0,free=0",
                    help="每板块上限，-1=不限，0=不推；例 today=-1,twoweeks=3")
    ap.add_argument("--cap-other", type=int, default=0,
                    help="per 模式下属「今天/周末」外每板块最多推几张（0=全推，默认）")
    ap.add_argument("--mode", choices=["per", "aggregate"], default="per",
                    help="per=每场一张（默认）；aggregate=3 张分类卡（旧版）")
    a = ap.parse_args()

    tk = token_of(a.env_file)
    content = doc_content(tk, a.doc)
    secs = parse(content)
    caps = {}
    for kv in (a.caps or "").split(","):
        if "=" in kv:
            k, v = kv.split("=", 1)
            caps[k.strip()] = None if int(v) < 0 else int(v)

    prices_path = a.prices or os.path.join(
        os.path.dirname(os.path.abspath(a.notice_config)), "run", "show-prices.json")

    # 剔除已结束的活动（口径与 HB 活动过期兜底一致）。
    # 必须在裁决与建卡之前做：已结束的场不该上屏，也不该参与跨源比价。
    expired = []
    try:
        secs, expired = filter_expired(secs)
        if expired:
            print("[INFO] 剔除已结束活动 %d 场：%s" % (len(expired), "、".join(expired[:8])),
                  file=sys.stderr)
    except Exception as e:                          # noqa: BLE001 —— 过滤失败不阻断推送
        print("[WARN] 过期过滤失败（不阻断推送）：%s" % e, file=sys.stderr)

    # 对称裁决：摩天轮更便宜 → 飞书让位（不推该场）。不阻断推送（失败即全推）。
    yielded = []
    try:
        secs, yielded = filter_by_peer_price(secs, prices_path)
        if yielded:
            print("[INFO] 跨源让位 %d 场（对方更便宜）：%s" % (len(yielded), "、".join(yielded[:5])),
                  file=sys.stderr)
    except Exception as e:                          # noqa: BLE001 —— 裁决失败不阻断推送
        print("[WARN] 跨源裁决失败（不阻断推送）：%s" % e, file=sys.stderr)

    notices = build_event_notices(secs, a.cap_other, caps) if a.mode == "per" else build_notices(secs)
    docurl = "https://ccnku63d6gcn.feishu.cn/docx/%s" % a.doc
    for n in notices:
        n["url"] = docurl

    if not a.push:
        print(json.dumps({"dry": True, "mode": a.mode, "doc": a.doc, "sections": {k: len(v) for k, v in secs.items()},
                          "expired": expired,
                          "yielded": yielded,
                          "notices": notices}, ensure_ascii=False, indent=1))
        return

    # 写价目表（跨源比价用；失败不阻断推送）
    try:
        np = record_prices(secs, prices_path)
        print("[INFO] 价目表写入 %d 条 → %s" % (np, prices_path), file=sys.stderr)
    except Exception as e:                          # noqa: BLE001 —— 价目表失败不阻断推送
        print("[WARN] 价目表写入失败（不阻断推送）：%s" % e, file=sys.stderr)

    # 真推：复用 gateway.notifier 统一入口（命中闸门则委托 InfoHub，否则本地唯一出口）
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from feishu_gateway import notifier
    cfg = load_notice_cfg(a.notice_config)
    gate = load_gate_cfg(a.notice_config)
    res = []
    for n in notices:
        r = notifier.deliver_or_publish(n, cfg, gate)
        res.append({"id": n["id"], "ok": r.get("ok"), "via": r.get("via", "local"),
                    "title": n["title"], "items": len(n["items"])})
    print(json.dumps({"mode": a.mode, "pushed": len(notices), "expired": len(expired),
                      "yielded": len(yielded), "results": res}, ensure_ascii=False))


if __name__ == "__main__":
    main()
