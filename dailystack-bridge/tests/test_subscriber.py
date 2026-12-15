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
    """假 client。table 的 key 可以是 ``(database_id, since)``（不分 kind）
    或 ``(database_id, since, kind)``（区分 kind）。"""

    def __init__(self, table):
        self.table = table
        self.calls = []

    def pull(self, since, database_id, limit=200, kind=None):
        self.calls.append((since, database_id, limit, kind))
        value = None
        for key in ((database_id, since, kind), (database_id, since)):
            if key in self.table:
                value = self.table[key]
                break
        if value is None:
            raise AssertionError("未预期的拉取: %s/%s/%s" % (database_id, since, kind))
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


# ------------------------------------------------------------ kind 订阅 ----
def _plan_todo_cfg(tmp_path):
    return _cfg(tmp_path, {"schedule": DB_PLAN + "?kind=todo"})


def test_parse_subscription_accepts_both_writings():
    """旧写法=全取；新写法带 ?kind=todo（DS 指南 v1.4 的 PLAN_TODO）。"""
    assert sub.parse_subscription("s", DB_PLAN) == (DB_PLAN, DB_PLAN, None)
    assert sub.parse_subscription("s", DB_PLAN + "?kind=todo") == (
        DB_PLAN + "?kind=todo", DB_PLAN, "todo")
    assert sub.parse_subscription("s", {"database_id": DB_PLAN, "kind": "note"}) == (
        DB_PLAN + "?kind=note", DB_PLAN, "note")
    assert sub.parse_subscription("s", DB_PLAN + "?kind=*") == (DB_PLAN, DB_PLAN, "*")
    with pytest.raises(ValueError, match="kind"):
        sub.parse_subscription("s", DB_PLAN + "?kind=oops")


def test_kind_subscription_sends_kind_and_drops_note_records(tmp_path):
    """订 todo：请求带 kind=todo，记录类（种类=记录）不落盘。"""
    cfg = _plan_todo_cfg(tmp_path)
    paths = _paths(cfg)
    client = FakeClient({
        (DB_PLAN, 0, "todo"): {
            "changes": [
                _change(10, DB_PLAN, {"内容": "交材料", "种类": "待办"}),
                _change(11, DB_PLAN, {"内容": "记一笔", "种类": "记录"}),
            ],
            "nextSeq": 11, "hasMore": False},
    })
    store = sub.CursorStore(paths["state_file"])
    store.load()
    result = sub.poll_once(cfg, paths, client, store)

    assert client.calls[0][3] == "todo", "请求必须带 kind"
    # 客户端二次过滤兜住服务端未过滤的情况（DS 的 scope 无 kindLimits 时会失效）
    assert result["events"] == 1
    lines = [json.loads(x) for x in Path(paths["event_log"]).read_text(encoding="utf-8").splitlines()]
    assert lines[0]["payload"]["title"] == "交材料"
    assert lines[0]["sub"] == DB_PLAN + "?kind=todo"
    assert store.get(DB_PLAN + "?kind=todo") == 11


def test_delete_frames_pass_kind_filter(tmp_path):
    """删除帧不按 kind 过滤（与 DS 一致）：待办被删了也要看到墓碑。"""
    cfg = _plan_todo_cfg(tmp_path)
    paths = _paths(cfg)
    client = FakeClient({
        (DB_PLAN, 0, "todo"): {
            "changes": [_change(12, DB_PLAN, deleted=True)],
            "nextSeq": 12, "hasMore": False},
    })
    store = sub.CursorStore(paths["state_file"])
    store.load()
    result = sub.poll_once(cfg, paths, client, store)
    assert result["events"] == 1
    lines = [json.loads(x) for x in Path(paths["event_log"]).read_text(encoding="utf-8").splitlines()]
    assert lines[0]["op"] == "delete" and lines[0]["deleted"] is True


def test_cursor_advances_when_server_filters_whole_batch(tmp_path):
    """位点停滞兜底：整批被服务端 kind 过滤掉时，客户端要能把位点推过去。

    DS 的 nextSeq 用**过滤后**的列表算 → 整批被过滤时不前进。
    客户端探一次不带 kind 的请求确认「确实有变更」，再用不带 kind 的整批拉取推进位点。
    """
    cfg = _plan_todo_cfg(tmp_path)
    paths = _paths(cfg)
    client = FakeClient({
        # 带 kind 的拉取：服务端把整批（记录类）都过滤掉了 → 空 + 位点不动
        (DB_PLAN, 0, "todo"): {"changes": [], "nextSeq": 0, "hasMore": False},
        # 探测（不带 kind，limit=1）：确认服务端确实有变更
        (DB_PLAN, 0, None): {"changes": [_change(30, DB_PLAN, {"内容": "记一笔", "种类": "记录"})],
                             "nextSeq": 30, "hasMore": False},
    })
    store = sub.CursorStore(paths["state_file"])
    store.load()
    result = sub.poll_once(cfg, paths, client, store)

    # 记录类不落盘，但位点必须推进（否则永远拉不到后面的待办）
    assert result["events"] == 0
    assert store.get(DB_PLAN + "?kind=todo") == 30
    kinds_used = [c[3] for c in client.calls]
    assert kinds_used == ["todo", None, None], kinds_used


def test_no_probe_when_nothing_pending(tmp_path):
    """真的没有新变更时，不该多发探测请求。"""
    cfg = _plan_todo_cfg(tmp_path)
    paths = _paths(cfg)
    client = FakeClient({
        (DB_PLAN, 0, "todo"): {"changes": [], "nextSeq": 0, "hasMore": False},
        (DB_PLAN, 0, None): {"changes": [], "nextSeq": 0, "hasMore": False},
    })
    store = sub.CursorStore(paths["state_file"])
    store.load()
    result = sub.poll_once(cfg, paths, client, store)
    assert result["events"] == 0
    # 空批次必须探一次（分不清「没变更」和「被 kind 过滤掉」），但探到没变更就不再兜底拉取
    assert [c[3] for c in client.calls] == ["todo", None]
    assert store.get(DB_PLAN + "?kind=todo") == 0


def test_cursor_inherits_legacy_database_key(tmp_path):
    """旧游标按裸库 ID 存 → 新订阅（库 ID?kind=todo）继承旧位点，不重放全量。"""
    cfg = _plan_todo_cfg(tmp_path)
    paths = _paths(cfg)
    Path(paths["state_file"]).write_text(json.dumps({DB_PLAN: 207}), encoding="utf-8")
    store = sub.CursorStore(paths["state_file"])
    store.load()
    assert store.get(DB_PLAN + "?kind=todo", DB_PLAN) == 207

    client = FakeClient({
        (DB_PLAN, 207, "todo"): {"changes": [], "nextSeq": 207, "hasMore": False},
        (DB_PLAN, 207, None): {"changes": [], "nextSeq": 207, "hasMore": False},
    })
    result = sub.poll_once(cfg, paths, client, store)
    assert result["events"] == 0
    assert client.calls[0][0] == 207, "必须从继承来的位点继续拉"
    # commit 后新 key 写回，旧 key 保留（可随时回退旧配置）
    saved = json.loads(Path(paths["state_file"]).read_text(encoding="utf-8"))
    assert saved[DB_PLAN + "?kind=todo"] == 207
    assert saved[DB_PLAN] == 207


def test_kind_matches_mirrors_server_rules():
    """客户端过滤规则必须与 DS 服务端逐条一致。"""
    todo = {"op": "upsert", "data": {"种类": "待办"}}
    note = {"op": "upsert", "data": {"种类": "记录"}}
    legacy = {"op": "upsert", "data": {"内容": "老数据"}}          # 没有「种类」字段
    tomb = {"op": "delete", "deleted": True}
    assert sub.kind_matches(todo, DB_PLAN, "todo") is True
    assert sub.kind_matches(note, DB_PLAN, "todo") is False
    assert sub.kind_matches(note, DB_PLAN, "note") is True
    assert sub.kind_matches(legacy, DB_PLAN, "todo") is True       # 判不出 → 放行
    assert sub.kind_matches(tomb, DB_PLAN, "todo") is True         # 删除帧放行
    assert sub.kind_matches(todo, DB_SHOPPING, "todo") is True      # 别的库不受 kind 影响
