# piper-tts — 本地 TTS 薄包装

把 piper 包成 **OpenAI 兼容**的 `/v1/audio/speech`，供 `main/xiaozhi-server` 的 `core/providers/tts/openai.py` 调用（`POST {model, input, voice, response_format, speed}` → wav 字节）。只做这一件事，不做会话、不做流式分句——那些在小智侧。

| 项 | 值 |
|---|---|
| 端口 | `PORT` 环境变量，默认 `23103`（现网值） |
| 模型 | `PIPER_MODEL` 环境变量，默认 `voices/zh_CN-huayan-medium.onnx`（**模型文件不入库**） |
| 依赖 | `piper-tts==1.8.0` / `fastapi==0.162.5` / `uvicorn==0.54.0`（见 `requirements.txt`） |
| 端点 | `POST /v1/audio/speech`、`GET /health` |

## 开发纪律

- **模型路径走环境变量**，不写死绝对路径；换音色只改 `PIPER_MODEL` + 重启，不改代码。
- **合成串行**：`synth_lock` 保护整段合成，CPU 推理加并发没有收益。不要改成线程池 / 异步并发。
- **采样率不动**：piper 原生 22.05k，重采样到 24k 由小智侧 pydub 负责；在 server 侧加一次重采样只会多一层失真。
- **文本归一化只做播报层**：`normalize_tts_text()` 只把 `60%` / `29℃` / `24~29` 转成中文读法，不改语义、不加断句。改这里要回归"29℃""60%""24~29度"三条。
- **端点配置化**：小智侧 `base_url` 必须是配置项，不要把这个服务的地址写进小智代码。
- 新增依赖或升级版本前先说明理由——`fastapi` 版本与主服务无共享，但升级要重测一遍播报。
