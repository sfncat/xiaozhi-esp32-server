package com.stackof.voiceentry

import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import kotlin.math.max

/**
 * 录放音引擎：上行 16k 录音出帧，下行 24k 有界队列播放。
 *
 * 设计要点（对应 `docs/design/client-demo-规划.md` §4.2 / §4.3）：
 *  - 两个方向各一个线程。WS 回调线程**只 enqueue**，绝不直接写 AudioTrack —— 否则网络抖动会把
 *    播放线程卡住，进而回压到 WS 读线程。
 *  - 播放队列必须有上界：没有上界时，`abort` 之前的缓冲会让"打断"延迟到秒级。
 *  - 上行 16k / 下行 24k，两端各管各的；用 16k 播 24k 数据会快 1.5 倍且**不报错**。
 */
class AudioEngine(
    private val onFrame: (ByteArray) -> Unit,
    private val onError: (String) -> Unit,
) {

    companion object {
        const val UPSTREAM_RATE = 16000
        const val DOWNSTREAM_RATE = 24000

        /** 30ms @16k 单声道 s16le = 960B（服务端单帧上限 32000B，远未触顶）。 */
        const val FRAME_BYTES = 960

        /** ≈12s 缓冲。超了就丢最旧，保证"按下去就静音"的感知延迟在百毫秒级。 */
        private const val QUEUE_MAX_FRAMES = 200

        /**
         * 攒帧超时：凑不够 [prerollFrames] 也不能无限等，否则服务端只发一帧时永远不出声。
         * 200ms ≈ 3.3 帧 @60ms，比 3 帧的 180ms 略宽，保证正常情况能攒满。
         */
        private const val PREROLL_TIMEOUT_MS = 200L
    }

    // ---------------- 上行 ----------------

    private var record: AudioRecord? = null
    private var recordThread: Thread? = null

    @Volatile
    private var recording = false

    val isRecording: Boolean get() = recording

    /** 返回 false 表示起不来，调用方不要再发 `listen start`（否则服务端等一段没有音频的输入）。 */
    fun startRecording(): Boolean {
        if (recording) return true
        val rec = record ?: buildRecord() ?: return false
        try {
            rec.startRecording()
        } catch (e: Exception) {
            onError("startRecording 失败：${e.message}")
            return false
        }
        if (rec.recordingState != AudioRecord.RECORDSTATE_RECORDING) {
            onError("startRecording 后状态是 ${rec.recordingState}（不是 RECORDING）")
            return false
        }
        recording = true
        recordThread = Thread({ recordLoop(rec) }, "voice-record").apply { start() }
        return true
    }

    fun stopRecording() {
        if (!recording) return
        recording = false
        try {
            recordThread?.join(300)
        } catch (_: InterruptedException) {
        }
        recordThread = null
        try {
            record?.stop()
        } catch (_: Exception) {
        }
    }

    private fun buildRecord(): AudioRecord? {
        val min = AudioRecord.getMinBufferSize(
            UPSTREAM_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT
        )
        if (min <= 0) {
            // 规划 §六.4：个别机型 16k 不支持。demo 不提前加重采样分支，先如实报出来。
            onError("AudioRecord 不支持 16k（getMinBufferSize=$min）；需退到 44100 再重采样")
            return null
        }
        val rec = try {
            AudioRecord(
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                UPSTREAM_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                max(min, FRAME_BYTES * 8),
            )
        } catch (e: Exception) {
            onError("AudioRecord 构造失败：${e.message}")
            return null
        }
        if (rec.state != AudioRecord.STATE_INITIALIZED) {
            onError("AudioRecord 未初始化（state=${rec.state}）")
            rec.release()
            return null
        }
        record = rec
        return rec
    }

    private fun recordLoop(rec: AudioRecord) {
        val buf = ByteArray(FRAME_BYTES)
        while (recording) {
            val n = try {
                rec.read(buf, 0, buf.size)
            } catch (e: Exception) {
                onError("read 失败：${e.message}")
                -1
            }
            when {
                n > 0 -> onFrame(buf.copyOf(n))
                n < 0 -> {
                    onError("read 返回 $n（录音被打断）")
                    break
                }
            }
        }
    }

    // ---------------- 下行 ----------------

    private var track: AudioTrack? = null
    private var playThread: Thread? = null
    private val queue = ArrayDeque<ByteArray>()
    private val lock = Object()

    @Volatile
    private var playing = false

    /**
     * 队列"排空过"标记。置 true 后播放线程要先攒够 [prerollFrames] 帧再写 ——
     * 服务端按句合成，句间有空隙，拿到首帧就写会让 AudioTrack 缓冲跑空（underrun，听感是句首咔哒/断音）。
     * 只在从空闲恢复时攒，正常连播不受影响。受 [lock] 保护。
     */
    private var starving = true

    @Volatile
    var droppedFrames: Int = 0
        private set

    /**
     * 攒帧数（默认 3 帧 ≈180ms）。实测 2 帧仍会每轮留下 1 次 underrun（2026-12-12 第 6–8 轮各 +1），
     * 调到 3 帧看能否归零。调大抗空隙能力强、首音频延迟变高；1 = 不攒（0.2.0 的行为）。
     */
    @Volatile
    var prerollFrames: Int = 3

    /** `AudioTrack.getUnderrunCount()`（API 24+），比翻 logcat 准。 */
    val underrunCount: Int get() = track?.underrunCount ?: 0

    fun startPlayback() {
        if (playing) return
        if (track == null && !ensureTrack()) return
        synchronized(lock) { starving = true }
        playing = true
        playThread = Thread({ playLoop() }, "voice-play").apply { start() }
    }

    fun enqueue(frame: ByteArray) {
        synchronized(lock) {
            if (queue.size >= QUEUE_MAX_FRAMES) {
                queue.removeFirst()
                droppedFrames++
            }
            queue.addLast(frame)
            lock.notifyAll()
        }
    }

    /** 打断：清队列 + flush 已缓冲音频。只发 `abort` 不清本地，用户会听到"打断失败"。 */
    fun stopPlaybackAndClear() {
        synchronized(lock) {
            queue.clear()
            starving = true
            lock.notifyAll()
        }
        track?.let {
            try {
                it.pause()
                it.flush()
                it.play()
            } catch (_: Exception) {
            }
        }
    }

    fun release() {
        stopRecording()
        synchronized(lock) {
            playing = false
            queue.clear()
            starving = true
            lock.notifyAll()
        }
        try {
            playThread?.join(300)
        } catch (_: InterruptedException) {
        }
        playThread = null
        track?.let {
            try {
                it.pause()
                it.flush()
                it.release()
            } catch (_: Exception) {
            }
        }
        track = null
        record?.let {
            try {
                it.release()
            } catch (_: Exception) {
            }
        }
        record = null
    }

    private fun ensureTrack(): Boolean {
        track?.let { return true }
        val min = AudioTrack.getMinBufferSize(
            DOWNSTREAM_RATE, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT
        )
        if (min <= 0) {
            onError("AudioTrack 不支持 24k（getMinBufferSize=$min）")
            return false
        }
        // ≈200ms，双倍余量：太小会频繁 underrun，太大首音频延迟变高
        val bufSize = max(min * 2, DOWNSTREAM_RATE / 5 * 2)
        val t = try {
            AudioTrack(
                AudioManager.STREAM_MUSIC,
                DOWNSTREAM_RATE,
                AudioFormat.CHANNEL_OUT_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                bufSize,
                AudioTrack.MODE_STREAM,
            )
        } catch (e: Exception) {
            onError("AudioTrack 构造失败：${e.message}")
            return false
        }
        if (t.state != AudioTrack.STATE_INITIALIZED) {
            onError("AudioTrack 未初始化（state=${t.state}）")
            t.release()
            return false
        }
        t.play()
        track = t
        return true
    }

    private fun playLoop() {
        while (true) {
            val frame = nextFrame() ?: return
            val t = track ?: return
            try {
                t.write(frame, 0, frame.size)
            } catch (e: Exception) {
                onError("write 失败：${e.message}")
                return
            }
        }
    }

    /**
     * 取下一帧，返回 null = 停止播放。
     * 从空闲恢复时先攒 [prerollFrames] 帧；连播中只等 1 帧。
     */
    private fun nextFrame(): ByteArray? = synchronized(lock) {
        while (playing) {
            if (starving) {
                // 攒帧有超时上限：服务端只发 1 帧（或最后一句只剩 1 帧）时也必须播出去
                val deadline = android.os.SystemClock.uptimeMillis() + PREROLL_TIMEOUT_MS
                while (playing && queue.size < prerollFrames) {
                    val left = deadline - android.os.SystemClock.uptimeMillis()
                    if (left <= 0L) break
                    try {
                        lock.wait(left)
                    } catch (_: InterruptedException) {
                        return null
                    }
                }
                if (!playing) return null
                if (queue.isEmpty()) continue // 超时了还是空 → 回到顶部重新等
                starving = false
                return queue.removeFirst()
            }
            if (queue.isNotEmpty()) return queue.removeFirst()
            // 排空了：下次有数据要重新攒帧
            starving = true
            try {
                lock.wait()
            } catch (_: InterruptedException) {
                return null
            }
        }
        null
    }
}
