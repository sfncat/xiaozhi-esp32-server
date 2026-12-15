# -*- coding: utf-8 -*-
"""SSE 订阅模式离线用例：假流 + 假 client，不联网、不碰真实 token。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sse  # noqa: E402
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


# ------------------------------------------------------------ frame parsing ---
def test_change_frame_parsed_with_id_and_data():
    frame = sse.parse_frame([
        "id: 462\n",
        "event: change\n",
        'data: {"seq":462,"op":"upsert","recordId":"r1","data":{"内容":"交材料"}}\n',
    ])
    assert frame.name == "change"
    assert frame.id == "462"
    payload = sse.frame_payload(frame)
    assert payload["seq"] == 462
    assert payload["data"]["内容"] == "交材料"


def test_comment_and_retry_blocks_produce_no_frame():
    assert sse.parse_frame([": ping\n"]) is None
    assert sse.parse_frame(["retry: 3000\n"]) is None


def test_iter_frames_splits_on_blank_line():
    lines = [
        "retry: 3000\n", "\n",
        ": ping\n", "\n",
        "id: 7\n", "event: change\n", 'data: {"seq":7}\n', "\n",
        "event: gap\n", 'data: {"truncated":true,"pending":300}\n', "\n",
    ]
    frames = list(sse.iter_frames(lines))
    assert [f.name for f in frames] == ["change", "gap"]
    assert frames[1].id is None
    assert sse.frame_payload(frames[1])["pending"] == 300


def test_multiline_data_is_joined():
    frame = sse.parse_frame(["event: change\n", "data: {\n", 'data: "seq":3\n', "data: }\n"])
    assert sse.frame_payload(frame) == {"seq": 3}


def test_bytes_lines_are_decoded():
    """HTTPResponse 迭代出的是 bytes 行，解析器必须能吃。"""
    frame = sse.parse_frame([b"id: 9\n", b"event: change\n", b'data: {"seq":9}\n'])
    assert frame.name == "change" and frame.id == "9"
    frames = list(sse.iter_frames([b"event: change\n", b'data: {"seq":9}\n', b"\n"]))
    assert sse.frame_payload(frames[0]) == {"seq": 9}


def test_control_frames_parsed():
    gap = sse.parse_frame(["event: gap\n", 'data: {"since":10,"pending":300,"truncated":true}\n'])
    bye = sse.parse_frame(["event: bye\n", 'data: {"reason":"server rotate"}\n'])
    rev = sse.parse_frame(["event: revoked\n", 'data: {"reason":"device token revoked"}\n'])
    assert gap.name == "gap" and gap.id is None
    assert bye.name == "bye"
    assert rev.name == "revoked"


def test_stream_url_and_auth_header():
    stream = sse.SseStream("http://ds.invalid:10052/", "TOK", DB_PLAN, 42)
    assert stream.url() == ("http://ds.invalid:10052/api/sync/events"
                             "?databaseId=%s&since=42" % DB_PLAN)
    req = stream.request()
    assert req.headers.get("Authorization") == "Bearer TOK"
    assert req.headers.get("Accept") == "text/event-stream"


def test_stream_url_carries_kind():
    """DB_PLAN 只订待办 → SSE 连接 URL 带 kind=todo（DS 1.9.6+）。"""
    stream = sse.SseStream("http://ds.invalid:10052/", "TOK", DB_PLAN, 42, kind="todo")
    assert stream.url() == ("http://ds.invalid:10052/api/sync/events"
                             "?databaseId=%s&since=42&kind=todo" % DB_PLAN)
    plain = sse.SseStream("http://ds.invalid:10052/", "TOK", DB_SHOPPING, 7)
    assert "kind=" not in plain.url()


# ------------------------------------------------------------------ worker ---
class FakeStream:
    def __init__(self, frames=(), on_end=None, error=None):
        self._frames = list(frames)
        self._on_end = on_end
        self._error = error

    def frames(self):
        # 用 try/finally：worker 因 break 提前退出时，生成器被回收也会走 finally，
        # 否则 on_end 不触发 → 测试死循环。
        try:
            for frame in self._frames:
                yield frame
            if self._error:
                raise self._error
        finally:
            if self._on_end:
                self._on_end()


class FakeClient:
    def __init__(self, table=None):
        self.table = table or {}
        self.calls = []

    def pull(self, since, database_id, limit=200, kind=None):
        self.calls.append((since, database_id, kind))
        value = self.table.get((database_id, since, kind))
        if value is None:
            value = self.table.get((database_id, since))
        if value is None:
            return {"changes": [], "nextSeq": since, "hasMore": False}
        if isinstance(value, Exception):
            raise value
        return value


def _coord(tmp_path, client, factory, databases=None):
    cfg = {
        "base_url": "http://example.invalid:10052",
        "token_env": "TEST_HIS_DS_TOKEN",
        "databases": databases or {"schedule": DB_PLAN},
        "event_log": str(tmp_path / "events.jsonl"),
        "audit_log": str(tmp_path / "audit.log"),
        "state_file": str(tmp_path / "cursor.json"),
        "max_events_per_poll": 200,
        "max_batches_per_poll": 10,
        "reconnect_min_s": 0.01,
        "reconnect_max_s": 0.02,
        "batch_delay_s": 0.01,
        "fallback_poll_s": 3600,
    }
    paths = {k: cfg[k] for k in ("state_file", "event_log", "audit_log")}
    store = sub.CursorStore(paths["state_file"])
    store.load()
    coord = sub.SseCoordinator(cfg, paths, client, store, "tok", stream_factory=factory)
    return cfg, paths, store, coord


def _audits(paths):
    text = Path(paths["audit_log"]).read_text(encoding="utf-8").strip()
    return [json.loads(line) for line in text.splitlines() if line]


def test_change_frame_only_marks_dirty_and_pull_writes_the_event(tmp_path):
    """骨架 change 帧（无 data）不得直接落盘；落盘内容必须来自 pull。"""
    skeleton = sse.SseFrame("change", '{"seq":11,"op":"upsert","recordId":"r1"}', "11", None)
    client = FakeClient({
        (DB_PLAN, 0): {"changes": [_change(11, DB_PLAN, {"内容": "交材料", "日期": "2026-12-14"})],
                       "nextSeq": 11, "hasMore": False},
    })
    holder = {}

    def factory(base_url, token, db_id, since, timeout, kind=None):
        holder["since"] = since
        return FakeStream([skeleton], on_end=lambda: holder["coord"].stop())

    cfg, paths, store, coord = _coord(tmp_path, client, factory)
    holder["coord"] = coord
    coord._worker("schedule", DB_PLAN, DB_PLAN, None)

    assert coord.take_dirty() == {"schedule"}          # 帧只当闹钟
    assert client.calls, "重连前必须先 pull 追平"        # 追平发生
    lines = Path(paths["event_log"]).read_text(encoding="utf-8").splitlines()
    payload = json.loads(lines[0])["payload"]
    assert payload["title"] == "交材料"                 # 落盘内容来自 pull
    assert store.get(DB_PLAN) == 11


def test_gap_frame_audits_and_reconnects(tmp_path):
    gap = sse.SseFrame("gap", '{"since":0,"pending":300,"truncated":true}', None, None)
    bye = sse.SseFrame("bye", '{"reason":"server rotate"}', None, None)
    holder = {}
    streams = []

    def factory(base_url, token, db_id, since, timeout, kind=None):
        streams.append(since)
        if len(streams) == 1:
            return FakeStream([gap])
        holder["coord"].stop()          # 第二轮开始即收工，避免死循环
        return FakeStream([bye])

    cfg, paths, store, coord = _coord(tmp_path, FakeClient(), factory)
    holder["coord"] = coord
    coord._worker("schedule", DB_PLAN, DB_PLAN, None)

    audits = _audits(paths)
    gap_audit = [a for a in audits if a["action"] == "sse_gap"]
    assert gap_audit and gap_audit[0]["detail"]["pending"] == 300
    assert gap_audit[0]["detail"]["truncated"] is True
    assert len(streams) == 2, "gap 后必须重连"


def test_revoked_frame_stops_worker_and_audits_failure(tmp_path):
    rev = sse.SseFrame("revoked", '{"reason":"device token revoked"}', None, None)
    holder = {}

    def factory(base_url, token, db_id, since, timeout, kind=None):
        return FakeStream([rev], on_end=lambda: holder["coord"].stop())

    cfg, paths, store, coord = _coord(tmp_path, FakeClient(), factory)
    holder["coord"] = coord
    coord._worker("schedule", DB_PLAN, DB_PLAN, None)

    audits = _audits(paths)
    revoked = [a for a in audits if a["action"] == "sse_revoked"]
    assert revoked and revoked[0]["result"] == "fail"
    assert len([a for a in audits if a["action"] == "sse_connect"]) == 1, "吊销后不得再重连"


def test_stream_error_backs_off_then_reconnects(tmp_path):
    holder = {}
    calls = []

    def factory(base_url, token, db_id, since, timeout, kind=None):
        calls.append(since)
        if len(calls) == 1:
            return FakeStream([], error=RuntimeError("boom"))
        return FakeStream([], on_end=lambda: holder["coord"].stop())

    cfg, paths, store, coord = _coord(tmp_path, FakeClient(), factory)
    holder["coord"] = coord
    coord._worker("schedule", DB_PLAN, DB_PLAN, None)

    audits = _audits(paths)
    errors = [a for a in audits if a["action"] == "sse_error"]
    assert errors and errors[0]["result"] == "fail" and "boom" in errors[0]["detail"]["error"]
    assert len(calls) == 2, "异常后必须退避重连"


def test_poll_only_touches_marked_kind(tmp_path):
    client = FakeClient({
        (DB_PLAN, 0): {"changes": [_change(11, DB_PLAN, {"内容": "A"})],
                       "nextSeq": 11, "hasMore": False},
        (DB_SHOPPING, 0): {"changes": [_change(21, DB_SHOPPING, {"物品名称": "B"})],
                           "nextSeq": 21, "hasMore": False},
    })
    cfg, paths, store, coord = _coord(
        tmp_path, client, lambda *a: FakeStream(),
        databases={"schedule": DB_PLAN, "shopping": DB_SHOPPING})
    coord.mark_dirty("schedule")
    kinds = coord.take_dirty()
    assert kinds == {"schedule"}
    result = coord.poll(kinds=kinds)
    assert set(result["cursors"]) == {"schedule"}
    assert [db for _, db, _kind in client.calls] == [DB_PLAN]


def test_worker_passes_kind_to_stream(tmp_path):
    """kind 订阅要一路带到 SSE 连接 URL（DB_PLAN 只订 todo）。"""
    holder = {}

    def factory(base_url, token, db_id, since, timeout, kind=None):
        holder["kind"] = kind
        return FakeStream([], on_end=lambda: holder["coord"].stop())

    cfg, paths, store, coord = _coord(tmp_path, FakeClient(), factory)
    holder["coord"] = coord
    coord._worker("schedule", DB_PLAN + "?kind=todo", DB_PLAN, "todo")
    assert holder["kind"] == "todo"


def test_take_dirty_is_exclusive():
    """dirty 集合取出后应清空，避免同一批变更被落盘两次。"""
    cfg, paths, store, coord = _coord(
        __import__("pathlib").Path("/tmp"), FakeClient(), lambda *a: FakeStream())
    coord.mark_dirty("schedule")
    assert coord.take_dirty() == {"schedule"}
    assert coord.take_dirty() == set()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
