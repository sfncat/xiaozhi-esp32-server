"""piper 本地 TTS 的 OpenAI 兼容薄包装。

对接 xiaozhi-esp32-server 的 OpenAITTS provider（core/providers/tts/openai.py）：
POST /v1/audio/speech {model, input, voice, response_format, speed} -> 音频字节。
xiaozhi-server 侧会用 pydub 把返回的 wav 重采样到 24k，故 piper 原生 22.05k 直接可用。

模型路径由 PIPER_MODEL 环境变量指定；并发用锁串行化（CPU 推理，无并行收益）。
"""

import io
import os
import re
import threading
import wave

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from piper import PiperVoice

MODEL_PATH = os.environ.get(
    "PIPER_MODEL",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "voices", "zh_CN-huayan-medium.onnx"),
)

app = FastAPI()
voice = PiperVoice.load(MODEL_PATH)
synth_lock = threading.Lock()


def normalize_tts_text(text: str) -> str:
    """把天气等符号转成中文读法，避免 piper 把 ~/℃/% 读成杂音。"""
    # 百分比：60% -> 百分之60（先处理，避免 % 被忽略）
    text = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"百分之\1", text)
    # 温度单位
    text = text.replace("℃", "摄氏度").replace("°C", "摄氏度").replace("°c", "摄氏度")
    # 数值范围：24~29 / 24～29 -> 24到29
    text = re.sub(r"(\d)\s*[~～]\s*(\d)", r"\1到\2", text)
    return text


def synthesize_wav_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        with synth_lock:
            if hasattr(voice, "synthesize_wav"):
                voice.synthesize_wav(text, wf)
            else:
                voice.synthesize(text, wf)
    return buf.getvalue()


@app.get("/health")
async def health():
    return JSONResponse({"status": "ok", "model": os.path.basename(MODEL_PATH)})


@app.post("/v1/audio/speech")
async def speech(req: Request):
    body = await req.json()
    text = (body.get("input") or "").strip()
    if not text:
        return JSONResponse({"error": "empty input"}, status_code=400)
    text = normalize_tts_text(text)
    wav = synthesize_wav_bytes(text)
    return Response(content=wav, media_type="audio/wav")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "23103")))
