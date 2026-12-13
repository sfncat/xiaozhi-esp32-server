#!/usr/bin/env python3
"""契约冒烟：对照 ref/CALL.md（58/231 现网同款口径）验证 RapidOCR 服务。

用法（先把服务起起来）：
  ./run_server.sh &
  .venv/bin/python test_server.py                                # 本机默认 10201
  RAPIDOCR_TEST_BASE=http://192.168.5.50:10201 .venv/bin/python test_server.py   # 跨机

覆盖：/health、/ocr simple、/ocr detailed、空图 No text detected、
      PDF 拒收、MCP 工具 ocr（服务端路径 + base64 两种输入）。
全绿退出码 0，任一失败非 0。
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.getenv("RAPIDOCR_TEST_BASE", "http://127.0.0.1:10201").rstrip("/")
HERE = os.path.dirname(os.path.abspath(__file__))
IMG = os.path.join(HERE, "ref", "Unifont点阵黑.png")

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    mark = "ok  " if cond else "FAIL"
    print(f"  [{mark}] {name}" + ("" if cond else f"  ← {detail[:160]}"))
    if not cond:
        FAILS.append(name)


def post_multipart(path: str, fields: dict[str, str], file_field: str | None = None,
                   filename: str = "a.png", file_bytes: bytes | None = None) -> tuple[int, dict]:
    """极简 multipart 构造（不引第三方依赖）。返回 (状态码, 解析后的 JSON)。"""
    boundary = "----rapidocrtest"
    parts: list[bytes] = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    if file_field:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
            f'filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
            + file_bytes + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)
    req = urllib.request.Request(
        BASE + path, data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"raw": raw.decode(errors="replace")}


def rest_tests() -> None:
    print("REST：")
    with urllib.request.urlopen(BASE + "/health", timeout=10) as r:
        h = json.loads(r.read())
    check("/health service=rapidocr", h.get("service") == "rapidocr", str(h))
    check("/health status=ok", h.get("status") == "ok", str(h))
    check("/health 带 mcp/rest 端点", h.get("mcp_endpoint") == "/mcp" and
          h.get("rest_endpoints") == ["/ocr"], str(h))

    img = open(IMG, "rb").read()

    code, d = post_multipart("/ocr", {"output_mode": "simple"}, "file",
                             os.path.basename(IMG), img)
    check("simple 200", code == 200, f"{code} {d}")
    check("simple 含 Confidence 尾行", "Confidence:" in d.get("text", "")
          and "text lines" in d.get("text", ""), d.get("text", "")[:120])
    check("simple 带 seconds/mode", isinstance(d.get("seconds"), (int, float))
          and d.get("mode") == "simple", str(d))

    code, d = post_multipart("/ocr", {"output_mode": "detailed"}, "file",
                             os.path.basename(IMG), img)
    res = d.get("result", {})
    lines = res.get("text_lines", [])
    check("detailed 200", code == 200, f"{code} {d}")
    check("detailed 有 text/confidence/text_lines",
          bool(res.get("text")) and isinstance(res.get("confidence"), (int, float))
          and len(lines) > 0, str(res)[:160])
    first = lines[0] if lines else {}
    check("text_lines 字段齐（text/confidence/bbox 4 数）",
          {"text", "confidence", "bbox"} <= set(first)
          and isinstance(first.get("bbox"), list) and len(first.get("bbox") or []) == 4,
          str(first))

    # 空图（纯白）→ 无文字
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (400, 200), "white").save(buf, format="PNG")
    code, d = post_multipart("/ocr", {"output_mode": "simple"}, "file", "blank.png", buf.getvalue())
    check("空图 → No text detected", code == 200 and d.get("text") == "No text detected", str(d))

    # PDF 拒收（契约差异，必须显式报错而不是 500）
    code, d = post_multipart("/ocr", {}, "file", "a.pdf", b"%PDF-1.4 fake")
    check("PDF → 400 且说明差异", code == 400 and "PDF" in str(d.get("error", "")), f"{code} {d}")


async def mcp_tests() -> None:
    print("MCP：")
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with streamable_http_client(f"{BASE}/mcp") as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            tools = await s.list_tools()
            names = [t.name for t in tools.tools]
            check("工具列表含 ocr", "ocr" in names, str(names))

            res = await s.call_tool("ocr", {"input_data": IMG, "output_mode": "simple"})
            txt = res.content[0].text if res.content else ""
            check("ocr(服务端路径) 返回带置信度文本", "text lines" in txt, txt[:160])

            b64 = base64.b64encode(open(IMG, "rb").read()).decode()
            res = await s.call_tool("ocr", {"input_data": b64, "output_mode": "detailed"})
            txt = res.content[0].text if res.content else ""
            try:
                payload = json.loads(txt)
                ok = "text_lines" in payload and len(payload["text_lines"]) > 0
            except json.JSONDecodeError:
                ok, payload = False, txt[:160]
            check("ocr(base64) detailed 可解析且有 text_lines", ok, str(payload))

            res = await s.call_tool("ocr", {"input_data": "/nonexistent/nope.png"})
            txt = res.content[0].text if res.content else ""
            check("ocr(坏路径) 给出可读错误", bool(txt.strip()), txt[:160])


def main() -> int:
    print(f"== RapidOCR 服务契约冒烟 @ {BASE} ==")
    rest_tests()
    asyncio.run(mcp_tests())
    print()
    if FAILS:
        print(f"FAIL {len(FAILS)} 项：{FAILS}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
