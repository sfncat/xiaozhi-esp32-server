# -*- coding: utf-8 -*-
"""`/expo/notify` 的离线用例（纯标准库，不联网、不推 MQTT）。

覆盖三件事：
1. `parse_expo_push` 的判定：新开幕 / 新收录 / 已结束 / 状态排除 / 无名称；
2. 排序：新开幕在前，同组按开始时间倒序；
3. `build_expo_item_notices` 的载荷形状：id 前缀、badge、items、body 长度上限。

跑法（不需要安装任何包）：
    cd feishu && /usr/bin/python3 -m pytest tests -q
或
    cd feishu && <venv>/bin/python -m pytest tests -q
"""

import pathlib
import sys
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from feishu_gateway import notifier, parsers  # noqa: E402

DAY = 86400 * 1000


class FakeClient:
    """只实现 parsers 用到的 `get(path)`，用于替掉真实的飞书 SDK。"""

    def __init__(self, tables=None, records=None):
        self.tables = tables or []
        self.records = records or []
        self.calls = []

    def get(self, path, **kwargs):
        self.calls.append(path)
        if "/tables" in path and "records" not in path:
            return {"data": {"items": self.tables}}
        if "records" in path:
            return {"data": {"items": self.records, "has_more": False}}
        raise AssertionError("未预期的请求：%s" % path)


def _rec(record_id, name, start=None, end=None, created=None, status="在展", **extra):
    f = {
        "活动名称": [{"text": name}] if name else None,
        "展览状态": status,
        "活动开始时间": start,
        "活动结束时间": end,
        "创建时间": created,
    }
    f.update(extra)
    return {"record_id": record_id, "fields": f}


def _records(now):
    return [
        # 新开幕：3 天前开始、还在展期
        _rec("rec-open", "敦煌大展", start=now - 3 * DAY, end=now + 10 * DAY, created=now - 60 * DAY),
        # 新收录：2 天前被写入，但 20 天后才开展
        _rec("rec-new", "未来艺术季", start=now + 20 * DAY, end=now + 40 * DAY, created=now - 2 * DAY),
        # 已结束：无论多新都不要
        _rec("rec-ended", "已经结束的展", start=now - 30 * DAY, end=now - DAY, created=now - 31 * DAY),
        # 状态排除
        _rec("rec-ignore", "不关注展", start=now - 2 * DAY, end=now + 5 * DAY, created=now - 3 * DAY, status="不关注"),
        # 无名称：脏数据，跳过
        _rec("rec-noname", "", start=now - 2 * DAY, end=now + 5 * DAY, created=now - 3 * DAY),
    ]


def test_parse_expo_push_filters_and_orders():
    now = int(time.time() * 1000)
    client = FakeClient(tables=[{"name": "展览活动表", "table_id": "tblEXPO"}])
    client.records = _records(now)

    out = parsers.parse_expo_push(client, "appX", table_id="tblEXPO")

    assert out["scanned"] == 5
    assert out["count"] == 2
    assert [i["record_id"] for i in out["items"]] == ["rec-open", "rec-new"]
    assert out["items"][0]["open_flag"] is True
    assert out["items"][0]["badge"] == "新开幕"
    assert out["items"][1]["new_flag"] is True
    assert out["items"][1]["badge"] == "新收录"
    # 文本字段是飞书富文本数组，必须被摊平成字符串
    assert out["items"][0]["name"] == "敦煌大展"


def test_parse_expo_push_resolves_table_by_name_when_missing():
    now = int(time.time() * 1000)
    client = FakeClient(
        tables=[{"name": "变更汇总", "table_id": "tblOTHER"}, {"name": "展览活动表", "table_id": "tblEXPO"}],
        records=_records(now),
    )

    out = parsers.parse_expo_push(client, "appX")

    assert out["table_id"] == "tblEXPO"
    assert out["count"] == 2


def test_parse_expo_push_raises_when_table_absent():
    client = FakeClient(tables=[{"name": "变更汇总", "table_id": "tblOTHER"}], records=[])
    with pytest.raises(ValueError, match="展览活动表"):
        parsers.parse_expo_push(client, "appX")


def test_parse_expo_push_respects_max_items():
    now = int(time.time() * 1000)
    client = FakeClient(tables=[{"name": "展览活动表", "table_id": "tblEXPO"}], records=_records(now))

    out = parsers.parse_expo_push(client, "appX", table_id="tblEXPO", max_items=1)

    assert out["count"] == 2, "count 是命中总数，不受 max_items 截断"
    assert len(out["items"]) == 1


def test_build_expo_item_notices_shape():
    now = int(time.time() * 1000)
    client = FakeClient(tables=[{"name": "展览活动表", "table_id": "tblEXPO"}], records=_records(now))
    parsed = parsers.parse_expo_push(client, "appX", table_id="tblEXPO")

    notices = notifier.build_expo_item_notices(parsed, source="展览雷达")

    assert len(notices) == 2
    first = notices[0]
    assert first["id"] == "expo-rec-open", "id 必须由 record_id 派生，重跑才幂等"
    assert first["title"].startswith("🆕 新开幕")
    assert first["source"] == "展览雷达"
    assert first["layout"] == "list"
    assert [i["primary"] for i in first["items"]] == ["📅 展期", "📍 场馆", "🎫 收费"]
    assert len(first["body"]) <= 280
    assert notices[1]["title"].startswith("✨ 新收录")


def test_build_expo_item_notices_includes_intro_when_present():
    now = int(time.time() * 1000)
    rec = _rec("rec-intro", "有位展", start=now - DAY, end=now + 5 * DAY,
               created=now - 2 * DAY, 活动简介="一段很长的简介" * 20)
    client = FakeClient(tables=[{"name": "展览活动表", "table_id": "tblEXPO"}], records=[rec])
    parsed = parsers.parse_expo_push(client, "appX", table_id="tblEXPO")

    notices = notifier.build_expo_item_notices(parsed)

    items = notices[0]["items"]
    assert len(items) == 4 and items[3]["primary"] == "📝 简介"
    assert len(items[3]["meta"]) <= 60, "简介要截断，不能把整段塞进卡片"
    assert len(notices[0]["body"]) <= 280
