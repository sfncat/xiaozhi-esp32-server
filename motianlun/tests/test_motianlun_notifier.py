# -*- coding: utf-8 -*-
"""摩天轮适配器离线用例（不联网、不推 MQTT）。

覆盖：分页推进口径（边界页重复/回绕）、名称归一化、票价解析、跨源比价裁决、
通知载荷形状（items 上限 / id 固定 / level / ttl_s）、价目表读写与过期。

运行（用主工程 venv，Python 3.10）：
    cd motianlun && ../main/xiaozhi-server/.venv/bin/python -m pytest tests -q
"""
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "feishu"))

import molianlun_rss as rss          # noqa: E402
import notifier as mt                # noqa: E402


# ── 分页推进口径 ───────────────────────────────────────────────────

class FakeResp:
    """模拟 fetch_page 的返回。pages: {offset: (shows, pagination)}

    echo_none=True 时不下发 pagination.offset（模拟服务端不回显）。
    """

    def __init__(self, pages, echo_none=False):
        self.pages = pages
        self.requested = []
        self.echo_none = echo_none

    def __call__(self, offset):
        self.requested.append(offset)
        shows, pagination = self.pages.get(offset, ([], {}))
        p = dict(pagination)
        if not self.echo_none:
            p.setdefault("offset", offset)
        return {"statusCode": 200, "data": {"searchData": shows, "pagination": p}}


def _show(sid, name, price=100, disc=None, date="2026.12.20"):
    s = {"showId": sid, "showName": name, "priceInfo": {"yuanNum": price},
         "showDate": date, "venueName": "某剧院"}
    if disc:
        s["displayDiscount"] = True
        s["discountInfo"] = {"num": disc, "suffix": "折起"}
    return s


def test_pagination_advances_by_actual_count_not_pagesize(monkeypatch):
    """边界页实际返回 36 条但 pageSize 写 20 → 必须按 36 推进，否则漏项。"""
    pages = {
        0: ([_show("a%d" % i, "演%d" % i) for i in range(20)], {"pageSize": 20, "total": 56}),
        20: ([_show("b%d" % i, "演%d" % i) for i in range(20)], {"pageSize": 20, "total": 56}),
        40: ([_show("c%d" % i, "演%d" % i) for i in range(16)], {"pageSize": 20, "total": 56}),
    }
    fake = FakeResp(pages)
    monkeypatch.setattr(rss.MotianlunClient, "fetch_page", lambda self, off, **kw: fake(off))
    monkeypatch.setattr(rss.time, "sleep", lambda s: None)

    out = rss.MotianlunClient().fetch_all()

    assert len(out) == 56
    # 推进序列必须是 0 → 20 → 40（按本页实际条数推进，不信 pageSize）
    # 第 4 次请求 56 是「探尾」：本页 0 条 → 停。上游 total 虚高，不作停止判据。
    assert fake.requested == [0, 20, 40, 56]
    assert [s["showId"] for s in out[:2]] == ["a0", "a1"]
    assert out[-1]["showId"] == "c15"


def test_pagination_stops_when_no_new_items(monkeypatch):
    """本页 0 新增（回绕到重复区）→ 停，不无限循环。"""
    dup = [_show("a%d" % i, "演%d" % i) for i in range(20)]
    pages = {
        0: (dup, {"pageSize": 20, "total": 40}),
        20: (dup, {"pageSize": 20, "total": 40}),   # 整页重复
    }
    fake = FakeResp(pages)
    monkeypatch.setattr(rss.MotianlunClient, "fetch_page", lambda self, off, **kw: fake(off))
    monkeypatch.setattr(rss.time, "sleep", lambda s: None)

    out = rss.MotianlunClient().fetch_all()

    assert len(out) == 20
    assert fake.requested == [0, 20], "重复页后应停止，不再请求"


def test_pagination_uses_server_offset_echo(monkeypatch):
    """服务端回显 offset 与请求不一致时（页对齐），以回显为基准再推进。"""
    a = [_show("a%d" % i, "演A%d" % i) for i in range(20)]
    b = [_show("b%d" % i, "演B%d" % i) for i in range(20)]
    pages = {
        0: (a, {"pageSize": 20, "total": 60, "offset": 0}),
        # 请求 20，服务端把基准对齐到 120 → 下一跳应为 120 + 20 = 140
        20: (b, {"pageSize": 20, "total": 60, "offset": 120}),
        140: ([], {"pageSize": 20, "total": 60, "offset": 140}),
    }
    fake = FakeResp(pages)
    monkeypatch.setattr(rss.MotianlunClient, "fetch_page", lambda self, off, **kw: fake(off))
    monkeypatch.setattr(rss.time, "sleep", lambda s: None)

    out = rss.MotianlunClient().fetch_all()

    assert len(out) == 40
    # 若不回显基准（只用 请求值+条数），下一跳会是 40；正确应为 140
    assert fake.requested == [0, 20, 140]


def test_pagination_without_offset_echo_keeps_requested_base(monkeypatch):
    """服务端不返回 offset 时，沿用请求 offset 作基准推进。"""
    a = [_show("a%d" % i, "演A%d" % i) for i in range(20)]
    b = [_show("b%d" % i, "演B%d" % i) for i in range(20)]
    pages = {
        0: (a, {"pageSize": 20, "total": 40}),          # 无 offset 字段
        20: (b, {"pageSize": 20, "total": 40}),
        40: ([], {"pageSize": 20, "total": 40}),
    }
    fake = FakeResp(pages, echo_none=True)
    monkeypatch.setattr(rss.MotianlunClient, "fetch_page", lambda self, off, **kw: fake(off))
    monkeypatch.setattr(rss.time, "sleep", lambda s: None)

    out = rss.MotianlunClient().fetch_all()

    assert len(out) == 40
    assert fake.requested == [0, 20, 40]


# ── 名称归一化 ─────────────────────────────────────────────────────

def test_normalize_name_strips_punctuation():
    assert mt.normalize_name("《爱乐之城》经典电影作品音乐会") == "爱乐之城经典电影作品音乐会"
    assert mt.normalize_name("卡农 · 经典名曲音乐会") == "卡农经典名曲音乐会"
    assert mt.normalize_name("百老汇原版音乐剧《长靴皇后》") == "百老汇原版音乐剧长靴皇后"
    assert mt.normalize_name("") == ""


def test_normalize_makes_the_three_known_overlaps_match():
    """实测的 3 条重叠：归一后必须完全一致（否则去重失效）。"""
    pairs = [
        ("《爱乐之城》经典电影作品音乐会", "《爱乐之城》经典电影作品音乐会"),
        ("卡农 · 经典名曲音乐会", "卡农·经典名曲音乐会"),
        ("百老汇原版音乐剧《长靴皇后》", "百老汇原版音乐剧《长靴皇后》"),
    ]
    for a, b in pairs:
        assert mt.normalize_name(a) == mt.normalize_name(b), a


# ── 票价解析 ───────────────────────────────────────────────────────

@pytest.mark.parametrize("text,expected", [
    ("¥50 起", 50),
    ("¥180 起 🌟🌟", 180),
    ("¥100 起（最低档 < ¥200）", 100),
    ("🆓 免费", 0),
    ("待查（深交出品）", None),
    ("", None),
    (None, None),
])
def test_parse_price(text, expected):
    assert mt.parse_price(text) == expected


def test_motianlun_price():
    assert mt.motianlun_price({"priceInfo": {"yuanNum": "166"}}) == 166
    assert mt.motianlun_price({"priceInfo": {}}) is None
    assert mt.motianlun_price({}) is None


# ── 跨源比价裁决 ───────────────────────────────────────────────────
#
# 拍板口径：谁便宜谁做主（文档 §3.2）。3 条实测重叠：
#   《爱乐之城》飞书50 / 摩天轮166 → 飞书做主（摩天轮让位）
#   卡农        飞书180 / 摩天轮166 → 摩天轮做主（飞书让位）
#   长靴皇后     飞书100 / 摩天轮140 → 飞书做主（摩天轮让位）

def test_should_yield_cheaper_peer_wins():
    """对方更便宜 → 本方让位。"""
    assert mt.should_yield(166, 50) is True, "摩天轮166 vs 飞书50 → 摩天轮让位"
    assert mt.should_yield(140, 100) is True
    assert mt.should_yield(166, 180) is False, "摩天轮166 vs 飞书180 → 摩天轮做主"
    assert mt.should_yield(50, 180) is False


def test_should_yield_equal_price_keeps_both():
    """同价 → 两边都保留（等价不做裁决，避免互相吞掉）。"""
    assert mt.should_yield(100, 100) is False


def test_should_yield_no_price_does_not_participate():
    """任一方无价 → 不参与裁决（都保留）。"""
    assert mt.should_yield(166, None) is False, "对方无价 → 不让位"
    assert mt.should_yield(None, 50) is False, "本方无价 → 不让位"
    assert mt.should_yield(None, None) is False


def test_should_yield_free_is_not_comparable():
    """免费（0）不参与比价 —— 免费展与收费演出不是同一场次。"""
    assert mt.comparable_price(0) is None
    assert mt.comparable_price(None) is None
    assert mt.comparable_price(50) == 50
    assert mt.should_yield(166, 0) is False, "对方免费 → 不参与裁决"
    assert mt.should_yield(0, 50) is False


def test_price_table_keeps_both_sources(tmp_path):
    """同名演出两个源都报过价 → 按源分槽，互不覆盖。"""
    path = str(tmp_path / "show-prices.json")
    t = mt.PriceTable(path)
    name = mt.normalize_name("卡农 · 经典名曲音乐会")
    t.put(name, 180, "feishu-culture")
    t.put(name, 166, "motianlun", "sid-1")
    t.save()

    t2 = mt.PriceTable(path)
    assert t2.get(name, "feishu-culture") == 180, "飞书的价不能被摩天轮覆盖"
    assert t2.get(name, "motianlun") == 166
    assert t2.get_all(name) == {"feishu-culture": 180, "motianlun": 166}


def test_price_table_arbitration_uses_the_right_slot(tmp_path):
    """裁决时读的是「对方源」那一格，不是任一格。"""
    path = str(tmp_path / "show-prices.json")
    t = mt.PriceTable(path)
    name = mt.normalize_name("卡农 · 经典名曲音乐会")
    t.put(name, 180, "feishu-culture")
    t.put(name, 166, "motianlun", "sid-1")
    t.save()

    t2 = mt.PriceTable(path)
    theirs = t2.get(name, "feishu-culture")           # 摩天轮视角：对方=飞书
    assert mt.should_yield(166, theirs) is False, "摩天轮166 < 飞书180 → 不让位"
    theirs2 = t2.get(name, "motianlun")                # 飞书视角：对方=摩天轮
    assert mt.should_yield(180, theirs2) is True, "飞书180 > 摩天轮166 → 飞书让位"


def test_no_price_does_not_participate(tmp_path):
    """一方无价（待查/免费）→ 不参与裁决（不排除）。"""
    table = mt.PriceTable(str(tmp_path / "show-prices.json"))
    table.put(mt.normalize_name("某演出"), None, "feishu-culture")
    table.save()

    t2 = mt.PriceTable(str(tmp_path / "show-prices.json"))
    assert t2.get(mt.normalize_name("某演出"), "feishu-culture") is None, "无价不参与裁决"


def test_expired_entry_not_used(tmp_path):
    """价目表条目超期 → 视为过期，不参与裁决。"""
    path = str(tmp_path / "show-prices.json")
    table = mt.PriceTable(path, ttl_days=14)
    table.put("某演出", 50, "feishu-culture")
    # 手工把 updated_at 改老
    table.data["某演出"]["feishu-culture"]["updated_at"] = int(time.time()) - 20 * 86400
    table.save()

    t2 = mt.PriceTable(path, ttl_days=14)
    assert t2.get("某演出", "feishu-culture") is None


def test_price_table_roundtrip(tmp_path):
    path = str(tmp_path / "show-prices.json")
    t = mt.PriceTable(path)
    t.put("演出甲", 88, "motianlun", "sid-1")
    t.save()
    assert os.path.exists(path)

    t2 = mt.PriceTable(path)
    assert t2.get("演出甲", "motianlun") == 88
    assert t2.data["演出甲"]["motianlun"]["show_id"] == "sid-1"


def test_collect_yields_to_cheaper_feishu(monkeypatch):
    """摩天轮侧：对更便宜的飞书场次让位。"""
    shows = [
        _show("s1", "《爱乐之城》经典电影作品音乐会", price=166),
        _show("s2", "摩天轮独有线", price=99),
    ]
    monkeypatch.setattr(rss.MotianlunClient, "fetch_all",
                        lambda self, max_pages=50: shows)
    monkeypatch.setattr(rss, "should_include", lambda s, t, w, lp: (True, ""))

    table = mt.PriceTable("/tmp/_unused.json")
    table.put(mt.normalize_name("《爱乐之城》经典电影作品音乐会"), 50, "feishu-culture")

    kept, skipped = mt.collect(price_table=table)

    assert len(kept) == 1 and kept[0]["showName"] == "摩天轮独有线"
    assert len(skipped) == 1 and skipped[0]["showName"] == "《爱乐之城》经典电影作品音乐会"


def test_collect_keeps_when_motianlun_cheaper(monkeypatch):
    """摩天轮侧：自己更便宜 → 保留（做主）。"""
    shows = [_show("s1", "卡农 · 经典名曲音乐会", price=166)]
    monkeypatch.setattr(rss.MotianlunClient, "fetch_all",
                        lambda self, max_pages=50: shows)
    monkeypatch.setattr(rss, "should_include", lambda s, t, w, lp: (True, ""))

    table = mt.PriceTable("/tmp/_unused2.json")
    table.put(mt.normalize_name("卡农 · 经典名曲音乐会"), 180, "feishu-culture")

    kept, skipped = mt.collect(price_table=table)

    assert len(kept) == 1, "摩天轮更便宜 → 保留"
    assert len(skipped) == 0


# ── 通知载荷 ───────────────────────────────────────────────────────

def test_build_notice_shape():
    shows = [
        _show("s1", "折扣最强剧", price=70, disc="3.4"),
        _show("s2", "第二场", price=120, disc="4.5"),
        _show("s3", "第三场", price=200),
    ]
    n = mt.build_notice(shows, limit=6)
    assert n["id"] == "motianlun:digest"          # 固定 id → 重跑只更新不重复占位
    assert n["level"] == "yellow", "info 档线上 8/8 满，先走 yellow（有 H-8 前是权宜）"
    assert n["ttl_s"] == 86400
    assert n["layout"] == "list"
    assert n["accent"] in ("blue", "purple", "green", "teal")
    assert len(n["items"]) == 3
    assert n["items"][0]["primary"] == "折扣最强剧"   # 折扣力度优先排序
    assert "3.4折起" in n["items"][0]["meta"]
    assert len(n["body"]) <= 280


def test_build_notice_respects_limit():
    shows = [_show("s%d" % i, "演%d" % i, price=100 + i) for i in range(20)]
    n = mt.build_notice(shows, limit=6)
    assert len(n["items"]) == 6
    assert "共 20 场" in n["title"]


def test_build_notice_returns_none_when_empty():
    assert mt.build_notice([], limit=6) is None


def test_sort_key_prefers_bigger_discount():
    a = _show("a", "A", price=300, disc="3.0")
    b = _show("b", "B", price=100, disc="8.0")
    assert mt.sort_key(a) < mt.sort_key(b), "折扣力度大的排前"
    # 无折扣的排最后
    c = _show("c", "C", price=50)
    assert mt.sort_key(b) < mt.sort_key(c)


def test_items_within_hb_limit():
    """items 是单卡明细，HB 上限 8（建议 ≤6）——超出必须被截断。"""
    shows = [_show("s%d" % i, "演%d" % i, price=100 + i) for i in range(30)]
    for limit in (6, 8):
        n = mt.build_notice(shows, limit=limit)
        assert len(n["items"]) <= 8


def test_build_notice_url_is_constructible():
    """API 无 showUrl 字段 → url 必须用 show_url() 拼，不能是空串。"""
    shows = [_show("sid-1", "某演出", price=100)]
    n = mt.build_notice(shows, limit=6)
    assert n["url"].startswith("https://www.motianlun.cn/show/sid-1")
    assert n["url"], "url 不能为空 —— 否则屏上点击跳不过去"


# ── 日期格式（防 HB 整卡丢弃误伤）───────────────────────────────

def test_format_date_cn_single_day():
    assert rss.format_date_cn("2026.12.25") == "12月25日"


def test_format_date_cn_cross_day():
    assert rss.format_date_cn("2026.12.25-2027.01.02") == "12月25日-1月2日"


def test_format_date_cn_keeps_unparsable_as_is():
    assert rss.format_date_cn("待定") == "待定"
    assert rss.format_date_cn("") == ""


def test_notice_meta_never_matches_hb_activity_date_regex():
    """HB 的活动过期兜底按 `(\\d{1,2})[/-](\\d{1,2})` 认日期，认到就可能整卡不下发。

    上屏的 meta 里绝不能出现这种两位月-两位日组合 —— 那会把整张聚合卡判过期。
    """
    import re
    hb_re = re.compile(r"(\d{1,2})[/-](\d{1,2})")
    shows = [_show("s1", "某场演出", price=100, date="2026.12.25-2027.01.02")]
    n = mt.build_notice(shows, limit=6)
    for it in n["items"]:
        assert not hb_re.search(it["meta"]), \
            "meta %r 会被 HB 认成活动日期，整卡可能被判过期" % it["meta"]


# ── 预览副作用（2026-12-18 评审 P0-3）────────────────────────────
#
# 拍板：dry-run / 管理台预览不得改共享价目表（run/show-prices.json）。
# 真实 cron 带 --push，落盘行为不变。见 notifier.main 的 `if args.push`。

def _notice_cfg(tmp_path):
    path = tmp_path / "notice-config.json"
    path.write_text("{}", encoding="utf-8")
    return str(path)


def test_dry_run_does_not_write_price_table(tmp_path, monkeypatch):
    """不带 --push 的预览：共享价目表文件不得被创建或修改。"""
    prices = tmp_path / "run" / "show-prices.json"
    monkeypatch.setattr(mt, "collect",
                        lambda **kw: ([_show("s1", "某演出", price=100)], []))
    rc = mt.main(["--dry-run", "--notice-config", _notice_cfg(tmp_path),
                  "--prices", str(prices)])
    assert rc == 0
    assert not prices.exists(), "dry-run 不得写共享价目表"


def test_push_writes_price_table(tmp_path, monkeypatch):
    """带 --push 的真推：摩天轮自己的价按源分槽落盘（行为不变）。"""
    import feishu_gateway.notifier as outlet

    monkeypatch.setattr(mt, "collect",
                        lambda **kw: ([_show("s1", "某演出", price=100)], []))
    monkeypatch.setattr(outlet, "deliver_or_publish",
                        lambda *a, **k: {"ok": True, "channel": "test"})
    prices = tmp_path / "run" / "show-prices.json"
    rc = mt.main(["--push", "--notice-config", _notice_cfg(tmp_path),
                  "--prices", str(prices)])
    assert rc == 0
    assert prices.exists(), "真推必须落盘价目表（供飞书侧对称裁决）"
    table = mt.PriceTable(str(prices))
    assert table.get(mt.normalize_name("某演出"), "motianlun") == 100
