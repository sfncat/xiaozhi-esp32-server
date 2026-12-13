# OCR 服务调用（统一入口 = 222:20003）

**2026-12-13 起全家族统一走 222 的 RapidOCR 服务**：一个端口同时给 REST 和 MCP，契约与原 PaddleOCR 服务同款（接口不变）。

| 机器 | 地址 | 引擎 / 档位 | 密排截图耗时 | 显存 | 状态 |
|---|---|---|---|---|---|
| **222** | `http://192.168.5.222:20003` | RapidOCR PP-OCRv6 small-gpu（GPU） | ~1.1s | 532MB | ✅ 唯一在跑 |
| 231 | — | PaddleOCR（原 `:10201`） | — | — | ⛔ 已停（2026-12-13） |
| 58 | — | PaddleOCR（原 `:10201`） | — | — | ⛔ 已停（2026-12-13） |

- 231/58 的 `paddleocr.service` 已 `stop` + `disable`，`:10201` 不再监听；旧部署目录与文档仅留作历史。
- 端点：`GET /health`、`POST /ocr`、`POST /mcp`（同端口）。
- **引擎差异**：222 是 RapidOCR（ONNX），**不收 PDF**（返回 400 并说明）；图片的 `simple`/`detailed` 口径、置信度尾行、`No text detected` 与旧服务一致。
- 服务由 222 的 `hif-ocr.service` 托管（enabled + active）。

（耗时样本：1285×1009 密排 UI 截图，222 small-gpu 档实测 ~1.1s；旧 PaddleOCR 58 tiny 档为 ~3.2s。）

---

## 一、REST（应用直接调）

### curl

```bash
# 简单文本（默认）
curl -F "file=@/path/a.png" http://192.168.5.222:20003/ocr

# 详细（带置信度 / 文本框坐标）
curl -F "file=@/path/a.png" -F "output_mode=detailed" http://192.168.5.222:20003/ocr
```

### Python（requests）

```python
import requests

URL = "http://192.168.5.222:20003/ocr"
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
{"text": "第一行\n第二行\n...", "seconds": 1.14, "mode": "simple"}
```

`output_mode=detailed`：
```json
{
  "result": {
    "text": "...",
    "confidence": 0.98,
    "text_lines": [{"text": "第一行", "confidence": 0.99, "bbox": [[x1,y1],...]}]
  },
  "seconds": 1.14,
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
    "ocr-222": {
      "type": "http",
      "url": "http://192.168.5.222:20003/mcp"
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
    async with streamable_http_client("http://192.168.5.222:20003/mcp") as (read, write):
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
| `input_data` | 图片（**不支持 PDF**）。四种形式：`http(s)://` URL、**服务端**绝对路径、base64 字符串、`data:` URL |
| `output_mode` | `simple`（默认，纯文本+置信度）/ `detailed`（JSON） |
| `runtime_params` | 可选，管线参数 |

⚠️ **绝对路径是「服务端」的路径**：从别的机器调 222 时，`/tmp/a.png` 指的是 **222 上的** `/tmp/a.png`。跨机调用请用 URL 或 base64。

---

## 三、选型

- **唯一入口**：`http://192.168.5.222:20003`（231/58 的 PaddleOCR 已停）。
- **应用只会 HTTP** → REST `/ocr`。
- **agent / 已接 MCP 的客户端** → `/mcp`。
- 需要 PDF 解析 → 另找文档解析服务（222 不收 PDF）。
