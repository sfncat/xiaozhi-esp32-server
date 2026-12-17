# client/android — 语音入口 demo

手机上装一个 APK，**按住说话 → 屏幕上出现识别文字 → 听到语音回答 → 播报中能打断**。
这是 HomeInfoServer 的语音入口试验台，不是产品端；验收标准与状态机在
[`docs/design/client-demo-规划.md`](../../docs/design/client-demo-规划.md)，协议事实在
[`docs/design/android-语音入口-实测.md`](../../docs/design/android-语音入口-实测.md)。

与 `HomeMedia/control` 的 Android 客户端（`com.stackof.scenecontrol`）的关系见规划文档 §十：
**demo 独立建，验收通过后再合入 control**，本目录不参与 control 的发版流程。
**2026-12-17 已把本 demo 的语音模块（0.3.3 的协议/状态机/音频/看门狗/自愈）合入 `HomeMedia/control/client/android`**（`voice/` 包 + 第 6 页 `VoiceScreen`，按 `docs/design/合一客户端与HB多终端方案-2026-12-17.md` 先做 Android 一段）；本目录继续作协议与回归基线，暂不退役、不再新增功能。

## 里程碑

| 版本 | 内容 | 状态 |
|---|---|---|
| 0.1.0 | **空壳**：连 `ws://…:23102`、发 hello、收服务端 hello、二进制帧只计数 | ✅ 真机已通（2026-12-12，`YLP-W00` / Android 17 / API 37） |
| 0.2.0 | `AudioRecord`(16k) 上行 + `AudioTrack`(24k) 下行 + 半双工 + 按下即打断 | ✅ 真机已通（stt 473ms、首音频 2111ms、上行 91 帧；播放侧 `MediaSessionService` 确认 `sampleRate=24000`） |
| 0.3.0 | 断线自愈（1/2/4/8/15s 退避 + close 兜底 + `pingInterval`）、WAITING 超时、每轮量化汇总 | ✅ 自愈真机已验（19:00 第 4 次重连接回，端到端 21s） |
| 0.3.1 | 修 0.3.0「等结果」卡死：配对式超时改为 1s 看门狗；日志落盘 `files/voiceentry.log` | ✅ 真机已验（19:07:06 等 10227ms 自动回 READY，连续两次） |
| 0.3.2 | 打断时丢弃在途音频帧；preroll 2→3 帧（治 underrun）；汇总行加 `丢弃 N 帧` | ✅ 真机已验（19:11:49 打断窗口丢弃 1 帧；106 帧下行 underrun 0） |
| 0.3.3 | 修汇总行串轮（打断后迟到的 `tts stop` 把上一轮数据编成下一轮） | ✅ 真机已验（空按不再打「上行 0 帧」假汇总） |

## 怎么跑

```bash
# 依赖：JDK 17+（本机 21）、SDK 见 local.properties、gradle 8.5 wrapper 已随仓
cd client/android
./gradlew :app:assembleDebug
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

`local.properties` 写 `sdk.dir=<SDK 根>`，**不入库**。本机实测可用值：`/home/kali/workspace/Android`。

打开 App 即自动连接，地址框可改（存 SharedPreferences），验网段时不必重编译。判定链路通的标志：

```
← HTTP 101 握手成功
→ hello {"type":"hello","audio_params":{…}}
← {"type":"hello","session_id":"…","audio_params":{"sample_rate":24000,…}}
```

看到服务端 hello 就说明 **网段 / 明文流量 / 端口 / 协议** 四项都对，可以进 0.2.0。

界面日志同时写 logcat（tag `VoiceEntry`）与文件，没有屏幕也能验：

```bash
adb logcat -c && adb shell am start -n com.stackof.voiceentry/.MainActivity
adb logcat -s VoiceEntry:I      # 应看到 101 / → hello / ← hello 三行
```

**复盘用文件日志，别指望 logcat**：设备主缓冲只有 256 KiB，3 分钟就被系统日志冲干净。

```bash
adb shell run-as com.stackof.voiceentry cat files/voiceentry.log
```

## 开发纪律

进本目录改代码前先读这节；与根 `AGENTS.md` 冲突时取更严者。

1. **服务端一行代码不改**。本 demo 只消费现有协议；要动 `main/xiaozhi-server` 得另立文档与批次。
2. **先链路后音频**。链路没通之前不要写 `AudioRecord`/`AudioTrack`——否则"没声音"要同时怀疑两端，是最费时间的排查方式。链路判据见上一节的日志三行。
3. **采样率两端各管各的**：上行录音 **16000** Hz，下行播放 **24000** Hz（服务端 hello 里给的就是 24000）。拿 16k 播 24k 数据 = 快 1.5 倍、音调偏高，且**不会报错**。
4. **不引 Compose**：单 Activity + XML 布局。demo 用不上，多一套依赖就多一处版本约束。
5. **第三方依赖只有 OkHttp**（2026-12-12 拍板放行，理由：`java.net.http` 在 Android 上不可用）。再加依赖要先说明。
6. **AGP 8.3.0 + Gradle 8.5 + Kotlin 1.9.24 + compileSdk 33 + minSdk 26 是已验证组合**，不要顺手升级。要升先跑一次 `assembleDebug` 留证据。
7. **提交前 `./gradlew :app:assembleDebug` 必须过**（本目录没有单测，构建即最小门槛）。
8. **明文流量只在 demo 开全局**（`usesCleartextTraffic="true"`）。v1 改 `res/xml/network_security_config.xml` 只放行 `192.168.5.231`，并在 README 记一笔。
9. **不做**：唤醒词、AEC 调优、前台服务/保活、TLS、多设备注册、UI 美化。都属 v1，见规划 §二。
10. **不登 dl 发版、不进 control 的签名族**：demo 用 AGP 自动生成的 debug 签名，`applicationId com.stackof.voiceentry` 独立。
11. **`local.properties` 与本目录 `build/` 不入库**（已 gitignore）。

## 协议补充（2026-12-12 读码确认，比实测文档细一档）

1. **`features` 可以省**：`core/handle/helloHandle.py` 的 `handleHelloMessage` 里 MCP 初始化整段包在 `if features:` 内，不报 `features` 就只是不建 `MCPClient`、不发 `mcp` 消息。空壳因此只发 `type` + `audio_params` 也能收到服务端 hello（已用真实报文验过解析：`eventType→hello`、`sample_rate→24000`、`session_id` 完整）。
2. **上报的采样率会被忽略**：同文件注释原文「仅 pcm（web 裸流）切换出帧方式；采样率恒用配置值」——客户端报的 `sample_rate` 只影响**出帧格式（pcm/opus）**，不决定录音速率。**上行 16k 必须由客户端自己保证**，别指望上报能改服务端行为。
3. `mode:"manual"` 时服务端跳过 VAD（`core/providers/vad/silero.py` 直接 return True），客户端不需要做静音检测。

## 已知坑

不在这里复述规划文档 §六（明文流量、24k 下行、`AudioRecord` 16k 支持性），只记**本轮真机新测出来的**：

1. **`AudioTrack` underrun**（2026-12-12 真机，**已治**）。0.2.0 无 preroll 时每轮必现：`tallyUnderrunFrames(1920) bump mUnderrunCount`，句间空隙让缓冲跑空 → 句首爆音/咔哒。**0.3.2 起 preroll 拉到 3 帧（180ms），真机 106 帧下行 underrun = 0。** 代价是首音频可听延迟 +60ms（从到达首帧起算），仍不值得回退。若将来改回 2 帧，underrun 会回到每轮 +1。
2. **"空闲 120s 被踢"在本客户端形态下没复现**（同日实测）。连接建好后空闲 13 分钟仍在（`ss` 可见 ESTAB），服务端 `journalctl -u voiceserver` 无任何超时日志。代码侧对不上：`_check_timeout` 每隔 10s 检查、阈值 `close_connection_no_voice_time + 60 = 180s`，本应触发；而 `no_voice_close_connect` 只在**收到上行音频**时才评估。触发条件待查，**验收 #5「断开自愈」不能用"等 2 分钟"这种方法**，改成主动断（关 Wi-Fi / 重启 App / 重启服务端）后看客户端能否在下次按键重连。
3. **服务端 hello 多两个字段**（`version` / `transport`），按需取字段不受影响。
4. **手机/pad 必须在 `192.168.5.0/24` 内，不要走 VIP `:100`**——23101/23102 经 VIP 目前返回 502。

### 0.3.0 新测出来的两条（都会让"看起来正常"的连接变成哑巴）

5. **对端只发 close 帧 + FIN 时，`onClosed` 永不回调**（2026-12-12 实测）。`readTimeout(0)` 的代价是没有读超时兜底：重启 `voiceserver` 后本端 socket 停在 `CLOSE-WAIT`（`adb shell ss` 可见）、进程仍是 READY，用户按下去音频发不出去、界面毫无提示——最坏的失败形态。已修三处：① `pingInterval(15s)` 做半开检测（读超时为 0 时必须靠它）；② `onClosing` 后 **2s** 未收到 `onClosed` 就 `cancel()` 并走自愈（实测触发点 19:00:03.475 → 19:00:05.477，正好 2.002s）；③ 上行连续 5 帧 `send()` 返回 false 主动重连。
6. **服务端重启要 18s**：`systemctl restart voiceserver` 从 stop 到 23102 重新 listening 实测 **18s**（18:59:02 stop → 18:59:21 listening）。所以退避窗口必须 ≥30s：现为 1/2/4/8/15s（5 次），原先 1/2/4s（7.6s）必然耗尽。真机自愈实测端到端 21s（19:00:22 断 → 19:00:43 第 4 次连上）。

### 0.3.1 修掉的卡死 + 两条测量事实

7. **空/无效识别结果时服务端不回任何消息**（19:02 实测）。ASR 得到「？」「Yeah.」这类结果后，服务端**既不发 `stt` 也不发 `tts`**，连接保持、服务端日志静默（无「大模型收到用户消息」）。客户端只能靠超时脱身，所以 **10s 看门狗是必需项，不是优化项**。实测短按（3–21 帧 / 0.09–0.6s）几乎必然落到这个分支；说完整句子（≥1s）才正常出结果。
8. **配对式超时不可靠，已改看门狗**（0.3.0 → 0.3.1）。0.3.0 用 `postDelayed(waitTimeout, 10s)` + 各处 `removeCallbacks(waitTimeout)`，实测**漏触发**：19:02:57 那一轮 UI 停在「等结果…」超过 1 分钟。`removeCallbacks` 只要有一次多于 `postDelayed`（或实例不匹配）就永久失效且查不出来。现改为每秒跑一次的看门狗，按 `tWaitingSince` 判超时；收到 `stt` 是**重置**10s 而不是取消（LLM+TTS 也可能不再回）。真机验：`19:06:56.496 WAITING → 19:07:06.723 等了 10227ms 回 READY`。
9. **logcat 主环形缓冲只有 256 KiB**（`adb logcat -g` 实测），3 分钟就被系统日志冲干净，事后一条 `VoiceEntry` 都捞不到（这次排查就吃过亏）。日志已落盘：`adb shell run-as com.stackof.voiceentry cat files/voiceentry.log`，512 KiB 滚动一代。

### 0.3.2/0.3.3 修掉的两处 + 一条延迟归因

10. **首音频延迟分两档，3s 门槛只对普通问答成立**（19:11–19:12 实测）。普通问答首音频 **1159–1762ms**；**天气类（服务端走 function_call）2726–3112ms**，其中约 2s 花在服务端「大模型收到用户消息 → 发送第一段语音」（`journalctl -u voiceserver` 逐行对时可见），客户端 preroll 只占 ≤180ms。所以 #2 超标不是客户端变慢，是工具链耗时；服务端本轮不改，记进 v1 待办。**注意口径**：日志里的「首音频」是首帧**到达**时刻，不含 preroll 等待，人耳听到的还要再晚 ≤180ms。
11. **汇总行会串轮**（0.3.2 实测，0.3.3 已修）。打断时只发 `abort` 不结算，服务端回的 `tts stop` 在新一轮计数器**已清零**之后触发汇总，打出「第 2 轮·上行 0 帧」，把第 1 轮的真实数据整条丢掉。修法两条：`bargeIn()` 里**先** `logRoundSummary(interrupted = true)` 再 abort；汇总加第二道守卫「本轮 `tStt` 与 `tFirstAudio` 都为 -1 就不打」。真机验：空按（3 帧）只留 watchdog 超时行，不再出现 0 帧假汇总。
12. **打断后会有 1 帧在途音频到达**（0.3.2 已修）。`⏹ 打断` 与 `← 首个音频帧` 相隔 1ms 时，旧实现在录音状态下仍 `enqueue` → 用户按住说话还听得到一小段残留。现改为**录音中到达的帧直接丢弃并计数**（`⏭ 录音中丢弃在途音频帧`），汇总行有 `丢弃 N 帧`。19:11:49 实测命中 1 帧；**听感经用户确认：基本无拖尾**（2026-12-12 19:22）。

## 构建环境（本机实测，2026-12-12）

| 组件 | 值 |
|---|---|
| JDK | 21.0.13.1（AGP 8.3 要求 17+） |
| SDK | `/home/kali/workspace/Android`，platforms 33/36，build-tools 34.0.0/36.0.0 |
| Gradle | wrapper 8.5（`~/.gradle/wrapper/dists` 已缓存发行版，不联网下载） |
| adb | 35.0.0 |
