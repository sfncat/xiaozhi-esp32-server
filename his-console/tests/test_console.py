import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import adapters
import auth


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
        expired = auth.sign_session(secret, "admin", -1)
        self.assertIsNone(auth.verify_session(secret, expired))


class AdapterTests(unittest.TestCase):
    def test_extract_plugin_functions_from_ast(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "demo.py"
            path.write_text(
                "from plugins_func.register import register_function\n"
                "@register_function('get_a')\n"
                "def a():\n    pass\n"
                "@register_function(name='get_b')\n"
                "def b():\n    pass\n"
                "@other_decorator\n"
                "def c():\n    pass\n",
                encoding="utf-8",
            )
            self.assertEqual(adapters.extract_plugin_functions(tmp), ["get_a", "get_b"])

    def test_preview_url_never_carries_push(self):
        pusher = {
            "base_url": "http://127.0.0.1:8787/",
            "path": "/expo/notify",
            "url_param": "url",
            "url_value": "https://example.test/base?table=t1",
            "params": {"open_days": "7", "push": "1", "push_mode": "1"},
        }
        url = adapters.build_preview_url(pusher)
        self.assertIn("open_days=7", url)
        self.assertNotIn("push=", url)
        with self.assertRaises(ValueError):
            adapters.build_preview_url({"base_url": "file:///tmp", "path": "/x"})

    def test_redact_hides_known_credential(self):
        with mock.patch.dict(os.environ, {"HIS_DAILYSTACK_TOKEN": "super-secret-value"}):
            cfg = {"access": {"credential_envs": ["HIS_DAILYSTACK_TOKEN"]}}
            text = adapters.redact("Authorization: Bearer abc.def token=super-secret-value", cfg)
            self.assertNotIn("super-secret-value", text)
            self.assertNotIn("abc.def", text)

    def test_disabled_subscription_is_not_probed(self):
        cfg = {"subscriptions": [{"id": "x", "kind": "dailystack", "enabled": False}]}
        with mock.patch.object(adapters, "run_command") as call:
            items = adapters.get_subscriptions(cfg)
        self.assertEqual(items[0]["state"], "disabled")
        call.assert_not_called()

    def test_preview_pusher_script_strips_push_variants(self):
        item = {
            "id": "culture", "kind": "script", "enabled": True,
            "argv": ["python3", "culture_push.py", "--push", "--push=1", "--dry"],
        }
        with mock.patch.object(
            adapters, "run_command",
            return_value={"ok": True, "rc": 0, "stdout": "", "stderr": ""},
        ) as call:
            adapters.preview_pusher({"pushers": [item]}, "culture")
        argv = call.call_args.args[0]
        self.assertNotIn("--push", argv)
        self.assertNotIn("--push=1", argv)
        self.assertIn("--dry", argv)

    def test_preview_subscription_uses_dry_run(self):
        item = {
            "id": "ds", "kind": "dailystack", "enabled": True,
            "python": "python3", "subscriber_py": "/tmp/subscriber.py",
            "config": "/tmp/config.json",
        }
        with mock.patch.object(adapters.os.path, "isfile", return_value=True), \
             mock.patch.object(adapters, "run_command", return_value={"ok": True, "rc": 0, "stdout": "{}", "stderr": ""}) as call:
            result = adapters.preview_subscription({"subscriptions": [item]}, "ds")
        argv = call.call_args.args[0]
        self.assertIn("--dry-run", argv)
        self.assertNotIn("--daemon", argv)
        self.assertTrue(result["ok"])


if __name__ == "__main__":
    unittest.main()
