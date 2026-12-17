"""query_info 固定只读语音入口的离线测试（假 HTTP，不联网、不碰真实令牌）。"""
from __future__ import annotations

import httpx
import pytest

from plugins_func.functions import query_info as query_module
from plugins_func.register import Action, ToolType, all_function_registry


class FakeResponse:
    def __init__(self, status_code=200, payload=None, json_error=None):
        self.status_code = status_code
        self.payload = payload
        self.json_error = json_error

    def json(self):
        if self.json_error is not None:
            raise self.json_error
        return self.payload


class FakeAsyncClient:
    requests = []
    responder = None
    init_kwargs = {}

    def __init__(self, *args, **kwargs):
        FakeAsyncClient.init_kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def get(self, url, params=None, headers=None):
        FakeAsyncClient.requests.append(
            {"url": url, "params": params, "headers": headers}
        )
        return FakeAsyncClient.responder(url, params, headers)


@pytest.fixture
def fake_http(monkeypatch):
    FakeAsyncClient.requests = []
    FakeAsyncClient.responder = lambda url, params, headers: FakeResponse(
        payload={"ok": True, "answer": "城市摄影年展（2026-12-17 至 2026-12-31）"}
    )
    FakeAsyncClient.init_kwargs = {}
    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)
    return FakeAsyncClient


class FakeConn:
    def __init__(self, plugins=None):
        self.config = {"plugins": plugins or {}}


def _conn(**plugin_cfg):
    base = {"base_url": "http://unit-info", "token_env": "TEST_INFO_VOICE_TOKEN"}
    base.update(plugin_cfg)
    return FakeConn({"query_info": base})


def test_tool_metadata_and_registration():
    desc = query_module.QUERY_INFO_FUNCTION_DESC["function"]
    assert desc["name"] == "query_info"
    assert len(desc["description"]) <= 80
    assert "不要调用" in desc["description"]
    item = all_function_registry.get("query_info")
    assert item is not None
    assert item.type == ToolType.SYSTEM_CTL
    assert len(item.description["function"]["parameters"]["properties"]) == 2


async def test_query_success_uses_fixed_rest_entry_and_bearer(monkeypatch, fake_http):
    monkeypatch.setenv("TEST_INFO_VOICE_TOKEN", "voice-secret")
    fake_http.responder = lambda url, params, headers: FakeResponse(
        payload={"ok": True, "answer": "城市摄影年展，南山区创意园 B 馆。", "count": 1}
    )

    res = await query_module.query_info(_conn(), category="展览", keyword="摄影")

    assert res.action == Action.RESPONSE
    assert res.response == "城市摄影年展，南山区创意园 B 馆。"
    assert res.result is None
    req = fake_http.requests[0]
    assert req["url"] == "http://unit-info/api/info/voice/answer"
    assert req["params"] == {"kind": "展览", "q": "摄影"}
    assert req["headers"]["Authorization"] == "Bearer voice-secret"
    timeout = fake_http.init_kwargs["timeout"]
    assert timeout.connect <= 3.0 and timeout.read <= 15.0


async def test_custom_token_env_is_supported(monkeypatch, fake_http):
    monkeypatch.setenv("CUSTOM_VOICE_TOKEN", "custom-secret")
    res = await query_module.query_info(
        _conn(token_env="CUSTOM_VOICE_TOKEN"), keyword="艺术展"
    )
    assert res.action == Action.RESPONSE
    assert fake_http.requests[0]["headers"]["Authorization"] == "Bearer custom-secret"


async def test_missing_token_skips_request_and_returns_error(monkeypatch, fake_http):
    monkeypatch.delenv("TEST_INFO_VOICE_TOKEN", raising=False)
    res = await query_module.query_info(_conn(), category="展览")
    assert res.action == Action.ERROR
    assert "暂时" in res.response or "没配置" in res.response
    assert fake_http.requests == []


async def test_empty_params_returns_error_without_request(fake_http, monkeypatch):
    monkeypatch.setenv("TEST_INFO_VOICE_TOKEN", "voice-secret")
    res = await query_module.query_info(_conn(), category="  ", keyword="")
    assert res.action == Action.ERROR
    assert "展览" in res.response or "哪类" in res.response
    assert fake_http.requests == []


async def test_http_error_returns_error_not_raise(monkeypatch, fake_http):
    monkeypatch.setenv("TEST_INFO_VOICE_TOKEN", "voice-secret")

    def boom(url, params, headers):
        raise httpx.ConnectError("down")

    fake_http.responder = boom
    res = await query_module.query_info(_conn(), category="展览")
    assert res.action == Action.ERROR
    assert "暂时" in res.response


async def test_non_200_non_json_and_bad_schema(monkeypatch, fake_http):
    monkeypatch.setenv("TEST_INFO_VOICE_TOKEN", "voice-secret")
    fake_http.responder = lambda url, params, headers: FakeResponse(status_code=503)
    res = await query_module.query_info(_conn(), category="展览")
    assert res.action == Action.ERROR

    fake_http.responder = lambda url, params, headers: FakeResponse(
        json_error=ValueError("not json")
    )
    res = await query_module.query_info(_conn(), category="展览")
    assert res.action == Action.ERROR

    fake_http.responder = lambda url, params, headers: FakeResponse(
        payload={"ok": False, "error": {"code": "FORBIDDEN"}}
    )
    res = await query_module.query_info(_conn(), category="展览")
    assert res.action == Action.ERROR


async def test_filler_time_keyword_is_dropped_not_sent_as_q(monkeypatch, fake_http):
    """生产实测：问「最近有什么展览」模型会填 keyword=最近；不能把时间词当内容关键词滤空。"""
    monkeypatch.setenv("TEST_INFO_VOICE_TOKEN", "voice-secret")
    res = await query_module.query_info(_conn(), category="展览", keyword="最近")
    assert res.action == Action.RESPONSE
    assert fake_http.requests[0]["params"] == {"kind": "展览"}

    fake_http.requests = []
    res = await query_module.query_info(_conn(), category="空气", keyword="空气")
    assert res.action == Action.RESPONSE
    assert fake_http.requests[0]["params"] == {"kind": "空气"}

    fake_http.requests = []
    res = await query_module.query_info(_conn(), category="展览", keyword="城市摄影")
    assert res.action == Action.RESPONSE
    assert fake_http.requests[0]["params"] == {"kind": "展览", "q": "城市摄影"}


async def test_empty_and_long_answer_handling(monkeypatch, fake_http):
    monkeypatch.setenv("TEST_INFO_VOICE_TOKEN", "voice-secret")
    fake_http.responder = lambda url, params, headers: FakeResponse(
        payload={"ok": True, "answer": "   "}
    )
    res = await query_module.query_info(_conn(), category="展览")
    assert res.action == Action.ERROR
    assert "没有找到" in res.response

    fake_http.responder = lambda url, params, headers: FakeResponse(
        payload={"ok": True, "answer": "长" * 900}
    )
    res = await query_module.query_info(_conn(), category="展览")
    assert res.action == Action.RESPONSE
    assert len(res.response) == query_module.MAX_ANSWER_CHARS
    assert res.response.endswith("…")
