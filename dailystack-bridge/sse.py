#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DailyStack SSE 订阅客户端（只读）。

DS 1.9.2 起提供 ``GET /api/sync/events?databaseId=<id>&since=<seq>`` 长连接推送，
帧与 ``pull.changes[]`` 同形（DS ``server.py:963-989`` 的 log_change 广播、
``:2227-2251`` 的 replay 补 data / naturalKey）。
DS 1.9.6 起该端点支持可选 ``kind`` 查询参数（``todo`` / ``note`` / ``*``），
DB_PLAN 的「待办 / 记录」可分开订阅 —— 本项目只订 ``kind=todo``。

**HIS 侧只把 SSE 当闹钟**：收到 ``change`` 帧只标记该库 dirty，落盘仍由 pull 完成。
原因：DS 的 ``log_change`` 在读不到记录内容时会退化成**无 data 的骨架帧**
（``server.py:988-990`` 的 ``except: pass``），直接拿帧落盘会写出 payload 全空的
upsert —— 需求单 09 §一 S2 记录过这个坑；D-4 修的是正常路径，异常路径仍是骨架。
因此「pull 是唯一真相源」这条口径在 SSE 模式下继续成立。

控制帧语义（DS 指南 v1.4 §2）：

| 帧 | 触发 | 客户端动作 |
|---|---|---|
| ``change`` | 有变更 | 标记该库 dirty → 由 pull 落盘 |
| ``gap`` | replay 超 256 / 队列溢出 | 立刻 pull 追平，然后重连 |
| ``bye`` | 连接满 10 分钟正常轮换 | 带当前位点重连 |
| ``revoked`` | 令牌被吊销（≤30s 内感知） | **停止重连**，交人工处理 |
| ``: ping`` | 30s 空闲保活（注释帧） | 忽略 |

只用标准库（urllib）；不读凭据（Bearer 由调用方传入）。
"""
import collections
import json
import urllib.parse
import urllib.request

FRAME_CHANGE = "change"
FRAME_GAP = "gap"
FRAME_BYE = "bye"
FRAME_REVOKED = "revoked"

#: 帧名 → 是否表示「这条连接该结束了」
TERMINAL_FRAMES = (FRAME_GAP, FRAME_BYE, FRAME_REVOKED)

SseFrame = collections.namedtuple("SseFrame", ["name", "data", "id", "retry"])


# ------------------------------------------------------------------ parsing ---
def _as_text(raw):
    """HTTPResponse 迭代出的是 **bytes** 行，统一转成 str。"""
    if isinstance(raw, (bytes, bytearray)):
        return raw.decode("utf-8", "replace")
    return raw


def parse_frame(block):
    """把一个 SSE 事件块（若干行）解析成 :class:`SseFrame`；注释块返回 None。

    块内语法按 SSE 规范：``field: value``（冒号后可有一个空格），
    ``data`` 多行用 ``\\n`` 连接，空行是事件边界，``:`` 开头是注释。
    """
    name = None
    data_lines = []
    event_id = None
    retry = None
    for raw in block:
        line = _as_text(raw).rstrip("\n").rstrip("\r")
        if line.startswith(":"):
            continue  # 注释帧（如 ": ping" 保活）
        field, sep, value = line.partition(":")
        if not sep:
            continue
        if value.startswith(" "):
            value = value[1:]
        if field == "event":
            name = value
        elif field == "data":
            data_lines.append(value)
        elif field == "id":
            event_id = value
        elif field == "retry":
            retry = int(value) if value.isdigit() else None
    if name is None and not data_lines:
        return None  # 只有 retry 之类的空块
    return SseFrame(name=name or "message", data="\n".join(data_lines),
                    id=event_id, retry=retry)


def iter_frames(lines):
    """把行迭代器切成 SSE 事件块并逐帧产出（行可以是 bytes 或 str）。"""
    block = []
    for raw in lines:
        line = _as_text(raw).rstrip("\n").rstrip("\r")
        if line == "":
            frame = parse_frame(block)
            block = []
            if frame is not None:
                yield frame
            continue
        block.append(raw)
    if block:
        frame = parse_frame(block)
        if frame is not None:
            yield frame


def frame_payload(frame):
    """把帧的 data 解析成 dict；不是合法 JSON 就返回 None。"""
    try:
        obj = json.loads(frame.data)
    except (ValueError, TypeError):
        return None
    return obj if isinstance(obj, dict) else None


# ---------------------------------------------------------------- streaming ---
def _default_opener(req, timeout):
    return urllib.request.urlopen(req, timeout=timeout)


class SseStream:
    """一条 SSE 长连接。

    ``frames()`` 逐帧产出；连接正常结束（服务端 bye 后关闭）时静默返回，
    网络异常 / 读超时会抛出去，由调用方决定退避重连策略。

    ``kind`` 可选（DS 1.9.6+）：DB_PLAN 只订 ``kind=todo`` 时带上，
    服务端只推该子类型的变更（delete 帧照旧全推）。
    """

    def __init__(self, base_url, token, database_id, since, timeout=90.0,
                 opener=None, kind=None):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.database_id = database_id
        self.since = int(since)
        self.timeout = float(timeout)
        self.kind = (str(kind).strip() if kind else "") or None
        self._opener = opener or _default_opener

    def url(self):
        query = urllib.parse.urlencode({
            "databaseId": self.database_id,
            "since": self.since,
        })
        if self.kind:
            query += "&kind=" + urllib.parse.quote(self.kind)
        return "%s/api/sync/events?%s" % (self.base_url, query)

    def request(self):
        req = urllib.request.Request(self.url(), method="GET", headers={
            "Authorization": "Bearer " + self.token,
            "Accept": "text/event-stream",
        })
        return req

    def frames(self):
        resp = self._opener(self.request(), timeout=self.timeout)
        try:
            for frame in iter_frames(resp):
                yield frame
        finally:
            try:
                resp.close()
            except Exception:  # noqa: BLE001 关闭失败不影响主流程
                pass


__all__ = [
    "FRAME_CHANGE", "FRAME_GAP", "FRAME_BYE", "FRAME_REVOKED", "TERMINAL_FRAMES",
    "SseFrame", "SseStream", "parse_frame", "iter_frames", "frame_payload",
]
