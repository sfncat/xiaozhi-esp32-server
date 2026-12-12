# -*- coding: utf-8 -*-
"""解析两类「自动化写好的记录」：
  1) 展览 bitable「变更汇总」表 -> 按最近批次/日期解析出 新增/更新/删除/统计
  2) 游戏 docx「每日更新记录」区块 -> 解析 上次/本次更新时间、本次新增游戏(NS/NS2)、工具发布
"""
import re
import time
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))


def _ms(v):
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _txt(v):
    if v is None:
        return ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, dict):
        return str(v.get("text") or v.get("link") or "").strip()
    if isinstance(v, list):
        return " ".join(_txt(x) for x in v).strip()
    return str(v).strip()


def _d(ms):
    return datetime.fromtimestamp(ms / 1000, CST).strftime("%Y-%m-%d") if ms else None


# ---------- 展览「变更汇总」 ----------
def parse_changes(client, app_token, table_id=None, days=None, change_type="新增"):
    if not table_id:
        r = client.get("/open-apis/bitable/v1/apps/%s/tables" % app_token, page_size=100)
        for t in (r.get("data") or {}).get("items") or []:
            if t.get("name") == "变更汇总":
                table_id = t.get("table_id")
                break
        if not table_id:
            raise ValueError("未找到名为「变更汇总」的表")

    items, pt = [], None
    while True:
        path = ("/open-apis/bitable/v1/apps/%s/tables/%s/records?page_size=200" % (app_token, table_id))
        if pt:
            path += "&page_token=" + pt
        r = client.get(path)
        d = r.get("data") or {}
        items += d.get("items") or []
        if d.get("has_more") and d.get("page_token"):
            pt = d["page_token"]
        else:
            break

    recs = []
    for it in items:
        f = it.get("fields", {}) or {}
        recs.append({"事项": _txt(f.get("变更事项")), "类型": _txt(f.get("变更类型")),
                     "场馆": _txt(f.get("场馆")), "展期": _txt(f.get("展期")),
                     "详情": _txt(f.get("详情")), "date": _ms(f.get("更新日期"))})
    dates = [x["date"] for x in recs if x["date"]]
    maxd = max(dates) if dates else None
    if days:
        cutoff = int(time.time() * 1000) - int(days) * 86400 * 1000
        sel = [x for x in recs if x["date"] and x["date"] >= cutoff]
    else:
        sel = [x for x in recs if x["date"] == maxd]  # 最近一次处理批次
    counts = {}
    for x in sel:
        counts[x["类型"]] = counts.get(x["类型"], 0) + 1
    picked = [x for x in sel if x["类型"] == change_type] if change_type else sel
    return {"table_id": table_id, "batch_date": _d(maxd),
            "counts": counts, "picked_type": change_type,
            "items": picked, "total_records": len(recs)}


# ---------- 游戏 docx「每日更新记录」 ----------
def parse_game_updates(client, doc_token):
    r = client.get("/open-apis/docx/v1/documents/%s/raw_content" % doc_token)
    content = (r.get("data") or {}).get("content", "")
    idx = content.rfind("每日更新记录")
    if idx < 0:
        raise ValueError("文档中未找到「每日更新记录」区块")
    seg = content[idx:]

    def grab(pat):
        m = re.search(pat, seg)
        return m.group(1).strip() if m else None

    rec_date = grab(r"每日更新记录\s*[（(]\s*([0-9]{4}-[0-9]{2}-[0-9]{2})\s*[)）]")
    last = grab(r"上次更新时间[：:]\s*([0-9]{4}-[0-9]{2}-[0-9]{2})")
    this = grab(r"本次更新时间[：:]\s*([0-9]{4}-[0-9]{2}-[0-9]{2})")

    new = []
    for m in re.finditer(r"(NS2?)[^\n：:]*[：:]\s*(\d+)\s*个新游戏[，,]\s*共\s*(\d+)\s*个", seg):
        new.append({"platform": m.group(1), "added": int(m.group(2)), "total": int(m.group(3))})
    new_total = sum(x["added"] for x in new)

    # 工具发布：取「游戏工具发布」之后、形如 "Xxx v1.2.3（date）：..." 的行
    tools = []
    m = re.search(r"游戏工具发布[：:]", seg)
    if m:
        for line in seg[m.end():].split("\n"):
            line = line.strip()
            if re.search(r"v\d+\.\d+", line):
                tools.append(line)
    return {"record_date": rec_date, "last_update": last, "this_update": this,
            "new": new, "new_total": new_total, "tools": tools}
