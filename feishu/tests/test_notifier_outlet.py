# -*- coding: utf-8 -*-
"""HIS 唯一出口（`feishu_gateway.notifier.publish`）离线用例。

**不联网、不发 MQTT**：HTTP 用假 client 打桩，`mosquitto_pub` 用假二进制顶替。
覆盖：HTTP 主路成功 / 缺 token / 缺 url / 失败重试 / MQTT 兜底 / 双失败落 outbox +
审计 / mqtt 回退开关 / 载荷字段（ttl_s 语义、accent 色板名）。

运行（用主工程 venv，Python 3.10）：
    cd feishu && ../main/xiaozhi-server/.venv/bin/python -m pytest tests -q
"""
import json
import os
import stat
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from feishu_gateway import notifier  # noqa: E402


# ── 打桩：HTTP ────────────────────────────────────────────────────

class FakeHttp:
    """替换 common.http_post_json，记录调用序列，按脚本返回结果。"""

    def __init__(self, script):
        # script: list of (ok, detail)；用尽后重复最后一个
        self.script = list(script)
        self.calls = []

    def __call__(self, url, payload, headers=None, timeout=20):
        self.calls.append({"url": url, "payload": payload,
                           "headers": headers or {}, "timeout": timeout})
        if len(self.script) > 1:
            ok, detail = self.script.pop(0)
        else:
            ok, detail = self.script[0]
        return ok, detail


@pytest.fixture
def fake_http(monkeypatch):
    def _install(script):
        fake = FakeHttp(script)
        monkeypatch.setattr(notifier.common, "http_post_json", fake)
        return fake
    return _install


# ── 打桩：mosquitto_pub ───────────────────────────────────────────

class FakePopen:
    """模仿 subprocess.CompletedProcess 的最小子集（只需 returncode / stderr）。"""

    def __init__(self, rc, stderr=""):
        self.returncode = rc
        self.stderr = stderr
        self.stdout = ""


@pytest.fixture
def fake_mqtt(monkeypatch):
    """把 subprocess.run 换成假的，记录 mosquitto_pub 调用。"""
    calls = []

    def _install(rc=0, stderr=""):
        def fake_run(cmd, **kw):
            if cmd and cmd[0] == "mosquitto_pub":
                calls.append({"cmd": cmd, "payload": json.loads(cmd[-1])})
                return FakePopen(rc, stderr)
            return FakePopen(0, "")
        monkeypatch.setattr(notifier.subprocess, "run", fake_run)
        return calls
    return _install


@pytest.fixture
def tmp_paths(tmp_path):
    return {"audit": str(tmp_path / "run" / "audit.log"),
            "outbox": str(tmp_path / "run" / "notice-outbox.jsonl")}


def _cfg(tmp_paths, **over):
    cfg = {
        "channel": "http",
        "ttl_s": 259200,
        "source": "展览雷达",
        "http": {"url": "https://hb.669915.xyz/panel/notice",
                 "token_env": "HB_NOTICE_TOKEN"},
        "mqtt": {"host": "192.168.5.100", "port": 10066,
                 "topic": "homebrief/notice"},
        "audit_log": tmp_paths["audit"],
        "outbox": tmp_paths["outbox"],
    }
    cfg.update(over)
    return cfg


def _notice(**over):
    n = {"id": "expo-abc", "title": "新展览", "body": "深圳美术馆",
         "source": "展览雷达", "level": "yellow", "ttl_s": 86400,
         "layout": "list", "accent": "purple",
         "items": [{"primary": "📅 展期", "meta": "2026-12-20 → 2027-01-05"}]}
    n.update(over)
    return n


# ── HTTP 主路 ─────────────────────────────────────────────────────

def test_http_success_no_mqtt_fallback(fake_http, fake_mqtt, tmp_paths, monkeypatch):
    """HTTP 200 → 不发 MQTT，审计记 ok。"""
    monkeypatch.setenv("HB_NOTICE_TOKEN", "tok")
    http = fake_http([(True, {"ok": True})])
    mqtt = fake_mqtt(0)

    r = notifier.publish(_notice(), _cfg(tmp_paths))

    assert r["ok"] is True
    assert r["channel"] == "http"
    assert len(http.calls) == 1
    assert mqtt == [], "HTTP 成功不应再发 MQTT"
    assert http.calls[0]["headers"]["Authorization"] == "Bearer tok"


def test_http_payload_uses_ttl_s_not_expires_at(fake_http, fake_mqtt, tmp_paths, monkeypatch):
    """HTTP 载荷不传 expires_at，只传 ttl_s（到期由 HB 算，两边时钟不分叉）。"""
    monkeypatch.setenv("HB_NOTICE_TOKEN", "tok")
    http = fake_http([(True, None)])

    notifier.publish(_notice(), _cfg(tmp_paths))

    p = http.calls[0]["payload"]
    assert "expires_at" not in p
    assert p["ttl_s"] == 86400
    assert p["id"] == "expo-abc"
    assert p["accent"] == "purple"


def test_absolute_expires_at_converted_to_ttl(fake_http, fake_mqtt, tmp_paths, monkeypatch):
    """上游给绝对 expires_at 时，换算成相对 ttl_s（下限 60s，ttl_s=0 在 HB 是「常驻」）。"""
    monkeypatch.setenv("HB_NOTICE_TOKEN", "tok")
    http = fake_http([(True, None)])

    now = int(__import__("time").time())
    notifier.publish(_notice(ttl_s=None, expires_at=now + 3600), _cfg(tmp_paths))

    ttl = http.calls[0]["payload"]["ttl_s"]
    assert 3500 <= ttl <= 3600, "expires_at 应换算成 ttl_s，实际 %s" % ttl


def test_missing_token_falls_back_to_mqtt(fake_http, fake_mqtt, tmp_paths, monkeypatch):
    """缺 token → 不静默：走 MQTT 兜底 + 审计记 fail。"""
    monkeypatch.delenv("HB_NOTICE_TOKEN", raising=False)
    fake_http([(False, "unused")])
    mqtt = fake_mqtt(0)

    r = notifier.publish(_notice(), _cfg(tmp_paths))

    assert r["ok"] is True
    assert r["channel"] == "http+mqtt"
    assert len(mqtt) == 1
    assert os.path.exists(tmp_paths["audit"])


def test_missing_url_falls_back_to_mqtt(fake_http, fake_mqtt, tmp_paths, monkeypatch):
    """没配 http.url → 走 MQTT 兜底（同 id 全量载荷），不静默。"""
    monkeypatch.setenv("HB_NOTICE_TOKEN", "tok")
    fake_http([(False, "unused")])
    mqtt = fake_mqtt(0)

    cfg = _cfg(tmp_paths, http={})
    r = notifier.publish(_notice(), cfg)

    assert r["ok"] is True
    assert r["channel"] == "http+mqtt"
    assert "notice.http.url" in r["http_error"]
    assert len(mqtt) == 1
    assert mqtt[0]["payload"]["id"] == "expo-abc"


def test_missing_url_and_mqtt_down_goes_to_outbox(fake_http, fake_mqtt, tmp_paths, monkeypatch):
    """HTTP 不可用且 MQTT 也不通 → 落 outbox + 审计，进程不退出。"""
    monkeypatch.setenv("HB_NOTICE_TOKEN", "tok")
    fake_http([(False, "unused")])
    fake_mqtt(1, "connection refused")

    r = notifier.publish(_notice(), _cfg(tmp_paths, http={}))

    assert r["ok"] is False
    rows = notifier.common.outbox_read(tmp_paths["outbox"])
    assert len(rows) == 1 and rows[0]["id"] == "expo-abc"


# ── 重试与兜底 ─────────────────────────────────────────────────────

def test_http_failure_retries_once_then_falls_back(fake_http, fake_mqtt, tmp_paths, monkeypatch):
    """HTTP 失败 → 重试 1 次 → 仍失败 → MQTT 兜底（同 id 全量载荷）。"""
    monkeypatch.setenv("HB_NOTICE_TOKEN", "tok")
    http = fake_http([(False, "HTTP 503")])
    mqtt = fake_mqtt(0)

    r = notifier.publish(_notice(), _cfg(tmp_paths))

    assert len(http.calls) == 2, "应重试 1 次（共 2 次尝试）"
    assert len(mqtt) == 1
    assert r["ok"] is True
    # MQTT 兜底载荷必须是同 id 全量字段（HB mqtt.py 把整条交给 notices.add，缺 title 会失败）
    mp = mqtt[0]["payload"]
    assert mp["id"] == "expo-abc"
    assert mp["title"] == "新展览"
    assert mp["body"] == "深圳美术馆"
    assert mp["items"]
    assert "expires_at" in mp and mp["expires_at"] > 0


def test_both_channels_fail_writes_outbox_and_audit(fake_http, fake_mqtt, tmp_paths, monkeypatch):
    """双通道都失败 → outbox 一行 + 审计一行，进程不退出。"""
    monkeypatch.setenv("HB_NOTICE_TOKEN", "tok")
    fake_http([(False, "HTTP 500")])
    fake_mqtt(1, "connection refused")

    r = notifier.publish(_notice(), _cfg(tmp_paths))

    assert r["ok"] is False
    assert "HTTP 500" in r["error"]
    rows = notifier.common.outbox_read(tmp_paths["outbox"])
    assert len(rows) == 1
    with open(tmp_paths["audit"], encoding="utf-8") as f:
        audits = [json.loads(l) for l in f if l.strip()]
    assert len(audits) == 1
    assert audits[0]["result"] == "fail"
    assert audits[0]["actor"] == "展览雷达"
    assert audits[0]["action"] == "notice.publish"


def test_audit_written_on_success(fake_http, fake_mqtt, tmp_paths, monkeypatch):
    """成功也要留审计（时间 + 来源 + 动作 + 结果）。"""
    monkeypatch.setenv("HB_NOTICE_TOKEN", "tok")
    fake_http([(True, None)])
    fake_mqtt(0)

    notifier.publish(_notice(), _cfg(tmp_paths))

    with open(tmp_paths["audit"], encoding="utf-8") as f:
        audits = [json.loads(l) for l in f if l.strip()]
    assert len(audits) == 1
    assert audits[0]["result"] == "ok"
    assert audits[0]["detail"]["id"] == "expo-abc"
    assert audits[0]["ts"]


# ── mqtt 回退开关 ──────────────────────────────────────────────────

def test_channel_mqtt_uses_legacy_path(fake_http, fake_mqtt, tmp_paths, monkeypatch):
    """channel=mqtt → 一行回退旧行为：只发 MQTT，不打 HTTP。"""
    monkeypatch.setenv("HB_NOTICE_TOKEN", "tok")
    http = fake_http([(True, None)])
    mqtt = fake_mqtt(0)

    r = notifier.publish(_notice(), _cfg(tmp_paths, channel="mqtt"))

    assert r["ok"] is True
    assert r["channel"] == "mqtt"
    assert http.calls == []
    assert len(mqtt) == 1


def test_channel_mqtt_failure_goes_outbox(fake_mqtt, tmp_paths):
    """mqtt 通道失败也落 outbox（不静默丢卡）。"""
    fake_mqtt(1, "broker down")

    r = notifier.publish(_notice(), _cfg(tmp_paths, channel="mqtt"))

    assert r["ok"] is False
    assert len(notifier.common.outbox_read(tmp_paths["outbox"])) == 1


# ── dry-run ───────────────────────────────────────────────────────

def test_dry_run_does_not_send(fake_http, fake_mqtt, tmp_paths, monkeypatch):
    """dry-run 不发任何东西。"""
    monkeypatch.setenv("HB_NOTICE_TOKEN", "tok")
    http = fake_http([(True, None)])
    mqtt = fake_mqtt(0)

    r = notifier.publish(_notice(), _cfg(tmp_paths), dry=True)

    assert r["dry"] is True
    assert http.calls == [] and mqtt == []
    assert not os.path.exists(tmp_paths["audit"])


# ── 载荷字段 ───────────────────────────────────────────────────────

def test_accent_is_palette_name_not_hex():
    """accent 必须是 HB 色板名（blue/purple/green/teal），传 #RRGGBB 会失效。"""
    from feishu_gateway.notifier import build_expo_notice, build_games_notice, build_expo_item_notices
    parsed = {"items": [{"事项": "某展", "场馆": "深圳美术馆", "展期": "2026-12-20 ~ 2027-01-05"}],
              "batch_date": "2026-12-14"}
    n = build_expo_notice(parsed)
    assert n["accent"] in ("blue", "purple", "green", "teal")

    g = build_games_notice({"new_total": 1, "new": [{"platform": "NS", "total": 10, "added": 1}],
                            "tools": [], "this_update": "2026-12-14", "last_update": "2026-12-13"})
    assert g["accent"] in ("blue", "purple", "green", "teal")

    items = build_expo_item_notices({"items": [{"record_id": "r1", "name": "某展", "venue": "馆",
                                                "city": "深圳", "fee": "免费",
                                                "start": 1796918400000, "end": 1803312000000,
                                                "open_flag": True}]})
    assert items[0]["accent"] in ("blue", "purple", "green", "teal")


def test_replay_outbox_reads_and_republishes(fake_http, fake_mqtt, tmp_paths, monkeypatch):
    """outbox 可人工重放（只读入口，不自动重放）。"""
    monkeypatch.setenv("HB_NOTICE_TOKEN", "tok")
    http = fake_http([(False, "HTTP 500")])
    fake_mqtt(1, "down")

    notifier.publish(_notice(), _cfg(tmp_paths))
    assert len(notifier.common.outbox_read(tmp_paths["outbox"])) == 1

    http.script = [(True, None)]
    fake_mqtt(0)
    r = notifier.replay_outbox(_cfg(tmp_paths))

    assert r["ok"] is True
    assert r["count"] == 1
    assert r["results"][0]["ok"] is True
    assert len(http.calls) == 3, "首次失败 2 次 + 重放 1 次"
