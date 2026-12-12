# tools/probe — 链路探针

不依赖 ESP32 / 浏览器 / 手机，直接用协议驱动服务端，用于"改完确认没坏"。

## ws_probe.py

走一遍完整语音链路：OTA → WS → `hello(format=pcm)` → `listen start` → 上行 16k s16le
→ `listen stop` → 收 `stt`/`llm`/`tts` → 收下行 24k s16le，打印时间线与各段耗时。

```bash
# 在仓库根执行；用 xiaozhi-server 的 venv（已装 websockets）
main/xiaozhi-server/.venv/bin/python tools/probe/ws_probe.py
main/xiaozhi-server/.venv/bin/python tools/probe/ws_probe.py --text "今天天气怎么样"
main/xiaozhi-server/.venv/bin/python tools/probe/ws_probe.py --pcm ./t16k.pcm --realtime 0
```

前置条件：

- server 在跑（默认 `http://127.0.0.1:23101/xiaozhi/ota/`，WS 由 OTA 返回）
- 不给 `--pcm` 时用 piper（默认 `http://127.0.0.1:23103/v1/audio/speech`）合成，需要 `ffmpeg`
- 鉴权未开时不需要 token；开了要自行在 URL 加 `authorization`

退出码：`0` = 收到下行音频，`1` = 没收到。

参数速查：

| 参数 | 默认 | 说明 |
|---|---|---|
| `--ota` | `http://127.0.0.1:23101/xiaozhi/ota/` | OTA 地址 |
| `--text` | `今天有什么要做的` | 要合成的问题 |
| `--pcm` | — | 现成 16k 单声道 s16le，给了就不合成 |
| `--device-id` / `--client-id` | `ws-probe-01` / `ws-probe` | 连接标识；上层逻辑不校验 |
| `--mode` | `manual` | `manual` 跳过 VAD，适合按键场景 |
| `--realtime` | `1` | 1=按 30ms 节奏发；0=尽快灌完 |
| `--wait` | `90` | `listen stop` 后最多等多久（首轮 ASR 冷加载要留够） |

## 已知限制

- 它验证的是**服务端**链路；麦克风、AEC、系统杀后台只能在真机上看。
- 上行帧固定 960B（30ms）。服务端上限 32000B/帧，超了直接丢。
- 首轮 ASR 冷加载约 4s，之后 ~0.35s；对比延迟时标明是第几轮。

背景与实测数据见 `docs/design/android-语音入口-实测.md`。
