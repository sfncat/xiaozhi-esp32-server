#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
展览新开/即将开展 → HomeBrief 通知推送

流程:
  1. 用秘书马(飞书应用)凭证读「展览活动」多维表格(会随时更新)
  2. 依据 活动开始/结束时间 筛出:
       - 最近新开(recently opened): 已开始、未结束、开始距今 <= new_window_days
       - 即将开展(upcoming):        未开始、开始距今 <= upcoming_window_days、未结束
     并排除 展览状态 in exclude_statuses(默认「不关注」)
  3. 按配置经 MQTT(内网 HomeBrief) 或 HTTP(Bearer) 推送到 HomeBrief 墙屏

仅依赖 Python 标准库 + 系统 mosquitto_pub(MQTT 通道时)。
"""
import os
import sys
import json
import time
import argparse
import subprocess
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))


def load_env(path):
    d = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"').strip("'")
    return d


def get_tenant_token(base, app_id, app_secret, timeout=15):
    body = json.dumps({"app_id": app_id, "app_secret": app_secret}).encode()
    req = urllib.request.Request(
        base + "/open-apis/auth/v3/tenant_access_token/internal",
        data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        resp = json.loads(r.read())
    if resp.get("code") != 0 or not resp.get("tenant_access_token"):
        raise RuntimeError("tenant_access_token 失败: %s" % resp)
    return resp["tenant_access_token"]


def _get(url, token, timeout=20):
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def list_all_records(base, token, app_token, table_id, page_size=200):
    out, token_page = [], None
    while True:
        url = ("%s/open-apis/bitable/v1/apps/%s/tables/%s/records?page_size=%d"
               % (base, app_token, table_id, page_size))
        if token_page:
            url += "&page_token=" + token_page
        data = _get(url, token).get("data", {})
        out.extend(data.get("items", []))
        if data.get("has_more") and data.get("page_token"):
            token_page = data["page_token"]
        else:
            break
    return out


def _ms(v):
    """DateTime 字段 -> epoch 毫秒(int)；容错 None/字符串。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _text(v):
    if v is None:
        return ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, dict):
        return str(v.get("text") or v.get("link") or "").strip()
    if isinstance(v, list):
        return " ".join(_text(x) for x in v).strip()
    return str(v).strip()


def _link(v):
    if isinstance(v, dict):
        return v.get("link") or v.get("text") or ""
    if isinstance(v, list) and v:
        return _link(v[0])
    return _text(v)


def fmt_day(ms):
    if not ms:
        return "?"
    return datetime.fromtimestamp(ms / 1000, CST).strftime("%Y-%m-%d")


def normalize(rec):
    f = rec.get("fields", {}) or {}
    return {
        "id": rec.get("record_id"),
        "name": _text(f.get("活动名称")),
        "venue": _text(f.get("场馆")),
        "city": _text(f.get("城市")),
        "fee": _text(f.get("收费信息")),
        "status": _text(f.get("展览状态")),
        "link": _link(f.get("活动链接")),
        "intro": _text(f.get("活动简介")),
        "start": _ms(f.get("活动开始时间")),
        "end": _ms(f.get("活动结束时间")),
    }


def classify(items, now_ms, new_days, upcoming_days, exclude_statuses):
    day = 86400 * 1000
    excl = set(exclude_statuses or [])
    newly, upcoming = [], []
    for it in items:
        if not it["name"] or it["status"] in excl:
            continue
        s, e = it["start"], it["end"]
        if s is None:
            continue
        if e is not None and e < now_ms:      # 已结束
            continue
        if s <= now_ms:                         # 已开始
            if now_ms - s <= new_days * day:
                newly.append(it)
        else:                                   # 未开始
            if s - now_ms <= upcoming_days * day:
                upcoming.append(it)
    newly.sort(key=lambda x: x["start"])
    upcoming.sort(key=lambda x: x["start"])
    return newly, upcoming


def _line(it):
    tail = "·".join([p for p in (it["venue"], it["city"], it["fee"]) if p])
    return "%s（%s，%s~%s）" % (it["name"], tail, fmt_day(it["start"]), fmt_day(it["end"]))


def build_notices(newly, upcoming, cfg, now_ms):
    ttl = int(cfg["notice"].get("ttl_s", 259200))
    src = cfg["notice"].get("source", "展览雷达")
    expires_at = int(time.time() + ttl)
    mode = cfg["notice"].get("mode", "aggregate")
    notices = []

    def push(nid, title, body, url=""):
        notices.append({
            "id": nid, "title": title[:64], "body": body[:280],
            "url": url or "", "source": src, "expires_at": expires_at,
        })

    if mode == "per_exhibition":
        for it in newly:
            push("expo-new-" + str(it["id"]), "新展：" + it["name"], _line(it), it["link"])
        for it in upcoming:
            push("expo-soon-" + str(it["id"]), "即将开展：" + it["name"], _line(it), it["link"])
    else:  # aggregate: 最多两张卡
        if newly:
            body = "；".join(_line(it) for it in newly[:8])
            if len(newly) > 8:
                body += "；…等%d个" % len(newly)
            push("expo-newly-opened", "最近新开展览 · %d 个" % len(newly), body)
        if upcoming:
            body = "；".join(_line(it) for it in upcoming[:8])
            if len(upcoming) > 8:
                body += "；…等%d个" % len(upcoming)
            push("expo-upcoming", "即将开展 · %d 个" % len(upcoming), body)
    return notices


def publish_mqtt(mqtt_cfg, notice, dry_run):
    payload = {k: notice[k] for k in ("id", "title", "body", "url", "source", "expires_at")}
    payload["source"] = notice.get("source", "")
    msg = json.dumps(payload, ensure_ascii=False)
    cmd = ["mosquitto_pub", "-h", str(mqtt_cfg["host"]), "-p", str(mqtt_cfg["port"]),
           "-t", mqtt_cfg.get("topic", "homebrief/notice"), "-m", msg]
    if dry_run:
        print("  [DRY][MQTT] " + msg)
        return True
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("  [MQTT 失败] " + (r.stderr or "").strip(), file=sys.stderr)
        return False
    print("  [MQTT 已推] " + notice["title"])
    return True


def publish_http(http_cfg, token, notice, http_headers, dry_run):
    body = json.dumps({k: notice[k] for k in ("id", "title", "body", "url", "source", "expires_at")},
                      ensure_ascii=False).encode()
    if dry_run:
        print("  [DRY][HTTP] " + body.decode())
        return True
    req = urllib.request.Request(http_cfg["url"], data=body, method="POST",
                                 headers={"Content-Type": "application/json", **http_headers})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            print("  [HTTP %d] %s" % (r.status, notice["title"]))
        return True
    except urllib.error.HTTPError as e:
        print("  [HTTP %d] %s -> %s" % (e.code, notice["title"], e.read()[:200]), file=sys.stderr)
        return False
    except Exception as e:  # noqa
        print("  [HTTP 异常] %s -> %s" % (notice["title"], e), file=sys.stderr)
        return False


def main():
    ap = argparse.ArgumentParser(description="展览新开/即将开展 → HomeBrief 推送")
    ap.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"))
    ap.add_argument("--dry-run", action="store_true", help="只计算并打印，不真推送")
    ap.add_argument("--now", help="覆盖当前时间(ISO, 便于测试)，如 2026-12-12T10:00:00")
    args = ap.parse_args()

    cfg = json.load(open(args.config, encoding="utf-8"))
    cfgdir = os.path.dirname(os.path.abspath(args.config))
    env = load_env(os.path.join(cfgdir, ".env"))
    # .env 也可覆盖到环境
    for k, v in env.items():
        os.environ.setdefault(k, v)

    fs = cfg["feishu"]
    domain = fs.get("domain", "feishu")
    base = "https://open.larksuite.com" if "lark" in domain else "https://open.feishu.cn"
    app_id = os.environ.get("FEISHU_APP_ID")
    app_secret = os.environ.get("FEISHU_APP_SECRET")
    if not (app_id and app_secret):
        sys.exit("缺少 FEISHU_APP_ID / FEISHU_APP_SECRET（放 config 同目录 .env）")

    if args.now:
        now_ms = int(datetime.fromisoformat(args.now).replace(tzinfo=CST).timestamp() * 1000)
    else:
        now_ms = int(time.time() * 1000)

    flt = cfg.get("filter", {})
    token = get_tenant_token(base, app_id, app_secret)
    records = list_all_records(base, token, fs["app_token"], fs["table_id"])
    items = [normalize(r) for r in records]
    newly, upcoming = classify(
        items, now_ms,
        int(flt.get("new_window_days", 14)),
        int(flt.get("upcoming_window_days", 30)),
        flt.get("exclude_statuses", ["不关注"]),
    )

    print("读取 %d 条展览；最近新开 %d，即将开展 %d（判定基准 %s）"
          % (len(items), len(newly), len(upcoming),
             datetime.fromtimestamp(now_ms / 1000, CST).strftime("%Y-%m-%d %H:%M")))
    print("--- 最近新开 ---")
    for it in newly:
        print("  •", _line(it))
    print("--- 即将开展 ---")
    for it in upcoming:
        print("  •", _line(it))

    notices = build_notices(newly, upcoming, cfg, now_ms)
    if not notices:
        print("没有需要推送的新/即将展览，结束。")
        return 0

    nc = cfg["notice"]
    channel = nc.get("channel", "mqtt")
    ok = 0
    for n in notices:
        if channel == "http":
            hb_token = os.environ.get(nc["http"].get("token_env", "HB_NOTICE_TOKEN"), "")
            if not hb_token and not args.dry_run:
                print("  [跳过 HTTP] 缺 token", file=sys.stderr)
                continue
            ok += publish_http(nc["http"], hb_token, n, {"Authorization": "Bearer " + hb_token} if hb_token else {}, args.dry_run)
        else:
            ok += publish_mqtt(nc["mqtt"], n, args.dry_run)
    print("完成：%d/%d 条%s" % (ok, len(notices), "（dry-run）" if args.dry_run else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
