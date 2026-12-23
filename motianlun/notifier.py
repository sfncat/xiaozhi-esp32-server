# -*- coding: utf-8 -*-
"""摩天轮演出 → HIS 通知（HIS 侧适配器，模式 B）。

**角色**（`角色定位与消息统一规范-2026-12-14.md` §4 模式 B）：
摩天轮是**业务源**，只产事实（深圳演出列表）。本模块是 HIS 侧的适配器，负责
「归一 → 跨源去重 → 定级 → 载荷组装」，然后交给 **HIS 唯一出口**推给 HomeBrief。

**HIS 与 HB 的分工**（2026-12-14 拍板）：
- **HIS**：信息整合、定级别（`level`/`ttl_s`）、按优先级限流、跨源去重。
- **HB**：上屏策略（摆几张、挤掉谁、怎么排、划掉）——**HB 侧一行不改**，
  继续用它的 `MAX_NOTICES` / 等级配额 / 到期淘汰（`HomeBrief/panel/app/notices.py`）。

**跨源去重口径（2026-12-14 拍板：谁便宜谁做主）**：
摩天轮与飞书活动速报都推深圳演出，实测有 3 条完全同名。两边都报得出最低票价时，
**价低者做主**，价高者不推；一方无价（待查 / 免费 / 未报）则不参与裁决，两边都保留。
价目表落 `run/show-prices.json`（持久路径，**禁 `/tmp`**），带 `updated_at`，
超期视为过期不参与裁决 —— 因此**与两个 cron 的执行顺序无关**。

用法：
    python3 notifier.py --dry-run            # 只算不推
    python3 notifier.py --push                # 真推（走 HIS 唯一出口）
    python3 notifier.py --push --limit 6      # 限流条数（默认 6）
    python3 notifier.py --snapshot-only       # 只刷新给 InfoHub 读的快照（不推、不写价目表）

**InfoHub 只读投影（2026-12-19）**：真跑（`--push`）时顺手把「通过筛选的全部折扣/低价演出」
落成 `run/shows-snapshot.json`，InfoHub 用现成的 JSON connector 按路径读，不另写抓取代码。
两源各留各的事实：让位给飞书速报的场次也进快照，只是带 `yield_to_feishu=true`，
裁决规则仍只此一份（`feishu/common.py`），IH 不重算。抓取不完整（上游报错 / 页数耗尽）
**不落快照**——IH 那边是「完整快照才提交」，半截列表会被当成「其余都下架了」。
条目的 `updated_at` 是「内容最近一次变化的时间」：和上一份快照逐场比对，没变的沿用旧值——
否则每天刷新都等于「全部演出今天更新」，IH 的变更门铃会一次响几十下、按更新时间排序也没了意义。
"""
import datetime as _dt
import json
import os
import re
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_FEISHU = os.path.join(os.path.dirname(_HERE), "feishu")
sys.path.insert(0, _HERE)
sys.path.insert(0, _FEISHU)                          # feishu/common.py（共享基建）

from common import (audit, load_env, outbox_append, normalize_name, parse_price,
                   comparable_price, should_yield, PriceTable,
                   SOURCE_FEISHU, SOURCE_MOTIANLUN)
import molianlun_rss as rss                          # noqa: E402


# ── 归一化（跨源比对的唯一口径）────────────────────────────────────
# normalize_name / parse_price / PriceTable / should_yield 统一在
# `feishu/common.py`（两个子项目唯一的共享底座），此处只做再导出，
# 保持 `notifier.normalize_name(...)` 等既有调用点不破。
__all__ = ["normalize_name", "parse_price", "comparable_price", "should_yield",
           "PriceTable", "motianlun_price", "sort_key", "build_notice",
           "snapshot_entry", "build_snapshot", "write_snapshot", "load_previous_snapshot",
           "collect", "main", "SOURCE_FEISHU", "SOURCE_MOTIANLUN"]

CST = _dt.timezone(_dt.timedelta(hours=8))   # 家用时区，与 InfoHub 一致
SNAPSHOT_VERSION = 1
SNAPSHOT_SCOPE = "motianlun:discount_shows"   # InfoHub source.scope 写同一样


def _iso(day, hour=0, minute=0, second=0):
    return _dt.datetime(day.year, day.month, day.day, hour, minute, second,
                        tzinfo=CST).isoformat(timespec="seconds")


def motianlun_price(show):
    """摩天轮演出的最低票价（`priceInfo.yuanNum`）。取不到返回 None。"""
    pi = show.get("priceInfo") or {}
    raw = pi.get("yuanNum")
    try:
        return int(raw) if raw else None
    except (TypeError, ValueError):
        return None


# ── 归一：演出 → 通知载荷 ──────────────────────────────────────────

def sort_key(show):
    """排序键：折扣力度大 → 小，同折扣按票价升序。

    沿用 `molianlun_rss.py` 的 `_sort_key` 口径（不另造规则）。
    """
    di = show.get("discountInfo") or {}
    try:
        disc = float(di.get("num"))
    except (TypeError, ValueError):
        disc = 99.0
    price = motianlun_price(show)
    if price is None:
        price = 999999
    return (disc, price)


def build_notice(shows, limit=6, source="摩天轮折扣"):
    """演出列表 → 1 张聚合通知（HB 侧上屏策略不变）。

    形态说明（2026-12-14 拍板「在 HIS 上信息整合，定级别，由 HB 决定上屏策略」）：
    - **不逐场推**：78 场逐场推必然被 HB 配额淘汰殆尽，还会挤掉展览雷达的卡。
    - **1 张聚合卡**：`layout="list"` + `items[]`（`items` 是**单卡明细**，
      HB 上限 8、建议 ≤6 —— 这是载荷字段的物理上限，不是上屏策略）。
    - **id 固定**：重跑只更新不重复占位（HB 同 id 覆盖）。
    """
    picked = sorted(shows, key=sort_key)[:limit]
    if not picked:
        return None

    items = []
    lines = []
    for s in picked:
        name = s.get("showName", "")
        price = motianlun_price(s)
        di = s.get("discountInfo") or {}
        disc = (di.get("num", "") or "") + (di.get("suffix", "") or "")
        date = s.get("showDate", "")
        venue = s.get("venueName", "")
        meta_bits = []
        if disc:
            meta_bits.append("🔥 " + disc)
        if price is not None:
            meta_bits.append("¥%d 起" % price)
        if date:
            # 中文短格式：避免被 HB 的活动过期兜底（`\d{1,2}[/-]\d{1,2}`）误判，
            # 那条兜底的粒度是「整条通知」，认错一个场次日期整张卡就不下发。
            meta_bits.append(rss.format_date_cn(date))
        if venue:
            meta_bits.append(venue)
        meta = " · ".join(meta_bits)[:60]
        items.append({"primary": name[:40], "meta": meta})
        lines.append("%s（%s）" % (name, " ".join(meta_bits)))

    title = "🎫 摩天轮折扣演出 · %d 场" % len(picked)
    if len(shows) > len(picked):
        title += "（共 %d 场）" % len(shows)
    body = "；".join(lines)[:280]
    return {
        "id": "motianlun:digest",
        "title": title[:64],
        "source": source,
        "subtitle": "折扣力度优先 · %s" % (picked[0].get("showDate", "") or ""),
        "layout": "list",
        "accent": "teal",
        "level": "yellow",        # 2026-12-14 实测：info 档线上 8/8 已满，
                                  # 推入即挤掉同档剩余最短者（游戏更新卡）；
                                  # yellow 档 5/6 有余量。HB 配额可配置后（需求单 10
                                  # 的 H-8）再调回 info。red 是时效独占档，不占。
        "ttl_s": 86400,           # 1 天：折扣演出时效性强
        "items": items,
        "body": body,
        # **API 里没有 showUrl 字段**（实测顶层字段只有 showId/imgUrl/... ），
        # 详情页 URL 必须用 `molianlun_rss.show_url()` 拼 —— 直接取 showUrl 恒为空串。
        "url": rss.show_url(picked[0].get("showId", ""), picked[0].get("showName", "")),
    }


# ── 折扣加大（今日高优先级单场卡）─────────────────────────────────
#
# 对比上一份只读快照里的同场折扣/最低价：折扣数字变小（3.0折 → 2.0折）或最低价
# 变低 → 说明「同一个活动今天折扣又大了」，单独推一张 red 卡（聚合卡保持 yellow）。
# 只比上一份里已有的场次（新出现的不算「又大了」）。

_DISC_RE = re.compile(r"(\d+(?:\.\d+)?)\s*折")


def _discount_value(text):
    """'3.0折起' → 3.0（数字越小折扣越大）；解析不到 → None。"""
    m = _DISC_RE.search(str(text or ""))
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _show_discount_text(show):
    di = show.get("discountInfo") or {}
    return (str(di.get("num", "") or "") + str(di.get("suffix", "") or "")).strip()


def detect_discount_drops(shows, previous):
    """找出较上一份快照折扣变大 / 最低价变低的场次（按折扣力度排序）。"""
    prev = {}
    for old in (previous or {}).get("items") or []:
        if isinstance(old, dict) and old.get("id"):
            prev[str(old["id"])] = old
    drops = []
    for s in shows:
        sid = str(s.get("showId") or "")
        old = prev.get(sid)
        if not old:
            continue
        old_disc = _discount_value(old.get("discount"))
        new_disc = _discount_value(_show_discount_text(s))
        old_price = old.get("min_price")
        new_price = motianlun_price(s)
        disc_dropped = (old_disc is not None and new_disc is not None
                        and new_disc < old_disc - 1e-9)
        price_dropped = (old_price is not None and new_price is not None
                         and new_price < old_price)
        if disc_dropped or price_dropped:
            drops.append({
                "show": s,
                "old_discount": str(old.get("discount") or ""),
                "new_discount": _show_discount_text(s),
                "old_price": old_price,
                "new_price": new_price,
                "discount_dropped": disc_dropped,
                "price_dropped": price_dropped,
            })
    drops.sort(key=lambda d: sort_key(d["show"]))
    return drops


def build_drop_notices(drops, limit=3, source="摩天轮折扣"):
    """折扣加大 → 每场一张 red 卡（最多 limit 张，防刷屏）。"""
    out = []
    for d in drops:
        if len(out) >= limit:
            break
        s = d["show"]
        name = str(s.get("showName") or "").strip()
        sid = str(s.get("showId") or "")
        if not name or not sid:
            continue
        date = s.get("showDate") or ""
        venue = str(s.get("venueName") or "").strip()
        items, bits = [], []
        if d["discount_dropped"] and d["old_discount"] and d["new_discount"] \
                and d["old_discount"] != d["new_discount"]:
            items.append({"primary": "🔥 折扣",
                          "meta": "%s → %s" % (d["old_discount"], d["new_discount"])})
            bits.append("折扣 %s → %s" % (d["old_discount"], d["new_discount"]))
        if d["price_dropped"]:
            items.append({"primary": "🎫 票价",
                          "meta": "¥%d → ¥%d" % (d["old_price"], d["new_price"])})
            bits.append("票价 ¥%d → ¥%d" % (d["old_price"], d["new_price"]))
        if date:
            items.append({"primary": "🕒 时间", "meta": rss.format_date_cn(date)[:60]})
        if venue:
            items.append({"primary": "📍 地点", "meta": venue[:60]})
        headline = "🔥 折扣加大 · " if d["discount_dropped"] else "🔥 降价了 · "
        out.append({
            "id": "motianlun:drop:" + sid,
            "title": (headline + name)[:64],
            "source": source,
            "subtitle": "；".join(bits)[:40],
            "layout": "list",
            "accent": "teal",
            "level": "red",
            "ttl_s": 86400,
            "items": items,
            "body": ("%s｜%s" % (name, "｜".join(bits)))[:280],
            "url": rss.show_url(sid, name),
        })
    return out


# ── InfoHub 只读投影快照 ───────────────────────────────────────────
#
# 给 InfoHub 的 `http_json` connector 按路径读（声明式 mapping 只会「按路径取字段」，
# 所以这里把字段预整形好）。IH 的 kind 是 `show`（与飞书活动速报同一个 kind、不同 source），
# 属性名沿用速报那套（date_text / venue / price），屏端不用记两套。

def snapshot_entry(show, city_name, low_price, today, generated_at,
                   yielded=False, feishu_price=None):
    """演出 → IH 只读投影条目。

    - `yield_to_feishu` / `feishu_price`：本场在跨源裁决里是否让位给飞书速报、对方价多少。
      **两源各留各的事实**——让位的也进快照，只是打标记；规则仍只 `feishu/common.py` 一份。
    - `expires_at` = 场次结束日 23:59:59（+08:00）：IH 的 active 查询据此自动滤掉已结束的场，
      与 `should_include` 的「演出已结束」同一口径。
    """
    pi = show.get("priceInfo") or {}
    price = motianlun_price(show)
    di = show.get("discountInfo") or {}
    disc = (di.get("num", "") or "") + (di.get("suffix", "") or "")
    date_raw = (show.get("showDate") or "").strip()
    date_text = rss.format_date_cn(date_raw)
    venue = (show.get("venueName") or "").strip()
    low = price is not None and price <= low_price
    price_text = "¥%d 起" % price if price is not None else ""
    tags = [t for t in (disc, "≤¥%d" % low_price if low else "") if t]
    bits = [b for b in (date_text, venue, price_text, disc) if b]
    rng = rss._parse_date_range(date_raw)
    stype = show.get("showType") or {}
    return {
        "id": str(show.get("showId") or ""),
        "title": (show.get("showName") or "").strip(),
        "summary": " · ".join(bits)[:120],
        "updated_at": generated_at,
        "status": "expired" if rng and rng[1] < today else "active",
        "start_at": _iso(rng[0]) if rng else None,
        "end_at": _iso(rng[1], 23, 59, 59) if rng else None,
        "expires_at": _iso(rng[1], 23, 59, 59) if rng else None,
        "date_text": date_text,
        "date_raw": date_raw,
        "venue": venue,
        "city": city_name,
        "price": price_text,
        "min_price": price,
        "discount": disc,
        "show_type": stype.get("displayName") or stype.get("name") or "",
        "yield_to_feishu": bool(yielded),
        "feishu_price": feishu_price,
        "tags": tags,
        "url": rss.show_url(str(show.get("showId") or ""), show.get("showName") or ""),
    }


def load_previous_snapshot(path):
    """上一份快照（同 scope 才算数）；读不到 / 损坏 / 换了 scope → None，当作首次生成。"""
    try:
        with open(path, encoding="utf-8") as f:
            snap = json.load(f)
    except (OSError, ValueError):
        return None
    if isinstance(snap, dict) and snap.get("scope") == SNAPSHOT_SCOPE \
            and isinstance(snap.get("items"), list):
        return snap
    return None


def _same_show(old, new):
    """两份条目除 `updated_at` 外逐字段相同 = 这场演出没变。"""
    return ({k: v for k, v in old.items() if k != "updated_at"}
            == {k: v for k, v in new.items() if k != "updated_at"})


def build_snapshot(kept, skipped, city="4403", city_name="深圳", weeks=4, low_price=200,
                   today=None, generated_at=None, price_table=None, previous=None):
    """(kept, skipped) → IH 只读快照文档。`items` = 通过筛选的全部演出（含让位的，带标记）。

    `previous` = 上一份快照（`load_previous_snapshot` 的结果，可为 None）：内容没变的场次沿用它的
    `updated_at`；新出现或有变化的用本次 `generated_at`。返回文档里 `changed` = 后者的条数。
    """
    today = today or rss.datetime.now().date()
    generated_at = generated_at or _dt.datetime.now(CST).isoformat(timespec="seconds")

    def theirs(show):
        if price_table is None:
            return None
        norm = normalize_name(show.get("showName", ""))
        return price_table.get(norm, SOURCE_FEISHU) if norm else None

    prev_by_id = {str(old["id"]): old for old in (previous or {}).get("items", [])
                 if isinstance(old, dict) and old.get("id")}
    items = []
    for shows, yielded in ((kept, False), (skipped, True)):
        for s in shows:
            entry = snapshot_entry(s, city_name, low_price, today, generated_at,
                                   yielded=yielded, feishu_price=theirs(s))
            if entry["id"] and entry["title"]:   # IH 要求 id/title 必填，缺的进不去
                items.append(entry)
    changed = 0
    for entry in items:
        old = prev_by_id.get(entry["id"])
        if old and old.get("updated_at") and _same_show(old, entry):
            entry["updated_at"] = old["updated_at"]   # 没变就沿用，别假装「今天更新」
        else:
            changed += 1
    return {
        "v": SNAPSHOT_VERSION,
        "source": "motianlun",
        "scope": SNAPSHOT_SCOPE,
        "generated_at": generated_at,
        "city": str(city),
        "city_name": city_name,
        "weeks": weeks,
        "low_price": low_price,
        "kept": len(kept),
        "skipped_dedup": len(skipped),
        "changed": changed,          # 新出现或有变化的条数；其余沿用上一份的 updated_at
        "items": items,
    }


def write_snapshot(path, snapshot):
    """原子落盘（先写 `.tmp` 再 `os.replace`），IH 不会读到半截文件。"""
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return path


# ── 主流程 ────────────────────────────────────────────────────────

def collect(city="4403", weeks=4, low_price=200, max_pages=50, price_table=None, report=None):
    """抓取 + 过滤 + 跨源裁决，返回 (保留的演出, 被去重跳过的演出)。

    **跨源裁决（2026-12-14 拍板：谁便宜谁做主）**：
    对每场演出，比自己的最低票价与**对方源（飞书速报）**报的价格：
    - 对方更便宜 → 跳过本场（对方做主）；
    - 自己的更便宜或等价 → 保留（自己做主）；
    - 任一方无价 / 免费（不可比）→ **两边都保留**（宁多不少，屏上容量由 HB 裁决）。

    `price_table` 为 `PriceTable` 实例；为 `None` 时不做跨源裁决（全部保留）。
    `report`（dict，可选）回填本次抓取情况：`complete`（是否自然抓完）、`fetched`（去重后条数）——
    只读快照只在 `complete` 时才落盘。
    """
    client = rss.MotianlunClient(city_id=city)
    all_shows = client.fetch_all(max_pages=max_pages)
    if report is not None:
        report["complete"] = bool(getattr(client, "last_complete", False))
        report["fetched"] = len(all_shows)
    today = rss.datetime.now().date()
    kept, skipped = [], []
    for s in all_shows:
        include, _reason = rss.should_include(s, today, weeks, low_price)
        if not include:
            continue
        if price_table is not None:
            norm = normalize_name(s.get("showName", ""))
            theirs = price_table.get(norm, SOURCE_FEISHU) if norm else None
            if should_yield(motianlun_price(s), theirs):
                skipped.append(s)
                continue
        kept.append(s)
    return kept, skipped


def _load_notice_cfg(path):
    """读网关配置里的 notice 段（出口配置与飞书共用一份）。"""
    with open(path, encoding="utf-8") as f:
        c = json.load(f)
    return c.get("notice") or c


def _load_gate_cfg(path):
    """读网关 config 顶层的 delivery_gate（单发送者闸门）；缺省=关闭。"""
    try:
        with open(path, encoding="utf-8") as f:
            c = json.load(f)
        return c.get("delivery_gate") or {}
    except Exception:
        return {}


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(description="摩天轮演出 → HIS 通知（模式 B 适配器）")
    p.add_argument("--push", action="store_true", help="真推（默认只算不推）")
    p.add_argument("--dry-run", action="store_true", help="同默认行为（只算不推，兼容显式写法）")
    p.add_argument("--city", default="4403")
    p.add_argument("--city-name", default="深圳")
    p.add_argument("--weeks", type=int, default=4)
    p.add_argument("--low-price", type=int, default=200)
    p.add_argument("--max-pages", type=int, default=50)
    p.add_argument("--limit", type=int, default=6, help="单卡明细条数上限（HB 上限 8，建议 ≤6）")
    p.add_argument("--notice-config", default="/home/kali/t2/testspace/feishu-gateway/config.json",
                   help="网关配置（取 notice 段作出口配置）")
    p.add_argument("--prices", default=None, help="价目表路径（默认 <notice 配置目录>/run/show-prices.json）")
    p.add_argument("--snapshot", default=None, help="IH 只读快照路径（默认 <notice 配置目录>/run/shows-snapshot.json）")
    p.add_argument("--snapshot-only", action="store_true",
                   help="只刷新 IH 只读快照：不推、不写价目表（上线/补数用）")
    p.add_argument("--env-file", default=None, help="env 文件（注入 HB_NOTICE_TOKEN 等）")
    args = p.parse_args(argv)

    notice_cfg = _load_notice_cfg(args.notice_config)
    gate_cfg = _load_gate_cfg(args.notice_config)
    base_dir = os.path.dirname(os.path.abspath(args.notice_config))
    prices_path = args.prices or os.path.join(base_dir, "run", "show-prices.json")
    snapshot_path = args.snapshot or os.path.join(base_dir, "run", "shows-snapshot.json")

    if args.env_file:
        for k, v in load_env(args.env_file).items():
            os.environ.setdefault(k, v)

    table = PriceTable(prices_path)
    report = {}
    kept, skipped = collect(city=args.city, weeks=args.weeks, low_price=args.low_price,
                             max_pages=args.max_pages, price_table=table, report=report)
    # 摩天轮自己的价也写回价目表（供飞书速报侧对称裁决）。
    # 按源分槽，不会覆盖飞书记的价 —— 覆盖了裁决就失效。
    #
    # **只有真推（--push）才落盘**（2026-12-18 评审 P0-3）：dry-run / 管理台预览
    # 剥掉 --push，不得改共享价目表；真实 cron 带 --push，落盘行为不变。
    if args.push:
        for s in kept + skipped:
            table.put(normalize_name(s.get("showName", "")), motianlun_price(s),
                      SOURCE_MOTIANLUN, s.get("showId"))
        table.save()

    # 上一份快照要在写新快照前读：既用于沿用 updated_at，也用于检测「今天折扣变大」。
    previous = load_previous_snapshot(snapshot_path)

    # IH 只读快照：真跑 / --snapshot-only 才落盘；抓取不完整不落——半截列表到了 IH 那边
    # 会被当成「其余都下架了」（IH 只认完整快照）。dry-run 一律不写（同价目表的 P0-3 口径）。
    snapshot_info = None
    if args.push or args.snapshot_only:
        if report.get("complete", True):
            snap = build_snapshot(kept, skipped, city=args.city, city_name=args.city_name,
                                  weeks=args.weeks, low_price=args.low_price, price_table=table,
                                  previous=previous)
            write_snapshot(snapshot_path, snap)
            snapshot_info = {"path": snapshot_path, "items": len(snap["items"]),
                             "changed": snap["changed"]}
        else:
            snapshot_info = {"path": snapshot_path, "skipped": "incomplete_fetch",
                             "fetched": report.get("fetched")}
            print("[WARN] 抓取不完整，未落 IH 只读快照：%s" % json.dumps(
                snapshot_info, ensure_ascii=False), file=sys.stderr)

    notice = build_notice(kept, limit=args.limit)
    drop_notices = build_drop_notices(detect_discount_drops(kept, previous))
    out = {
        "kept": len(kept),
        "skipped_dedup": len(skipped),
        "dedup_names": [s.get("showName", "") for s in skipped][:10],
        "notice": notice,
        "drop_notices": drop_notices,
    }
    if snapshot_info:
        out["snapshot"] = snapshot_info
    if args.snapshot_only:
        out["dry"] = True
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    if not args.push or (notice is None and not drop_notices):
        out["dry"] = True
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0

    from feishu_gateway import notifier as outlet
    to_send = ([notice] if notice else []) + drop_notices
    audit_path = notice_cfg.get("audit_log")
    pushes = []
    all_ok = True
    for n in to_send:
        r = outlet.deliver_or_publish(n, notice_cfg, gate_cfg)
        pushes.append({"id": n["id"],
                       **{k: r.get(k) for k in ("ok", "channel", "via", "error", "http_error")}})
        if audit_path:
            audit(audit_path, "摩天轮折扣", "notice.publish",
                  {"id": n["id"], "kept": len(kept), "skipped_dedup": len(skipped)},
                  ok=bool(r.get("ok")), reason=r.get("error"))
        if not r.get("ok"):
            all_ok = False
    out["pushes"] = pushes
    if pushes:
        out["push"] = {k: pushes[0].get(k) for k in ("ok", "channel", "via", "error", "http_error")}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
