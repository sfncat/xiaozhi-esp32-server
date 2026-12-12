package com.stackof.voiceentry

import android.content.Context
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * UI 日志同时落盘。
 *
 * 为什么需要：设备 logcat 主环形缓冲只有 **256 KiB**（`adb logcat -g` 实测），
 * 实测 **3 分钟**就被系统日志冲干净，事后复盘时一条 VoiceEntry 都捞不到。
 *
 * 取日志：
 * ```
 * adb shell run-as com.stackof.voiceentry cat files/voiceentry.log
 * ```
 * 滚动到 512 KiB 就改名成 `voiceentry.log.1`（只留一代），防止无限膨胀。
 */
object FileLog {

    private const val NAME = "voiceentry.log"
    private const val MAX_BYTES = 512 * 1024L

    private val stamp = SimpleDateFormat("MM-dd HH:mm:ss.SSS", Locale.US)
    private var file: File? = null

    fun init(ctx: Context) {
        file = File(ctx.filesDir, NAME)
    }

    @Synchronized
    fun write(text: String) {
        val f = file ?: return
        try {
            if (f.length() > MAX_BYTES) {
                val old = File(f.parentFile, "$NAME.1")
                old.delete()
                f.renameTo(old)
                f.createNewFile()
            }
            f.appendText("${stamp.format(Date())}  $text\n")
        } catch (_: Exception) {
            // 落盘失败不影响主流程
        }
    }
}
