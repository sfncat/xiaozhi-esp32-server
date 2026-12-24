"""固定语音只读入口：通过 HIS InfoHub 的只读模板问答接口查已收录信息。

定位（docs/design/history/HIS信息中心统一接入与多消费方案-2026-12-17.md 评审修订版 v2 §5）：
- 只读、无副作用；不直连业务源（DS/AM/飞书/摩天轮等），只调 HIS InfoHub 的
  `/api/info/voice/answer` 固定模板入口，输出 ≤500 字口语；
- 不在插件里硬编码业务字段/kind 逻辑：kind 别名、字段模板与数据权限全在 HIS
  InfoHub 注册表与消费方令牌里，新增源/同 kind 源不改本插件；
- 配置只写地址与凭据环境变量名（规范 C10/C5）：`plugins.query_info.base_url`
  默认 `127.0.0.1:10098`（生产已启用），令牌从环境变量读，不写进配置文件/日志。
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import httpx

from config.logger import setup_logging
from plugins_func.register import Action, ActionResponse, ToolType, register_function

if TYPE_CHECKING:
    from core.connection import ConnectionHandler

TAG = __name__
logger = setup_logging()

DEFAULT_BASE_URL = "http://127.0.0.1:10098"
DEFAULT_TOKEN_ENV = "HIS_INFO_VOICE_TOKEN"
MAX_ANSWER_CHARS = 500
# 小模型常把“最近/有什么/今天”这类时间/语气词填进 keyword（参数语义是内容关键词）；
# 这些词对 HIS 的全字段子串检索是噪声，会在 category 已正确时把结果滤空（生产试跑实测）。
_FILLER_KEYWORDS = {
    "最近", "现在", "目前", "今天", "明天", "近期", "当前", "这两天",
    "有什么", "有哪些", "哪些", "什么", "新的", "最新", "好看",
}

QUERY_INFO_FUNCTION_DESC = {
    "type": "function",
    "function": {
        "name": "query_info",
        "description": "查询 HIS 收录的展览、文章、资讯、空气、待办。问天气或控制设备时不要调用。",
        "parameters": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": "类别，如展览、文章、空气、待办",
                },
                "keyword": {
                    "type": "string",
                    "description": "内容关键词，可选（不要填时间词）",
                },
            },
            "required": [],
        },
    },
}


def _plugin_config(conn):
    return conn.config.get("plugins", {}).get("query_info", {})


def _error_reply(message: str) -> ActionResponse:
    return ActionResponse(action=Action.ERROR, response=message)


@register_function("query_info", QUERY_INFO_FUNCTION_DESC, ToolType.SYSTEM_CTL)
async def query_info(
    conn: "ConnectionHandler",
    category: str | None = None,
    keyword: str | None = None,
):
    """查询 HIS InfoHub 已收录信息（只读）。"""
    cfg = _plugin_config(conn)
    base_url = str(cfg.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
    token_env = str(cfg.get("token_env") or DEFAULT_TOKEN_ENV)
    token = os.environ.get(token_env, "")
    if not token:
        logger.bind(tag=TAG).warning("InfoHub 查询未配置令牌环境变量 %s", token_env)
        return _error_reply("信息查询还没配置好，暂时查不了。")

    params = {}
    cat = category.strip() if isinstance(category, str) else ""
    if cat:
        params["kind"] = cat
    if isinstance(keyword, str) and keyword.strip():
        kw = keyword.strip()
        # 模型常把类别名/时间词重复填进 keyword；对已限定 kind 的查询这是噪声
        if kw not in _FILLER_KEYWORDS and kw != cat:
            params["q"] = kw
    if not params:
        return _error_reply("请告诉我想查哪类信息，比如展览或文章。")

    try:
        timeout_raw = cfg.get("timeout", 5.0)
        timeout = float(timeout_raw) if isinstance(timeout_raw, (int, float, str)) else 5.0
        timeout = max(1.0, min(timeout, 15.0))
    except (TypeError, ValueError):
        timeout = 5.0

    url = base_url + "/api/info/voice/answer"
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=min(3.0, timeout))
        ) as client:
            resp = await client.get(
                url,
                params=params,
                headers={"Authorization": f"Bearer {token}"},
            )
        if resp.status_code != 200:
            logger.bind(tag=TAG).error(
                "InfoHub 查询失败: HTTP %s", resp.status_code
            )
            return _error_reply("暂时查不到相关信息，请稍后再试。")
        try:
            body = resp.json()
        except (ValueError, TypeError) as exc:
            logger.bind(tag=TAG).error("InfoHub 返回非 JSON: %s", type(exc).__name__)
            return _error_reply("暂时查不到相关信息，请稍后再试。")
        if not isinstance(body, dict) or body.get("ok") is False:
            logger.bind(tag=TAG).error("InfoHub 返回异常结构")
            return _error_reply("暂时查不到相关信息，请稍后再试。")
        answer = body.get("answer")
        if not isinstance(answer, str) or not answer.strip():
            return _error_reply("没有找到相关内容。")
        answer = answer.strip()
        if len(answer) > MAX_ANSWER_CHARS:
            answer = answer[: MAX_ANSWER_CHARS - 1] + "…"
        return ActionResponse(action=Action.RESPONSE, result=None, response=answer)
    except httpx.HTTPError as exc:
        logger.bind(tag=TAG).error("InfoHub 查询请求失败: %s", type(exc).__name__)
        return _error_reply("暂时查不到相关信息，请稍后再试。")
    except Exception as exc:  # noqa: BLE001 —— 工具失败返回可读 ERROR，不向用户抛异常
        logger.bind(tag=TAG).error("InfoHub 查询异常: %s", type(exc).__name__)
        return _error_reply("暂时查不到相关信息，请稍后再试。")
