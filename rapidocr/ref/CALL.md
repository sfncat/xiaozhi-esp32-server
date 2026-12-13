# PaddleOCR 服务调用（231 / 58 同标准）

两台机器跑的是**同一套服务**：一个端口同时给 REST 和 MCP。

| 机器 | 本机地址 | 跨机地址 | CPU 线程 | 密排截图耗时 | 内存 |
|---|---|---|---|---|---|
| **231** | http://127.0.0.1:10201 | http://192.168.5.231:10201 | 8 | ~6.7s | 732MB |
| **58** | http://127.0.0.1:10201 | http://192.168.5.58:10201 | 16 | ~3.2s | 708MB |

> **222（RapidOCR small-gpu）用 `20003`，不要照抄 10201**：`http://192.168.5.222:20003`（`/ocr`、`/mcp`、`/health` 同端口）。2026-12-13 起 222 的 `10201` 已不监听，由 `hif-ocr.service` 托管。契约与 231/58 同款，引擎是 RapidOCR（ONNX）而非 Paddle。

（耗时样本：1285×1009 密排 UI 截图，fast/tiny 档；58 更快，缺资源时用 58。）

端点：`GET /health`、`POST /ocr`、`POST /mcp`

---

## 一、REST（应用直接调）

### curl

```bash
# 简单文本（默认）
curl -F "file=@/path/a.png" http://192.168.5.58:10201/ocr

# 详细（带置信度 / 文本框坐标）
curl -F "file=@/path/a.png" -F "output_mode=detailed" http://192.168.5.58:10201/ocr
```

### Python（requests）

```python
import requests

URL = "http://192.168.5.58:10201/ocr"
with open("a.png", "rb") as f:
    r = requests.post(URL, files={"file": f}, timeout=120)
r.raise_for_status()
d = r.json()
print(d["text"])        # 多行文本，行之间用 \n
print(d["seconds"])     # 本次耗时
```

### 返回结构

`output_mode=simple`（默认）：
```json
{"text": "第一行\n第二行\n...", "seconds": 3.19, "mode": "simple"}
```

`output_mode=detailed`：
```json
{
  "result": {
    "text": "...",
    "confidence": 0.98,
    "text_lines": [{"text": "第一行", "confidence": 0.99, "bbox": [[x1,y1],...]}]
  },
  "seconds": 3.19,
  "mode": "detailed"
}
```

无文字时 `text` 为 `"No text detected"`。

---

## 二、MCP（agent / MCP 客户端）

### 客户端配置（Claude Desktop / Cursor / Cline 等）

```json
{
  "mcpServers": {
    "paddleocr-58": {
      "type": "http",
      "url": "http://192.168.5.58:10201/mcp"
    },
    "paddleocr-231": {
      "type": "http",
      "url": "http://192.168.5.231:10201/mcp"
    }
  }
}
```

老格式客户端用 `"transport": "streamable-http"`；只要指向 `/mcp` 即可。

### Python（官方 mcp SDK）

```python
import asyncio
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

async def main():
    async with streamable_http_client("http://192.168.5.58:10201/mcp") as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            tools = await s.list_tools()
            print([t.name for t in tools.tools])          # ['ocr']
            res = await s.call_tool("ocr", {
                "input_data": "/tmp/a.png",               # 服务端路径 / URL / base64
                "output_mode": "simple",
            })
            print(res.content[0].text)

asyncio.run(main())
```

### 工具 `ocr` 入参

| 参数 | 说明 |
|---|---|
| `input_data` | 图片或 PDF。四种形式：`http(s)://` URL、**服务端**绝对路径、base64 字符串、`data:` URL |
| `output_mode` | `simple`（默认，纯文本+置信度）/ `detailed`（JSON） |
| `runtime_params` | 可选，管线参数 |

⚠️ **绝对路径是「服务端」的路径**：从 231 调 58 时，`/tmp/a.png` 指的是 **58 上的** `/tmp/a.png`。跨机调用请用 URL 或 base64。

---

## 三、选型建议

- **要快 / 要省资源** → 58（3.2s，16 线程）
- **231 本机应用** → 用 127.0.0.1，省一跳
- **应用只会 HTTP** → REST `/ocr`
- **agent / 已接 MCP 的客户端** → `/mcp`
