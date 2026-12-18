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
"""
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
           "collect", "main", "SOURCE_FEISHU", "SOURCE_MOTIANLUN"]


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


# ── 主流程 ────────────────────────────────────────────────────────

def collect(city="4403", weeks=4, low_price=200, max_pages=50, price_table=None):
    """抓取 + 过滤 + 跨源裁决，返回 (保留的演出, 被去重跳过的演出)。

    **跨源裁决（2026-12-14 拍板：谁便宜谁做主）**：
    对每场演出，比自己的最低票价与**对方源（飞书速报）**报的价格：
    - 对方更便宜 → 跳过本场（对方做主）；
    - 自己的更便宜或等价 → 保留（自己做主）；
    - 任一方无价 / 免费（不可比）→ **两边都保留**（宁多不少，屏上容量由 HB 裁决）。

    `price_table` 为 `PriceTable` 实例；为 `None` 时不做跨源裁决（全部保留）。
    """
    client = rss.MotianlunClient(city_id=city)
    all_shows = client.fetch_all(max_pages=max_pages)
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
    p.add_argument("--env-file", default=None, help="env 文件（注入 HB_NOTICE_TOKEN 等）")
    args = p.parse_args(argv)

    notice_cfg = _load_notice_cfg(args.notice_config)
    gate_cfg = _load_gate_cfg(args.notice_config)
    base_dir = os.path.dirname(os.path.abspath(args.notice_config))
    prices_path = args.prices or os.path.join(base_dir, "run", "show-prices.json")

    if args.env_file:
        for k, v in load_env(args.env_file).items():
            os.environ.setdefault(k, v)

    table = PriceTable(prices_path)
    kept, skipped = collect(city=args.city, weeks=args.weeks, low_price=args.low_price,
                             max_pages=args.max_pages, price_table=table)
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

    notice = build_notice(kept, limit=args.limit)
    out = {
        "kept": len(kept),
        "skipped_dedup": len(skipped),
        "dedup_names": [s.get("showName", "") for s in skipped][:10],
        "notice": notice,
    }
    if not args.push or notice is None:
        out["dry"] = True
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0

    from feishu_gateway import notifier as outlet
    r = outlet.deliver_or_publish(notice, notice_cfg, gate_cfg)
    out["push"] = {k: r.get(k) for k in ("ok", "channel", "via", "error", "http_error")}
    audit_path = notice_cfg.get("audit_log")
    if audit_path:
        audit(audit_path, "摩天轮折扣", "notice.publish",
              {"id": notice["id"], "kept": len(kept), "skipped_dedup": len(skipped)},
              ok=bool(r.get("ok")), reason=r.get("error"))
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
