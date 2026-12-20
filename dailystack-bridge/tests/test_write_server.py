# -*- coding: utf-8 -*-
"""写回服务离线用例：假 client，不联网、不碰真实令牌。"""
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import write_server as ws  # noqa: E402

DB_PLAN = "kfcOwpte1qIqLkJaUI4Tnf"
RID = "a" * 32
TOKEN = "test-write-token"


def _ch(seq, rid, data=None, rev=None, deleted=False):
    ch = {
        "seq": seq, "recordId": rid, "databaseId": DB_PLAN,
        "rev": rev if rev is not None else seq,
        "deviceId": "phone-1", "updatedAt": "2026-12-20T09:00:00+08:00",
    }
    if deleted:
        ch["deleted"] = True
        ch["op"] = "delete"
    else:
        ch["data"] = data or {}
        ch["op"] = "upsert"
    return ch


class FakeDsClient:
    """假 DS client：按 seq 分页回放 changes，记录 update 调用。"""

    def __init__(self, changes=None, update_result=(200, {"ok": True, "rev": 2, "seq": 9}),
                 pull_error=None):
        self.all_changes = sorted(changes or [], key=lambda c: c.get("seq", 0))
        self.update_result = update_result
        self.pull_error = pull_error
        self.pull_calls = []
        self.update_calls = []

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


def _service(tmp_path, client, token=TOKEN, source="10.0.0.5"):
    cfg = {"base_url": "http://example.invalid:10052", "write_device_id": "his-todo-writeback"}
    paths = {
        "audit_log": str(tmp_path / "write-audit.log"),
        "control_file": str(tmp_path / "run" / "pull-request.json"),
    }
    return ws.WriteService(cfg, paths, client, token, source_label=source)


def _audit(tmp_path):
    path = tmp_path / "write-audit.log"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _body(rid=RID):
    return json.dumps({"id": rid}).encode("utf-8")


def _auth(token=TOKEN):
    return "Bearer " + token


# ------------------------------------------------------------------ 鉴权三态 ---
def test_503_when_token_not_configured(tmp_path):
    client = FakeDsClient([_ch(1, RID, {"状态": "待完成", "种类": "待办"})])
    svc = _service(tmp_path, client, token=None)
    status, obj = svc.handle_done(_body(), _auth(), "10.0.0.5")
    assert status == 503 and obj["error"]
    assert client.update_calls == []
    rows = _audit(tmp_path)
    assert rows[-1]["action"] == "todo_done"
    assert rows[-1]["result"] == "fail" and rows[-1]["detail"]["outcome"] == "no_token"


def test_401_when_token_missing_or_wrong(tmp_path):
    client = FakeDsClient([_ch(1, RID, {"状态": "待完成", "种类": "待办"})])
    svc = _service(tmp_path, client)
    for auth in ("", "Bearer wrong", "Basic " + TOKEN):
        status, obj = svc.handle_done(_body(), auth, "10.0.0.5")
        assert status == 401 and obj["error"] == "unauthorized"
    assert client.update_calls == []
    assert all(r["result"] == "fail" for r in _audit(tmp_path))


def test_200_with_correct_token_and_safe_write_args(tmp_path):
    client = FakeDsClient([_ch(5, RID, {"状态": "待完成", "种类": "待办"}, rev=7)])
    svc = _service(tmp_path, client)
    status, obj = svc.handle_done(_body(), _auth(), "10.0.0.5")
    assert status == 200 and obj["ok"] is True and obj["id"] == RID
    assert obj["rev"] == 2 and obj["seq"] == 9
    assert client.update_calls == [(
        DB_PLAN, RID, {"状态": "已完成"}, "his-todo-writeback", 7,
    )]
    assert client.pull_calls[0][3] == "todo"  # 只按 todo 拉，不取记录类
    row = _audit(tmp_path)[-1]
    assert row["result"] == "ok" and row["detail"]["id"] == RID
    assert row["source"] == "10.0.0.5" and row["detail"]["base_rev"] == 7


# ------------------------------------------------------------------ id 校验 ---
@pytest.mark.parametrize("bad_id", [
    "", "abc", "z" * 32, "a" * 31, "a" * 33, "a" * 32 + "';DROP TABLE--",
    "<script>", None, 12345,
])
def test_400_invalid_id(tmp_path, bad_id):
    client = FakeDsClient([_ch(1, RID, {"状态": "待完成", "种类": "待办"})])
    svc = _service(tmp_path, client)
    status, obj = svc.handle_done(_body(bad_id), _auth(), "10.0.0.5")
    assert status == 400 and obj["error"] == "invalid id"
    assert client.update_calls == [] and client.pull_calls == []
    assert _audit(tmp_path)[-1]["detail"]["outcome"] == "invalid_id"


# ------------------------------------------------------------------ 404 / 409 ---
def test_404_when_record_absent(tmp_path):
    client = FakeDsClient([])
    svc = _service(tmp_path, client)
    status, obj = svc.handle_done(_body(), _auth(), "10.0.0.5")
    assert status == 404 and client.update_calls == []
    assert _audit(tmp_path)[-1]["detail"]["outcome"] == "not_found"


def test_404_when_record_is_note(tmp_path):
    client = FakeDsClient([_ch(1, RID, {"状态": "已完成", "种类": "记录"})])
    svc = _service(tmp_path, client)
    status, obj = svc.handle_done(_body(), _auth(), "10.0.0.5")
    assert status == 404 and client.update_calls == []
    assert _audit(tmp_path)[-1]["detail"]["outcome"] == "not_todo"


def test_404_when_deleted(tmp_path):
    client = FakeDsClient([_ch(1, RID, deleted=True)])
    svc = _service(tmp_path, client)
    status, obj = svc.handle_done(_body(), _auth(), "10.0.0.5")
    assert status == 404 and client.update_calls == []


def test_409_conflict_when_version_raced(tmp_path):
    client = FakeDsClient(
        [_ch(1, RID, {"状态": "待完成", "种类": "待办"}, rev=3)],
        update_result=(409, {"error": "conflict", "serverRev": 4}),
    )
    svc = _service(tmp_path, client)
    status, obj = svc.handle_done(_body(), _auth(), "10.0.0.5")
    assert status == 409 and obj["serverRev"] == 4
    assert not (tmp_path / "run" / "pull-request.json").exists()  # 冲突不触发 pull
    row = _audit(tmp_path)[-1]
    assert row["result"] == "fail" and row["detail"]["outcome"] == "conflict"


# ------------------------------------------------------------------ 幂等 / pull ---
def test_idempotent_when_already_done(tmp_path):
    client = FakeDsClient([_ch(1, RID, {"状态": "已完成", "种类": "待办"}, rev=6)])
    svc = _service(tmp_path, client)
    status, obj = svc.handle_done(_body(), _auth(), "10.0.0.5")
    assert status == 200 and obj["ok"] is True and obj["outcome"] == "already_done"
    assert obj["rev"] == 6 and obj["seq"] == 1
    assert client.update_calls == []  # 不重复写、不产生第二条变更
    assert not (tmp_path / "run" / "pull-request.json").exists()
    assert _audit(tmp_path)[-1]["detail"]["outcome"] == "already_done"


def test_success_triggers_local_pull_via_control_file(tmp_path):
    client = FakeDsClient([_ch(1, RID, {"状态": "待完成", "种类": "待办"})])
    svc = _service(tmp_path, client)
    status, _ = svc.handle_done(_body(), _auth(), "10.0.0.5")
    assert status == 200
    control = tmp_path / "run" / "pull-request.json"
    assert control.exists()
    payload = json.loads(control.read_text(encoding="utf-8"))
    assert payload.get("nonce") and payload.get("ts")
    assert _audit(tmp_path)[-1]["detail"]["pull_triggered"] is True


def test_lookup_error_is_fail_closed(tmp_path):
    client = FakeDsClient(pull_error=RuntimeError("ds down"))
    svc = _service(tmp_path, client)
    status, obj = svc.handle_done(_body(), _auth(), "10.0.0.5")
    assert status == 502 and client.update_calls == []
    assert _audit(tmp_path)[-1]["detail"]["outcome"] == "upstream_error"


# ------------------------------------------------------------------ HTTP 契约 ---
def test_http_endpoint_contract(tmp_path):
    client = FakeDsClient([_ch(1, RID, {"状态": "待完成", "种类": "待办"})])
    svc = _service(tmp_path, client)
    server = ws.http.server.ThreadingHTTPServer(("127.0.0.1", 0), ws._Handler)
    server.daemon_threads = True
    server.service = svc
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % server.server_address[1]

    def post(path, body, token):
        req = urllib.request.Request(base + path, data=body, method="POST", headers={
            "Content-Type": "application/json", "Authorization": token,
        })
        try:
            with urllib.request.urlopen(req, timeout=2) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    try:
        status, obj = post("/api/todo/done", _body(), _auth())
        assert status == 200 and obj["ok"] is True and obj["id"] == RID
        status, obj = post("/api/todo/done", _body(), "Bearer wrong")
        assert status == 401
        status, obj = post("/api/todo/done", json.dumps({"id": "bad"}).encode(), _auth())
        assert status == 400
        status, obj = post("/api/nope", _body(), _auth())
        assert status == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
