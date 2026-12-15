# -*- coding: utf-8 -*-
"""端到端：HIS 订阅器（sse.py + subscriber.py）对 DailyStack **隔离实例**。

起一个临时 DS 实例（独立 DB、独立端口、临时目录），用真实 SSE 长连接验证：

- 写入一条变更后，事件被**推送**进 events.jsonl
- 落盘 payload 完整（不是 DS 异常路径那种无 data 的骨架帧）
- 游标推进、审计里有 sse_connect

关键设计：``fallback_poll_s`` 设成 1 小时 —— 兜底轮询不可能在测试窗口内触发，
**落盘只可能来自 SSE 推送**，这就证明了走的是订阅而非轮询。

不碰任何生产库。需要 DailyStack 源码；找不到时整个模块 skip（不影响常规基线）。
"""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import subscriber as sub  # noqa: E402

PLAN = "kfcOwpte1qIqLkJaUI4Tnf"
PASSWORD = "his-e2e-pass-123"


def _find_server_py():
    for cand in (os.environ.get("DS_SERVER_DIR"),
                 "/home/kali/workspace/DailyStack/server",
                 "/home/kali/t2/workspace/DailyStack/server"):
        if cand and os.path.exists(os.path.join(cand, "server.py")):
            return os.path.join(cand, "server.py")
    return None


SERVER_PY = _find_server_py()
pytestmark = pytest.mark.skipif(SERVER_PY is None,
                                reason="找不到 DailyStack server.py（设 DS_SERVER_DIR 指向它）")


def _free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class Http:
    def __init__(self, port):
        self.port = port

    def req(self, method, path, body=None, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        conn.request(method, path, json.dumps(body) if body is not None else None, headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        try:
            return resp.status, json.loads(data)
        except ValueError:
            return resp.status, data.decode("utf-8", "replace")

    def push(self, token, db, rid, data):
        return self.req("POST", "/api/sync/push", {"changes": [{
            "databaseId": db, "recordId": rid, "op": "upsert", "rev": 1, "data": data,
        }]}, token)


def _wait_health(port, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            status, body = Http(port).req("GET", "/api/health")
            if status == 200:
                return body
        except Exception:
            pass
        time.sleep(0.2)
    raise AssertionError("隔离 DS 实例未就绪")


@pytest.fixture()
def isolated_ds():
    """起一个隔离的 DS 实例，产出 (port, token)。"""
    port = _free_port()
    workdir = tempfile.mkdtemp(prefix="ds-his-e2e-")
    log = open(os.path.join(workdir, "server.log"), "w")
    proc = subprocess.Popen(
        [sys.executable, SERVER_PY, "--port", str(port), "--host", "127.0.0.1",
         "--dir", workdir, "--backup-every", "0"],
        stdout=log, stderr=subprocess.STDOUT)
    try:
        _wait_health(port)
        http = Http(port)
        http.req("POST", "/api/setup", {"password": PASSWORD})
        status, body = http.req("POST", "/api/auth/token/legacy",
                                {"password": PASSWORD, "deviceName": "his-e2e"})
        assert status == 200, body
        yield port, body["token"]
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        shutil.rmtree(workdir, ignore_errors=True)


def test_sse_push_delivers_event_without_poll_fallback(isolated_ds, tmp_path):
    port, token = isolated_ds
    http = Http(port)

    cfg = {
        "base_url": "http://127.0.0.1:%d" % port,
        "token_env": "TEST_HIS_DS_TOKEN",
        "databases": {"schedule": PLAN},
        "event_log": str(tmp_path / "events.jsonl"),
        "audit_log": str(tmp_path / "audit.log"),
        "state_file": str(tmp_path / "cursor.json"),
        "max_events_per_poll": 200,
        "max_batches_per_poll": 10,
        "reconnect_min_s": 0.2,
        "reconnect_max_s": 1.0,
        "batch_delay_s": 0.2,
        # 兜底轮询设成 1 小时：落盘只可能来自 SSE 推送
        "fallback_poll_s": 3600,
        "connect_timeout_s": 5.0,
    }
    paths = {k: cfg[k] for k in ("state_file", "event_log", "audit_log")}
    store = sub.CursorStore(paths["state_file"])
    store.load()
    client = sub.DsClient(cfg["base_url"], token, timeout=5.0)
    coord = sub.SseCoordinator(cfg, paths, client, store, token)

    thread = threading.Thread(target=coord.run, daemon=True)
    thread.start()
    try:
        # 等 SSE 连上（审计里出现 sse_connect）
        deadline = time.time() + 10
        while time.time() < deadline:
            if os.path.exists(paths["audit_log"]):
                text = Path(paths["audit_log"]).read_text(encoding="utf-8")
                if "sse_connect" in text:
                    break
            time.sleep(0.1)
        else:
            raise AssertionError("SSE 未在 10s 内连上")

        pushed_at = time.time()
        status, body = http.push(token, PLAN, "his-e2e-1", {
            "日期": "2026-12-14", "内容": "E2E推送验证", "类型": "生活", "状态": "待完成",
        })
        assert status == 200, body

        # 等事件落盘 + poll 审计。
        # 注意 poll_once 的顺序是「先写事件 → 提交游标 → 再写审计」，
        # 只等事件文件会有竞态（审计还没落盘就读）。
        event_path = Path(paths["event_log"])
        audit_path = Path(paths["audit_log"])
        deadline = time.time() + 15
        lines = []
        audits = []
        while time.time() < deadline:
            if event_path.exists():
                lines = [x for x in event_path.read_text(encoding="utf-8").splitlines() if x]
            if audit_path.exists():
                audits = [json.loads(x) for x in
                          audit_path.read_text(encoding="utf-8").splitlines() if x]
                if any(a["action"] == "poll" for a in audits):
                    break
            time.sleep(0.05)
        assert lines, "SSE 推送后 15s 内没有事件落盘"
        assert any(a["action"] == "poll" for a in audits), "没有 poll 审计"

        latency = time.time() - pushed_at
        print("\n[E2E] push → 落盘延迟 %.3fs（兜底轮询 3600s，故只可能来自 SSE 推送）" % latency)
        assert latency < 10, "落盘延迟 %.1fs，太慢（兜底轮询是 3600s，说明走的是推送）" % latency

        event = json.loads(lines[0])
        assert event["kind"] == "schedule"
        assert event["payload"]["title"] == "E2E推送验证", json.dumps(event, ensure_ascii=False)
        assert event["payload"]["date"] == "2026-12-14"
        assert event["payload"]["done"] is False
        assert event["payload"]["item_kind"] == "todo"

        # 游标推进
        deadline = time.time() + 5
        while time.time() < deadline and store.get(PLAN) == 0:
            time.sleep(0.1)
        assert store.get(PLAN) > 0, "游标未推进"

        assert any(a["action"] == "sse_connect" for a in audits)
        # 关键：SSE 连接全程没断过，事件才可能是「推送」来的，
        # 否则「异常 → 追平」也能落盘，测不出推送。
        assert not [a for a in audits if a["action"] == "sse_error"], \
            "SSE 连接异常，事件是追平落盘的，不算推送"
    finally:
        coord.stop()
        thread.join(timeout=10)


# ------------------------------------------------------------ kind 订阅 ----
def _poll_cfg(port, tmp_path, sub_value):
    return {
        "base_url": "http://127.0.0.1:%d" % port,
        "token_env": "TEST_HIS_DS_TOKEN",
        "databases": {"schedule": sub_value},
        "event_log": str(tmp_path / "events.jsonl"),
        "audit_log": str(tmp_path / "audit.log"),
        "state_file": str(tmp_path / "cursor.json"),
        "max_events_per_poll": 200,
        "max_batches_per_poll": 10,
    }


def _issue_scoped_token(http, scope):
    status, body = http.req("POST", "/api/auth/token/legacy",
                            {"password": PASSWORD, "deviceName": "his-e2e-todo",
                             "scope": scope})
    assert status == 200, body
    return body["token"]


def test_kind_todo_subscription_lands_only_todo(isolated_ds, tmp_path):
    """真实 DS：订 kind=todo，记录类（种类=记录）不落盘。

    这里用**服务端也限制 todo** 的令牌（scope.kindLimits），验证服务端过滤 + 客户端兜底
    两条防线一起生效。
    """
    port, token = isolated_ds
    http = Http(port)
    assert http.push(token, PLAN, "note-1", {"内容": "记一笔", "种类": "记录"})[0] == 200
    assert http.push(token, PLAN, "todo-1", {"内容": "交材料", "种类": "待办",
                                              "日期": "2026-12-15"})[0] == 200

    scoped = _issue_scoped_token(http, {
        "read": [PLAN], "write": [], "backup": False, "devices": False,
        "kindLimits": {PLAN: {"read": ["todo"], "write": []}},
    })
    cfg = _poll_cfg(port, tmp_path, PLAN + "?kind=todo")
    paths = {k: cfg[k] for k in ("state_file", "event_log", "audit_log")}
    store = sub.CursorStore(paths["state_file"])
    store.load()
    client = sub.DsClient(cfg["base_url"], scoped, timeout=5.0)
    result = sub.poll_once(cfg, paths, client, store)

    assert result["events"] == 1, json.dumps(result, ensure_ascii=False)
    lines = [json.loads(x) for x in Path(paths["event_log"]).read_text(encoding="utf-8").splitlines()]
    ids = {line["record_id"] for line in lines}
    assert "todo-1" in ids
    assert "note-1" not in ids, "记录类不该进事件流"
    assert store.get(PLAN + "?kind=todo") > 0


def test_kind_todo_subscription_filters_client_side_when_scope_is_wide(isolated_ds, tmp_path):
    """服务端**不过滤**（全权限令牌）时，客户端本地过滤仍要挡住记录类。

    这是必要的兜底：DS 的 scope 若没配 kindLimits，服务端会丢弃显式的 kind 参数。
    """
    port, token = isolated_ds
    http = Http(port)
    assert http.push(token, PLAN, "note-2", {"内容": "记一笔", "种类": "记录"})[0] == 200
    assert http.push(token, PLAN, "todo-2", {"内容": "交材料", "种类": "待办",
                                              "日期": "2026-12-15"})[0] == 200

    cfg = _poll_cfg(port, tmp_path, PLAN + "?kind=todo")
    paths = {k: cfg[k] for k in ("state_file", "event_log", "audit_log")}
    store = sub.CursorStore(paths["state_file"])
    store.load()
    client = sub.DsClient(cfg["base_url"], token, timeout=5.0)
    result = sub.poll_once(cfg, paths, client, store)

    assert result["events"] == 1, json.dumps(result, ensure_ascii=False)
    lines = [json.loads(x) for x in Path(paths["event_log"]).read_text(encoding="utf-8").splitlines()]
    ids = {line["record_id"] for line in lines}
    assert "todo-2" in ids
    assert "note-2" not in ids
