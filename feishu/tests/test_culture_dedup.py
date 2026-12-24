# -*- coding: utf-8 -*-
"""飞书活动速报的对称跨源裁决用例（不联网、不推 MQTT）。

覆盖：摩天轮更便宜时飞书让位、飞书更便宜时保留、无价不参与裁决、
价目表按源分槽不被覆盖、让位后票数正确扣减。

运行（用主工程 venv，Python 3.10）：
    cd feishu && ../main/xiaozhi-server/.venv/bin/python -m pytest tests -q
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import common                                              # noqa: E402
import culture_push as cp                                  # noqa: E402


def _sec(name, price_text):
    """造一个速报板块条目。"""
    return [{"name": name, "meta": "测试", "fields": {"票价": price_text}}]


def _table(tmp_path, entries):
    """entries: [(name, price, source)] → 写好的价目表路径。"""
    path = str(tmp_path / "show-prices.json")
    t = common.PriceTable(path)
    for name, price, source in entries:
        t.put(common.normalize_name(name), price, source)
    t.save()
    return path


def test_filter_yields_to_cheaper_motianlun(tmp_path):
    """摩天轮更便宜 → 飞书让位（该场不推）。"""
    path = _table(tmp_path, [("卡农 · 经典名曲音乐会", 166, common.SOURCE_MOTIANLUN)])
    secs = {"twoweeks": _sec("卡农 · 经典名曲音乐会", "¥180 起")}

    kept, yielded = cp.filter_by_peer_price(secs, path)

    assert len(yielded) == 1
    assert kept["twoweeks"] == [], "让位的场次不应留在推送列表里"


def test_filter_keeps_when_feishu_cheaper(tmp_path):
    """飞书更便宜 → 保留（飞书做主）。"""
    path = _table(tmp_path, [("《爱乐之城》经典电影作品音乐会", 166, common.SOURCE_MOTIANLUN)])
    secs = {"twoweeks": _sec("《爱乐之城》经典电影作品音乐会", "¥50 起")}

    kept, yielded = cp.filter_by_peer_price(secs, path)

    assert yielded == []
    assert len(kept["twoweeks"]) == 1


def test_filter_no_price_does_not_participate(tmp_path):
    """对方无价 → 不参与裁决（都保留）。"""
    path = _table(tmp_path, [("某演出", None, common.SOURCE_MOTIANLUN)])
    secs = {"twoweeks": _sec("某演出", "¥180 起")}

    kept, yielded = cp.filter_by_peer_price(secs, path)

    assert yielded == []
    assert len(kept["twoweeks"]) == 1


def test_filter_free_peer_not_comparable(tmp_path):
    """对方免费（0）→ 不可比 → 保留。"""
    path = _table(tmp_path, [("免费展", 0, common.SOURCE_MOTIANLUN)])
    secs = {"twoweeks": _sec("免费展", "¥180 起")}

    kept, yielded = cp.filter_by_peer_price(secs, path)

    assert yielded == []
    assert len(kept["twoweeks"]) == 1


def test_filter_without_price_file_is_noop(tmp_path):
    """价目表不存在 → 不裁决（首次运行无历史数据，全推）。"""
    secs = {"twoweeks": _sec("某演出", "¥180 起")}

    kept, yielded = cp.filter_by_peer_price(secs, str(tmp_path / "nope.json"))

    assert yielded == []
    assert len(kept["twoweeks"]) == 1


def test_filter_keeps_other_sections_intact(tmp_path):
    """让位只影响对应演出，其余条目不动。"""
    path = _table(tmp_path, [("贵的那场", 100, common.SOURCE_MOTIANLUN)])
    secs = {"twoweeks": _sec("贵的那场", "¥180 起") + _sec("便宜的那场", "¥50 起")}

    kept, yielded = cp.filter_by_peer_price(secs, path)

    assert len(yielded) == 1
    assert len(kept["twoweeks"]) == 1
    assert kept["twoweeks"][0]["name"] == "便宜的那场"


def test_record_prices_does_not_overwrite_peer_slot(tmp_path):
    """飞书写价不能冲掉摩天轮那一格（否则裁决失效）。"""
    path = str(tmp_path / "show-prices.json")
    t = common.PriceTable(path)
    t.put(common.normalize_name("卡农"), 166, common.SOURCE_MOTIANLUN)
    t.save()

    secs = {"twoweeks": _sec("卡农", "¥180 起")}
    cp.record_prices(secs, path)

    t2 = common.PriceTable(path)
    name = common.normalize_name("卡农")
    assert t2.get(name, common.SOURCE_MOTIANLUN) == 166, "摩天轮的价不能被覆盖"
    assert t2.get(name, common.SOURCE_FEISHU) == 180


# ── 过期活动过滤（2026-12-14 生产实测后补）───────────────────────
#
# HB 的活动过期兜底是「整条通知」粒度：一条明细日期过期 → 整张卡不下发，
# 而推送方拿到的是 ok:true —— 静默失配。推送方必须自己先剔除。

def _d(y, m, d):
    import datetime
    return datetime.date(y, m, d)


def test_is_expired_detects_past_date():
    """meta 里写着 12/12（今天 12/14）→ 已结束。"""
    assert cp.is_expired({"时间": "12/12 16:00（今天）"}, _d(2026, 12, 14)) is True


def test_is_expired_keeps_today():
    """今天演出的场不算过期（HB 口径：< 今天 才算）。"""
    assert cp.is_expired({"时间": "12/14 20:00"}, _d(2026, 12, 14)) is False


def test_is_expired_keeps_future():
    assert cp.is_expired({"时间": "12/25 20:00"}, _d(2026, 12, 14)) is False


def test_is_expired_takes_latest_date_of_range():
    """跨天场次取**最晚**日期（与 HB `_activity_passed` 同口径）。"""
    assert cp.is_expired({"展期": "12/12-12/20"}, _d(2026, 12, 14)) is False
    assert cp.is_expired({"展期": "12/01-12/10"}, _d(2026, 12, 14)) is True


def test_is_expired_no_date_is_false():
    """没有日期可解析 → 不算过期（安全兜底，不过滤）。"""
    assert cp.is_expired({"地点": "深圳音乐厅"}, _d(2026, 12, 14)) is False
    assert cp.is_expired({}, _d(2026, 12, 14)) is False


def test_is_expired_invalid_month_day_is_false():
    """月日非法（如展期里被匹配出 27/05）→ 与 HB 一致，不算过期。"""
    assert cp.is_expired({"展期": "12/12-2027/05/05"}, _d(2026, 12, 14)) is False


def test_is_expired_cross_year():
    """跨年：12 月里的 1 月场次算明年，不被误判过期（对齐 IH 跨年推断）。"""
    assert cp.is_expired({"时间": "1/1 19:30"}, _d(2026, 12, 24)) is False
    assert cp.is_expired({"时间": "1/8 20:00"}, _d(2026, 12, 24)) is False
    assert cp.is_expired({"展期": "12/30-1/3"}, _d(2026, 12, 24)) is False
    assert cp.is_expired({"时间": "1/15 20:00"}, _d(2026, 12, 24)) is False


def test_filter_expired_drops_only_expired_rows():
    secs = {
        "today": [
            {"name": "旧场次", "fields": {"时间": "12/12 16:00（今天）"}},
            {"name": "在场次", "fields": {"时间": "12/14 20:00"}},
        ],
        "presale": [
            {"name": "预售场次", "fields": {"时间": "12/28 19:30"}},
        ],
    }
    out, dropped = cp.filter_expired(secs, _d(2026, 12, 14))
    assert [e["name"] for e in out["today"]] == ["在场次"]
    assert [e["name"] for e in out["presale"]] == ["预售场次"]
    assert dropped == ["旧场次"]
