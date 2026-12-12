# Android 语音入口 — 实测记录（2026-12-12）

**一句话结论**：服务端**一行代码都不用改**就能接 Android——它已内建「裸 PCM」通道。真正的障碍全在客户端与传输层：浏览器/WebView 拿麦克风需要 **secure context**，而 `http://192.168.x.x` 不是。因此"手机浏览器直接开页面"这条路不通，"原生 App"和"HTTPS 反代 + 页面"才有意义。

本文只写**实际跑出来的东西**。三组实验都能复跑，命令见 §7。

---

## 1. 实验设计与结论

| 实验 | 手段 | 回答的问题 |
|---|---|---|
| A. 协议链 | `tools/probe/ws_probe.py`，等价原生客户端（同协议、无 Opus、无握手头） | 服务端能不能被非 ESP32 客户端驱动；每段延迟多少 |
| B. secure context | 无头 Chrome + CDP，对三个 URL 读 `isSecureContext` / `navigator.mediaDevices` | 手机浏览器开 `http://IP:8006` 到底能不能录音 |
| C. 真实页面 | 无头 Chrome 加载 `digital-human` 页面，假麦克风喂真实语音 wav | 现成页面能不能完成一次完整对话 |

结论汇总：

1. **协议层通**：OTA → WS → hello(pcm) → 上行 → ASR → LLM → TTS → 下行 PCM 全链路成功，三个问句都拿到了语音回复。
2. **浏览器层不通**：`http://192.168.5.231:8006` 的 `isSecureContext=false`、`navigator.mediaDevices=undefined`，页面**连麦克风 API 都拿不到**；同一页面的 `http://127.0.0.1:8006` 与自签 `https://192.168.5.231:8443` 都是 `true`。
3. **页面能跑通**：换成 HTTPS 后，现成页面完整跑通 6 轮对话（假音频循环导致重复），证明前端代码本身没问题。

---

## 2. 实验 A：协议链与延迟

### 2.1 握手事实

```
POST http://192.168.5.231:23101/xiaozhi/ota/    → 200
  {"websocket":{"url":"ws://192.168.5.231:23102/xiaozhi/v1/","token":""}}
```

`token` 为空 = 服务端鉴权未开（`server.auth.enabled` 缺省 false），**不需要智控台、不需要绑定码**（本地配置模式下 `need_bind=false`）。

客户端 hello 的 `audio_params.format="pcm"`，服务端回显：

```json
{"type":"hello","audio_params":{"format":"pcm","sample_rate":24000,"channels":1,"frame_duration":60}}
```

→ **上行 16k、下行 24k**，两端采样率不同，客户端必须自己处理（浏览器里靠 `AudioContext({sampleRate:16000})` + 重采样；Android 里 `AudioTrack` 直接按 24k 建）。

### 2.2 三轮实测耗时（相对 `listen stop`）

| 问句 | ASR | LLM 首字 | 首个下行音频 | 播报结束 | 备注 |
|---|---|---|---|---|---|
| 今天有什么要做的（**首次，模型冷加载**） | 4.03s | 2.49s | — | 12.18s | 首轮含 FunASR 初始化 |
| 客厅空气怎么样（预热） | **0.36s** | 1.40s | **2.12s** | 5.78s | |
| 今天天气怎么样（预热） | 0.31s | 1.98s | 2.62s | 8.69s | |

- 冷热差 10 倍量级（4.03s → 0.36s）。**首轮延迟不能当作常态指标**，评测要注明是第几轮。
- 首音频 2.1–2.6s：真实的语音对话体验下限，主要花在 ASR 收尾 + LLM 首 token + TTS 首句合成。
- 下行音频量：1.53s 语音问句 → 3.60s 回复（172800B @24k）；问天气那句 → 6.00s（288000B）。

### 2.3 协议约束（代码钉死，不是建议）

| 约束 | 位置 | 后果 |
|---|---|---|
| 上行单帧 ≤ 32000B（约 1s） | `core/connection.py:412` `_enqueue_pcm_uplink` | 超长帧**直接丢弃**并 warning；奇数尾字节被裁 |
| 上行必须偶数长度 s16le | 同上 | 否则丢最后 1 字节 |
| `listen start` 会清空音频缓冲 | `core/handle/textHandler/listenMessageHandler.py` | 重连后必须先 start 再发音频 |
| `mode=manual` 跳过 VAD | `core/providers/vad/silero.py:57` 直接 return True | 按键说话不需要服务端端点检测 |
| 空闲 120s 断开 | `close_connection_no_voice_time` 默认 120，另有 +60s 二道 | 手机必须重连或保活 |
| `enable_websocket_ping` 默认 false | `core/handle/textHandler/pingMessageHandler.py:26` | 此时客户端 ping **不刷新活跃时间**，发 ping 也没用 |

---

## 3. 实验 B：secure context 三点对照（本轮最关键）

无头 Chrome + CDP 读 `window.isSecureContext` / `typeof navigator.mediaDevices`：

| URL | `isSecureContext` | `navigator.mediaDevices` | `getUserMedia` | `audioWorklet` |
|---|---|---|---|---|
| `http://127.0.0.1:8006/index.html` | **true** | object | function | true |
| `http://192.168.5.231:8006/index.html` | **false** | **undefined** | n/a | **false** |
| `https://192.168.5.231:8443/index.html`（自签） | **true** | object | function | true |

含义很直接：

- 手机浏览器打开 `http://192.168.5.231:8006` → `navigator.mediaDevices` 是 `undefined`，`getUserMedia` 根本不存在，页面的"麦克风可用性检查"必然失败。
- `audioWorklet` 同时为 false，连降级的 `ScriptProcessor` 路径也受影响。
- **localhost 是例外**（`127.0.0.1` 被视为可信源），所以"在服务器本机浏览器里能跑"完全不能推广到手机。
- 自签 HTTPS 就够（Chrome 对证书错误页面仍给 secure context；手机需安装并信任该证书）。

### 3.1 连带的第二个坑：mixed content

实验 C 里，HTTPS 页面连 `ws://192.168.5.231:23102` 时 Chrome 打出：

```
Mixed Content: The page at 'https://...' attempted to connect to the insecure WebSocket endpoint 'ws://...'
Connecting to a non-secure WebSocket server from a secure origin is deprecated.
```

当前**仍放行**（否则实验 C 不会成功），但已被标记 deprecated。也就是说：如果走 HTTPS 路线，OTA(23101) 与 WS(23102) 迟早也得 TLS（反代或 wss 直出），否则某次 Chrome 升级就会断。这不是"可以不处理"的警告。

---

## 4. 实验 C：现成页面能不能跑通

无头 Chrome（`--use-fake-device-for-media-stream --use-file-for-fake-audio-capture=t16k.wav`）加载 `https://192.168.5.231:8443/index.html`，OTA 指向 23101，点"拨号"：

```
页面状态: {"secure":true,"md":"object","ota":"http://192.168.5.231:23101/xiaozhi/ota/","dialDisabled":false}
[SUCCESS] 麦克风可用性检查完成: 可用
[SUCCESS] 已连接到服务器: ws://192.168.5.231:23102/xiaozhi/v1/?device-id=3C%3AED%3A74%3A2B%3A8A%3A5D
[SUCCESS] 服务器握手成功，会话ID: 8ee36f04-...
<- tts/sentence_start 请您讲话，我准备好了。        ← 唤醒词回复
<- stt/ 今天有什么要做的？                        ← 假音频被识别
<- tts/sentence_start 今天没有特别的事情
```

22 秒内跑完 6 轮（假音频是循环播放的 1.9s 片段，VAD 一直判定"有人在说"，所以不断触发）。上下行二进制帧合计约 680KB / 280KB。**页面代码本身是好的**。

### 4.1 页面在手机上会坏的两处

| 问题 | 证据 | 影响 |
|---|---|---|
| 唤醒词桥指向 `ws://127.0.0.1:8006/wakeword-ws` | `index.html:212` 占位符、`js/ui/controller.js:548` | 手机上 `127.0.0.1` 是**手机自己**，桥必连不上；唤醒词功能在手机端完全不可用 |
| 页面默认 OTA 是 `http://127.0.0.1:8002/xiaozhi/ota/` | `index.html:182` | 8002 是智控台，本项目没跑；手机端必须手动改成 23101 |
| 连上后自动发 `listen detect(嘿，你好呀)` + `listen start(mode=auto)` | `js/core/network/websocket.js` `_sendWakeupMessages` | 会先触发唤醒词回复"请您讲话，我准备好了"，且进入 auto 模式（持续监听），手机上没有硬件 AEC 时容易自激 |

结论：**手机端应该用 `manual`（按键说话）+ 隐藏唤醒词区**，而不是照搬页面默认流程。

---

## 5. 顺带实测出的三个事实（对"信息中枢"这个目标更要紧）

同一套探针问了三句话，暴露的问题比协议本身重要：

| 问句 | 实际回复 | 真相 |
|---|---|---|
| 今天有什么要做的？ | 「今天没有特别的事情」 | **没有任何日程工具**。服务端日志 `当前支持的函数列表: ['handle_exit_intent', 'get_weather']`，DailyStack 未接入 → 纯幻觉 |
| 客厅空气怎么样？ | 「客厅空气目前状况良好，没有明显污染」 | AirMonitor `/api/forecast/latest` **有 `aqi:28`**，但 `build_airmonitor_report()` 只格式化 `weather/temp/rain_probability`，**AQI 被丢掉** → LLM 没有数据，只能编（这次碰巧编对） |
| 今天天气怎么样？ | 「今天深圳天气阴天，气温17~21℃，降水概率0%」 | **真数据**，与接口 `weather=阴, temp 16.66~21.1, rain 0.0` 完全对上 → 注入链路是通的 |

因此：

- "语音问天气"是当前唯一**从数据到语音都对**的链路；
- "语音问空气"是**链路通、内容假**——差一行格式化；
- "语音问日程"是**链路通、能力无**——差一个插件。

这三条合起来正好说明：现在缺的不是语音通道，是**数据侧**。

---

## 6. 三条路线与建议

| 路线 | 做法 | 实际代价 | 判断 |
|---|---|---|---|
| **A. 页面 / WebView 包壳** | 自签 HTTPS + 反代；页面用 `manual` 模式，去掉唤醒词区 | 要在 23101/23102 前加 TLS（否则 mixed content 迟早断）；手机装 CA | 能做，但"自签证书 + 装 CA"在家庭多设备场景比想象中重 |
| **B. 原生 App** | OkHttp WS + `AudioRecord`(16k) + `AudioTrack`(24k) + 前台服务 | 不受 secure context 限制，也不需要 CA；3–5 天 | **推荐**。协议已由实验 A 证明可行，客户端代码量小 |
| **C. MQTT + UDP** | 需部署 `mqtt_gateway`/`udp_gateway` | 更长，且要先解决 UDP 加密与鉴权 | 只有要走出外网 4G 时才值得 |

选 B 的理由不是"原生更好"，而是实验 B 的结果：**浏览器路线的第一道门（secure context）就得靠自签证书绕过，而证书在手机上要手动信任**。原生 App 把这道门整个拿掉了。

### 6.1 原生客户端最小实现清单（据实测）

> 2026-12-12：已按 B 路线立了 demo 开工文档 → `client-demo-规划.md`（范围、状态机、线程模型、Android 四个坑、验收、降级路径）。本节清单仍是最底层的协议事实来源。

1. 不用 OTA 也能连：直接 `ws://192.168.5.231:23102/xiaozhi/v1/?device-id=xxx&client-id=xxx`（鉴权未开）。
2. 发 hello：`{"type":"hello","audio_params":{"format":"pcm","sample_rate":16000,"channels":1,"frame_duration":60}}`。
3. 上行 `AudioRecord`：16k / 单声道 / s16le，每次 ≤ 32000B（建议 960B=30ms）。
4. 按键开始：`{"type":"listen","state":"start","mode":"manual"}`；松手：`{"type":"listen","state":"stop"}`。
5. 下行按 **24k** 建 `AudioTrack`，写裸 PCM。
6. 打断：`{"type":"abort"}`。
7. 保活：把服务端 `enable_websocket_ping` 改成 true 再每 30s 发 ping；否则实现"收到 close 就重连"。

---

## 7. 复跑方式

```bash
# 依赖：server 在跑（23101/23102），piper 在跑（23103），ffmpeg 可用
cd /home/kali/workspace/homeinfoserver
main/xiaozhi-server/.venv/bin/python tools/probe/ws_probe.py                              # 默认问"今天有什么要做的"
main/xiaozhi-server/.venv/bin/python tools/probe/ws_probe.py --text "今天天气怎么样"
main/xiaozhi-server/.venv/bin/python tools/probe/ws_probe.py --pcm ./t16k.pcm --realtime 0 # 已有 pcm，尽快灌完
```

退出码 `0` = 收到下行音频（链路通），`1` = 没收到。脚本会自动用 piper 合成语音再转 16k，无需自备素材。

secure context 与页面实验的一次性脚本在 `.tmp/probe/`（不入库：`secure_context.py` / `browser_probe.py` / `https_static.py`）。它们依赖本机 `/usr/bin/google-chrome`，换机器要改路径。

---

## 8. 验收门槛（做客户端时照这个判）

| # | 门槛 | 判据 |
|---|---|---|
| 1 | 按键说话能出文字 | 松手后 ≤ 1.5s 收到 `stt` 事件（预热状态） |
| 2 | 首音频 ≤ 3s | `listen stop` → 首个二进制下行帧 |
| 3 | 播报期间能打断 | 发 `abort` 后 1s 内不再有音频帧 |
| 4 | 连续 5 轮不崩 | 5 轮问答后连接仍活、无内存增长 |
| 5 | 空闲 3 分钟自动恢复 | 超过 120s 断开后，下一次按键能自动重连并成功一轮 |
| 6 | 半双工不啸叫 | 外放播报时上行不产生自触发（必要时播报期间暂停录音） |

---

## 9. 没做的

- **没有真机验证**。手机上的麦克风增益、AEC、系统杀后台都只能上机才知道；本文所有结论来自无头 Chrome（假音频）与协议探针。
- **没有验证 TLS 反代方案**。自签 HTTPS 只用于证明 secure context 可以恢复，没做 23101/23102 的 wss 反代。
- **没有验证 MQTT/UDP 网关**。
- 实验 C 的 6 轮重复是假音频循环播放造成的，不代表真实用户会连续触发；真实手机上是 VAD 判定，需上机复测。
