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
from datetime import datetime, timedelta

BASE = "https://open.feishu.cn"
HEADERS = {"#", "活动名称", "时间", "演出时间", "展期", "地点", "票价", "备注", "亮点", "开票状态"}
SECTIONS = [("今天/周末速览", "today"), ("未来两周演出", "twoweeks"),
            ("中高票价", "mid"), ("预售", "presale"), ("免费展览", "free")]
STOPS = ("场馆位置参考", "购票渠道", "更新记录")


def load_env(p):
    d = {}
    for line in open(p):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip().strip('"').strip("'")
    return d


def token_of(env_file):
    e = load_env(env_file)
    body = json.dumps({"app_id": e["FEISHU_APP_ID"], "app_secret": e["FEISHU_APP_SECRET"]}).encode()
    r = json.loads(urllib.request.urlopen(urllib.request.Request(
        BASE + "/open-apis/auth/v3/tenant_access_token/internal", data=body,
        headers={"Content-Type": "application/json"}), timeout=15).read())
    return r["tenant_access_token"]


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
    for tk in toks:
        if tk.startswith(STOPS):
            break
        hit = None
        for key, tag in SECTIONS:
            if tk.startswith(key):
                hit = tag
                break
        if hit:
            cur, ev = hit, None
            continue
        if tk in HEADERS:
            continue
        if is_int(tk):
            ev = {"n": int(tk), "f": []}
            if cur:
                secs[cur].append(ev)
            continue
        if ev is not None:
            ev["f"].append(tk)
    out = {}
    for tag, evs in secs.items():
        out[tag] = [{"n": e["n"],
                     "name": e["f"][0] if e["f"] else "",
                     "meta": " · ".join(e["f"][1:])}
                    for e in evs if e["f"]]
    return out


def _dates():
    """动态日期：today/周末尾，两周窗口。"""
    now = datetime.now()
    md = lambda d: "%d/%d" % (d.month, d.day)
    sunday = now + timedelta(days=(6 - now.weekday()) % 7)   # 本周日；周日当天即今天
    return {"today": md(now), "weekend_end": md(sunday),
            "up_from": md(now + timedelta(days=1)), "up_to": md(now + timedelta(days=16))}


def _items(evs, cap=8):
    return [{"primary": e["name"][:40], "meta": e["meta"][:60]} for e in evs[:cap]]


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
                "mqtt": {"host": "192.168.5.100", "port": 10066, "topic": "homebrief/notice"}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", default="EUZwd8qtDoLD9ZxeYG6cGjX1nab")
    ap.add_argument("--env-file", default="/home/kali/.hermes/.env")
    ap.add_argument("--notice-config", default="/home/kali/t2/testspace/feishu-gateway/config.json")
    ap.add_argument("--push", action="store_true")
    a = ap.parse_args()

    tk = token_of(a.env_file)
    content = doc_content(tk, a.doc)
    secs = parse(content)
    notices = build_notices(secs)
    docurl = "https://ccnku63d6gcn.feishu.cn/docx/%s" % a.doc
    for n in notices:
        n["url"] = docurl

    if not a.push:
        print(json.dumps({"dry": True, "doc": a.doc, "sections": {k: len(v) for k, v in secs.items()},
                          "notices": notices}, ensure_ascii=False, indent=1))
        return

    # 真推：复用 gateway.notifier.publish
    sys.path.insert(0, "/home/kali/workspace/homeinfoserver/feishu")
    from feishu_gateway import notifier
    cfg = load_notice_cfg(a.notice_config)
    res = []
    for n in notices:
        r = notifier.publish(n, cfg)
        res.append({"id": n["id"], "ok": r.get("ok"), "title": n["title"], "items": len(n["items"])})
    print(json.dumps({"pushed": len(notices), "results": res}, ensure_ascii=False))


if __name__ == "__main__":
    main()
