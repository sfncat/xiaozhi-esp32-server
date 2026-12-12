#!/usr/bin/env python3
"""用「裸 PCM」走一遍 xiaozhi-server 的完整语音链路，不依赖 ESP32 / 浏览器 / 手机。

它做的事与 Android 原生客户端完全等价（同协议、无 Opus、无自定义握手头）：
    OTA POST → WS 连接 → hello(format=pcm) → listen start → 上行 16k s16le
    → listen stop → 收 stt / llm / tts → 收下行 24k s16le → 打印时间线

用途：改了服务端或插件后，30 秒内确认「语音这条链路没坏」，不用掏手机。

前置：
    1. server 在跑（默认 23101 OTA / 23102 WS）
    2. 有一段测试语音。不给 --pcm 时用它合成：
       POST {piper}/v1/audio/speech {"input": "..."} → wav → ffmpeg 转 16k

用法：
    python ws_probe.py                                  # 用 piper 合成「今天有什么要做的」
    python ws_probe.py --text "客厅空气怎么样"           # 换一句
    python ws_probe.py --pcm ./t16k.pcm                 # 用现成 pcm（16k 单声道 s16le）
    python ws_probe.py --ota http://127.0.0.1:23101/xiaozhi/ota/ --realtime 0

退出码：0 = 收到下行音频（链路通）；1 = 没收到或连不上。
"""
import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

try:
    import websockets
except ImportError:
    sys.exit("需要 websockets：pip install websockets")

UPLINK_CHUNK = 960          # 30ms @ 16k s16le


class Clock:
    def __init__(self):
        self.t0 = time.monotonic()

    def __call__(self):
        return f"{time.monotonic() - self.t0:7.2f}s"


def synth_pcm(text, piper_url, workdir):
    """用本地 piper 合成 16k 单声道 s16le，返回文件路径。"""
    req = urllib.request.Request(
        piper_url, data=json.dumps({"input": text}).encode(), method="POST",
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        wav = r.read()
    wav_path = os.path.join(workdir, "probe.wav")
    pcm_path = os.path.join(workdir, "probe.pcm")
    with open(wav_path, "wb") as f:
        f.write(wav)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", wav_path,
                    "-ar", "16000", "-ac", "1", "-f", "s16le", pcm_path],
                   check=True)
    return pcm_path


def ota(ota_url, device_id, client_id):
    body = {
        "version": 0, "uuid": "",
        "application": {"name": "ws-probe", "version": "1.0.0",
                        "compile_time": "2026-01-01 00:00:00",
                        "idf_version": "4.4.3", "elf_sha256": "0" * 64},
        "ota": {"label": "ws-probe"},
        "board": {"type": "ws-probe", "ssid": "ws-probe", "rssi": 0,
                  "channel": 0, "ip": "0.0.0.0", "mac": "02:00:00:00:00:01"},
        "flash_size": 0, "minimum_free_heap_size": 0,
        "mac_address": "02:00:00:00:00:01",
        "chip_model_name": "",
        "chip_info": {"model": 0, "cores": 0, "revision": 0, "features": 0},
        "partition_table": [{"label": "", "type": 0, "subtype": 0,
                             "address": 0, "size": 0}],
    }
    req = urllib.request.Request(
        ota_url, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Device-Id": device_id, "Client-Id": client_id})
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.loads(r.read())


async def run(args):
    ts = Clock()
    if args.pcm:
        pcm_path = args.pcm
    else:
        pcm_path = synth_pcm(args.text, args.piper, args.workdir)
    audio = open(pcm_path, "rb").read()
    print(f"{ts()} 上行音频 {len(audio)}B = {len(audio)/32000:.2f}s ({pcm_path})")

    info = ota(args.ota, args.device_id, args.client_id)
    ws_url = info["websocket"]["url"]
    token = info["websocket"].get("token") or ""
    sep = "&" if "?" in ws_url else "?"
    conn_url = f"{ws_url}{sep}device-id={args.device_id}&client-id={args.client_id}"
    if token:
        conn_url += "&authorization=" + urllib.parse.quote(token)
    print(f"{ts()} OTA ok -> {conn_url}")

    down_bytes = 0
    marks = {}
    async with websockets.connect(conn_url, max_size=None, open_timeout=10) as ws:
        print(f"{ts()} WS connected")

        await ws.send(json.dumps({
            "type": "hello", "device_id": args.device_id,
            "device_name": "ws-probe", "device_mac": "02:00:00:00:00:01",
            "audio_params": {"format": "pcm", "sample_rate": 16000,
                             "channels": 1, "frame_duration": 60},
            "features": {"mcp": False},
        }))
        print(f"{ts()} -> hello (pcm/16000)")

        hello = None
        while hello is None:
            raw = await asyncio.wait_for(ws.recv(), timeout=10)
            if isinstance(raw, str):
                msg = json.loads(raw)
                if msg.get("type") == "hello":
                    hello = msg
                    print(f"{ts()} <- hello session={msg.get('session_id')} "
                          f"audio_params={msg.get('audio_params')}")
                else:
                    print(f"{ts()} <- {raw[:100]}")
        sid = hello.get("session_id")

        await ws.send(json.dumps({"type": "listen", "state": "start",
                                  "mode": args.mode, "session_id": sid}))
        print(f"{ts()} -> listen start ({args.mode})")

        for i in range(0, len(audio), UPLINK_CHUNK):
            await ws.send(audio[i:i + UPLINK_CHUNK])
            if args.realtime:
                await asyncio.sleep(0.03)

        await ws.send(json.dumps({"type": "listen", "state": "stop",
                                  "session_id": sid}))
        t_stop = time.monotonic()
        print(f"{ts()} -> listen stop（等 ASR/LLM/TTS）")

        deadline = t_stop + args.wait
        while time.monotonic() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=5)
            except asyncio.TimeoutError:
                continue
            except websockets.ConnectionClosed as e:
                print(f"{ts()} WS closed code={e.code}")
                break
            if isinstance(raw, bytes):
                if down_bytes == 0:
                    marks["first_audio"] = time.monotonic() - t_stop
                    print(f"{ts()} <- 首个下行音频帧 {len(raw)}B")
                down_bytes += len(raw)
                continue
            msg = json.loads(raw)
            typ = msg.get("type")
            state = msg.get("state", "")
            text = (msg.get("text") or "")[:60]
            if typ == "stt":
                marks.setdefault("stt", time.monotonic() - t_stop)
            if typ == "llm":
                marks.setdefault("llm", time.monotonic() - t_stop)
            if typ == "tts" and state == "start":
                marks.setdefault("tts_start", time.monotonic() - t_stop)
            print(f"{ts()} <- {typ}/{state} {text}")
            if typ == "tts" and state == "stop":
                marks["tts_stop"] = time.monotonic() - t_stop
                break

    dur = down_bytes / 48000 if down_bytes else 0
    print(f"\n下行 {down_bytes}B ≈ {dur:.2f}s @24k s16le")
    if marks:
        print("耗时（相对 listen stop）：" + ", ".join(
            f"{k}={v:.2f}s" for k, v in marks.items()))
    return 0 if down_bytes else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ota", default="http://127.0.0.1:23101/xiaozhi/ota/")
    ap.add_argument("--piper", default="http://127.0.0.1:23103/v1/audio/speech")
    ap.add_argument("--text", default="今天有什么要做的")
    ap.add_argument("--pcm", help="现成的 16k 单声道 s16le 文件")
    ap.add_argument("--device-id", default="ws-probe-01")
    ap.add_argument("--client-id", default="ws-probe")
    ap.add_argument("--mode", default="manual", choices=["manual", "auto"])
    ap.add_argument("--realtime", type=int, default=1, help="1=按 30ms 节奏发")
    ap.add_argument("--wait", type=float, default=90.0, help="listen stop 后最多等多久")
    args = ap.parse_args()

    workdir = tempfile.mkdtemp(prefix="ws-probe-")
    args.workdir = workdir
    try:
        sys.exit(asyncio.run(run(args)))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
