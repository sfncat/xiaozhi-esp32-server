import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import adapters
import auth
import kinds
import schema


def write_cfg(tmp, payload):
    path = Path(tmp) / "config.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return str(path)


def base_cfg(resources, groups=None):
    return {
        "console": {"title": "T", "allow_actions": ["probe", "preview", "dry-run"], "allow_write": False},
        "groups": groups or [{"id": "g1", "name": "G1"}],
        "resources": resources,
    }


class AuthTests(unittest.TestCase):
    def test_password_roundtrip(self):
        encoded = auth.hash_password("correct horse", iterations=1000)
        self.assertTrue(auth.verify_password("correct horse", encoded))
        self.assertFalse(auth.verify_password("wrong", encoded))
        self.assertFalse(auth.verify_password("correct horse", "broken$hash"))

    def test_session_signature_and_expiry(self):
        secret = "unit-test-secret"
        token = auth.sign_session(secret, "admin", 2)
        self.assertEqual(auth.verify_session(secret, token), "admin")
        self.assertIsNone(auth.verify_session("other-secret", token))
        self.assertIsNone(auth.verify_session(secret, auth.sign_session(secret, "admin", -1)))


class PrimerTests(unittest.TestCase):
    def test_extract_plugin_functions_from_ast(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "demo.py").write_text(
                "from plugins_func.register import register_function\n"
                "@register_function('get_a')\ndef a():\n    pass\n"
                "@register_function(name='get_b')\ndef b():\n    pass\n"
                "@other\ndef c():\n    pass\n",
                encoding="utf-8",
            )
            self.assertEqual(adapters.extract_plugin_functions(tmp), ["get_a", "get_b"])

    def test_redact_hides_known_credential_and_bearer(self):
        with mock.patch.dict(os.environ, {"HIS_DAILYSTACK_TOKEN": "super-secret-value"}):
            cfg = {"console": {"secret_envs": ["HIS_DAILYSTACK_TOKEN"]}}
            text = adapters.redact("Authorization: Bearer abc.def token=super-secret-value", cfg)
        self.assertNotIn("super-secret-value", text)
        self.assertNotIn("abc.def", text)

    def test_strip_forbidden_removes_push_variants(self):
        argv = adapters.strip_forbidden(
            ["python3", "x.py", "--push", "--push=1", "--dry", "push=1"]
        )
        self.assertEqual(argv, ["python3", "x.py", "--dry", "push=1"])

    def test_path_get_nested_and_missing(self):
        data = {"data": {"cursors": [{"seq": 5}], "mode": "sse"}}
        self.assertEqual(adapters.path_get(data, "data.cursors.0.seq"), 5)
        self.assertEqual(adapters.path_get(data, "data.mode"), "sse")
        self.assertIsNone(adapters.path_get(data, "data.nope.deep"))


class SchemaTests(unittest.TestCase):
    def test_validate_flags_unknown_kind_and_group(self):
        cfg = base_cfg([
            {"id": "a", "name": "A", "group": "nope", "kind": "not_a_kind", "spec": {}},
            {"id": "a", "name": "A2", "group": "g1", "kind": "tcp_port", "spec": {}},
        ])
        messages = " ".join(item["message"] for item in schema.validate(cfg))
        self.assertIn("未知 kind", messages)
        self.assertIn("group=nope", messages)
        self.assertIn("id 重复", messages)
        self.assertIn("spec.host", messages)

    def test_validate_accepts_example_config(self):
        cfg = schema.load(str(Path(__file__).resolve().parent.parent / "config.example.json"))
        self.assertEqual(schema.validate(cfg), [])

    def test_unknown_field_is_reported(self):
        cfg = base_cfg([{"id": "a", "name": "A", "group": "g1", "kind": "tcp_port",
                         "spec": {"host": "127.0.0.1", "port": 1}, "purple": 1}])
        self.assertIn("未知字段", " ".join(x["message"] for x in schema.validate(cfg)))

    def test_fields_override_metrics(self):
        cfg = schema.load(write_cfg(tempfile.mkdtemp(), base_cfg([
            {
                "id": "a", "name": "A", "group": "g1", "kind": "tcp_port", "enabled": True,
                "spec": {"host": "127.0.0.1", "port": 1},
                "fields": [{"label": "自定义", "path": "data.open", "tone": "ok"}],
            }
        ])))
        with mock.patch.object(adapters, "probe_tcp", return_value=(True, 3)):
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["metrics"], [{"label": "自定义", "value": "是", "tone": "ok", "hint": ""}])

    def test_disabled_resource_skips_kind(self):
        cfg = base_cfg([{"id": "a", "name": "A", "group": "g1", "kind": "tcp_port",
                         "enabled": False, "spec": {"host": "h", "port": 1}}])
        with mock.patch.object(adapters, "probe_tcp") as probe:
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["state"], "disabled")
        probe.assert_not_called()

    def test_action_whitelist_requires_global_allow_and_readonly(self):
        cfg = base_cfg([
            {"id": "a", "name": "A", "group": "g1", "kind": "script_dryrun",
             "spec": {"argv": ["true"]}, "actions": ["dry-run"]},
        ])
        ids = [a["id"] for a in schema.allowed_actions(cfg, cfg["resources"][0])]
        self.assertEqual(ids, ["dry-run"])

        cfg["console"]["allow_actions"] = []
        self.assertEqual(schema.allowed_actions(cfg, cfg["resources"][0]), [])

    def test_no_explicit_actions_means_no_actions(self):
        """评审 P0-2：资源未声明/显式空 actions 不再回退到 kind 动作（默认拒绝）。"""
        for declared in (None, [], "dry-run"):
            resource = {"id": "a", "name": "A", "group": "g1", "kind": "script_dryrun",
                        "spec": {"argv": ["true"]}}
            if declared is not None:
                resource["actions"] = declared
            cfg = base_cfg([resource])
            self.assertEqual(schema.allowed_actions(cfg, cfg["resources"][0]), [])

    def test_disabled_resource_has_no_actions(self):
        cfg = base_cfg([{"id": "a", "name": "A", "group": "g1", "kind": "script_dryrun",
                         "enabled": False, "spec": {"argv": ["true"]},
                         "actions": ["dry-run"]}])
        self.assertEqual(schema.allowed_actions(cfg, cfg["resources"][0]), [])

    def test_allow_write_string_is_strict(self):
        """字符串 "false"/"0" 不得被真值化成允许写。"""
        self.assertFalse(schema.allow_write({"allow_write": "false"}))
        self.assertFalse(schema.allow_write({"allow_write": "0"}))
        self.assertTrue(schema.allow_write({"allow_write": "true"}))
        self.assertTrue(schema.allow_write({"allow_write": True}))
        self.assertFalse(schema.allow_write({}))

    def test_error_is_isolated_per_resource(self):
        cfg = base_cfg([
            {"id": "a", "name": "A", "group": "g1", "kind": "tcp_port",
             "spec": {"host": "127.0.0.1", "port": 1}},
            {"id": "b", "name": "B", "group": "g1", "kind": "tcp_port",
             "spec": {"host": "127.0.0.1", "port": 2}},
        ])
        with mock.patch.object(adapters, "probe_tcp", side_effect=[(True, 1), RuntimeError("boom")]):
            payload = schema.view_payload(cfg, {"cfg": cfg})
        by_id = {item["id"]: item for item in payload["resources"]}
        self.assertEqual(by_id["a"]["state"], "ok")
        self.assertEqual(by_id["b"]["state"], "error")
        self.assertIn("boom", by_id["b"]["detail"])


class KindTests(unittest.TestCase):
    def test_script_dryrun_strips_push_from_argv(self):
        cfg = base_cfg([{
            "id": "m", "name": "M", "group": "g1", "kind": "script_dryrun",
            "spec": {"argv": ["python3", "notifier.py", "--push"]},
        }])
        resource = cfg["resources"][0]
        with mock.patch.object(adapters, "run_command",
                               return_value={"ok": True, "rc": 0, "stdout": "", "stderr": ""}) as call:
            result = kinds.get("script_dryrun").action(resource, "dry-run", {"cfg": cfg})
        argv = call.call_args.args[0]
        self.assertNotIn("--push", argv)
        self.assertTrue(result["ok"])

    def test_dailystack_preview_uses_dry_run_once(self):
        cfg = base_cfg([{
            "id": "ds", "name": "DS", "group": "g1", "kind": "dailystack_subscriber",
            "spec": {"python": "python3", "subscriber_py": "/tmp/sub.py", "config": "/tmp/c.json"},
        }])
        with mock.patch.object(adapters, "run_command",
                               return_value={"ok": True, "rc": 0, "stdout": "{}", "stderr": ""}) as call:
            kinds.get("dailystack_subscriber").action(cfg["resources"][0], "preview", {"cfg": cfg})
        argv = call.call_args.args[0]
        self.assertIn("--dry-run", argv)
        self.assertIn("--once", argv)
        self.assertNotIn("--daemon", argv)

    def test_dailystack_status_metrics_from_json(self):
        cfg = base_cfg([{
            "id": "ds", "name": "DS", "group": "g1", "kind": "dailystack_subscriber",
            "spec": {"python": "python3", "subscriber_py": "/tmp/sub.py",
                     "config": "/tmp/c.json", "run_dir": "/tmp/none"},
        }])
        status = {"event_count": 96, "cursors": {"schedule": {"seq": 204}, "shopping": {"seq": 205}},
                  "mode": "sse"}
        with mock.patch.object(adapters.os.path, "isfile", return_value=True), \
             mock.patch.object(adapters, "run_command",
                               return_value={"ok": True, "rc": 0,
                                             "stdout": json.dumps(status), "stderr": ""}):
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        labels = {m["label"]: m["value"] for m in view["metrics"]}
        self.assertEqual(labels["事件总数"], 96)
        self.assertIn("schedule=204", labels["游标"])
        self.assertEqual(view["state"], "ok")

    def test_notice_gateway_reports_outbox_backlog(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = Path(tmp, "audit.log")
            audit.write_text("a\nb\n", encoding="utf-8")
            outbox = Path(tmp, "outbox.jsonl")
            outbox.write_text('{"id":1}\n{"id":2}\n', encoding="utf-8")
            cfg = base_cfg([{
                "id": "n", "name": "N", "group": "g1", "kind": "notice_gateway",
                "spec": {"audit_path": str(audit), "outbox_path": str(outbox)},
            }])
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        metrics = {m["label"]: m for m in view["metrics"]}
        self.assertEqual(metrics["待补发(outbox)"]["value"], 2)
        self.assertEqual(metrics["待补发(outbox)"]["tone"], "warn")

    def test_http_endpoint_expect_mismatch_is_bad(self):
        cfg = base_cfg([{
            "id": "h", "name": "H", "group": "g1", "kind": "http_endpoint",
            "spec": {"url": "http://127.0.0.1:1/health", "expect": 200},
        }])
        with mock.patch.object(adapters, "http_get",
                               return_value={"ok": False, "status": 502, "body": "bad gateway",
                                             "latency_ms": 9}):
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["state"], "bad")
        self.assertIn("502", view["detail"])

    def test_mcp_settings_missing_file_is_muted(self):
        cfg = base_cfg([{
            "id": "m", "name": "M", "group": "g1", "kind": "mcp_settings",
            "spec": {"path": "/tmp/definitely-missing-mcp-settings.json"},
        }])
        view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["state"], "muted")
        self.assertIn("未配置", view["detail"])

    def test_mcp_catalog_without_secret_is_muted(self):
        cfg = base_cfg([{
            "id": "c", "name": "C", "group": "g1", "kind": "mcp_catalog",
            "spec": {"url": "http://127.0.0.1:1/catalog", "secret_env": "HIS_TEST_MISSING_SECRET"},
            "actions": ["probe"],
        }])
        os.environ.pop("HIS_TEST_MISSING_SECRET", None)
        view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        result = kinds.get("mcp_catalog").action(cfg["resources"][0], "probe", {"cfg": cfg})
        self.assertEqual(view["state"], "muted")
        self.assertIn("未探测", view["detail"])
        self.assertFalse(result["ok"])
        self.assertIn("HIS_TEST_MISSING_SECRET", result["error"])

    def test_kind_registry_has_no_duplicate_names(self):
        self.assertGreaterEqual(len(kinds.KINDS), 10)
        names = [item["name"] for item in kinds.describe()]
        self.assertEqual(len(names), len(set(names)))


class ServerTests(unittest.TestCase):
    def test_password_override_takes_precedence_and_errors_are_muted(self):
        import console_server
        with tempfile.TemporaryDirectory() as tmp:
            override = Path(tmp) / "console_password.json"
            hashed = auth.hash_password("override-pass", iterations=1000)
            override.write_text(json.dumps({"hash": hashed}), encoding="utf-8")
            cfg = base_cfg([])
            server = console_server.ConsoleServer(("127.0.0.1", 0), console_server.ConsoleHandler, cfg,
                                                  config_path=str(Path(tmp) / "config.json"))
            try:
                with mock.patch.dict(os.environ, {auth.PASSWORD_ENV: "env-hash"}):
                    self.assertEqual(console_server._password_hash(server), hashed)
                    self.assertTrue(console_server._env_ready(server) == [auth.SECRET_ENV]
                                    or auth.SECRET_ENV in console_server._env_ready(server))
                override.write_text("{bad-json", encoding="utf-8")
                self.assertIsNone(console_server._read_override_hash(override))
                with mock.patch.dict(os.environ, {auth.PASSWORD_ENV: "env-hash"}):
                    self.assertEqual(console_server._password_hash(server), "env-hash")
            finally:
                server.server_close()

    def _http(self, port, method, path, body=None, cookie=None):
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
            return response.status, data, response.getheader("Set-Cookie")
        finally:
            conn.close()

    def test_password_change_endpoint_updates_override_and_audits(self):
        import console_server
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg = base_cfg([])
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            old_hash = auth.hash_password("old-pass-1", iterations=1000)
            env = {auth.PASSWORD_ENV: old_hash, auth.SECRET_ENV: "unit-secret"}
            server = console_server.ConsoleServer(("127.0.0.1", 0), console_server.ConsoleHandler, cfg,
                                                  config_path=str(cfg_path))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            with mock.patch.dict(os.environ, env):
                thread.start()
                try:
                    port = server.server_address[1]
                    status, _, cookie = self._http(port, "POST", "/api/login", {"password": "old-pass-1"})
                    self.assertEqual(status, 200)
                    cookie = cookie.split(";", 1)[0]
                    status, body, _ = self._http(port, "POST", "/api/password",
                                                 {"current_password": "wrong", "new_password": "new-pass-1"},
                                                 cookie)
                    self.assertEqual(status, 400)
                    self.assertIn("当前口令错误", body)
                    status, body, _ = self._http(port, "POST", "/api/password",
                                                 {"current_password": "old-pass-1", "new_password": "short"},
                                                 cookie)
                    self.assertEqual(status, 400)
                    status, body, _ = self._http(port, "POST", "/api/password",
                                                 {"current_password": "old-pass-1", "new_password": "new-pass-1"},
                                                 cookie)
                    self.assertEqual(status, 200)
                    override = Path(tmp) / "console_password.json"
                    self.assertTrue(override.is_file())
                    self.assertEqual(override.stat().st_mode & 0o777, 0o600)
                    self.assertTrue(auth.verify_password(
                        "new-pass-1", json.loads(override.read_text(encoding="utf-8"))["hash"]))
                    status, _, _ = self._http(port, "POST", "/api/login", {"password": "old-pass-1"})
                    self.assertEqual(status, 401)
                    status, _, _ = self._http(port, "POST", "/api/login", {"password": "new-pass-1"})
                    self.assertEqual(status, 200)
                    audit = Path(tmp) / "state" / "console-audit.log"
                    text = audit.read_text(encoding="utf-8")
                    self.assertIn("password.change", text)
                    self.assertIn("bad_current", text)
                    self.assertNotIn("old-pass-1", text)
                    self.assertNotIn("new-pass-1", text)
                    self.assertNotIn("pbkdf2_sha256", text)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)

    def test_run_action_rejects_action_outside_whitelist(self):
        import console_server

        cfg = base_cfg([{
            "id": "s", "name": "S", "group": "g1", "kind": "script_dryrun",
            "spec": {"argv": ["true"]},
        }])
        server = console_server.ConsoleServer(("127.0.0.1", 0), console_server.ConsoleHandler, cfg)
        try:
            result = server.run_action("s", "push")
            self.assertFalse(result["ok"])
            self.assertIn("白名单", result["error"])
            self.assertFalse(server.run_action("missing", "dry-run")["ok"])
        finally:
            server.server_close()

    def test_run_action_rejects_disabled_resource(self):
        import console_server
        cfg = base_cfg([{"id": "s", "name": "S", "group": "g1", "kind": "script_dryrun",
                         "enabled": False, "spec": {"argv": ["true"]},
                         "actions": ["dry-run"]}])
        server = console_server.ConsoleServer(("127.0.0.1", 0), console_server.ConsoleHandler, cfg)
        try:
            result = server.run_action("s", "dry-run")
            self.assertFalse(result["ok"])
            self.assertIn("停用", result["error"])
        finally:
            server.server_close()

    def _start_server(self, tmp, cfg):
        import console_server
        import threading
        cfg_path = Path(tmp) / "config.json"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        server = console_server.ConsoleServer(
            ("127.0.0.1", 0), console_server.ConsoleHandler, cfg, config_path=str(cfg_path))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, thread

    def test_login_rate_limit_blocks_after_failures(self):
        import console_server
        with tempfile.TemporaryDirectory() as tmp:
            cfg = base_cfg([])
            old = auth.hash_password("right-pass-1", iterations=1000)
            env = {auth.PASSWORD_ENV: old, auth.SECRET_ENV: "unit-secret"}
            server, thread = self._start_server(tmp, cfg)
            with mock.patch.dict(os.environ, env):
                try:
                    port = server.server_address[1]
                    for _ in range(5):
                        status, _, _ = self._http(port, "POST", "/api/login", {"password": "wrong-pass"})
                        self.assertEqual(status, 401)
                    # 超限后即使口令正确也先被限速（429），避免爆破。
                    status, _, _ = self._http(port, "POST", "/api/login", {"password": "right-pass-1"})
                    self.assertEqual(status, 429)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)

    def test_secure_cookie_only_behind_tls(self):
        import console_server
        import http.client
        with tempfile.TemporaryDirectory() as tmp:
            cfg = base_cfg([])
            old = auth.hash_password("right-pass-1", iterations=1000)
            env = {auth.PASSWORD_ENV: old, auth.SECRET_ENV: "unit-secret"}
            server, thread = self._start_server(tmp, cfg)
            with mock.patch.dict(os.environ, env):
                try:
                    port = server.server_address[1]
                    status, _, cookie = self._http(port, "POST", "/api/login", {"password": "right-pass-1"})
                    self.assertEqual(status, 200)
                    self.assertNotIn("Secure", cookie or "", "裸 HTTP 直连不应发 Secure Cookie")
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        conn.request("POST", "/api/login",
                                     body=json.dumps({"password": "right-pass-1"}).encode("utf-8"),
                                     headers={"Content-Type": "application/json",
                                              "X-Forwarded-Proto": "https"})
                        response = conn.getresponse()
                        response.read()
                        self.assertIn("Secure", response.getheader("Set-Cookie") or "")
                    finally:
                        conn.close()
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)

    def test_password_change_revokes_old_sessions(self):
        import console_server
        with tempfile.TemporaryDirectory() as tmp:
            cfg = base_cfg([])
            old = auth.hash_password("old-pass-1", iterations=1000)
            env = {auth.PASSWORD_ENV: old, auth.SECRET_ENV: "unit-secret"}
            server, thread = self._start_server(tmp, cfg)
            with mock.patch.dict(os.environ, env):
                try:
                    port = server.server_address[1]
                    status, _, cookie = self._http(port, "POST", "/api/login", {"password": "old-pass-1"})
                    self.assertEqual(status, 200)
                    old_cookie = cookie.split(";", 1)[0]
                    status, _, cookie = self._http(
                        port, "POST", "/api/password",
                        {"current_password": "old-pass-1", "new_password": "new-pass-1"}, old_cookie)
                    self.assertEqual(status, 200)
                    new_cookie = cookie.split(";", 1)[0]
                    # 旧会话立即失效（401），换发的新会话可用（200）。
                    status, _, _ = self._http(port, "GET", "/api/schema", None, old_cookie)
                    self.assertEqual(status, 401)
                    status, _, _ = self._http(port, "GET", "/api/schema", None, new_cookie)
                    self.assertEqual(status, 200)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)


class HttpsRedirectTests(unittest.TestCase):
    def _get(self, port, path, headers=None):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", path, headers=headers or {})
            resp = conn.getresponse()
            resp.read()
            return resp.status, resp.getheader("Location")
        finally:
            conn.close()

    def _serve(self, cfg):
        import console_server
        import threading
        server = console_server.ConsoleServer(("127.0.0.1", 0), console_server.ConsoleHandler, cfg)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        # LIFO：先 shutdown，再 join，最后关 socket。
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, timeout=2)
        self.addCleanup(server.shutdown)
        return server

    def test_plain_http_redirects_to_https_domain(self):
        cfg = base_cfg([])
        cfg["console"]["https_redirect_host"] = "his.example"
        server = self._serve(cfg)
        port = server.server_address[1]
        status, location = self._get(port, "/api/schema")
        self.assertEqual(status, 301)
        self.assertEqual(location, "https://his.example/api/schema")
        # 反代过来的（X-Forwarded-Proto=https）不受影响 → 不再重定向（走正常处理）
        status, location = self._get(port, "/api/schema", {"X-Forwarded-Proto": "https"})
        self.assertNotEqual(status, 301)
        self.assertIsNone(location)

    def test_no_redirect_when_host_unset(self):
        server = self._serve(base_cfg([]))
        status, _ = self._get(server.server_address[1], "/api/schema")
        self.assertNotEqual(status, 301)


class SystemdUnitKindTests(unittest.TestCase):
    def _cfg(self, unit="his-schedule-view.service", health="http://127.0.0.1:10091/health",
              allow_write=False):
        resource = {"id": "view", "name": "视图 unit", "group": "g1", "kind": "systemd_unit",
                    "spec": {"unit": unit, "helper": "/usr/local/bin/his-view-ctl",
                             "health_url": health, "health_timeout": 2},
                    "actions": ["status", "restart"]}
        return {"console": {"title": "T", "allow_actions": ["status", "restart"],
                            "allow_write": allow_write},
                "groups": [{"id": "g1", "name": "G1"}], "resources": [resource]}

    def test_status_ok(self):
        cfg = self._cfg()
        with mock.patch.object(adapters, "run_command",
                               return_value={"ok": True, "stdout": "active\n", "stderr": ""}) as call:
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["state"], "ok")
        argv = call.call_args.args[0]
        self.assertEqual(argv[:3], ["sudo", "-n", "/usr/local/bin/his-view-ctl"])
        self.assertEqual(argv[3:], ["status", "his-schedule-view.service"])

    def test_restart_success_waits_for_health(self):
        cfg = self._cfg()
        with mock.patch.object(adapters, "run_command",
                               return_value={"ok": True, "stdout": "active\n", "stderr": ""}), \
             mock.patch.object(adapters, "http_get",
                               return_value={"ok": True, "status": 200, "latency_ms": 2}):
            result = kinds.get("systemd_unit").action(cfg["resources"][0], "restart", {"cfg": cfg})
        self.assertTrue(result["ok"])
        self.assertTrue(result["healthy"])
        self.assertNotIn("unknown", result)

    def test_restart_helper_refused(self):
        cfg = self._cfg()
        with mock.patch.object(adapters, "run_command",
                               return_value={"ok": False, "stdout": "", "stderr": "refuse: not MASTER"}):
            result = kinds.get("systemd_unit").action(cfg["resources"][0], "restart", {"cfg": cfg})
        self.assertFalse(result["ok"])
        self.assertIn("error", result)

    def test_restart_health_timeout_is_unknown(self):
        """健康未恢复 → 结果未知，不谎报成功、不自动重放。"""
        cfg = self._cfg()
        with mock.patch.object(adapters, "run_command",
                               return_value={"ok": True, "stdout": "active\n", "stderr": ""}), \
             mock.patch.object(adapters, "http_get",
                               return_value={"ok": False, "status": 503, "latency_ms": 2}), \
             mock.patch("time.sleep", lambda s: None):
            result = kinds.get("systemd_unit").action(cfg["resources"][0], "restart", {"cfg": cfg})
        self.assertFalse(result["ok"])
        self.assertTrue(result["unknown"])

    def test_write_action_not_exposed_without_allow_write(self):
        cfg = self._cfg()
        ids = [a["id"] for a in schema.allowed_actions(cfg, cfg["resources"][0])]
        self.assertEqual(ids, ["status"])

    def test_example_has_view_units_and_validates(self):
        cfg = schema.load(str(Path(__file__).resolve().parent.parent / "config.example.json"))
        self.assertEqual(schema.validate(cfg), [])
        self.assertIsNotNone(kinds.get("systemd_unit"))
        ids = {r["id"] for r in cfg["resources"]}
        self.assertIn("view-schedule", ids)
        self.assertIn("view-airmonitor", ids)


class SubscriptionAdminKindTests(unittest.TestCase):
    def _cfg(self, control_file, allow_write=False):
        resource = {"id": "ds-pull", "name": "DS 拉取", "group": "g1",
                    "kind": "subscription_admin", "spec": {"control_file": str(control_file)},
                    "actions": ["pull"]}
        return {"console": {"title": "T", "allow_actions": ["pull"], "allow_write": allow_write},
                "groups": [{"id": "g1", "name": "G1"}], "resources": [resource]}

    def test_build_warns_when_control_file_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp) / "pull-request.json")
            view = schema.build_view(cfg, cfg["resources"][0], {"cfg": cfg})
        self.assertEqual(view["state"], "warn")

    def test_pull_writes_control_file_with_nonce(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "pull-request.json"
            cfg = self._cfg(target)
            first = kinds.get("subscription_admin").action(cfg["resources"][0], "pull", {"cfg": cfg})
            self.assertTrue(first["ok"])
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            payload = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(payload["nonce"], first["nonce"])
            second = kinds.get("subscription_admin").action(cfg["resources"][0], "pull", {"cfg": cfg})
            self.assertNotEqual(second["nonce"], first["nonce"], "每次触发应换新 nonce")

    def test_write_action_not_exposed_without_allow_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp) / "pull-request.json")
            ids = [a["id"] for a in schema.allowed_actions(cfg, cfg["resources"][0])]
        self.assertEqual(ids, [])

    def test_example_has_pull_resource_and_validates(self):
        cfg = schema.load(str(Path(__file__).resolve().parent.parent / "config.example.json"))
        self.assertEqual(schema.validate(cfg), [])
        self.assertIsNotNone(kinds.get("subscription_admin"))
        self.assertTrue(any(r.get("kind") == "subscription_admin" for r in cfg["resources"]))


if __name__ == "__main__":
    unittest.main()
