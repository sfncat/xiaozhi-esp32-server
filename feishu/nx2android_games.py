#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
nx2android 支持游戏列表 —— docx 读取 + 相对上次快照的增量(新增/移除)检测。

做法:
  1. 用飞书应用读 docx 正文(docx raw_content)，解析出每款游戏
     (中文名/英文名/开始支持日期/类型/状态/TitleID)
  2. 与本地快照(按 TitleID 比对): 新增 = 现有没有的; 移除 = 快照有现在没有的
  3. 首次运行=建立基线, 并报「最新加入日期」那一批; 之后每次报真正增量
纯标准库。凭证与快照路径可配。
"""
import os
import sys
import re
import json
import argparse
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))
BASE = "https://open.feishu.cn"
DEFAULT_DOC = os.environ.get("FEISHU_NX2ANDROID_DOC", "")
TID_RE = re.compile(r"^[0-9A-F]{16}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def load_env(path):
    d = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"').strip("'")
    return d


def token(app_id, app_secret):
    body = json.dumps({"app_id": app_id, "app_secret": app_secret}).encode()
    req = urllib.request.Request(BASE + "/open-apis/auth/v3/tenant_access_token/internal",
                                 data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        resp = json.loads(r.read())
    if resp.get("code") != 0:
        raise RuntimeError("token 失败: %s" % resp)
    return resp["tenant_access_token"]


def raw_content(tk, doc):
    req = urllib.request.Request(BASE + "/open-apis/docx/v1/documents/%s/raw_content" % doc,
                                 headers={"Authorization": "Bearer " + tk})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            resp = json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            resp = json.loads(e.read())
        except Exception:
            raise RuntimeError("docx 读取 HTTP %s" % e.code)
    if resp.get("code") != 0:
        raise RuntimeError("docx 读取失败(权限?): code=%s msg=%s" % (resp.get("code"), resp.get("msg")))
    return (resp.get("data") or {}).get("content", "")


def parse_games(content):
    lines = [x.strip() for x in content.split("\n") if x.strip()]
    games = []
    for i, ln in enumerate(lines):
        if TID_RE.match(ln) and i >= 5:
            prev = lines[i - 5:i]  # [中文, 英文, 日期, 类型, 状态]
            if DATE_RE.match(prev[2]):
                games.append({"cn": prev[0], "en": prev[1], "date": prev[2],
                              "type": prev[3], "status": prev[4], "tid": ln})
    return games


def key(g):
    return g["tid"] or g["en"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", default=DEFAULT_DOC,
                    help="docx token；未传时读环境变量 FEISHU_NX2ANDROID_DOC")
    ap.add_argument("--env", default="/home/kali/t2/testspace/feishu/.env")
    ap.add_argument("--snapshot", default="/home/kali/t2/testspace/feishu/nx2android_games.json")
    ap.add_argument("--baseline", action="store_true", help="强制只建基线，不比对")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    args = ap.parse_args()

    if not args.doc:
        sys.exit("缺少 doc token：用 --doc 指定，或设置环境变量 FEISHU_NX2ANDROID_DOC")

    env = load_env(args.env)
    tk = token(env["FEISHU_APP_ID"], env["FEISHU_APP_SECRET"])
    games = parse_games(raw_content(tk, args.doc))
    if not games:
        sys.exit("未解析到任何游戏，检查文档结构/解析规则")
    cur = {key(g): g for g in games}
    dates = [g["date"] for g in games]
    maxdate = max(dates)
    newest = [g for g in games if g["date"] == maxdate]

    snap = None
    if os.path.exists(args.snapshot) and not args.baseline:
        try:
            snap = json.load(open(args.snapshot, encoding="utf-8"))
        except Exception:
            snap = None

    result = {"total": len(games), "date_min": min(dates), "date_max": maxdate}
    lines = []

    if snap is None:
        result.update({"mode": "baseline", "newest_date": maxdate,
                       "newest": newest})
        lines.append("【首次基线】共 %d 款，日期 %s ~ %s" % (len(games), min(dates), maxdate))
        lines.append("最新加入日期 %s（%d 款）：" % (maxdate, len(newest)))
        for g in newest:
            lines.append("  + %s / %s [%s·%s] %s" % (g["cn"], g["en"], g["type"], g["status"], g["tid"]))
    else:
        old = {key(g): g for g in snap.get("games", [])}
        added = [cur[k] for k in cur if k not in old]
        removed = [old[k] for k in old if k not in cur]
        # 也按「开始支持日期 > 上次日期」再补一层
        added.sort(key=lambda g: g["date"])
        removed.sort(key=lambda g: g.get("date", ""))
        result.update({"mode": "diff", "added": added, "removed": removed,
                       "prev_updated_at": snap.get("updated_at")})
        lines.append("【相对上次】现 %d 款（上次 %d）｜新增 %d，移除 %d"
                     % (len(games), len(old), len(added), len(removed)))
        if added:
            lines.append("新增：")
            for g in added:
                lines.append("  + %s / %s [%s·%s] %s（%s）" % (g["cn"], g["en"], g["type"], g["status"], g["tid"], g["date"]))
        else:
            lines.append("新增：无")
        if removed:
            lines.append("移除：")
            for g in removed:
                lines.append("  - %s / %s %s" % (g.get("cn"), g.get("en"), g.get("tid")))

    # 保存新快照
    os.makedirs(os.path.dirname(args.snapshot), exist_ok=True)
    json.dump({"updated_at": maxdate,
               "saved_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
               "games": games}, open(args.snapshot, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)

    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print("\n".join(lines))
        print("\n快照已更新:", args.snapshot)


if __name__ == "__main__":
    sys.exit(main())
