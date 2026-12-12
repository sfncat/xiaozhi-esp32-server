package com.stackof.voiceentry

/**
 * 小智语音协议的常量与文本工具 —— 单一事实源在
 * `docs/design/android-语音入口-实测.md` §2 与 `docs/design/client-demo-规划.md` §5。
 *
 * 三条容易记错的硬事实（都是实测，不是推测）：
 *  1. 上行 hello 报 16000 Hz；服务端回 hello 里的 sample_rate 是 **24000**，那是下行值，
 *     不能拿去改上行 —— 拿 24k 播 24k、录 16k，是两端各管各的。
 *  2. `mode:"manual"` 时服务端跳过 VAD，不需要客户端做静音检测。
 *  3. 服务端空闲 120s 断开，且默认 `enable_websocket_ping=false` 时客户端 ping 不刷新活跃时间，
 *     所以只能靠"收到 close 就重连"，不能靠定时 ping 保活。
 */
object XiaozhiProtocol {

    const val DEFAULT_HOST = "192.168.5.231"
    const val DEFAULT_PORT = 23102
    const val DEVICE_ID = "demo-phone"

    /** 上行采样率（录音）；下行固定 24000，见文件头第 1 条。 */
    const val UPSTREAM_SAMPLE_RATE = 16000
    const val DOWNSTREAM_SAMPLE_RATE = 24000

    const val FRAME_DURATION_MS = 60

    fun url(
        host: String = DEFAULT_HOST,
        port: Int = DEFAULT_PORT,
        deviceId: String = DEVICE_ID,
    ): String = "ws://$host:$port/xiaozhi/v1/?device-id=$deviceId&client-id=$deviceId"

    val DEFAULT_URL: String = url()

    /** 连上后必须**立刻**发，且格式逐字照抄（`format:"pcm"` 才会走裸流分支）。 */
    fun helloFrame(
        sampleRate: Int = UPSTREAM_SAMPLE_RATE,
        frameMs: Int = FRAME_DURATION_MS,
    ): String = """{"type":"hello","audio_params":{"format":"pcm","sample_rate":$sampleRate,""" +
        """"channels":1,"frame_duration":$frameMs}}"""

    /** 取出事件的 `type`（hello / stt / llm / tts / abort / iot / mcp）。 */
    fun eventType(json: String): String? =
        Regex("\"type\"\\s*:\\s*\"([^\"]+)\"").find(json)?.groupValues?.get(1)

    /** 取一个标量字段（数字或字符串都行）。空壳阶段只用来读 `sample_rate`。 */
    fun field(json: String, name: String): String? =
        Regex("\"$name\"\\s*:\\s*\"?([^,\"}]+)\"?").find(json)?.groupValues?.get(1)

    /** 按下说话。`mode:"manual"` 时服务端跳过 VAD，客户端不需要做静音检测。 */
    fun listenStart(): String = """{"type":"listen","state":"start","mode":"manual"}"""

    /** 松手结束本轮。 */
    fun listenStop(): String = """{"type":"listen","state":"stop"}"""

    /** 打断：服务端停发音频；客户端还必须**本地**清空播放队列（否则已缓冲的会继续播）。 */
    fun abort(): String = """{"type":"abort"}"""
}
