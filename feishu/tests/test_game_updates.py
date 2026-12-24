# -*- coding: utf-8 -*-
"""/docx/game-updates 的具体新增名单离线用例（不联网、不推 MQTT）。

覆盖：
1. parse_game_updates 按 TitleID 快照 diff 出新增游戏中文名；
2. 首次无快照只建基线、不误报全量新增；
3. build_games_notice 逐款列名、items 不超 HB 上限 8；
4. 无 added_games 时回退到平台统计（兼容旧调用）；
5. 已有快照且全表追平时，旧批次跨天重跑判为 already_pushed，不再推无名单统计版。

跑法：cd feishu && ../main/xiaozhi-server/.venv/bin/python -m pytest tests -q
"""
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from feishu_gateway import notifier, parsers  # noqa: E402


class FakeClient:
    def __init__(self, content):
        self.content = content

    def get(self, path, **kwargs):
        return {"data": {"content": self.content}}


def _row(cn, en, date, typ="动作", status="可玩", tid=None):
    tid = tid or ("%016X" % (abs(hash(en)) % (16 ** 16)))
    return "%s\n%s\n%s\n%s\n%s\n%s" % (cn, en, date, typ, status, tid)


TID_A = "010033500E444000"
TID_B = "01006560184E6000"
TID_NEW = "01006960121A8001"


def _doc(games, new_count=1):
    head = "nx2android 支持游戏列表\n\n支持游戏列表\n\n中文名\n\n英文名\n\n开始支持日期\n\n游戏类型\n\n状态\n\nTitle ID\n\n"
    body = "\n\n".join(games)
    note = ("\n\n附：每日更新记录（2026-12-15）\n1. 上次更新时间：2026-12-13\n"
            "2. 本次更新时间：2026-12-15\n本次新增游戏：\n"
            "NS（nx2android Android 原生移植）：%d 个新游戏，共 %d 个游戏\n"
            "NS2（Switch 2 模拟器支持）：0 个新游戏，共 0 个游戏\n") % (new_count, len(games))
    return head + body + note


def test_diff_lists_added_game_names(tmp_path):
    snap = str(tmp_path / "games-catalog.json")
    # 旧快照 2 款，当前文档 3 款 → 新增 1 款
    old = {"updated_at": "2026-12-13", "games": [
        {"cn": "游戏甲", "en": "Alpha", "date": "2026-12-01", "tid": TID_A},
        {"cn": "游戏乙", "en": "Beta", "date": "2026-12-02", "tid": TID_B},
    ]}
    with open(snap, "w", encoding="utf-8") as f:
        json.dump(old, f)

    content = _doc([
        _row("游戏甲", "Alpha", "2026-12-01", tid=TID_A),
        _row("游戏乙", "Beta", "2026-12-02", tid=TID_B),
        _row("终极自定义夜", "Ultimate Custom Night", "2026-12-14",
             typ="恐怖冒险", tid=TID_NEW),
    ])
    parsed = parsers.parse_game_updates(FakeClient(content), "doc", snapshot_path=snap)

    assert parsed["new_total"] == 1
    assert len(parsed["added_games"]) == 1
    g = parsed["added_games"][0]
    assert g["cn"] == "终极自定义夜"
    assert g["en"] == "Ultimate Custom Night"
    assert g["date"] == "2026-12-14"
    # 快照已更新为 3 款
    saved = json.load(open(snap, encoding="utf-8"))
    assert len(saved["games"]) == 3


def test_dry_parse_does_not_advance_snapshot(tmp_path):
    """dry-run（save_snapshot=False）只读快照，不推进水位——避免先 dry 再 push 吃掉增量。"""
    snap = str(tmp_path / "games-catalog.json")
    old = {"updated_at": "2026-12-13", "games": [
        {"cn": "游戏甲", "en": "Alpha", "date": "2026-12-01", "tid": TID_A},
    ]}
    with open(snap, "w", encoding="utf-8") as f:
        json.dump(old, f)
    content = _doc([
        _row("游戏甲", "Alpha", "2026-12-01", tid=TID_A),
        _row("新游戏", "Gamma", "2026-12-14", tid=TID_NEW),
    ])
    parsed = parsers.parse_game_updates(FakeClient(content), "doc",
                                        snapshot_path=snap, save_snapshot=False)
    assert len(parsed["added_games"]) == 1
    # 快照仍是 1 款（未推进）
    assert len(json.load(open(snap, encoding="utf-8"))["games"]) == 1


def test_first_run_builds_baseline_without_false_positives(tmp_path):
    snap = str(tmp_path / "games-catalog.json")
    content = _doc([
        _row("游戏甲", "Alpha", "2026-12-01", tid=TID_A),
        _row("游戏乙", "Beta", "2026-12-02", tid=TID_B),
    ], new_count=0)
    parsed = parsers.parse_game_updates(FakeClient(content), "doc", snapshot_path=snap)
    assert parsed["added_games"] == [], "首次不应把全表当新增"
    saved = json.load(open(snap, encoding="utf-8"))
    assert len(saved["games"]) == 2


def test_notice_lists_names_and_caps_items():
    parsed = {
        "new_total": 3, "tools": [], "this_update": "2026-12-15",
        "last_update": "2026-12-13",
        "added_games": [
            {"cn": "游戏1", "en": "G1", "date": "2026-12-14", "status": "可玩"},
            {"cn": "游戏2", "en": "G2", "date": "2026-12-14", "status": "可玩"},
            {"cn": "游戏3", "en": "G3", "date": "2026-12-14", "status": "实验性"},
        ],
    }
    n = notifier.build_games_notice(parsed)
    assert "游戏1" in n["body"] and "游戏2" in n["body"]
    assert n["items"][0]["primary"] == "游戏1"
    assert "G1" in n["items"][0]["meta"]
    assert len(n["items"]) <= 8


def test_notice_falls_back_to_platform_stats_without_names():
    parsed = {"new_total": 6, "tools": [], "this_update": "2026-12-15",
              "last_update": "2026-12-13",
              "new": [{"platform": "NS", "total": 172, "added": 6}]}
    n = notifier.build_games_notice(parsed)
    assert n["items"][0]["primary"] == "NS · 共 172 款"
    assert "新游戏 · 6 款" in n["title"]


def test_repeat_push_of_same_batch_is_skipped(tmp_path):
    """快照已含全部游戏（昨天推过），文档「每日更新记录」仍留着旧的新增个数：
    今天重跑不得回退成无名单的平台统计文案。"""
    snap = str(tmp_path / "games-catalog.json")
    old = {"updated_at": "2026-12-15", "games": [
        {"cn": "游戏甲", "en": "Alpha", "date": "2026-12-01", "tid": TID_A},
        {"cn": "游戏乙", "en": "Beta", "date": "2026-12-02", "tid": TID_B},
        {"cn": "终极自定义夜", "en": "Ultimate Custom Night", "date": "2026-12-14",
         "type": "恐怖冒险", "status": "可玩", "tid": TID_NEW},
    ]}
    with open(snap, "w", encoding="utf-8") as f:
        json.dump(old, f)

    # 文档未更新，但「每日更新记录」还写着 NS +1 共 3 个
    content = _doc([
        _row("游戏甲", "Alpha", "2026-12-01", tid=TID_A),
        _row("游戏乙", "Beta", "2026-12-02", tid=TID_B),
        _row("终极自定义夜", "Ultimate Custom Night", "2026-12-14",
             typ="恐怖冒险", tid=TID_NEW),
    ], new_count=1)
    parsed = parsers.parse_game_updates(FakeClient(content), "doc", snapshot_path=snap)
    assert parsed["already_pushed"] is True
    assert parsed["added_games"] == []
    assert parsed["new_total"] == 0
    assert parsed["new"] == []
    assert parsed["this_update"] == "2026-12-15"
    assert notifier.build_games_notice(parsed) is None


def test_new_batch_still_lists_names(tmp_path):
    """有真正的 TitleID 增量时，仍逐款列名，不误判为已推。"""
    snap = str(tmp_path / "games-catalog.json")
    old = {"updated_at": "2026-12-13", "games": [
        {"cn": "游戏甲", "en": "Alpha", "date": "2026-12-01", "tid": TID_A},
        {"cn": "游戏乙", "en": "Beta", "date": "2026-12-02", "tid": TID_B},
    ]}
    with open(snap, "w", encoding="utf-8") as f:
        json.dump(old, f)
    content = _doc([
        _row("游戏甲", "Alpha", "2026-12-01", tid=TID_A),
        _row("游戏乙", "Beta", "2026-12-02", tid=TID_B),
        _row("终极自定义夜", "Ultimate Custom Night", "2026-12-14",
             typ="恐怖冒险", tid=TID_NEW),
    ], new_count=1)
    parsed = parsers.parse_game_updates(FakeClient(content), "doc", snapshot_path=snap)
    assert parsed["already_pushed"] is False
    assert len(parsed["added_games"]) == 1
    n = notifier.build_games_notice(parsed)
    assert "终极自定义夜" in n["body"]
