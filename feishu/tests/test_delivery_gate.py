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
import threading
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from feishu_gateway import notifier, server as gw_server  # noqa: E402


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


# ── 网关 /docx/game-updates 分支：单发送者路由 ────────────────────

def _run_game_endpoint(monkeypatch, gate, doc_content):
    """起一个假网关，打桩飞书解析，返回 (响应 dict, 是否调了本地 publish, 是否调了 gate)。"""
    import feishu_gateway.parsers as parsers
    parsed = {"ok": True, "this_update": "2026-12-18", "last_update": "2026-12-17",
              "new_total": 1, "new": [{"platform": "NS", "added": 1, "total": 173}],
              "added_games": [{"cn": "叠层大陆", "en": "Stacklands", "date": "2026-12-15", "status": "可玩"}],
              "tools": []}
    monkeypatch.setattr(parsers, "parse_game_updates", lambda *a, **k: parsed)
    # 打桩 URL 解析，避免走真实飞书 title 回补
    monkeypatch.setattr(gw_server.resolver, "parse",
                        lambda url: {"obj_type": "docx", "token": "tok"})
    monkeypatch.setattr(gw_server.resolver, "resolve", lambda client, t: t)

    calls = {"publish": [], "gate": []}
    monkeypatch.setattr(notifier, "publish", lambda n, c: calls["publish"].append(n) or {"ok": True, "channel": "http"})
    monkeypatch.setattr(notifier, "publish_via_gate", lambda n, g: calls["gate"].append(n) or {"ok": True, "channel": "gate"})

    auth = type("A", (), {
        "get_token": lambda self: "t",
        "client": lambda self, app: type("C", (), {"get": lambda s, *a, **k: {}})(),
    })()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), gw_server.make_server("127.0.0.1", 0, auth, None,
                                  {"channel": "http"}, gate).RequestHandlerClass)
    port = httpd.server_address[1]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        url = "http://127.0.0.1:%d/docx/game-updates?url=https%%3A%%2F%%2Fx.feishu.cn%%2Fdocx%%2Ftok&push=1" % port
        with urllib.request.urlopen(url, timeout=5) as r:
            body = json.loads(r.read().decode("utf-8"))
        return body, calls
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_game_endpoint_uses_gate_when_enabled(monkeypatch):
    gate = {"enabled": True, "url": "http://127.0.0.1:10098/api/info/deliver",
            "token_env": "T", "notice_ids": ["games-update"]}
    body, calls = _run_game_endpoint(monkeypatch, gate, "doc")
    assert body["push"]["via"] == "infohub-gate"
    assert len(calls["gate"]) == 1
    assert len(calls["publish"]) == 0  # 关键：不双发


def test_game_endpoint_uses_gate_when_not_matched(monkeypatch):
    gate = {"enabled": True, "url": "http://x", "notice_ids": ["other-id"]}
    body, calls = _run_game_endpoint(monkeypatch, gate, "doc")
    assert len(calls["publish"]) == 1  # 回退本地 publish
    assert len(calls["gate"]) == 0


def test_game_endpoint_local_when_gate_disabled(monkeypatch):
    gate = {"enabled": False, "url": "http://x", "notice_ids": ["games-update"]}
    body, calls = _run_game_endpoint(monkeypatch, gate, "doc")
    assert len(calls["publish"]) == 1
    assert len(calls["gate"]) == 0


# ── 全量接管：前缀匹配 + 统一入口 + token_file 兜底 ──────────────

def test_gate_id_allowed_prefix_and_exact():
    gate = {"enabled": True, "notice_ids":
            ["games-update", "expo-*", "culture-*", "motianlun:digest"]}
    for nid in ("games-update", "expo-new-rec1", "expo-soon-rec9",
                "culture-today", "motianlun:digest"):
        assert notifier.gate_id_allowed(nid, gate) is True, nid
    assert notifier.gate_id_allowed("random-thing", gate) is False
    # 裸 * 不放行
    assert notifier.gate_id_allowed("anything", {"notice_ids": ["*"]}) is False
    # 空清单=不接管
    assert notifier.gate_id_allowed("games-update", {"notice_ids": []}) is False


def test_deliver_or_publish_routes(monkeypatch):
    calls = {"publish": [], "gate": []}
    monkeypatch.setattr(notifier, "publish", lambda n, c: calls["publish"].append(n) or {"ok": True})
    monkeypatch.setattr(notifier, "publish_via_gate", lambda n, g: calls["gate"].append(n) or {"ok": True})
    gate = {"enabled": True, "notice_ids": ["games-update", "expo-*"]}
    r = notifier.deliver_or_publish(_notice("expo-new-r1"), {}, gate)
    assert r["via"] == "infohub-gate"
    assert len(calls["gate"]) == 1 and len(calls["publish"]) == 0
    r = notifier.deliver_or_publish(_notice("culture-today"), {}, gate)
    assert r["via"] == "local"
    assert len(calls["publish"]) == 1 and len(calls["gate"]) == 1


def test_publish_via_gate_token_file_fallback(monkeypatch, tmp_path):
    # 独立脚本进程无 env 令牌时，从 600 token_file 读（速报/摩天轮场景）
    monkeypatch.delenv("HIS_INFO_DELIVERY_TOKEN", raising=False)
    tf = tmp_path / "secrets.env"
    tf.write_text("HIS_INFO_DELIVERY_TOKEN=from-file-tok\n")
    tf.chmod(0o600)
    seen = {}
    def fake_post(url, payload, headers=None, timeout=20):
        seen["auth"] = headers["Authorization"]
        return True, {"ok": True, "status": "sent"}
    monkeypatch.setattr(notifier.common, "http_post_json", fake_post)
    res = notifier.publish_via_gate(_notice(), {"url": "http://x", "token_file": str(tf)})
    assert res["ok"] is True
    assert seen["auth"] == "Bearer from-file-tok"
