# -*- coding: utf-8 -*-
"""订阅器离线用例：假 client，不联网、不碰真实 token。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import subscriber as sub  # noqa: E402

DB_PLAN = "kfcOwpte1qIqLkJaUI4Tnf"
DB_SHOPPING = "qc474m7rUNsB79z4mtmK3l"


def _change(seq, db, data=None, deleted=False, record_id="r1"):
    ch = {
        "seq": seq, "op": "delete" if deleted else "upsert",
        "recordId": record_id, "databaseId": db, "rev": seq,
        "deviceId": "dev-1", "updatedAt": "2026-12-14T09:00:00+08:00",
        "deleted": deleted,
    }
    if data is not None:
        ch["data"] = data
    return ch


def _cfg(tmp_path, databases=None):
    return {
        "base_url": "http://example.invalid:10052",
        "token_env": "TEST_HIS_DS_TOKEN",
        "databases": databases or {"schedule": DB_PLAN, "shopping": DB_SHOPPING},
        "event_log": str(tmp_path / "events.jsonl"),
        "audit_log": str(tmp_path / "audit.log"),
        "state_file": str(tmp_path / "cursor.json"),
        "max_events_per_poll": 200,
        "max_batches_per_poll": 10,
    }


def _paths(cfg):
    return {k: cfg[k] for k in ("state_file", "event_log", "audit_log")}


class FakeClient:
    def __init__(self, table):
        self.table = table
        self.calls = []

    def pull(self, since, database_id, limit=200):
        self.calls.append((since, database_id, limit))
        value = self.table.get((database_id, since))
        if value is None:
            raise AssertionError("未预期的拉取: %s/%s" % (database_id, since))
        if isinstance(value, Exception):
            raise value
        return value


def test_schedule_normalize_matches_mergeplan():
    todo = sub.normalize_change(_change(1, DB_PLAN, {
        "日期": "2026-12-14", "内容": "交材料", "类型": "工作",
        "状态": "已完成", "种类": "待办",
    }), "schedule")
    assert todo["payload"]["item_kind"] == "todo"
    assert todo["payload"]["done"] is True
    assert todo["payload"]["date"] == "2026-12-14"

    note_by_kind = sub.normalize_change(_change(2, DB_PLAN, {
        "内容": "记一笔", "状态": "已完成", "种类": "记录",
    }), "schedule")
    assert note_by_kind["payload"]["item_kind"] == "note"
    assert note_by_kind["payload"]["done"] is False

    note_by_status = sub.normalize_change(_change(3, DB_PLAN, {
        "内容": "已记", "状态": "已记录", "种类": "待办",
    }), "schedule")
    assert note_by_status["payload"]["item_kind"] == "note"


def test_shopping_normalize_matches_mergeshopping():
    ev = sub.normalize_change(_change(4, DB_SHOPPING, {
        "物品名称": "燕麦", "数量": "2", "预估价格": 18.5,
        "是否已买": "已买", "备注": "周末采购",
    }), "shopping")
    assert ev["payload"]["bought"] is True
    assert ev["payload"]["quantity"] == "2"
    assert ev["payload"]["price"] == 18.5
    assert ev["payload"]["note"] == "周末采购"


def test_delete_change_has_no_payload():
    ev = sub.normalize_change(_change(5, DB_PLAN, deleted=True), "schedule")
    assert ev["op"] == "delete" and ev["deleted"] is True
    assert "payload" not in ev


def test_poll_once_commits_events_then_cursor_and_is_replay_safe(tmp_path):
    cfg = _cfg(tmp_path)
    paths = _paths(cfg)
    client = FakeClient({
        (DB_PLAN, 0): {"changes": [_change(10, DB_PLAN, {"内容": "交材料"})],
                       "nextSeq": 10, "hasMore": False},
        (DB_SHOPPING, 0): {"changes": [_change(20, DB_SHOPPING, {"物品名称": "燕麦"})],
                           "nextSeq": 20, "hasMore": False},
    })
    store = sub.CursorStore(paths["state_file"])
    store.load()

    first = sub.poll_once(cfg, paths, client, store)
    assert first["events"] == 2
    lines = [json.loads(x) for x in Path(paths["event_log"]).read_text(encoding="utf-8").splitlines()]
    assert {e["kind"] for e in lines} == {"schedule", "shopping"}

    # 模拟进程重启：新 store 从磁盘读回位点，同一批数据不会重复入库
    store2 = sub.CursorStore(paths["state_file"])
    store2.load()
    assert store2.get(DB_PLAN) == 10 and store2.get(DB_SHOPPING) == 20
    replay = FakeClient({
        (DB_PLAN, 10): {"changes": [], "nextSeq": 10, "hasMore": False},
        (DB_SHOPPING, 20): {"changes": [], "nextSeq": 20, "hasMore": False},
    })
    second = sub.poll_once(cfg, paths, replay, store2)
    assert second["events"] == 0
    assert len(Path(paths["event_log"]).read_text(encoding="utf-8").splitlines()) == 2

    audits = [json.loads(x) for x in Path(paths["audit_log"]).read_text(encoding="utf-8").splitlines()]
    assert len(audits) == 2 and all(a["result"] == "ok" for a in audits)


def test_has_more_loops_until_cursor_stalls(tmp_path):
    cfg = _cfg(tmp_path, {"schedule": DB_PLAN})
    paths = _paths(cfg)
    client = FakeClient({
        (DB_PLAN, 0): {"changes": [_change(5, DB_PLAN, {"内容": "A"})],
                       "nextSeq": 5, "hasMore": True},
        (DB_PLAN, 5): {"changes": [_change(9, DB_PLAN, {"内容": "B"})],
                       "nextSeq": 9, "hasMore": False},
    })
    store = sub.CursorStore(paths["state_file"])
    store.load()
    result = sub.poll_once(cfg, paths, client, store)
    assert result["events"] == 2
    assert result["cursors"]["schedule"]["to"] == 9
    assert [c[0] for c in client.calls] == [0, 5]


def test_failure_audits_and_never_advances_cursor(tmp_path):
    cfg = _cfg(tmp_path, {"schedule": DB_PLAN})
    paths = _paths(cfg)
    store = sub.CursorStore(paths["state_file"])
    store.load()
    client = FakeClient({(DB_PLAN, 0): RuntimeError("boom")})

    with pytest.raises(RuntimeError, match="boom"):
        sub.poll_once(cfg, paths, client, store)

    assert not Path(paths["state_file"]).exists()
    assert not Path(paths["event_log"]).exists()
    audit = json.loads(Path(paths["audit_log"]).read_text(encoding="utf-8").strip())
    assert audit["result"] == "fail" and "boom" in audit["detail"]["error"]


def test_dry_run_does_not_write_anything(tmp_path):
    cfg = _cfg(tmp_path, {"shopping": DB_SHOPPING})
    paths = _paths(cfg)
    client = FakeClient({
        (DB_SHOPPING, 0): {"changes": [_change(7, DB_SHOPPING, {"物品名称": "牛奶"})],
                           "nextSeq": 7, "hasMore": False},
    })
    store = sub.CursorStore(paths["state_file"])
    store.load()
    result = sub.poll_once(cfg, paths, client, store, dry=True)
    assert result["dry"] is True and len(result["events"]) == 1
    for key in ("state_file", "event_log", "audit_log"):
        assert not Path(paths[key]).exists()


def test_get_token_requires_env(monkeypatch):
    cfg = _cfg(Path("/tmp"))
    monkeypatch.delenv("TEST_HIS_DS_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="TEST_HIS_DS_TOKEN"):
        sub.get_token(cfg)
