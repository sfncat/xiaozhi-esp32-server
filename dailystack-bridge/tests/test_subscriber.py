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


def test_dry_run_stall_does_not_write_audit(tmp_path):
    """预览遇到「有数据但位点不推进」：不得写业务审计（2026-12-18 评审 P0-3）。

    成功路径原本就不写审计（`if dry: return` 在审计之前）；停滞与异常两条
    路径此前仍会 append 审计，本用例锁死修复后的行为。
    """
    cfg = _cfg(tmp_path, {"schedule": DB_PLAN})
    paths = _paths(cfg)
    client = FakeClient({
        (DB_PLAN, 0): {"changes": [_change(5, DB_PLAN, {"内容": "A"})],
                       "nextSeq": 0, "hasMore": False},
    })
    store = sub.CursorStore(paths["state_file"])
    store.load()
    result = sub.poll_once(cfg, paths, client, store, dry=True)
    assert result["dry"] is True
    for key in ("state_file", "event_log", "audit_log"):
        assert not Path(paths[key]).exists(), "dry-run 停滞不得留任何持久副作用"


def test_dry_run_failure_does_not_write_audit(tmp_path):
    """预览拉取异常：不得写业务审计（评审 P0-3）。"""
    cfg = _cfg(tmp_path, {"schedule": DB_PLAN})
    paths = _paths(cfg)
    store = sub.CursorStore(paths["state_file"])
    store.load()
    client = FakeClient({(DB_PLAN, 0): RuntimeError("boom")})
    with pytest.raises(RuntimeError, match="boom"):
        sub.poll_once(cfg, paths, client, store, dry=True)
    for key in ("state_file", "event_log", "audit_log"):
        assert not Path(paths[key]).exists(), "dry-run 异常不得留任何持久副作用"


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
    # 客户端二次过滤兜住服务端未过滤的情况（DS 1.9.6 之前会丢弃显式 kind）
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
    """整批被服务端 kind 过滤掉时，位点照样推进 —— 且**不发任何不带 kind 的请求**。

    DS 1.9.7 起 ``nextSeq`` 按**扫描边界**算（扫到的最后一条变更的 seq），
    整批是记录类时服务端返回 ``changes=[]`` 但 ``nextSeq`` 照常前进。
    所以客户端不需要「不带 kind 的整批拉取」去推水位 —— 那条老路正是「取记录」。
    """
    cfg = _plan_todo_cfg(tmp_path)
    paths = _paths(cfg)
    client = FakeClient({
        # 带 kind 的拉取：服务端把整批（记录类）都过滤掉了 → 空，但扫描边界推进了
        (DB_PLAN, 0, "todo"): {"changes": [], "nextSeq": 30, "hasMore": False},
    })
    store = sub.CursorStore(paths["state_file"])
    store.load()
    result = sub.poll_once(cfg, paths, client, store)

    # 记录类不落盘
    assert result["events"] == 0
    # 位点必须推进（否则永远拉不到后面的待办）
    assert store.get(DB_PLAN + "?kind=todo") == 30
    # 关键纪律：全程只发带 kind 的请求，绝不发不带 kind 的
    kinds_used = [c[3] for c in client.calls]
    assert kinds_used == ["todo"], kinds_used


def test_stalled_cursor_audits_and_never_falls_back_to_unfiltered_pull(tmp_path):
    """服务端回了数据却不推进位点（上游行为异常）时：写审计、**绝不去取记录**。

    旧实现会退回「不带 kind 的整批拉取」来推水位 —— 那会把记录类拉回 HIS。
    现在宁可停在原地并留痕，也不取记录。
    """
    cfg = _plan_todo_cfg(tmp_path)
    paths = _paths(cfg)
    client = FakeClient({
        # 自相矛盾：给了数据却没推进 nextSeq
        (DB_PLAN, 0, "todo"): {"changes": [_change(30, DB_PLAN, {"内容": "交材料", "种类": "待办"})],
                               "nextSeq": 0, "hasMore": False},
    })
    store = sub.CursorStore(paths["state_file"])
    store.load()
    result = sub.poll_once(cfg, paths, client, store)

    assert result["events"] == 1
    assert store.get(DB_PLAN + "?kind=todo") == 0, "停滞时位点不动"
    # 只发过一次带 kind 的请求，没有第二次（不带 kind 的）兜底
    assert [c[3] for c in client.calls] == ["todo"], client.calls
    # 停滞必须留痕
    audits = [json.loads(x) for x in Path(paths["audit_log"]).read_text(encoding="utf-8").splitlines()]
    stalled = [a for a in audits if a["action"] == "poll_stalled"]
    assert len(stalled) == 1 and stalled[0]["result"] == "fail"
    assert stalled[0]["detail"]["kind"] == "todo"
    assert stalled[0]["detail"]["pending"] == 1


def test_quiet_idle_poll_does_not_flood_audit(tmp_path):
    """正常空转（确实没新变更）不该被记成停滞 —— 兜底轮询每 60s 一轮，记了就是刷屏。"""
    cfg = _plan_todo_cfg(tmp_path)
    paths = _paths(cfg)
    client = FakeClient({
        (DB_PLAN, 0, "todo"): {"changes": [], "nextSeq": 0, "hasMore": False},
    })
    store = sub.CursorStore(paths["state_file"])
    store.load()
    sub.poll_once(cfg, paths, client, store)

    audits = [json.loads(x) for x in Path(paths["audit_log"]).read_text(encoding="utf-8").splitlines()]
    assert [a["action"] for a in audits] == ["poll"], audits
    # 空转时位点原地不动，但每次 poll 审计里看得到 from/to
    assert audits[0]["detail"]["cursors"]["schedule"]["from"] == 0
    assert audits[0]["detail"]["cursors"]["schedule"]["to"] == 0


def test_no_probe_when_nothing_pending(tmp_path):
    """真的没有新变更时，只发一次带 kind 的请求 —— 不多发任何探测。"""
    cfg = _plan_todo_cfg(tmp_path)
    paths = _paths(cfg)
    client = FakeClient({
        (DB_PLAN, 0, "todo"): {"changes": [], "nextSeq": 0, "hasMore": False},
    })
    store = sub.CursorStore(paths["state_file"])
    store.load()
    result = sub.poll_once(cfg, paths, client, store)
    assert result["events"] == 0
    # 「没变更」和「被过滤掉」不再需要区分：服务端按扫描边界给位点。
    # 唯一发出的请求必须带 kind —— 没有任何不带 kind 的探测。
    assert [c[3] for c in client.calls] == ["todo"], client.calls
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
    })
    result = sub.poll_once(cfg, paths, client, store)
    assert result["events"] == 0
    assert client.calls[0][0] == 207, "必须从继承来的位点继续拉"
    # 全程只发带 kind 的请求
    assert [c[3] for c in client.calls] == ["todo"], client.calls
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


# ------------------------------------------------------------ B6 手动拉取 ----

def _coordinator(tmp_path, databases=None):
    cfg = _cfg(tmp_path, databases or {"schedule": DB_PLAN})
    paths = dict(_paths(cfg))
    paths["control_file"] = str(tmp_path / "pull-request.json")
    return sub.SseCoordinator(cfg, paths, client=None, store=None, token="t"), paths


def test_manual_pull_control_marks_all_dirty_once(tmp_path):
    """控制文件出现新 nonce → 标记全部订阅 dirty；同一 nonce 不重复触发（幂等）。"""
    coord, paths = _coordinator(tmp_path, {"schedule": DB_PLAN, "shopping": DB_SHOPPING})
    control = Path(paths["control_file"])
    coord._check_manual_pull()
    assert coord.take_dirty() == set(), "无控制文件不得触发"
    control.write_text(json.dumps({"ts": "2026-12-19T09:00:00", "nonce": "n1"}),
                       encoding="utf-8")
    coord._check_manual_pull()
    assert coord.take_dirty() == {"schedule", "shopping"}
    coord._check_manual_pull()
    assert coord.take_dirty() == set(), "同一 nonce 不得重复触发"


def test_manual_pull_bad_control_is_ignored(tmp_path):
    coord, paths = _coordinator(tmp_path)
    Path(paths["control_file"]).write_text("not-json", encoding="utf-8")
    coord._check_manual_pull()
    assert coord.take_dirty() == set()


def test_manual_pull_audits_request(tmp_path):
    coord, paths = _coordinator(tmp_path)
    control = Path(paths["control_file"])
    control.write_text(json.dumps({"ts": "2026-12-19T09:00:00", "nonce": "abc"}),
                       encoding="utf-8")
    coord._check_manual_pull()
    audits = [json.loads(x) for x in Path(paths["audit_log"]).read_text(encoding="utf-8").splitlines()]
    assert any(a["action"] == "manual_pull_requested" and a["detail"]["nonce"] == "abc"
               for a in audits)
