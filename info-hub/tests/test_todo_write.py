# -*- coding: utf-8 -*-
"""IH 内化写执行器离线用例：假 DS client，不联网、不碰真实令牌。"""
import sys
from pathlib import Path

import pytest

HUB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HUB_DIR))
import todo_write as tw  # noqa: E402

DB = "kfcOwpte1qIqLkJaUI4Tnf"
RID = "a" * 32
TOKEN = "test-ds-write-token"


def _ch(seq, rid, data=None, rev=None, deleted=False):
    ch = {"seq": seq, "recordId": rid, "databaseId": DB,
          "rev": rev if rev is not None else seq, "deviceId": "phone-1"}
    if deleted:
        ch["deleted"] = True
        ch["op"] = "delete"
    else:
        ch["data"] = data or {"状态": "待完成", "种类": "待办"}
        ch["op"] = "upsert"
    return ch


class FakeClient:
    def __init__(self, changes=None, update_result=(200, {"ok": True, "rev": 2, "seq": 9}),
                 pull_error=None):
        self.all_changes = sorted(changes or [], key=lambda c: c.get("seq", 0))
        self.update_result = update_result
        self.pull_error = pull_error
        self.pull_calls, self.update_calls = [], []

    def pull(self, since, database_id, limit=200, kind=None):
        self.pull_calls.append((since, database_id, limit, kind))
        if self.pull_error:
            raise self.pull_error
        pending = [c for c in self.all_changes if c.get("seq", 0) > since]
        rows = pending[:limit]
        next_seq = rows[-1]["seq"] if rows else since
        return {"changes": rows, "nextSeq": next_seq, "hasMore": len(pending) > limit}

    def update(self, database_id, record_id, properties, device_id, base_rev):
        self.update_calls.append((database_id, record_id, properties, device_id, base_rev))
        if isinstance(self.update_result, Exception):
            raise self.update_result
        return self.update_result


def _executor(client, changes_token=TOKEN, control_calls=None, cfg=None):
    """装配执行器：token getter 固定返回 token，_client 注入 fake。"""
    ex = tw.TodoDoneExecutor(
        cfg or {"ds_base_url": "http://example.invalid:10052", "timeout_s": 3},
        lambda: changes_token,
        write_control_file=(lambda: control_calls.append(1))
        if control_calls is not None else None,
    )
    ex._client = lambda token: client
    return ex


# ---------------------------------------------------------------- fail-closed ---
def test_no_token_503():
    ex = _executor(FakeClient(), changes_token=None)
    status, obj = ex.execute(RID, "10.0.0.5")
    assert status == 503 and obj["outcome"] == "no_ds_token"


def test_invalid_id_400():
    ex = _executor(FakeClient([]))
    for bad in ("../etc/passwd", "xyz", "a" * 31 + "g", ""):
        status, obj = ex.execute(bad, "10.0.0.5")
        assert status == 400 and obj["outcome"] == "invalid_id"


# ---------------------------------------------------------------- 幂等/分支 ---
def test_already_done_idempotent_no_write():
    client = FakeClient([_ch(1, RID, {"状态": "已完成", "种类": "待办"})])
    ex = _executor(client)
    status, obj = ex.execute(RID, "10.0.0.5")
    assert status == 200 and obj["outcome"] == "already_done"
    assert client.update_calls == []


def test_not_found_404():
    ex = _executor(FakeClient([_ch(1, "b" * 32)]))
    status, obj = ex.execute(RID, "10.0.0.5")
    assert status == 404 and obj["outcome"] == "not_found"


def test_deleted_404():
    ex = _executor(FakeClient([_ch(1, RID, deleted=True)]))
    status, obj = ex.execute(RID, "10.0.0.5")
    assert status == 404 and obj["outcome"] == "not_found"


def test_record_kind_not_todo_404():
    ex = _executor(FakeClient([_ch(1, RID, {"状态": "待完成", "种类": "记录"})]))
    status, obj = ex.execute(RID, "10.0.0.5")
    assert status == 404 and obj["outcome"] == "not_todo"


# ---------------------------------------------------------------- 安全写回 ---
def test_written_with_base_rev_and_pull_trigger():
    client = FakeClient([_ch(1, RID, {"状态": "待完成", "种类": "待办"}, rev=7)])
    calls = []
    ex = _executor(client, control_calls=calls)
    status, obj = ex.execute(RID, "10.0.0.5")
    assert status == 200 and obj["outcome"] == "written"
    assert obj["pull_triggered"] is True
    assert len(calls) == 1
    # baseRev 必须取当前 rev，不盲写
    assert client.update_calls[0][4] == 7
    assert client.update_calls[0][2] == {"状态": "已完成"}
    assert client.update_calls[0][3] == "his-todo-writeback"


def test_conflict_409_no_pull():
    client = FakeClient([_ch(1, RID, {"状态": "待完成", "种类": "待办"}, rev=7)],
                        update_result=(409, {"serverRev": 9}))
    calls = []
    ex = _executor(client, control_calls=calls)
    status, obj = ex.execute(RID, "10.0.0.5")
    assert status == 409 and obj["outcome"] == "conflict"
    assert calls == []


def test_upstream_pull_error_502():
    client = FakeClient(pull_error=RuntimeError("boom"))
    ex = _executor(client)
    status, obj = ex.execute(RID, "10.0.0.5")
    assert status == 502 and obj["outcome"] == "upstream_error"


def test_pull_trigger_failure_does_not_fail_write():
    client = FakeClient([_ch(1, RID, {"状态": "待完成", "种类": "待办"}, rev=7)])

    def boom():
        raise OSError("disk full")

    ex = tw.TodoDoneExecutor(
        {"ds_base_url": "http://example.invalid:10052"}, lambda: TOKEN,
        write_control_file=boom)
    ex._client = lambda token: client
    status, obj = ex.execute(RID, "10.0.0.5")
    assert status == 200 and obj["outcome"] == "written"
    assert obj["pull_triggered"] is False


def test_env_token_getter_reads_each_call(monkeypatch):
    ex = tw.TodoDoneExecutor({}, tw._env_token_getter("HB_TEST_DS_TOKEN"))
    assert ex._token_getter() is None
    monkeypatch.setenv("HB_TEST_DS_TOKEN", "fresh")
    assert ex._token_getter() == "fresh"


def test_build_executor_uses_env_name():
    ex = tw.build_executor({"executor": "todo_done", "ds_token_env": "X_TOKEN",
                            "ds_base_url": "http://x.invalid"})
    # 未设 env → getter None（fail-closed）
    assert ex._token_getter() is None
