package com.stackof.voiceentry

import android.Manifest
import android.app.Activity
import android.content.pm.PackageManager
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import android.view.MotionEvent
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.ScrollView
import android.widget.TextView
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.TimeUnit

/**
 * 0.3.0：在 0.2.0（按住说话 → 文字 → 回答 → 打断）之上补断线自愈与量化。
 *
 * 状态机（照 `docs/design/client-demo-规划.md` §4.1，不自创）：
 *   IDLE ──连接──► CONNECTING ──hello──► READY
 *                                          │ 按下
 *                                          ▼
 *                    PLAYING ◄──音频── WAITING ◄──松手── RECORDING
 *                       │ 按下（打断）
 *                       └──► RECORDING
 *
 * 0.3.0 补的三件事：
 *  - **断线自愈**：[scheduleReconnect] 按 1s/2s/4s 退避自动重连，用户手动断开不重连。
 *  - **WAITING 超时**：松手后 10s 没等到 stt/音频就回 READY，避免卡在"等结果…"。
 *  - **每轮汇总**：轮次 / 上行帧 / stt 延迟 / 首音频延迟 / underrun 计数，一行进 logcat。
 *
 * 半双工：播报时若要说话，先 `abort` + 本地清队列，再开始录音 —— 零 AEC 调参也不啸叫。
 */
class MainActivity : Activity() {

    private enum class Phase { IDLE, CONNECTING, READY, RECORDING, WAITING, PLAYING }

    private val ui = Handler(Looper.getMainLooper())
    private val client = OkHttpClient.Builder()
        // 长连接：别让默认 10s 读超时把 WS 掐掉
        .readTimeout(0, TimeUnit.MILLISECONDS)
        // 半开连接检测：15s 一次 ping，不回 pong 就当失败 → 走自愈。
        // readTimeout(0) 的代价是没有读超时兜底，必须靠 pingInterval（OkHttp 官方推荐组合）。
        .pingInterval(15, TimeUnit.SECONDS)
        .build()

    /** 录音线程回调 16k 帧 → 直接塞 WS；播放侧由 AudioEngine 自己的线程负责。 */
    private val audio = AudioEngine(
        onFrame = { bytes ->
            txFrames++
            val sent = socket?.send(bytes.toByteString()) ?: false
            if (!sent) {
                // 半开连接：socket 非 null 但已不可写。单帧无意义，连续 5 帧才认定连接已死。
                txFailStreak++
                if (txFailStreak == 5) {
                    log("!! 上行连续 $txFailStreak 帧发送失败（连接已不可写），主动自愈")
                    ui.post { forceReconnect("上行不可写") }
                }
            } else {
                txFailStreak = 0
            }
        },
        onError = { msg -> log("!! 音频 $msg") },
    )

    private lateinit var urlInput: EditText
    private lateinit var statusView: TextView
    private lateinit var replyView: TextView
    private lateinit var logView: TextView
    private lateinit var logScroll: ScrollView
    private lateinit var connectButton: Button
    private lateinit var holdButton: Button

    private var socket: WebSocket? = null

    @Volatile
    private var phase = Phase.IDLE

    private var tListenStop = 0L
    private var tStt = -1L
    private var tFirstAudio = -1L
    private var firstAudioLogged = false
    private var rxAudioFrames = 0
    private var txFrames = 0
    private var roundNo = 0

    // 断线自愈：用户主动断开 = false，只有非主动断开才自动重连
    private var autoReconnect = true
    private var reconnectAttempt = 0
    private var reconnectRunnable: Runnable? = null
    private var closeGuard: Runnable? = null
    private var txFailStreak = 0
    private var discardedFrames = 0
    private var summaryRound = -1

    /** 进入 WAITING 的时刻（elapsedRealtime）；0 = 不在等。收到 stt 会重置，相当于再给 10s。 */
    private var tWaitingSince = 0L

    /**
     * 看门狗：每秒看一眼 WAITING 停了多久。
     *
     * 为什么不用 `postDelayed` + `removeCallbacks` 配对：0.3.0 用那套时实测**漏触发**
     * （19:02:57 那一轮 ASR 只出「？」，服务端不回任何消息，界面停在「等结果…」到 1 分钟以上）。
     * 配对式超时一旦有一次 removeCallbacks 多于 postDelayed 就永久失效，而且查不出来。
     * 看门狗是无状态的周期检查，漏不掉，也能给出实际等了多久。
     */
    private val watchdog = object : Runnable {
        override fun run() {
            if (phase == Phase.WAITING) {
                val since = tWaitingSince
                if (since > 0L) {
                    val waited = SystemClock.elapsedRealtime() - since
                    if (waited > WAIT_TIMEOUT_MS) {
                        log("!! 等了 ${waited}ms 没等到 stt/音频，回 READY（空识别结果服务端不回消息）")
                        setPhase(Phase.READY)
                    }
                }
            }
            ui.postDelayed(this, WATCHDOG_MS)
        }
    }

    private val lines = ArrayList<String>()
    private val stamp = SimpleDateFormat("HH:mm:ss.SSS", Locale.US)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        FileLog.init(this)

        urlInput = findViewById(R.id.urlInput)
        statusView = findViewById(R.id.statusView)
        replyView = findViewById(R.id.replyView)
        logView = findViewById(R.id.logView)
        logScroll = findViewById(R.id.logScroll)
        connectButton = findViewById(R.id.connectButton)
        holdButton = findViewById(R.id.holdButton)

        val saved = getSharedPreferences(PREFS, MODE_PRIVATE).getString(KEY_URL, null)
        urlInput.setText(saved ?: XiaozhiProtocol.DEFAULT_URL)
        log("默认 ${XiaozhiProtocol.DEFAULT_URL}")
        log("本机需在 192.168.5.0/24 内，且不要走 VIP :100（会 502）")

        connectButton.setOnClickListener {
            if (socket == null) connect() else disconnect()
        }
        findViewById<Button>(R.id.clearButton).setOnClickListener {
            lines.clear()
            logView.text = ""
        }

        holdButton.setOnTouchListener { _, e ->
            when (e.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    onPress()
                    true
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    onRelease()
                    true
                }
                else -> false
            }
        }

        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), REQ_MIC)
        } else {
            log("麦克风权限已授予")
        }

        connect()
        ui.postDelayed(watchdog, WATCHDOG_MS)
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_MIC) {
            val ok = grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
            log(if (ok) "麦克风权限已授予" else "!! 麦克风权限被拒，按下说话不会上行")
        }
    }

    override fun onDestroy() {
        autoReconnect = false
        ui.removeCallbacks(watchdog)
        cancelPendingTimers()
        disconnect()
        audio.release()
        client.dispatcher.executorService.shutdown()
        super.onDestroy()
    }

    private fun cancelPendingTimers() {
        reconnectRunnable?.let { ui.removeCallbacks(it) }
        reconnectRunnable = null
        closeGuard?.let { ui.removeCallbacks(it) }
        closeGuard = null
    }

    /**
     * 兜底自愈：连接已不可用、但 onFailure/onClosed 未必会来（如服务端只发了 FIN 就消失，
     * 本端停在 CLOSE-WAIT，readTimeout(0) 下永远等不到回调）。自己收尾 + 退避重连。
     */
    private fun forceReconnect(why: String) {
        val ws = socket
        socket = null
        audio.stopRecording()
        audio.stopPlaybackAndClear()
        try {
            ws?.cancel()
        } catch (_: Exception) {
        }
        txFailStreak = 0
        setPhase(Phase.IDLE)
        setStatus("连接已失效（$why），正在重连…")
        connectButton.text = getString(R.string.action_connect)
        scheduleReconnect(why)
    }

    // ---------------------------------------------------------------- 按键

    private fun onPress() {
        when (phase) {
            Phase.READY -> beginListening()
            Phase.PLAYING -> {
                bargeIn()
                beginListening()
            }
            Phase.RECORDING -> Unit
            Phase.WAITING -> log("上一轮还没出结果，稍等一下")
            Phase.CONNECTING -> log("正在连接，连上后再按")
            Phase.IDLE -> {
                // 自动重连没接上时给个手动兜底
                autoReconnect = true
                reconnectAttempt = 0
                log("连接已断，正在重连；连上后再按一次")
                connect()
            }
        }
    }

    private fun onRelease() {
        if (phase != Phase.RECORDING) return
        audio.stopRecording()
        socket?.send(XiaozhiProtocol.listenStop())
        tListenStop = SystemClock.elapsedRealtime()
        log("■ listen stop（上行 ${txFrames} 帧，等 ASR/LLM/TTS）")
        // 超时由 watchdog 按 tWaitingSince 判，setPhase 会打点
        setPhase(Phase.WAITING)
    }

    private fun beginListening() {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            log("!! 没有麦克风权限，先授权再按")
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), REQ_MIC)
            return
        }
        if (!audio.startRecording()) {
            log("!! 录音起不来（原因见上一条），未发 listen start")
            setPhase(Phase.READY)
            return
        }
        txFrames = 0
        rxAudioFrames = 0
        discardedFrames = 0
        firstAudioLogged = false
        tListenStop = 0
        tStt = -1
        tFirstAudio = -1
        roundNo++
        socket?.send(XiaozhiProtocol.listenStart())
        log("▶ listen start（16k 上行，第 $roundNo 轮）")
        setPhase(Phase.RECORDING)
    }

    private fun bargeIn() {
        log("⏹ 打断：abort + 本地清队列（队列内丢弃 ${audio.droppedFrames} 帧）")
        // 先结算本轮再 abort：否则服务端回的 `tts stop` 会在下一轮的计数器上打汇总（0.3.2 实测踩到，
        // 第 1 轮数据被编成「第 2 轮·上行 0 帧」）。bargeIn 在 beginListening 之前调用，roundNo 还是本轮。
        logRoundSummary(interrupted = true)
        socket?.send(XiaozhiProtocol.abort())
        audio.stopPlaybackAndClear()
        setPhase(Phase.READY)
    }

    // ---------------------------------------------------------------- 连接

    private fun connect(isAuto: Boolean = false) {
        val url = urlInput.text.toString().trim()
        if (url.isEmpty()) {
            setStatus("地址为空")
            return
        }
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(KEY_URL, url).apply()
        if (!isAuto) {
            // 用户手点连接 = 重新开始，把退避计数清零并恢复自愈
            autoReconnect = true
            reconnectAttempt = 0
        }

        rxAudioFrames = 0
        firstAudioLogged = false
        tListenStop = 0
        tStt = -1
        tFirstAudio = -1
        setPhase(Phase.CONNECTING)
        log("→ 连接 $url" + if (isAuto) "（自动重连第 $reconnectAttempt 次）" else "")

        val request = Request.Builder().url(url).build()
        socket = client.newWebSocket(request, listener)
        connectButton.text = getString(R.string.action_disconnect)
    }

    private fun disconnect() {
        autoReconnect = false
        cancelPendingTimers()
        val ws = socket
        socket = null
        audio.stopRecording()
        audio.stopPlaybackAndClear()
        ws?.close(1000, "client close")
        connectButton.text = getString(R.string.action_connect)
        setPhase(Phase.IDLE)
        setStatus("已断开")
    }

    /**
     * 非主动断开后按 1s/2s/4s/8s/15s 退避重连（合计约 30s 窗口）；5 次都没成停手，等用户手点。
     * 窗口取 30s 的依据：实测 `systemctl restart voiceserver` 从断开到 23102 重新监听要 **18s**
     * （stop 18:59:02 → listening 18:59:21），原来 7s 的窗口必然耗尽。
     */
    private fun scheduleReconnect(why: String) {
        if (!autoReconnect) return
        reconnectRunnable?.let { ui.removeCallbacks(it) }
        val delay = when (reconnectAttempt) {
            0 -> 1000L
            1 -> 2000L
            2 -> 4000L
            3 -> 8000L
            4 -> 15000L
            else -> {
                log("!! 已连续重连 $reconnectAttempt 次未成功（约 30s），停手；按「连接」手动再来")
                return
            }
        }
        reconnectAttempt++
        log("↻ ${delay}ms 后自动重连（第 $reconnectAttempt 次，原连接$why）")
        val r = Runnable {
            if (autoReconnect && socket == null) connect(isAuto = true)
        }
        reconnectRunnable = r
        ui.postDelayed(r, delay)
    }

    /** 每轮结束打一行量化；`n/a` = 该轮没走上（被打断或只按了一下）。同一轮只打一次。 */
    private fun logRoundSummary(interrupted: Boolean = false) {
        if (roundNo <= 0 || summaryRound == roundNo) return
        if (tStt < 0 && tFirstAudio < 0) return
        summaryRound = roundNo
        fun ms(v: Long) = if (v >= 0) "${v}ms" else "n/a"
        log(
            "≡ 第 $roundNo 轮：上行 $txFrames 帧 · stt ${ms(tStt)} · 首音频 ${ms(tFirstAudio)}" +
                " · 下行 ${rxAudioFrames} 帧 · 丢弃 ${discardedFrames} 帧" +
                " · underrun ${audio.underrunCount}（累计） · preroll ${audio.prerollFrames} 帧" +
                (if (interrupted) " · 用户打断" else "")
        )
    }

    /** 闭包里的 ws 与当前 socket 不是同一个 = 上一轮连接的迟到回调，直接忽略。 */
    private fun isStale(ws: WebSocket): Boolean = ws !== socket

    private val listener = object : WebSocketListener() {

        override fun onOpen(webSocket: WebSocket, response: Response) {
            if (isStale(webSocket)) return
            log("← HTTP ${response.code} 握手成功" + if (reconnectAttempt > 0) "（自愈重连成功）" else "")
            val hello = XiaozhiProtocol.helloFrame()
            webSocket.send(hello)
            log("→ hello $hello")
            setStatus("已连上，已发 hello，等服务器 hello…")
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            if (isStale(webSocket)) return
            log("← $text")
            when (XiaozhiProtocol.eventType(text)) {
                "hello" -> {
                    val rate = XiaozhiProtocol.field(text, "sample_rate")
                    val sid = XiaozhiProtocol.field(text, "session_id")
                    setStatus("握手完成 · 下行 ${rate ?: "?"} Hz · session ${sid?.take(8) ?: "?"}…")
                    if (rate != null && rate != XiaozhiProtocol.DOWNSTREAM_SAMPLE_RATE.toString()) {
                        log("!! 下行采样率是 $rate，与实测 24000 不一致 —— 先查服务端配置")
                    }
                    if (reconnectAttempt > 0) log("✓ 自愈完成（第 $reconnectAttempt 次重连后收到 hello）")
                    reconnectAttempt = 0
                    if (phase == Phase.CONNECTING) setPhase(Phase.READY)
                }

                "stt" -> {
                    val t = XiaozhiProtocol.field(text, "text") ?: ""
                    tStt = sinceStop()
                    // 收到 stt 说明 ASR 出来了，重新给 LLM+TTS 10s（不是取消超时）
                    tWaitingSince = SystemClock.elapsedRealtime()
                    setReply("你：$t")
                    log("≈ stt「$t」" + if (tStt >= 0) "（松手后 ${tStt}ms）" else "")
                }

                "tts" -> {
                    when (XiaozhiProtocol.field(text, "state")) {
                        "start" -> {
                            audio.startPlayback()
                            if (phase != Phase.PLAYING) setPhase(Phase.PLAYING)
                        }
                        "sentence_start" -> {
                            val t = XiaozhiProtocol.field(text, "text") ?: ""
                            if (t.isNotEmpty()) appendReply("小智：$t")
                        }
                        "stop" -> {
                            if (phase == Phase.PLAYING) setPhase(Phase.READY)
                            logRoundSummary()
                        }
                    }
                }

                "abort" -> {
                    audio.stopPlaybackAndClear()
                    setPhase(Phase.READY)
                    logRoundSummary()
                }
            }
        }

        override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
            if (isStale(webSocket)) return
            // 半双工：正在录音时到达的是「打断之前的在途帧」。必须丢弃 —— 不丢的话用户按住说话的
            // 同时还能听到一小段残留播报（2026-12-12 19:09:14 实测抓到一帧 2880B 被 enqueue）。
            if (phase == Phase.RECORDING) {
                discardedFrames++
                if (discardedFrames == 1) {
                    log("⏭ 录音中丢弃在途音频帧（打断窗口，半双工正常行为，本次共 ${discardedFrames}+ 帧）")
                }
                return
            }
            rxAudioFrames++
            if (!firstAudioLogged) {
                firstAudioLogged = true
                tFirstAudio = sinceStop()
                log(
                    "← 首个音频帧 ${bytes.size}B" +
                        if (tFirstAudio >= 0) "（松手后 ${tFirstAudio}ms）" else ""
                )
            }
            audio.startPlayback()
            audio.enqueue(bytes.toByteArray())
            if (phase != Phase.PLAYING) setPhase(Phase.PLAYING)
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            if (isStale(webSocket)) return
            socket = null
            audio.stopRecording()
            audio.stopPlaybackAndClear()
            log("!! 失败 ${t.javaClass.simpleName}: ${t.message}（HTTP ${response?.code ?: "-"}）")
            setStatus("连接失败：${t.message ?: t.javaClass.simpleName}")
            connectButton.text = getString(R.string.action_connect)
            setPhase(Phase.IDLE)
            scheduleReconnect("失败")
        }

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            if (isStale(webSocket)) return
            log("← 服务端要关闭 code=$code reason=$reason")
            // 实测：重启 voiceserver 后本端只收到 close 帧 + FIN，socket 停在 CLOSE-WAIT，
            // onClosed 永不回调（readTimeout=0）。2s 内没等到就自己收尾，别让 UI 停在 READY。
            val guard = Runnable {
                if (socket === webSocket) forceReconnect("close 后 2s 未收到 onClosed")
            }
            closeGuard?.let { ui.removeCallbacks(it) }
            closeGuard = guard
            ui.postDelayed(guard, CLOSE_GUARD_MS)
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            if (isStale(webSocket)) return
            closeGuard?.let { ui.removeCallbacks(it) }
            closeGuard = null
            socket = null
            audio.stopRecording()
            audio.stopPlaybackAndClear()
            log("← 已关闭 code=$code reason=$reason")
            setStatus("已断开 code=$code")
            connectButton.text = getString(R.string.action_connect)
            setPhase(Phase.IDLE)
            scheduleReconnect("被关闭 code=$code")
        }
    }

    // ---------------------------------------------------------------- UI

    private fun sinceStop(): Long =
        if (tListenStop <= 0) -1 else SystemClock.elapsedRealtime() - tListenStop

    private fun setPhase(p: Phase) {
        phase = p
        // WAITING 打点交给 watchdog；离开 WAITING 清零
        tWaitingSince = if (p == Phase.WAITING) SystemClock.elapsedRealtime() else 0L
        Log.i(TAG, "phase → $p")
        FileLog.write("phase → $p")
        ui.post {
            holdButton.text = when (p) {
                Phase.RECORDING -> "松手结束"
                Phase.PLAYING -> "按住说话（会打断播报）"
                Phase.WAITING -> "等结果…"
                else -> "按住说话"
            }
        }
    }

    private fun setStatus(text: String) {
        ui.post { statusView.text = text }
    }

    private fun setReply(text: String) {
        ui.post { replyView.text = text }
    }

    private fun appendReply(text: String) {
        ui.post {
            val cur = replyView.text.toString()
            replyView.text = if (cur.contains("小智：")) "$cur$text" else "$cur\n$text"
        }
    }

    private fun log(text: String) {
        // 三路留痕：logcat（实时看）+ 文件（logcat 主缓冲只有 256 KiB，3 分钟就被冲掉）+ UI
        Log.i(TAG, text)
        FileLog.write(text)
        ui.post {
            lines.add("${stamp.format(Date())}  $text")
            while (lines.size > MAX_LINES) lines.removeAt(0)
            logView.text = lines.joinToString("\n")
            logScroll.post { logScroll.fullScroll(View.FOCUS_DOWN) }
        }
    }

    private companion object {
        const val TAG = "VoiceEntry"
        const val PREFS = "voiceentry"
        const val KEY_URL = "server_url"
        const val MAX_LINES = 200
        const val REQ_MIC = 1
        const val WAIT_TIMEOUT_MS = 10_000L
        const val WATCHDOG_MS = 1_000L
        const val CLOSE_GUARD_MS = 2_000L
    }
}
