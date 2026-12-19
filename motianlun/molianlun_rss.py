#!/usr/bin/env python3
"""
摩天轮（motianlun.cn）深圳演出折扣 RSS 爬虫

抓取深圳（cityId=4403）的演出列表，过滤低价/折扣/近期演出，生成标准 RSS 2.0。

API 结构（2026-12-13 实测）：
  POST https://www.motianlun.cn/mtl_recommendapi/pub/search/v4/find_show_list
  body: {"cityId":"4403", "showCityList":["4403"], "offset":0, "length":50, ...}
  返回: data.searchData[] 数组
  折扣字段: displayDiscount=true 时 discountInfo={"num":"6.2","suffix":"折起"}

用法:
  python3 molianlun_rss.py                          # 默认参数，输出到 /tmp/molianlun-shenzhen.xml
  python3 molianlun_rss.py --out /var/www/rss.xml   # 指定输出路径
  python3 molianlun_rss.py --city 4403 --low-price 200 --weeks 4
  python3 molianlun_rss.py --all   # 不过滤，全部163条都输出

cron 每天 8:00 跑:
  0 8 * * * /usr/bin/python3 /path/to/molianlun_rss.py --out /srv/rss/molianlun-shenzhen.xml
"""

import argparse
import hashlib
import json
import os
import random
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import formatdate


# ── 配置 ──────────────────────────────────────────────────────────

API_BASE = os.environ.get("MOTIANLUN_API_BASE", "https://www.motianlun.cn").rstrip("/")
API_PATH = "/mtl_recommendapi/pub/search/v4/find_show_list"
API_VER = "6.94.1"

# 默认请求头（CloudWAF 会拦不带这些 header 的请求）
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json",
    "Origin": API_BASE,
    "Referer": API_BASE + "/shenzhen",
    "src": "web",
    "source": "web",
    "ver": API_VER,
    "X-Requested-With": "XMLHttpRequest",
}


# ── 工具函数 ──────────────────────────────────────────────────────

def _device_id() -> str:
    """生成一个伪固定的 device-id（MD5 of a seed）"""
    # 用 hostname + 一个固定 salt，这样同一台机器每次生成一样
    try:
        import socket
        seed = f"molianlun-rss@{socket.gethostname()}"
    except Exception:
        seed = "molianlun-rss-default"
    return hashlib.md5(seed.encode()).hexdigest()


def _sale_channel_id() -> str:
    """摩天轮 web 端 sale-channel-id，硬编码从浏览器抓包得到"""
    return "6ab242473e733f00012118ab"


def _ts_ms() -> str:
    return str(int(time.time() * 1000))


def _parse_date_range(date_str: str) -> tuple | None:
    """
    解析摩天轮日期格式 "2026.12.25-2027.01.02" 或 "2026.12.25"
    返回 (start_date, end_date) 或 None（解析失败）
    """
    if not date_str:
        return None
    try:
        parts = date_str.split("-")
        # 去掉空格
        parts = [p.strip() for p in parts]

        if len(parts) == 1:
            start = end = datetime.strptime(parts[0], "%Y.%m.%d").date()
        elif len(parts) == 2:
            start = datetime.strptime(parts[0], "%Y.%m.%d").date()
            # 结束日期可能是 "2026.01.02" 这种跨年度
            if "." in parts[1]:
                end = datetime.strptime(parts[1], "%Y.%m.%d").date()
            else:
                # 只有月日，补 start 的年份
                end = datetime.strptime(f"{start.year}.{parts[1]}", "%Y.%m.%d").date()
                if end < start:
                    end = end.replace(year=start.year + 1)
        else:
            return None
        return (start, end)
    except ValueError:
        return None


def format_date_cn(date_str: str) -> str:
    """摩天轮日期 → 中文短格式：`2026.12.25` → `12月25日`；跨天 `2026.12.25-2027.01.02` → `12月25日-1月2日`。

    **为什么不用原格式上屏（2026-12-14）**：HomeBrief 的活动过期兜底按
    `(\\d{1,2})[/-](\\d{1,2})` 从明细 meta 里认「活动日期」，认到就可能把整条
    通知判为过期而不下发（判定粒度是整条通知，见需求单 10 的 H-10）。
    原格式 `2026.12.25-2027.01.02` 会被它误解析成 `(25, 20)` 这种非法月日 ——
    现在靠 HB「解析抛异常即放过」的分支侥幸不触发，但那是对方的实现细节，
    对方哪天把分隔符放开就会整卡消失。中文格式不匹配该正则，兜底判定权
    交回推送方自己（我们已按**场次结束日**过滤过期的场）。
    """
    if not date_str:
        return ""
    rng = _parse_date_range(date_str)
    if rng is None:
        return date_str[:16]
    start, end = rng
    if start == end:
        return "%d月%d日" % (start.month, start.day)
    return "%d月%d日-%d月%d日" % (start.month, start.day, end.month, end.day)


def show_url(show_id: str, show_name: str) -> str:
    """生成摩天轮演出详情页 URL"""
    slug = urllib.parse.quote(show_name[:30])
    return f"https://www.motianlun.cn/show/{show_id}?name={slug}"


# ── API 客户端 ─────────────────────────────────────────────────────

class MotianlunClient:
    def __init__(self, city_id: str = "4403", page_size: int = 50):
        self.city_id = city_id
        self.page_size = page_size
        self.headers = dict(DEFAULT_HEADERS)
        self.headers["device-id"] = _device_id()
        self.headers["sale-channel-id"] = _sale_channel_id()

    def fetch_page(self, offset: int, length: int | None = None) -> dict:
        length = length or self.page_size
        ts = _ts_ms()
        params = f"src=web&time={ts}&ver={API_VER}"
        url = f"{API_BASE}{API_PATH}?{params}"

        body = {
            "src": "web",
            "ver": API_VER,
            "time": ts,
            "cityId": self.city_id,
            "showCityList": [self.city_id],
            "beginDateTime": None,
            "endDateTime": None,
            "sorting": "weight",
            "showType": None,
            "needShowTypeOption": False,
            "offset": offset,
            "length": length,
        }

        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers=self.headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            print(f"[ERROR] HTTP {e.code} fetching offset={offset}", file=sys.stderr)
            return {"statusCode": e.code, "success": False}
        except Exception as e:
            print(f"[ERROR] {e}", file=sys.stderr)
            return {"statusCode": 0, "success": False}

    def fetch_all(self, max_pages: int = 50) -> list:
        """分页拉完所有演出。

        **分页坑（2026-12-14 实测，勿回退）**：
        服务端的 `offset` 会被**页对齐**（请求 130 → 回 `offset:120`；请求 140 → 回 `offset:140`），
        且边界页会返回「整页 + 尾部余量」（`offset=140` 实返 **36** 条，`pagination.pageSize` 仍写 20，
        `total` 还会从 156 翻倍成 312 —— 那是计数 bug，不是真有 312 条）。
        更麻烦的是：边界页返回的 36 条里，**末尾 20 条正好是第 1 页的内容**
        （首尾 showId 完全一致），即服务端在边界页把首页塞了回来。
        旧实现按 `pagination.pageSize` 累加 offset，于是：边界页拿不全 → **漏 2 条**（154/156），
        之后每页都是重复数据 → 白打 21 次请求。

        修法：① 以 `pagination.offset`（服务端回显）校正基准；
              ② 以**本页实际条数**推进 offset（`echo + len(searchData)`），不信任 `pageSize`；
              ③ 本页 0 新增即停（防回绕死循环）。

        **实测结论**：修好后 **8 页拿全 151 条**（唯一 id 稳定为 151，多轮重扫结果一致）。
        上游 `total` 报 156，比实际可见多 5 条 —— 那是上游计数包含了列表外条目
        （边界页把首页重复塞入导致 total 虚高），**不是分页漏项**，重扫补不回。
        故 `total` 只作参考，不作停止判据；以「实际去重后的唯一条数」为准。
        """
        all_shows = []
        seen_ids = set()
        offset = 0
        expected_total = None
        # 完整性标记（供适配器判断能否把结果当「完整快照」交给 InfoHub 只读投影）：
        # 上游报错、或页数耗尽仍没走到自然结束 = 不完整；空页 / 回绕 = 正常结束。
        self.last_complete = False
        for page in range(max_pages):
            data = self.fetch_page(offset)
            if data.get("statusCode") != 200:
                print(f"[WARN] API returned {data.get('statusCode')}, stopping at offset={offset}",
                      file=sys.stderr)
                break

            d = data.get("data", {})
            shows = d.get("searchData", [])
            if not shows:
                self.last_complete = True
                break

            # 去重（边界页与前页有重叠；offset 回绕时整页重复）
            new_shows = []
            for s in shows:
                sid = s.get("showId")
                if sid and sid not in seen_ids:
                    seen_ids.add(sid)
                    new_shows.append(s)
            all_shows.extend(new_shows)

            p = d.get("pagination", {})
            echo = p.get("offset")
            if echo is not None:
                offset = int(echo)
            if expected_total is None:
                expected_total = p.get("total", 0)

            print(f"  page {page + 1}: offset={offset} got {len(new_shows)} new (of {len(shows)} raw), "
                  f"unique so far: {len(all_shows)} (api total={expected_total})", file=sys.stderr)

            # 本页没有新条目 = 已回绕到重复区，停（防死循环）
            if not new_shows:
                self.last_complete = True
                break

            # 按**本页实际条数**推进，不信任 pagination.pageSize（边界页两者不一致）
            offset += len(shows)
            time.sleep(0.5)  # 友好限速

        return all_shows


# ── 过滤 ──────────────────────────────────────────────────────────

def should_include(
    show: dict,
    today: datetime.date,
    max_weeks: int,
    low_price_threshold: int,
) -> tuple[bool, str]:
    """
    判断一个演出是否应该进入 RSS。
    返回 (include, reason)
    """
    pi = show.get("priceInfo") or {}
    price_yuan = pi.get("yuanNum")
    try:
        price = int(price_yuan) if price_yuan else 999999
    except ValueError:
        price = 999999

    date_range = _parse_date_range(show.get("showDate", ""))
    if date_range is None:
        return False, f"无法解析日期 {show.get('showDate')}"

    start, end = date_range

    # 儿童类排除（用户不想要）
    stype = show.get("showType") or {}
    if stype.get("name") == "Children":
        return False, f"排除儿童亲子"

    # 高价演唱会排除：票价 >800
    if price > 800:
        return False, f"排除高价 (>¥800，实际 ¥{price})"

    # 已经过期的演出
    if end < today:
        return False, f"演出已结束 ({end})"

    # 超出时间窗口（太远的未来不关心）
    window_end = today + timedelta(weeks=max_weeks)
    if start > window_end:
        return False, f"超出 {max_weeks} 周窗口 (start={start}, window_end={window_end})"

    # 判断条件
    is_low_price = price <= low_price_threshold
    has_discount = show.get("displayDiscount", False)
    discount_info = show.get("discountInfo") or {}
    discount_num = discount_info.get("num", "")
    discount_suffix = discount_info.get("suffix", "")

    # RSS 里只保留有价值的：低价 或 有折扣
    if is_low_price or has_discount:
        tags = []
        if has_discount:
            tags.append(f"{discount_num}{discount_suffix}")
        if is_low_price:
            tags.append(f"≤¥{low_price_threshold}")
        return True, "+".join(tags) if tags else "符合条件"

    return False, f"价格 ¥{price} 高于阈值 ¥{low_price_threshold}，无折扣"


# ── RSS 生成 ───────────────────────────────────────────────────────

TYPE_EMOJI = {
    "VocalConcert": "🎤",  # 演唱会
    "Musical": "🎭",       # 音乐剧
    "Play": "🎬",          # 话剧歌剧
    "Concert": "🎼",       # 音乐会
    "Livehouse": "🏠",     # Livehouse
    "StandUp": "💬",       # 脱口秀/曲艺
    "Sports": "🏀",        # 体育赛事
    "Children": "🧒",      # 儿童剧
}


def _show_type_emoji(show_type: dict) -> str:
    if not show_type:
        return "🎟️"
    name = show_type.get("name", "")
    return TYPE_EMOJI.get(name, "🎟️")


def _desc_html(show: dict, price: int, max_weeks: int, low_price_threshold: int) -> str:
    """生成 item 的 HTML description"""
    pi = show.get("priceInfo") or {}
    display_price = show.get("displayPrice")

    discount_html = ""
    if show.get("displayDiscount"):
        di = show.get("discountInfo") or {}
        num = di.get("num", "?")
        suffix = di.get("suffix", "折起")
        discount_html = f'<div style="color:#e94d4c;font-weight:bold;margin:4px 0;">🔥 折扣：{num}{suffix}</div>'

    price_badge = ""
    if price <= low_price_threshold:
        price_badge = f'<span style="background:#e94d4c;color:#fff;padding:2px 6px;border-radius:4px;font-size:12px;margin-left:6px;">低价 ¥{price}以下</span>'

    venue = show.get("venueName", "")
    city = show.get("showCity", "")
    date = show.get("showDate", "")
    img_url = show.get("imgUrl", "")

    type_name = (show.get("showType") or {}).get("displayName", "")

    parts = [
        f'<div style="font-size:14px;line-height:1.6">',
        f'  {discount_html}',
        f'  <div><strong>类型：</strong>{type_name} {_show_type_emoji(show.get("showType"))}</div>',
        f'  <div><strong>时间：</strong>{date}</div>',
        f'  <div><strong>场馆：</strong>{venue}（{city}）</div>',
        f'  <div><strong>票价：</strong><span style="color:#e94d4c;font-size:16px;font-weight:bold;">¥{price}{pi.get("suffix","起")}</span>{price_badge}</div>',
    ]
    if show.get("recommendRemark"):
        parts.append(f'  <div><em>备注：{show["recommendRemark"]}</em></div>')
    if img_url:
        parts.append(f'  <div style="margin-top:10px;"><img src="{img_url}" style="max-width:300px;border-radius:6px;" /></div>')
    parts.append('</div>')

    return "\n".join(parts)


def generate_rss(
    shows: list,
    out_path: str,
    city_name: str,
    low_price_threshold: int,
    max_weeks: int,
) -> str:
    today = datetime.now().date()
    pub_date = formatdate(time.time(), usegmt=True)

    # RSS root
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")

    ET.SubElement(channel, "title").text = f"摩天轮 {city_name} 演出折扣速递"
    ET.SubElement(channel, "link").text = f"https://www.motianlun.cn/{city_name.lower()}"
    ET.SubElement(channel, "description").text = (
        f"{city_name}地区摩天轮平台折扣演出自动聚合。"
        f"筛选条件：票价 ≤ ¥{low_price_threshold} 或有折扣标记，"
        f"演出时间在未来 {max_weeks} 周内。"
        f"数据源：motianlun.cn 公开 API（非登录态）。"
    )
    ET.SubElement(channel, "language").text = "zh-CN"
    ET.SubElement(channel, "pubDate").text = pub_date
    ET.SubElement(channel, "lastBuildDate").text = pub_date
    ET.SubElement(channel, "generator").text = "molianlun_rss.py"
    ET.SubElement(channel, "ttl").text = "360"  # 6 小时刷新一次

    # 排序：折扣力度越大越靠前（discount_num 越小越靠前），无折扣的靠后，再按票价升序
    def _sort_key(s):
        di = s.get("discountInfo") or {}
        num_str = di.get("num")
        try:
            disc_num = float(num_str)  # 如 2.8, 9.8
        except (TypeError, ValueError):
            disc_num = 99.0  # 无折扣的排最后
        pi = s.get("priceInfo") or {}
        try:
            price = int(pi.get("yuanNum", "999999"))
        except ValueError:
            price = 999999
        return (disc_num, price)  # 元组升序 = 折扣力度大→小，同折扣下便宜→贵

    shows_sorted = sorted(shows, key=_sort_key)

    for show in shows_sorted:
        pi = show.get("priceInfo") or {}
        try:
            price = int(pi.get("yuanNum", "0"))
        except ValueError:
            price = 0

        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = f"{show.get('showName','?')}  ￥{price}起"
        ET.SubElement(item, "link").text = show_url(show["showId"], show["showName"])
        ET.SubElement(item, "guid", isPermaLink="false").text = show["showId"]
        ET.SubElement(item, "description").text = _desc_html(
            show, price, max_weeks, low_price_threshold
        )

        date_range = _parse_date_range(show.get("showDate", ""))
        if date_range:
            pub = datetime.combine(date_range[0], datetime.min.time())
            ET.SubElement(item, "pubDate").text = formatdate(pub.timestamp(), usegmt=True)

        ET.SubElement(item, "category").text = (show.get("showType") or {}).get("displayName", "其他")

    # XML 声明 + 输出
    tree = ET.ElementTree(rss)
    ET.indent(tree, space="  ")
    xml_bytes = ET.tostring(rss, encoding="utf-8", xml_declaration=True)

    # 给 channel 加 item 数量注释（方便人工查看）
    n_items = len(list(rss.findall(".//item")))
    xml_str = xml_bytes.decode("utf-8")

    if out_path == "-":
        print(xml_str)
    else:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(xml_str)
        print(f"[OK] RSS written to {out_path} ({n_items} items)", file=sys.stderr)

    return xml_str


# ── 主流程 ─────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="摩天轮深圳演出折扣 RSS 爬虫")
    parser.add_argument("--city", default="4403", help="城市 cityId，默认 4403 (深圳)")
    parser.add_argument("--city-name", default="深圳", help="城市中文名，用于 RSS 标题")
    parser.add_argument("--out", default="/tmp/molianlun-shenzhen.xml",
                        help="RSS 输出路径，用 - 表示 stdout")
    parser.add_argument("--weeks", type=int, default=4,
                        help="只抓取演出时间在未来多少周内的（默认 4 周）")
    parser.add_argument("--low-price", type=int, default=200,
                        help="低价阈值，票价 ≤ 此数值的演出会保留（默认 200 元）")
    parser.add_argument("--all", action="store_true",
                        help="不过滤，所有演出都输出到 RSS")
    parser.add_argument("--max-pages", type=int, default=50,
                        help="最多拉取多少页（每页 50 条），防止 API 炸")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()

    client = MotianlunClient(city_id=args.city)
    print(f"[INFO] 爬取城市: {args.city_name} (cityId={args.city})", file=sys.stderr)
    print(f"[INFO] API version: {API_VER}, page_size: {client.page_size}", file=sys.stderr)

    all_shows = client.fetch_all(max_pages=args.max_pages)
    print(f"[INFO] 共拉取 {len(all_shows)} 条演出", file=sys.stderr)

    if args.all:
        filtered = all_shows
        print(f"[INFO] --all 模式，不过滤", file=sys.stderr)
    else:
        today = datetime.now().date()
        filtered = []
        skipped_count = 0
        for s in all_shows:
            include, reason = should_include(s, today, args.weeks, args.low_price)
            if include:
                filtered.append(s)
                if args.verbose:
                    print(f"  ✓ [{reason}] {s['showName'][:50]}", file=sys.stderr)
            else:
                skipped_count += 1
                if args.verbose:
                    print(f"  ✗ [{reason}] {s['showName'][:50]}", file=sys.stderr)

        print(f"[INFO] 过滤后保留 {len(filtered)} 条，跳过 {skipped_count} 条", file=sys.stderr)

    if not filtered:
        print("[WARN] 过滤后没有符合条件的演出，RSS 只有框架", file=sys.stderr)

    xml = generate_rss(filtered, args.out, args.city_name, args.low_price, args.weeks)

    # 打印统计
    if args.verbose or args.out != "-":
        print(f"\n=== RSS 统计 ===", file=sys.stderr)
        print(f"  总演出数: {len(all_shows)}", file=sys.stderr)
        print(f"  RSS 条目数: {len(filtered)}", file=sys.stderr)
        if filtered:
            today = datetime.now().date()
            soon = [s for s in filtered
                    if _parse_date_range(s.get("showDate", ""))
                    and _parse_date_range(s.get("showDate", ""))[0]
                    <= today + timedelta(weeks=2)]
            low = sorted(filtered,
                         key=lambda s: int((s.get("priceInfo") or {}).get("yuanNum", "999999")))[:5]
            print(f"  未来两周内: {len(soon)} 条", file=sys.stderr)
            print(f"  最低 5 条:", file=sys.stderr)
            for s in low:
                p = s["priceInfo"]["yuanNum"]
                print(f"    ￥{p}起 | {s['showName'][:45]} | {s.get('showDate','')}", file=sys.stderr)


if __name__ == "__main__":
    main()
