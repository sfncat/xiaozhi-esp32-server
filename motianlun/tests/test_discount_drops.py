# -*- coding: utf-8 -*-
"""摩天轮「今天折扣又大了」高优先级单场卡用例。"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "feishu"))

import notifier as mt  # noqa: E402


def _show(sid, name, price=100, disc=None, date="2026.12.26-2026.12.27"):
    s = {"showId": sid, "showName": name, "priceInfo": {"yuanNum": price},
         "showDate": date, "venueName": "某剧院"}
    if disc:
        s["discountInfo"] = {"num": disc, "suffix": "折起"}
    return s


def _prev(sid, discount, min_price, title="演出甲"):
    return {"scope": mt.SNAPSHOT_SCOPE,
            "items": [{"id": sid, "title": title, "discount": discount,
                       "min_price": min_price, "updated_at": "2026-12-22T08:10:00+08:00"}]}


def test_discount_value_parsing():
    assert mt._discount_value("3.0折起") == 3.0
    assert mt._discount_value("5折") == 5.0
    assert mt._discount_value("热卖中") is None
    assert mt._discount_value("") is None


def test_detect_discount_drops():
    old = _prev("s1", "5.0折起", 200)
    drops = mt.detect_discount_drops([_show("s1", "演出甲", price=120, disc="3.0")], old)
    assert len(drops) == 1
    d = drops[0]
    assert d["discount_dropped"] is True and d["price_dropped"] is True
    assert d["old_discount"] == "5.0折起" and d["new_discount"] == "3.0折起"


def test_detect_ignores_unchanged_new_and_worse():
    old = _prev("s1", "3.0折起", 100)
    drops = mt.detect_discount_drops([
        _show("s1", "演出甲", price=100, disc="3.0"),   # 没变
        _show("s2", "新演出", price=50, disc="2.0"),     # 上一份没有：新出现，不算「又大了」
        _show("s3", "变贵了", price=300, disc="8.0"),    # 更贵不报
    ], old)
    assert drops == []


def test_detect_price_drop_without_discount_change():
    old = _prev("s1", "5.0折起", 200)
    drops = mt.detect_discount_drops([_show("s1", "演出甲", price=160, disc="5.0")], old)
    assert len(drops) == 1
    assert drops[0]["discount_dropped"] is False and drops[0]["price_dropped"] is True


def test_build_drop_notices_shape_and_limit():
    old = _prev("s1", "5.0折起", 200, "演出甲")
    drops = mt.detect_discount_drops([
        _show("s1", "演出甲", price=120, disc="3.0"),
        _show("s2", "演出乙", price=80, disc="2.0"),
    ], old)
    notices = mt.build_drop_notices(drops, limit=1)
    assert len(notices) == 1
    n = notices[0]
    assert n["id"] == "motianlun:drop:s1"
    assert n["level"] == "red"
    assert n["title"].startswith("🔥 折扣加大 · 演出甲")
    assert n["ttl_s"] == 86400
    metas = {it["primary"]: it["meta"] for it in n["items"]}
    assert metas["🔥 折扣"] == "5.0折起 → 3.0折起"
    assert metas["🎫 票价"] == "¥200 → ¥120"
    assert "🕒 时间" in metas and "📍 地点" in metas


def test_main_pushes_drop_card_once_then_stops(tmp_path, monkeypatch):
    import feishu_gateway.notifier as outlet

    cfg_path = tmp_path / "notice-config.json"
    cfg_path.write_text(json.dumps({"notice": {"audit_log": str(tmp_path / "audit.log")}}),
                        encoding="utf-8")
    snap_path = tmp_path / "run" / "shows-snapshot.json"
    prices = tmp_path / "run" / "show-prices.json"

    # 先落一份基线快照（旧折扣 5.0 折 / ¥200）
    monkeypatch.setattr(mt, "collect",
                        lambda **kw: ([_show("s1", "演出甲", price=200, disc="5.0")], []))
    assert mt.main(["--snapshot-only", "--notice-config", str(cfg_path),
                    "--prices", str(prices), "--snapshot", str(snap_path)]) == 0

    calls = []
    monkeypatch.setattr(mt, "collect",
                        lambda **kw: ([_show("s1", "演出甲", price=120, disc="3.0")], []))
    monkeypatch.setattr(outlet, "deliver_or_publish",
                        lambda notice, *a, **k: calls.append(notice["id"])
                        or {"ok": True, "channel": "test"})
    rc = mt.main(["--push", "--notice-config", str(cfg_path),
                  "--prices", str(prices), "--snapshot", str(snap_path)])
    assert rc == 0
    assert calls == ["motianlun:digest", "motianlun:drop:s1"]

    # 快照已更新为 3.0 折：同一天/第二天再跑不会再报「又大了」
    calls.clear()
    rc = mt.main(["--push", "--notice-config", str(cfg_path),
                  "--prices", str(prices), "--snapshot", str(snap_path)])
    assert rc == 0 and calls == ["motianlun:digest"]
