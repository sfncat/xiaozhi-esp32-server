# -*- coding: utf-8 -*-
"""解析两类「自动化写好的记录」：
  1) 展览 bitable「变更汇总」表 -> 按最近批次/日期解析出 新增/更新/删除/统计
  2) 游戏 docx「每日更新记录」区块 -> 解析 上次/本次更新时间、本次新增游戏(NS/NS2)、工具发布
"""
import os
import re
import json
import time
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))

# 游戏列表快照：按 TitleID 比对出本次新增的具体游戏（见 parse_game_updates）
_TID_RE = re.compile(r"^[0-9A-F]{16}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_game_catalog(content):
    """从 docx 正文解析游戏全表：中文名/英文名/开始支持日期/类型/状态/TitleID。
    表头分两段排版，数据行固定 6 列；以 TitleID(16位十六进制) 定位，往前取 5 行。"""
    lines = [x.strip() for x in content.split("\n") if x.strip()]
    games = []
    for i, ln in enumerate(lines):
        if _TID_RE.match(ln) and i >= 5:
            prev = lines[i - 5:i]
            if _DATE_RE.match(prev[2]):
                games.append({"cn": prev[0], "en": prev[1], "date": prev[2],
                              "type": prev[3], "status": prev[4], "tid": ln})
    return games


def _game_key(g):
    return g.get("tid") or g.get("en")


def _read_game_snapshot(path):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _write_game_snapshot(path, games, date):
    if not path:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"updated_at": date, "games": games}, f, ensure_ascii=False)
    os.replace(tmp, path)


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
def parse_game_updates(client, doc_token, snapshot_path=None, save_snapshot=True):
    """解析游戏更新。

    「每日更新记录」段只有新增个数（NS/NS2），没有名字；具体新增游戏名按
    游戏全表的 TitleID 与快照 diff 得出（见 added_games）。逻辑与 feishu/
    nx2android_games.py 一致：谁在快照里没有就是新增。

    snapshot_path=None 时不做 diff（兼容旧调用）；首次无快照时把当前全表
    当基线写回，added_games 留空，避免首次误报全量新增。

    有快照且全表已追平（added_games 为空）时，置 already_pushed=True 并清零
    new/new_total：「每日更新记录」里的个数只是上次批次残留，不该再回退成
    无名单的平台统计文案重复推送。
    """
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

    # 具体新增游戏：全表按 TitleID 与快照 diff（「每日更新记录」段只给个数）
    added = []
    already_pushed = False
    catalog = _read_game_snapshot(snapshot_path) if snapshot_path else None
    if snapshot_path:
        catalog_now = _parse_game_catalog(content)
        if catalog is None:
            # 首次运行：建基线，不报全量新增（避免 172 款全当新游戏刷屏）
            if save_snapshot and catalog_now:
                _write_game_snapshot(snapshot_path, catalog_now, this or rec_date or "")
        else:
            old_keys = set(_game_key(g) for g in (catalog.get("games") or []))
            added = [g for g in catalog_now if _game_key(g) not in old_keys]
            added.sort(key=lambda g: (g["date"], g["cn"]))
            if not added:
                # 全表已与快照追平：「每日更新记录」里的新增个数是上次批次的历史残留
                # （定时推送每天照跑，文档没更新时就会跨天重推同一批）。清零统计，
                # 避免 build_games_notice 回退成「NS · 共 N 款」的无名单旧闻。
                already_pushed = True
                new_total = 0
                new = []
            if save_snapshot:
                _write_game_snapshot(snapshot_path, catalog_now, this or rec_date or "")

    return {"record_date": rec_date, "last_update": last, "this_update": this,
            "new": new, "new_total": new_total, "tools": tools,
            "added_games": added, "already_pushed": already_pushed}


# ---------- 展览活动表：逐展览「新收录/新开幕」 ----------
def parse_expo_push(client, app_token, table_id=None, open_days=7, new_days=7,
                    exclude_status=None, max_items=20):
    """从「展览活动表」逐条判定：
       new_flag  = 创建时间在近 new_days 天（新收录）
       open_flag = 活动开始时间在近 open_days 天内、未结束（实际新开幕）
       命中任一即返回，每条带 record_id（便于端侧逐卡划掉）。"""
    if not table_id:
        r = client.get("/open-apis/bitable/v1/apps/%s/tables" % app_token, page_size=100)
        for t in (r.get("data") or {}).get("items") or []:
            if t.get("name") == "展览活动表":
                table_id = t.get("table_id")
                break
        if not table_id:
            raise ValueError("未找到「展览活动表」")

    items, pt = [], None
    while True:
        path = "/open-apis/bitable/v1/apps/%s/tables/%s/records?page_size=200" % (app_token, table_id)
        if pt:
            path += "&page_token=" + pt
        r = client.get(path)
        d = r.get("data") or {}
        items += d.get("items") or []
        if d.get("has_more") and d.get("page_token"):
            pt = d["page_token"]
        else:
            break

    now = int(time.time() * 1000)
    day = 86400 * 1000
    excl = set(exclude_status or ["不关注", "已参观"])
    out = []
    for it in items:
        f = it.get("fields", {}) or {}
        name = _txt(f.get("活动名称"))
        status = _txt(f.get("展览状态"))
        if not name or status in excl:
            continue
        start = _ms(f.get("活动开始时间"))
        end = _ms(f.get("活动结束时间"))
        created = _ms(f.get("创建时间"))
        if end is not None and end < now:      # 已结束
            continue
        open_flag = bool(start) and start <= now and (now - start) <= open_days * day and (end is None or end >= now)
        new_flag = bool(created) and (now - created) <= new_days * day
        if not (open_flag or new_flag):
            continue
        out.append({
            "record_id": it.get("record_id"), "name": name, "status": status,
            "venue": _txt(f.get("场馆")), "city": _txt(f.get("城市")), "fee": _txt(f.get("收费信息")),
            "start": start, "end": end, "intro": _txt(f.get("活动简介")),
            "link": _txt(f.get("活动链接")),
            "new_flag": new_flag, "open_flag": open_flag,
            "badge": "新开幕" if open_flag else "新收录",
        })
    out.sort(key=lambda x: (0 if x["open_flag"] else 1, -(x["start"] or 0)))
    return {"table_id": table_id, "scanned": len(items), "count": len(out), "items": out[:max_items]}
