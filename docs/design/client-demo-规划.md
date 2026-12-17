# Client Demo 规划（开工文档 · demo 已到 0.3.3，验收过完）

> **2026-12-17 后续方案**：demo 之后的合一形态（与 control 客户端、HB 展示端合并为 Android/HarmonyOS 双端应用 + HB 多终端管理）已另出规划稿 `合一客户端与HB多终端方案-2026-12-17.md`；§十的「demo 独立建、后续合入 control」方向不变，合并形态以新文档为准。**2026-12-17 已先把 Android 语音模块合入 `HomeMedia/control/client/android`（voiceentry 0.3.3 的协议/状态机/音频原样移植，构建过、未真机复测、未发版）；本 demo 继续作协议与回归基线，暂未退役。**

> **2026-12-15 端口变更**：语音服务已从 231 迁到 vip100，**WebSocket = `ws://192.168.5.230:10095/xiaozhi/v1/`**；**OTA 10094 当前关闭**（无 P4/C5）。本文与 `android-语音入口-实测.md` 里的 `23101/23102/23103` 是迁移前实测值；Android demo 若要复跑，需直连 10095，或临时把 `http_port` 改回 10094 再走 OTA。

> 目的：把「Android 手机当语音入口」从**协议已证明**推进到**手上能按一下说话、看到文字、听到回答**。
> 本文只定范围、形态、验收与已知坑，不写业务代码。协议事实全部来自 `docs/design/android-语音入口-实测.md`（2026-12-12 实跑），不重复论证。

## 一、交接状态（开工前先看这段）

| 项 | 状态 |
|---|---|
| **demo 进度** | `client/android/` 已建，**0.1.0 空壳出 APK**：连 23102 + hello 回显 + 二进制帧计数；0.2.0 录放音待做（里程碑见该目录 README） |
| 服务端 | `voiceserver` / `voiceserver-piper` 均 active；23101(HTTP/OTA) / 23102(WS) / 23103(Piper) 都在监听 |
| 链路 | `tools/probe/ws_probe.py` 刚刚复跑通过：`stt=0.23s, llm=1.86s, first_audio=2.02s` |
| 开发副本 | `workspace/homeinfoserver`，分支 `my_version`；demo 建到 0.3.3 的提交是 `d2d59d98` |
| 测试基线 | `uv run pytest -q` → 383 passed / 5 skipped |
| **会消失的** | 本会话起的 `:8006`（digital-human 页面）与 `:8443`（自签 HTTPS）是临时进程，**会话结束即失效**；下个会话要复现页面实验得重启，命令见实测文档 §7 |

开工第一件事不是写代码，是跑一次探针确认服务端还活着：

```bash
cd /home/kali/workspace/homeinfoserver
main/xiaozhi-server/.venv/bin/python tools/probe/ws_probe.py --text "你好"
# 退出码 0 = 收到下行音频；非 0 先去查 voiceserver，不要开始调客户端
```

## 二、Demo 的定义与边界

**要的（验收即演示）**：手机上装一个 APK，按住按钮说话 → 屏幕上出现识别文字 → 松手后听到语音回答 → 播报中能按一下打断。

**明确不要**（这些进 v1，不进 demo）：

| 不做 | 理由 |
|---|---|
| 唤醒词 | 服务端唤醒词桥写死 `127.0.0.1`，页面方案在手机上必然失效；手机端要 KWS 是另一条线（sherpa-onnx），与语音链路解耦 |
| AEC 调优 | demo 用**半双工**：播报时停止录音。零调参即可不啸叫，且不影响"证明链路"这个目标 |
| 前台服务 / 保活 | demo 允许"锁屏/切后台会断"。前台服务（`FOREGROUND_SERVICE_MICROPHONE` + 通知 + 国产 ROM 白名单）是 v1 的活 |
| TLS / wss | 局域网明文足够；给 23101/23102 加 TLS 反代是独立决策，会牵连所有客户端 |
| 多设备 / 设备注册 | 服务端是本地配置模式（无 `manager-api.url`），`need_bind=False`，任意 device-id 可连 |
| UI 美化、历史记录、设置页 | demo 只有一个按钮一块文字区 |

**不做业务侧改动**：demo 期间服务端一行代码都不改。要改的只有 `data/.config.yaml`（可选，见 §六.4）。

## 三、本机构建环境（2026-12-12 实测，非推测）

| 组件 | 实情 | 结论 |
|---|---|---|
| JDK | `openjdk 21.0.13.1`（Ubuntu 24.04） | AGP 8.3 要求 JDK 17+，✅ |
| Android SDK | **两处完整 SDK**：`/home/kali/workspace/Android`（platforms 33/36，build-tools 34.0.0/36.0.0）、`/home/kali/android-sdk`（platforms 35/36） | ✅ 不用下载 platform |
| `/usr/lib/android-sdk` | 只有 `build-tools/debian` 占位 + platform-tools | ❌ 不能当 SDK 根 |
| Gradle | 无全局 `gradle`，但 `~/.gradle/wrapper/dists` 已有 **gradle-8.5-bin / 8.5-all / 8.11.1**（缓存 3.1G） | ✅ 用 wrapper，不联网下载发行版 |
| 网络 | `repo.maven.apache.org` 200、`dl.google.com` 200 | ✅ 依赖可拉 |
| adb | `/usr/bin/adb` 35.0.0 | ✅ 可装可调试 |
| 参考工程 | `workspace/flipclock-android-V2`（AGP 8.3.0 / compileSdk 33 / gradle 8.5 wrapper / `local.properties` 指 `workspace/Android`） | ✅ **直接抄它的工程骨架**，省掉配 build 的时间 |

结论：**本机能出 APK**，不需要 Windows 或 Android Studio。`local.properties` 写 `sdk.dir=/home/kali/workspace/Android`。

## 四、工程形态

目录：`client/android/`（新子项目；建目录的同一次提交里，在 `AGENTS.md`「子项目清单」登记一行 + 写 `client/android/README.md` 的「开发纪律」节，否则算未完成）。

选型：**Kotlin + 单 Activity + OkHttp WebSocket**，不引 Compose（多一套依赖与版本约束，demo 用不上），布局用 XML + 一个 `Button` 一个 `TextView`。

依赖只加两个（`uv` 那套管不到 Gradle，按 Kotlin 惯例写 `libs.versions.toml`）：

- `com.squareup.okhttp3:okhttp`（WS 客户端，别用 `java.net.http`——Android 上不可用）
- `androidx.appcompat` / `androidx.core`（`ActivityCompat.requestPermissions` 用）

### 4.1 状态机（照这个实现，别自创）

```
IDLE ──连接──► CONNECTING ──收到 hello──► READY
                │                          │
                └─失败─► ERROR ──重试──► CONNECTING
                                           │
                            ┌──按下──► RECORDING ──松手──► WAITING
                            │                                │
                            └──‹── tts stop ── PLAYING ◄── stt ─┘
```

四条硬规则：

1. **hello 必须在连上后立刻发**，格式 `{"type":"hello","audio_params":{"format":"pcm","sample_rate":16000,"channels":1,"frame_duration":60}}`；服务端回的 hello 里 `sample_rate` 是 **24000**，那是下行值，别拿去改上行。
2. 按下发 `{"type":"listen","state":"start","mode":"manual"}`，松手发 `{"type":"listen","state":"stop"}`。`mode:"manual"` 时服务端跳过 VAD（`core/providers/vad/silero.py:57` 直接 return True），所以**不需要静音检测**。
3. 打断发 `{"type":"abort"}`，同时**本地立即**清空播放队列并 `AudioTrack.flush()`；不本地清的话会继续播已缓冲的音频，看起来像"打断失败"。
4. 收到 `tts` 的 `stop` 才回 `READY`；收到 close 或 60s 无音频也要能退出播放态（服务端空闲 120s 会断，详见 §六.3）。

### 4.2 线程模型（三线程 + 一个队列）

| 线程 | 职责 |
|---|---|
| 主线程 | UI、按钮状态、把 `stt`/`tts` 文本贴到 TextView |
| OkHttp WS 回调线程 | 解析文本帧（hello/stt/tts/llm/abort）；二进制帧**只入队**，不直接写 AudioTrack |
| 录音线程 | `AudioRecord.read` 循环 → `ws.send(ByteString)`；`RECORDING` 才有 |
| 播放线程 | `ArrayDeque<ByteArray>` + 条件变量；从队列取 → `AudioTrack.write`；`abort` 时清队列 |

队列必须有上界（比如 200 帧 ≈ 12s），否则 `abort` 前的缓冲会让"打断"延迟到秒级。

### 4.3 音频参数（两端不一致是最大的坑）

| 方向 | 采样率 | 格式 | 单帧 |
|---|---|---|---|
| 上行 `AudioRecord` | **16000** Hz 单声道 | s16le | 960B = 30ms（≤32000B，服务端会裁奇数尾字节） |
| 下行 `AudioTrack` | **24000** Hz 单声道 | s16le | 服务端发 2880B = 60ms |

**用 16k 播 24k 数据会快 1.5 倍**（音调偏高、语速加快），这是这类客户端最常见的 bug，实测里服务端回的就是 24000。

## 五、协议事实（照抄，不必回查）

```text
WS  ws://192.168.5.231:23102/xiaozhi/v1/?device-id=demo-phone&client-id=demo-phone
    device-id 走 query（浏览器/OkHttp 设自定义头都不可靠；服务端 websocket_server.py:86-110 支持这条路径）
鉴权 无。OTA 返回 token:""，本地配置模式不校验设备
hello 客户端 {"type":"hello","audio_params":{"format":"pcm","sample_rate":16000,"channels":1,"frame_duration":60}}
      服务端 {"type":"hello","session_id":"…","audio_params":{"sample_rate":24000,…}}
上行  binary 裸 PCM，16k s16le
下行  binary 裸 PCM，24k s16le
事件  stt / llm / tts(state=start|sentence_start|stop) / abort / iot / mcp
```

OTA 只在**需要拿 ws 地址**时才用：`POST http://192.168.5.231:23101/xiaozhi/ota/` 带 `Device-Id`/`Client-Id` 头，返回 `{"websocket":{"url":…,"token":""}}`。demo 直接把地址写进配置即可，跳过 OTA。

## 六、Android 特有的四个坑（按踩到概率排序）

1. **明文流量被禁**（最高概率）。`targetSdk ≥ 28` 时系统默认拒绝 `http://` 与 `ws://`，报 `CLEARTEXT communication not permitted`。修法二选一：`AndroidManifest.xml` 里 `android:usesCleartextTraffic="true"`（demo 够用），或 `res/xml/network_security_config.xml` 只放行 `192.168.5.231`（写进 README 当 v1 做法）。**这条是 Android 平台规则，不是本机实测**——这次没上过真机。
2. **24k 下行**（见 §4.3）。错写成 16k 不会报错，只会声音不对，很容易被当成"服务端 TTS 有问题"去查错方向。
3. **空闲 120s 断开**（**2026-12-12 真机未复现，见下方更正**）。`close_connection_no_voice_time=120`，且 `enable_websocket_ping` 默认 **false**，此时客户端发 `{"type":"ping"}` 会被**直接忽略、不刷新活跃时间**（`pingMessageHandler.py:26`）。demo 阶段不碰服务端配置，客户端实现"收到 close → 下次按键自动重连"即可。
   > **更正（2026-12-12 18:47 真机 + 服务端日志）**：本 demo（`manual` 模式，只在按住时上行）空闲 **13 分钟**连接仍在（`ss` 见 ESTAB），`journalctl -u voiceserver` 全程无超时日志。代码侧本应 180s 触发（`_check_timeout` 每 10s 查一次，阈值 `close_connection_no_voice_time + 60`），而 `no_voice_close_connect` 只在**收到上行音频**时才评估——两条路径都对不上实测。触发条件待查。**连带影响**：验收 #5 不能用"等 2 分钟"，改为主动断（关 Wi-Fi / 重启 App / 重启服务端）后验"下次按键能重连"。
   >
   > **验收 #5 实测结果（2026-12-12 19:00，已通过）**：用"重启服务端"作为断法，客户端 **21s 自愈**（19:00:22 断 → 1s/2s/4s 三次失败 → 第 4 次 8s 于 19:00:43 连回，`✓ 自愈完成`）。过程中测出两条本次才暴露的事实：
   > - **只收到 close 帧（code=1001）+ FIN 时，`onClosed` 永不回调**。`readTimeout(0)` 下本端 socket 停在 `CLOSE-WAIT`、UI 仍显示 READY，按下去音频发不出去且无提示。治法是 `pingInterval(15s)` + close 后 2s 兜底 `cancel()` + 上行连续 5 帧发送失败触发重连（三条都已落进 0.3.0）。
   > - **服务端重启到重新 listening 实测 18s**（18:59:02 stop → 18:59:21 listening）。退避窗口必须 ≥30s，1/2/4s 的 7.6s 窗口必然耗尽 —— 现改为 1/2/4/8/15s。
   >
   > **另一类"卡住"（2026-12-12 19:02 实测，0.3.1 已修）**：**空/无效识别结果时服务端不发任何消息**。ASR 得到「？」这类结果后既不发 `stt` 也不发 `tts`，连接保持、服务端日志静默，客户端于是停在自己的 `WAITING` 态。`manual` 模式下这不是 bug 而是服务端的选择（demo 不改服务端），客户端必须**自带超时脱身**。0.3.0 用的 `postDelayed` + `removeCallbacks` 配对超时实测会**漏触发**（UI 卡了 1 分钟以上），0.3.1 改成每秒一次的看门狗，按 `tWaitingSince` 判 10s；收到 `stt` 是**重置**而不是取消（因为 `stt` 之后仍可能没有 `tts`）。
4. **`AudioRecord` 的 16k 在个别机型要先查支持**。`getMinBufferSize(16000, MONO, PCM_16BIT)` 返回负数说明不支持，退到 44100 再重采样（demo 里先按 16k 做，出问题再加分支，别提前加复杂度）。

另有一条不属于坑但要写进 README：手机与服务器必须在同一网段（192.168.5.0/24），**不要走 VIP `:100`**——23101/23102 经 VIP 现在返回 502（需求单 G-0 未修）。

## 七、验收（照实测文档 §8 收敛为 demo 版）

| # | 判据 | 怎么测 |
|---|---|---|
| 1 | 松手后 ≤ 1.5s 出现识别文字 | 预热后按秒表；冷启动首轮允许 5s（ASR 冷加载实测 4.03s） |
| 2 | 松手到首音频 ≤ 3s | 实测基线 2.02s，留 1s 余量 |
| 3 | 播报中打断，1s 内静音 | 按打断后听 + 看 TextView 停止刷新 |
| 4 | 连续 5 轮不崩 | 5 轮问答，进程不重启、连接不重连 |
| 5 | 断开后能自愈 | 等 2 分钟让它被服务端踢掉，再按一次，能重连并成功一轮 |
| 6 | 不啸叫 | 外放播报时麦克风是停的（半双工），确认没有自触发 |

前 5 条是硬门槛，第 6 条是设计保证（半双工），只需确认实现里真的停了录音。

### 7.1 实测结果（2026-12-12，0.3.2 版，平板 `YLP-W00` / Android 17）

| # | 判据 | 实测 | 结论 |
|---|---|---|---|
| 1 | stt ≤ 1.5s | **338 / 348 / 373 / 436 / 456 / 491 / 534ms**（7 轮，最差余量 2.8 倍） | ✅ |
| 2 | 首音频 ≤ 3s | 普通问答 **1159–1762ms**；**天气类（服务端 function_call）2726–3112ms** | ⚠️ 见下 |
| 3 | 打断 1s 内静音 | 打断 → 服务端 `tts stop` **15ms**；本地队列清空 + 在途帧丢弃 | ✅ 数字 15ms，**听感经用户确认无拖尾**（2026-12-12 19:22） |
| 4 | 连续 5 轮不崩 | 连做 6 轮，进程全程存活、session 未变（零重连） | ✅ |
| 5 | 断开后能自愈 | `systemctl restart voiceserver` → **21s** 自愈（1/2/4/8/15s 退避） | ✅（方法由"等 2 分钟"改为主动断，理由见 §六.3 更正块） |
| 6 | 不啸叫 | 半双工成立：播报中 `audio.isRecording == false`；录音中到达的在途帧丢弃并计数 | ✅ |

**#2 的边界要说清**：3s 门槛只对普通问答成立。天气类查询本体在服务端多花约 2s（`journalctl` 对时：`大模型收到用户消息` → `发送第一段语音` 间隔 ≈2s），客户端 preroll 只占 ≤180ms。**这是工具链耗时，不是客户端回归**；demo 阶段服务端不改，记为 v1 待办（服务端侧优化 function_call 或先出"正在查"垫话）。

## 八、降级路径（构建或真机卡住时）

按顺序试，别从后往前：

1. **Gradle 拉依赖失败** → 用 `flipclock-android-V2` 已验证的 `gradle/wrapper` 与 `gradle.properties`（它有 `local.properties` 指 `workspace/Android`），只换 `app/` 源码。
2. **APK 装不上** → `adb install -r` 看是否签名/架构问题；demo 只要 `arm64-v8a`，别加 NDK。
3. **真机拿不到麦克风** → 先确认是权限被拒（`ActivityCompat.shouldShowRequestPermissionRationale`）还是 `AudioRecord` 状态非 `STATE_INITIALIZED`，两者修法不同。
4. **链路通但没声音** → 先放 `tools/probe/` 里现成的下行 PCM 文件用 `AudioTrack` 单独播（验证播放侧），再查 WS 是否真收到帧。**不要同时怀疑两端**。

## 九、待定（下个会话开始时问，不阻塞写代码）

- **装到哪台手机**：用户手上 HONOR MEY-AN00 是逆向分析的目标设备，demo 是否装同一台？（装上去不会影响逆向，但要先说一声。）
- **要不要顺手做 `build_airmonitor_report()` 补 aqi/humidity**：一行级改动，能让"问空气"从编造变真实，但它属于服务端改动，与 demo 不同批。
- **demo 通过后往哪走**：进 v1（前台服务 + 唤醒词 + 屏端卡片）还是先回头补数据侧（`get_schedule` + aqi）？建议后者——语音通道已经证明，数据侧才是项目主线的缺口。**落地形态已定为合入 control 客户端**（见 §十），但"先走 A 还是先走 B"仍留待 demo 验收后按结果定。

## 十、与 control 客户端的关系（2026-12-12 拍板）

背景：本仓原先假设"手机上还没有入口，从零建"，实际**已有一个在用的 Android 客户端**——`workspace/HomeMedia/control/client/android/`（Kotlin + Compose，`com.stackof.scenecontrol`，1.0.020，`Api.kt` 212 行 + `MainActivity.kt` 1796 行，统一签名证书，真机装着）。因此"要不要直接做进 control"是个真问题，不是重构洁癖。

**拍板结论四条**（2026-12-12，用户当场定）：

| # | 结论 | 含义 |
|---|---|---|
| 1 | **demo 独立建** `client/android/`（本仓），不并 control | 本规划全篇照旧有效，不改设计 |
| 2 | **允许破"零第三方运行时库"** | demo 用 OkHttp 即可，不必手写 RFC6455；未来合入 control 时同样允许引 OkHttp |
| 3 | **鸿蒙端不涉** | demo 不出 HAP；合入 control 也不要求 Harmony 端补语音实现 |
| 4 | **方向是后面合入 control** | demo 验收通过后再合，不在本轮做 |

### 10.1 为什么 demo 阶段不并（四道闸门）

1. **双端配对发版**：`control/README.md` 规定 dl 项目 `control` 的 `android`/`harmony` 变体**均必填**、版本两端一致、单调递增、只留最新一版。语音进 Android 后，Harmony 端即使没改动也得跟着升版本重打重发。
2. **协议所有权错位**：`hello/listen/abort/stt/tts` + 16k 上行 / 24k 下行是**本仓契约**，且细节还会踩（24k、`abort` 清队列、120s 断连）。放进 control 等于改一次协议动两个仓、两次评审、两次发版。
3. **风险隔离**：demo 的验收是"5 轮不崩 + 断开自愈"，需要随便装、随便卸；control 是**在用的遥控器**（能真实开关电视），反复卸载会清掉它的本机设置（换签名族时的已知行为），1796 行单 Activity 里再塞三线程音频子系统，坏了代价是"遥控器不能用了"。
4. **调试节奏**：demo 要为每个坑快速迭代，不该被 dl 发版（单调递增、只留最新）的节奏绑架。

### 10.2 合入时的两条路（demo 之后再选）

| 路 | 做法 | 前置条件 |
|---|---|---|
| **A. App 零改动**（优先） | 手机 → 小智(23102) → function_call → 服务端插件 → `POST control /api/scenes/{id}/run` | 需求单 `04-control-写端点幂等.md` 的 `Idempotency-Key`；评审 `A5`（control 写操作）拍板；场景会真实开机，按规范要过 A/B/C 分级 + 闸门 |
| **B. 模块内置** | 把 demo 里已稳定的 WS + `AudioRecord`/`AudioTrack` 模块搬进 control，加 `RECORD_AUDIO` 权限与入口 | control 侧登记"允许第三方运行时库"（改其 `AGENTS.md` 硬约束，需 owner 同意）；双端版本同步升 |

A 路不碰客户端代码，B 路才需要合并。**首选 A**，因为它同时解掉"遥控器被动过"和"双端发版"两个问题。

### 10.3 边界（本轮不做）

- **不在 `HomeMedia/control` 仓改任何文件**：不登记子项目、不改其 README/AGENTS、不碰 `client/harmony`。
- demo 的 OkHttp 依赖不构成对 control 的既成事实——合入时仍要按 control 的流程单独说明理由。
- demo 目录只在**建目录的同一次提交**里登记到本仓 `AGENTS.md`「子项目清单」并写 `client/android/README.md` 的「开发纪律」节。
