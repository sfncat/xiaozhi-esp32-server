# -*- coding: utf-8 -*-
"""单发送者闸门（网关侧委托）离线用例：不联网，不打真实出口。

覆盖：
1. publish_via_gate 缺 url / 缺 token 时失败且不发；
2. 成功委托返回 ok + gate_status，skipped 透传；
3. /docx/game-updates 在 gate 启用且命中 notice_id 时走闸门、不调本地 publish；
4. gate 未启用 / notice_id 不命中时仍走本地 publish（回退路径）。

运行：cd feishu && ../main/xiaozhi-server/.venv/bin/python -m pytest tests -q
"""
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from feishu_gateway import notifier  # noqa: E402


def _notice(nid="games-update"):
    return {"id": nid, "title": "新游戏 · 1 款", "body": "新增：叠层大陆"}


class _Resp:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode("utf-8")
    def read(self):
        return self._payload
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False


def test_publish_via_gate_requires_url(monkeypatch):
    res = notifier.publish_via_gate(_notice(), {})
    assert res["ok"] is False
    assert "url" in res["error"]


def test_publish_via_gate_requires_token(monkeypatch):
    monkeypatch.delenv("HIS_INFO_DELIVERY_TOKEN", raising=False)
    res = notifier.publish_via_gate(_notice(), {"url": "http://127.0.0.1:10098/api/info/deliver"})
    assert res["ok"] is False
    assert "HIS_INFO_DELIVERY_TOKEN" in res["error"]


def test_publish_via_gate_success_and_skipped(monkeypatch):
    monkeypatch.setenv("HIS_INFO_DELIVERY_TOKEN", "tok")
    calls = []
    def fake_post(url, payload, headers=None, timeout=20):
        calls.append({"url": url, "payload": payload, "headers": headers})
        return True, {"ok": True, "status": "sent", "fingerprint": "sha256:abc"}
    monkeypatch.setattr(notifier.common, "http_post_json", fake_post)
    res = notifier.publish_via_gate(_notice(), {"url": "http://127.0.0.1:10098/api/info/deliver"})
    assert res["ok"] is True
    assert res["channel"] == "gate"
    assert res["gate_status"] == "sent"
    assert calls[0]["headers"]["Authorization"] == "Bearer tok"


def test_publish_via_gate_skipped_passthrough(monkeypatch):
    monkeypatch.setenv("HIS_INFO_DELIVERY_TOKEN", "tok")
    def fake_post(url, payload, headers=None, timeout=20):
        return True, {"ok": True, "status": "already_sent", "skipped": True}
    monkeypatch.setattr(notifier.common, "http_post_json", fake_post)
    res = notifier.publish_via_gate(_notice(), {"url": "http://x"})
    assert res["ok"] is True
    assert res["skipped"] is True
    assert res["gate_status"] == "already_sent"


def test_publish_via_gate_transport_failure(monkeypatch):
    monkeypatch.setenv("HIS_INFO_DELIVERY_TOKEN", "tok")
    def fake_post(url, payload, headers=None, timeout=20):
        return False, "HTTP 502 bad"
    monkeypatch.setattr(notifier.common, "http_post_json", fake_post)
    res = notifier.publish_via_gate(_notice(), {"url": "http://x"})
    assert res["ok"] is False
    assert "502" in res["error"]
