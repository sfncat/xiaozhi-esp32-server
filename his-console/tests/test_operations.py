"""B2 操作审计：意图 / 结果成对落盘、操作 ID 关联、unknown 告警、不自动重放。"""
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import adapters
import kinds
import operations
import schema
from kinds.base import Kind
from kinds.registry import register


@register
class DummyWrite(Kind):
    """测试用写 kind：behavior = ok / fail / raise。"""
    name = "dummy_write_test"
    label = "测试写动作"
    params = {"target": "str"}
    actions = {"write": {"label": "写", "readonly": False, "confirm": True}}

    def __init__(self):
        self.behavior = "ok"

    def build(self, res, ctx):
        return self.make(res, state="ok")

    def action(self, res, action_id, ctx):
        if action_id != "write":
            return {"ok": False, "error": "不支持"}
        if self.behavior == "raise":
            raise RuntimeError("boom-secret")
        if self.behavior == "fail":
            return {"ok": False, "error": "nope"}
        return {"ok": True}


def _cfg(resource, console=None):
    merged = {"title": "T", "allow_actions": ["probe", "preview", "dry-run", "write"],
              "allow_write": False}
    merged.update(console or {})
    return {"console": merged,
            "groups": [{"id": "g1", "name": "G1"}],
            "resources": [resource]}


def _read(path):
    return [json.loads(line) for line in
            Path(path).read_text(encoding="utf-8").splitlines()]


class OperationStoreTests(unittest.TestCase):
    def test_intent_then_result_linked_by_op_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = operations.OperationStore(Path(tmp) / "state",
                                              {"console": {"operations_max_records": 100}})
            op_id = store.begin("admin", "ds-subscriber", "sync", {"source": "netwatch"})
            self.assertTrue(op_id)
            store.finish(op_id, "success", "synced", ok=True)
            records = _read(Path(tmp) / "state" / "operations.jsonl")
        self.assertEqual([r["phase"] for r in records], ["accepted", "result"])
        self.assertEqual({r["op_id"] for r in records}, {op_id})
        self.assertEqual(records[0]["actor"], "admin")
        self.assertEqual(records[0]["node"], socket.gethostname())
        self.assertEqual(records[1]["status"], "success")

    def test_begin_returns_none_when_unwritable(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 用文件占住 state 目录的位置 → 写不进
            blocker = Path(tmp) / "state"
            blocker.write_text("not a dir", encoding="utf-8")
            store = operations.OperationStore(blocker, {"console": {}})
            self.assertIsNone(store.begin("admin", "r", "a"))

    def test_unknown_goes_to_alert_and_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            store = operations.OperationStore(state, {"console": {}})
            op_id = store.begin("admin", "r", "a")
            store.finish(op_id, "unknown", "失联", ok=False)
            alert = _read(state / "operations-alert.log")
            self.assertEqual(alert[0]["op_id"], op_id)
            pending = store.pending()
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["op_id"], op_id)

    def test_accepted_without_result_is_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = operations.OperationStore(Path(tmp) / "state", {"console": {}})
            store.begin("admin", "r", "a")
            self.assertEqual(len(store.pending()), 1)
            self.assertEqual(store.recent(10)[0]["phase"], "accepted")

    def test_params_are_redacted(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = operations.OperationStore(
                Path(tmp) / "state",
                {"console": {"secret_envs": ["HIS_TEST_SECRET"]}})
            with mock.patch.dict("os.environ", {"HIS_TEST_SECRET": "super-secret-value"}):
                op_id = store.begin("admin", "r", "a", {"token": "super-secret-value"})
            records = _read(Path(tmp) / "state" / "operations.jsonl")
        self.assertNotIn("super-secret-value", json.dumps(records, ensure_ascii=False))

    def test_prune_keeps_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            store = operations.OperationStore(state, {"console": {"operations_max_records": 3}})
            for _ in range(5):
                store.begin("admin", "r", "a")
            records = _read(state / "operations.jsonl")
        self.assertEqual(len(records), 3)


class ServerOperationTests(unittest.TestCase):
    def _server(self, tmp, cfg):
        import console_server
        cfg_path = Path(tmp) / "config.json"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        server = console_server.ConsoleServer(
            ("127.0.0.1", 0), console_server.ConsoleHandler, cfg, config_path=str(cfg_path))
        self.addCleanup(server.server_close)
        return server

    def test_readonly_action_writes_no_operation_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg({"id": "s", "name": "S", "group": "g1", "kind": "script_dryrun",
                        "spec": {"argv": ["true"]}, "actions": ["dry-run"]})
            server = self._server(tmp, cfg)
            with mock.patch.object(adapters, "run_command",
                                   return_value={"ok": True, "rc": 0, "stdout": "", "stderr": ""}):
                result = server.run_action("s", "dry-run")
            self.assertTrue(result["ok"])
            self.assertNotIn("op_id", result)
            self.assertFalse((Path(tmp) / "state" / "operations.jsonl").exists())

    def test_write_action_success_records_intent_and_result(self):
        kinds.get("dummy_write_test").behavior = "ok"
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg({"id": "w", "name": "W", "group": "g1", "kind": "dummy_write_test",
                        "spec": {"target": "x"}, "actions": ["write"]},
                       {"allow_write": True})
            server = self._server(tmp, cfg)
            result = server.run_action("w", "write")
            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "success")
            records = _read(Path(tmp) / "state" / "operations.jsonl")
            self.assertEqual([r["phase"] for r in records], ["accepted", "result"])
            self.assertEqual(records[1]["status"], "success")
            self.assertEqual(result["op_id"], records[0]["op_id"])

    def test_write_action_failure_is_failed_not_replayed(self):
        kinds.get("dummy_write_test").behavior = "fail"
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg({"id": "w", "name": "W", "group": "g1", "kind": "dummy_write_test",
                        "spec": {"target": "x"}, "actions": ["write"]},
                       {"allow_write": True})
            server = self._server(tmp, cfg)
            result = server.run_action("w", "write")
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "failed")
            # 只执行一次：一条意图 + 一条结果，没有重放。
            records = _read(Path(tmp) / "state" / "operations.jsonl")
            self.assertEqual(len(records), 2)

    def test_write_action_exception_is_unknown_and_alerted(self):
        kinds.get("dummy_write_test").behavior = "raise"
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg({"id": "w", "name": "W", "group": "g1", "kind": "dummy_write_test",
                        "spec": {"target": "x"}, "actions": ["write"]},
                       {"allow_write": True})
            server = self._server(tmp, cfg)
            result = server.run_action("w", "write")
            self.assertEqual(result["status"], "unknown")
            self.assertIn("op_id", result)
            records = _read(Path(tmp) / "state" / "operations.jsonl")
            self.assertEqual(records[-1]["status"], "unknown")
            alert = _read(Path(tmp) / "state" / "operations-alert.log")
            self.assertEqual(alert[0]["op_id"], result["op_id"])
            # 不自动重放：只有 accepted + result 各一条。
            self.assertEqual(len(records), 2)

    def test_write_action_blocked_when_audit_unwritable(self):
        kinds.get("dummy_write_test").behavior = "ok"
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg({"id": "w", "name": "W", "group": "g1", "kind": "dummy_write_test",
                        "spec": {"target": "x"}, "actions": ["write"]},
                       {"allow_write": True})
            # 占住 state 目录 → 审计写不进
            (Path(tmp) / "state").write_text("not a dir", encoding="utf-8")
            server = self._server(tmp, cfg)
            result = server.run_action("w", "write")
            self.assertFalse(result["ok"])
            self.assertIn("审计", result["error"])

    def test_operations_endpoint(self):
        import console_server
        import threading
        kinds.get("dummy_write_test").behavior = "ok"
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg({"id": "w", "name": "W", "group": "g1", "kind": "dummy_write_test",
                        "spec": {"target": "x"}, "actions": ["write"]},
                       {"allow_write": True})
            server, thread = _start(tmp, cfg)
            env = {auth_env(): _hash("right-pass-1"), _secret_env(): "unit-secret"}
            with mock.patch.dict("os.environ", env):
                try:
                    port = server.server_address[1]
                    status, _, cookie = _http(port, "POST", "/api/login", {"password": "right-pass-1"})
                    self.assertEqual(status, 200)
                    status, body, _ = _http(port, "GET", "/api/operations?limit=10",
                                            cookie=cookie.split(";", 1)[0])
                    self.assertEqual(status, 200)
                    self.assertEqual(body["operations"], [])
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)


class ConfirmationStoreTests(unittest.TestCase):
    def test_issue_consume_and_replay(self):
        store = operations.ConfirmationStore(ttl_s=60)
        token = store.issue("sess-1", "r1", "write", "摘要")
        self.assertEqual(store.peek_summary(token), "摘要")
        reused, error = store.consume(token, "sess-1", "r1", "write")
        self.assertIsNone(reused)
        self.assertIsNone(error)
        # 第二次用同一 token：已消费且无结果 → 拒绝，不重复执行。
        reused, error = store.consume(token, "sess-1", "r1", "write")
        self.assertIsNone(reused)
        self.assertIn("已使用", error)

    def test_replay_reuses_result(self):
        store = operations.ConfirmationStore(ttl_s=60)
        token = store.issue("sess-1", "r1", "write", "摘要")
        store.consume(token, "sess-1", "r1", "write")
        store.store_result(token, {"ok": True, "status": "success", "op_id": "abc"})
        reused, error = store.consume(token, "sess-1", "r1", "write")
        self.assertIsNone(error)
        self.assertEqual(reused["op_id"], "abc")

    def test_wrong_session_or_action_rejected(self):
        store = operations.ConfirmationStore(ttl_s=60)
        token = store.issue("sess-1", "r1", "write", "摘要")
        self.assertIn("会话", store.consume(token, "sess-2", "r1", "write")[1])
        self.assertIn("操作不符", store.consume(token, "sess-1", "r1", "other")[1])

    def test_expired_rejected(self):
        store = operations.ConfirmationStore(ttl_s=0)
        token = store.issue("sess-1", "r1", "write", "摘要")
        self.assertIn("过期", store.consume(token, "sess-1", "r1", "write")[1])


class ConfirmationEndpointTests(unittest.TestCase):
    def _login(self, tmp):
        import auth
        cfg = _cfg({"id": "w", "name": "W", "group": "g1", "kind": "dummy_write_test",
                    "spec": {"target": "x"}, "actions": ["write"]},
                   {"allow_write": True})
        server, thread = _start(tmp, cfg)
        env = {auth.PASSWORD_ENV: auth.hash_password("right-pass-1", iterations=1000),
               auth.SECRET_ENV: "unit-secret"}
        return server, thread, server.server_address[1], env

    def test_prepare_then_confirm_and_replay(self):
        kinds.get("dummy_write_test").behavior = "ok"
        with tempfile.TemporaryDirectory() as tmp:
            server, thread, port, env = self._login(tmp)
            with mock.patch.dict("os.environ", env):
                try:
                    status, _, cookie = _http(port, "POST", "/api/login",
                                              {"password": "right-pass-1"})
                    self.assertEqual(status, 200)
                    cookie = cookie.split(";", 1)[0]
                    status, body, _ = _http(port, "POST", "/api/action/w/write",
                                            {"prepare": True}, cookie)
                    self.assertEqual(status, 200)
                    self.assertTrue(body["ok"])
                    token = body["confirm_token"]
                    self.assertIn("W", body["summary"])
                    # 未带 token → 要求确认
                    status, body, _ = _http(port, "POST", "/api/action/w/write", {}, cookie)
                    self.assertFalse(body["ok"])
                    self.assertTrue(body["require_confirm"])
                    # 带 token 执行
                    status, body, _ = _http(port, "POST", "/api/action/w/write",
                                            {"confirm_token": token}, cookie)
                    self.assertTrue(body["ok"])
                    self.assertEqual(body["status"], "success")
                    op_id = body["op_id"]
                    # 重复提交同一 token → 复用结果，不重复执行
                    status, body, _ = _http(port, "POST", "/api/action/w/write",
                                            {"confirm_token": token}, cookie)
                    self.assertEqual(body["op_id"], op_id)
                    records = _read(Path(tmp) / "state" / "operations.jsonl")
                    self.assertEqual(len(records), 2, "重复提交不得产生第二次执行")
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)

    def test_readonly_action_needs_no_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg({"id": "s", "name": "S", "group": "g1", "kind": "script_dryrun",
                        "spec": {"argv": ["true"]}, "actions": ["dry-run"]})
            server, thread = _start(tmp, cfg)
            import auth
            env = {auth.PASSWORD_ENV: auth.hash_password("right-pass-1", iterations=1000),
                   auth.SECRET_ENV: "unit-secret"}
            with mock.patch.dict("os.environ", env):
                try:
                    port = server.server_address[1]
                    _, _, cookie = _http(port, "POST", "/api/login", {"password": "right-pass-1"})
                    cookie = cookie.split(";", 1)[0]
                    status, body, _ = _http(port, "POST", "/api/action/s/dry-run",
                                            {"prepare": True}, cookie)
                    self.assertFalse(body["ok"])
                    self.assertIn("不需要二次确认", body["error"])
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)


# —— 小工具（避免在测试顶部 import console_server 触发 kinds.load_all 顺序问题）——
def auth_env():
    import auth
    return auth.PASSWORD_ENV


def _secret_env():
    import auth
    return auth.SECRET_ENV


def _hash(password):
    import auth
    return auth.hash_password(password, iterations=1000)


def _start(tmp, cfg):
    import console_server
    import threading
    cfg_path = Path(tmp) / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    server = console_server.ConsoleServer(
        ("127.0.0.1", 0), console_server.ConsoleHandler, cfg, config_path=str(cfg_path))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _http(port, method, path, body=None, cookie=None):
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    try:
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        data = response.read().decode("utf-8")
        return response.status, (json.loads(data) if data else {}), response.getheader("Set-Cookie")
    finally:
        conn.close()


if __name__ == "__main__":
    unittest.main()
