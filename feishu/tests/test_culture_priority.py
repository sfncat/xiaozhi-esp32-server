# -*- coding: utf-8 -*-
"""活动速报优先级用例：今天开票升 red 且不被板块上限截掉。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import culture_push as cp  # noqa: E402


def _ev(name, status="", date="12/26 20:00"):
    return {"name": name, "meta": "test",
            "fields": {"活动名称": name, "演出时间": date, "开票状态": status,
                       "地点": "深圳", "票价": "¥80 起"}}


def test_opens_today_detection():
    assert cp.opens_today({"开票状态": "今天 10:00 开票"}) is True
    assert cp.opens_today({"开票状态": "今日开票"}) is True
    assert cp.opens_today({"开票状态": "今晚 20:00 开票"}) is True
    assert cp.opens_today({"开票状态": "二轮开票中"}) is False
    assert cp.opens_today({"开票状态": "热卖中"}) is False
    assert cp.opens_today({"开票状态": "明天 10:00 开票"}) is False
    assert cp.opens_today({}) is False


def test_today_opening_card_is_red_and_prefixed():
    secs = {"presale": [_ev("今天开的票", "今天 10:00 开票"),
                        _ev("慢慢卖的票", "热卖中")]}
    notices = cp.build_event_notices(secs, caps={"presale": 3})
    by_name = {n["title"]: n for n in notices}
    hot = [n for n in notices if "今天开的票" in n["title"]][0]
    assert hot["level"] == "red"
    assert hot["title"].startswith("🎟 今日开票 · ")
    cold = [n for n in notices if "慢慢卖的票" in n["title"]][0]
    assert cold["level"] == "yellow"
    assert cold["title"].startswith("🎫 预售 · ")


def test_today_opening_survives_section_cap():
    """板块上限截断前先排今天开票的，避免它排在后面被截掉。"""
    secs = {"presale": [_ev("普通一", "热卖中"), _ev("普通二", "热卖中"),
                        _ev("今天开的票", "今日开票")]}
    notices = cp.build_event_notices(secs, caps={"presale": 1})
    assert [n["title"] for n in notices] == ["🎟 今日开票 · 今天开的票"]


def test_today_section_stays_red():
    from datetime import date
    secs = {"today": [_ev("今天的活动", "", "12/23 20:00")]}
    notices = cp.build_event_notices(secs, caps={"today": None}, today=date(2026, 12, 23))
    assert notices[0]["level"] == "red"
    assert notices[0]["title"].startswith("🎭 今天 · ")


def test_today_section_week_rest_is_yellow():
    """「今天/本周速览」板块：今天场 red、本周其余降 yellow，避免 9 张同到期 red 互挤。"""
    from datetime import date
    secs = {"today": [
        _ev("今晚的场", "", "12/24 19:30"),
        _ev("跨天含今天", "", "12/24–12/27 19:30"),
        _ev("明天的场", "", "12/25 20:00"),
        _ev("后天的场", "", "12/26 19:30"),
    ]}
    notices = cp.build_event_notices(secs, caps={"today": None}, today=date(2026, 12, 24))
    by_name = {n["title"]: n for n in notices}
    assert by_name["🎭 今天 · 今晚的场"]["level"] == "red"
    assert by_name["🎭 今天 · 跨天含今天"]["level"] == "red"
    assert by_name["🎭 本周 · 明天的场"]["level"] == "yellow"
    assert by_name["🎭 本周 · 后天的场"]["level"] == "yellow"
    assert "expires_at" in by_name["🎭 今天 · 今晚的场"]
    assert "ttl_s" in by_name["🎭 本周 · 明天的场"]
