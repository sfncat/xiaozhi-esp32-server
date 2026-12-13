#!/usr/bin/env python3
"""RapidOCR 单端口服务（222/route50）：REST + MCP over HTTP，同进程共享一个引擎实例。

契约照抄 paddleocr-mcp/server.py（58/231 现网同款，调用口径见 ref/CALL.md）：
  GET  /health                                 服务与模型状态
  POST /ocr                                    图片 → 文本/JSON（multipart 字段 file，
                                               可选 output_mode=simple|detailed）
  MCP Streamable HTTP：/mcp                    工具 ocr(input_data, output_mode)

与 58/231 PaddleOCR 服务的差异（详见 README.md「服务」节）：
  · 引擎是 RapidOCR(ONNX)，档位/加速由 RAPIDOCR_SERVER_PROFILE 选，进程启动时定死
  · 只收图片不收 PDF（rapidocr 不解析 PDF），PDF 会明确报错
  · detailed 的 bbox 是轴对齐 [x1,y1,x2,y2]（rapidocr 原生 4 角点，取 min/max 压平，
    与 58/231 实际返回形状一致）

环境变量：
  RAPIDOCR_SERVER_PROFILE  small-gpu(默认) / tiny-gpu / small-cpu / tiny-cpu
  RAPIDOCR_SERVER_HOST     默认 0.0.0.0
  RAPIDOCR_SERVER_PORT     默认 10201（与 58/231 同号，机位不冲突）

档位预设的依据（全部是 2026-12-12 在 222 的实测，见 README.md「对比」节）：
  small-gpu  1.04s/张、532MB 显存、关键串 23/30 —— 质量最好且最快，故为默认
  tiny-gpu   0.92s/张、787MB 显存、19/30
  tiny-cpu   0.72s/张、0 显存、19/30 —— 显存吃紧时的退路
  small-cpu  3.7s/张、0 显存、22/30 —— 只在不想碰 GPU 时用
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import tempfile
import time
import urllib.parse
import urllib.request
from statistics import mean

import numpy as np
import uvicorn
from fastmcp import FastMCP
from PIL import Image, ImageDraw, ImageFont
from starlette.requests import Request
from starlette.responses import JSONResponse

from rapidocr import EngineType, ModelType, OCRVersion, RapidOCR

# ---------------------------------------------------------------- 档位预设

_PROFILES: dict[str, dict] = {
    "small-gpu": {"tier": "small", "gpu": True, "tuned": True},
    "tiny-gpu": {"tier": "tiny", "gpu": True, "tuned": False},
    "small-cpu": {"tier": "small", "gpu": False, "tuned": False},
    "tiny-cpu": {"tier": "tiny", "gpu": False, "tuned": False},
}


def _build_params(profile: str) -> dict:
    cfg = _PROFILES[profile]
    mt = ModelType.SMALL if cfg["tier"] == "small" else ModelType.TINY
    params: dict = {
        "Det.engine_type": EngineType.ONNXRUNTIME,
        "Rec.engine_type": EngineType.ONNXRUNTIME,
        "Det.ocr_version": OCRVersion.PPOCRV6,
        "Rec.ocr_version": OCRVersion.PPOCRV6,
        "Det.model_type": mt,
        "Rec.model_type": mt,
    }
    if cfg["gpu"]:
        # 两个必须钉死的坑（详见 README.md「三道坑」）：
        # 1) CUDA 开关的键名是 EngineConfig.onnxruntime.use_cuda；
        #    写 Det.use_cuda 会被静默忽略——结果其实是 CPU 还查不出来
        # 2) cudnn_conv_algo_search 必须 DEFAULT；EXHAUSTIVE 在 sm_52 上病态慢
        #    （端到端 5.7s vs 0.9s），算法搜索缓存被反复打掉
        params["EngineConfig.onnxruntime.use_cuda"] = True
        params["EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search"] = "DEFAULT"
        if cfg["tuned"]:
            # 显存三件套（small-gpu 专用，实测 1469MB → 532MB，且 1810ms → 1042ms）：
            # arena 不按 2 的幂扩容 + 384MB 上限（256MB 会 OOM）+ det 限长边 736
            params["EngineConfig.onnxruntime.cuda_ep_cfg.arena_extend_strategy"] = "kSameAsRequested"
            params["EngineConfig.onnxruntime.cuda_ep_cfg.gpu_mem_limit"] = 384 * 1024 * 1024
            params["Det.limit_type"] = "max"
            params["Det.limit_side_len"] = 736
    return params


# ---------------------------------------------------------------- 启动参数

def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="RapidOCR 单端口服务（REST + MCP）")
    p.add_argument("--host", default=os.getenv("RAPIDOCR_SERVER_HOST", "0.0.0.0"))
    p.add_argument("--port", type=int, default=int(os.getenv("RAPIDOCR_SERVER_PORT", "10201")))
    p.add_argument("--profile", default=os.getenv("RAPIDOCR_SERVER_PROFILE", "small-gpu"),
                   choices=sorted(_PROFILES), help="档位（进程启动时定死）")
    return p.parse_args()


ARGS = _parse_args()
if ARGS.profile not in _PROFILES:
    raise SystemExit(f"未知 RAPIDOCR_SERVER_PROFILE={ARGS.profile!r}，可选：{sorted(_PROFILES)}")

MCP = FastMCP(name=f"RapidOCR {_PROFILES[ARGS.profile]['tier']} MCP server", mask_error_details=True)

ENGINE: RapidOCR | None = None
_STARTED = False
_LOCK = asyncio.Lock()  # 同一个引擎实例串行推理（RapidOCR 非线程安全）

_IMG_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff", ".gif"}
_MAX_INPUT = 30 * 1024 * 1024  # 下载/解码上限 30MB


# ---------------------------------------------------------------- 结果格式化（对齐 58/231 口径）

def _lines_of(res) -> list[dict]:
    """抽出 (text, confidence, bbox[4]) 列表；bbox 轴对齐压平，形状同 Paddle 版。"""
    txts = list(res.txts or [])
    scores = list(res.scores or [])
    boxes = res.boxes
    out = []
    for i, txt in enumerate(txts):
        conf = float(scores[i]) if i < len(scores) else 0.0
        bbox = None
        if boxes is not None and i < len(boxes):
            pts = np.asarray(boxes[i], dtype=np.int64)  # (4,2) 四角点
            bbox = [int(pts[:, 0].min()), int(pts[:, 1].min()),
                    int(pts[:, 0].max()), int(pts[:, 1].max())]
        out.append({"text": txt, "confidence": conf, "bbox": bbox})
    return out


def _format(res, detailed: bool) -> str:
    """simple → 纯文本 + 置信度尾行；detailed → JSON 字符串。空图 → No text detected。"""
    lines = _lines_of(res)
    text = "\n".join(l["text"] for l in lines)
    if not text.strip():
        return "No text detected" if not detailed else json.dumps(
            {"error": "No text detected"}, ensure_ascii=False)

    if detailed:
        conf = mean([l["confidence"] for l in lines]) if lines else 0.0
        return json.dumps(
            {"text": text, "confidence": conf, "text_lines": lines},
            ensure_ascii=False, indent=2)

    conf = mean([l["confidence"] for l in lines]) if lines else 0.0
    out = text
    if conf > 0:
        out += f"\n\nConfidence: {(conf * 100):.1f}% | {len(lines)} text lines"
    return out


# ---------------------------------------------------------------- 输入物化（MCP 侧）

def _materialize(input_data: str) -> tuple[str, bool]:
    """支持：服务端绝对路径 / http(s) URL / data: URL / 纯 base64。返回 (路径, 是临时文件)。"""
    s = (input_data or "").strip()
    if not s:
        raise ValueError("input_data 为空")

    if s.startswith(("http://", "https://")):
        suffix = os.path.splitext(urllib.parse.urlparse(s).path)[1] or ".png"
        if suffix.lower() not in _IMG_EXT:
            suffix = ".png"
        with urllib.request.urlopen(s, timeout=30) as r:
            data = r.read(_MAX_INPUT + 1)
        if len(data) > _MAX_INPUT:
            raise ValueError(f"输入超过 {_MAX_INPUT // (1024 * 1024)}MB 上限")
        fd, path = tempfile.mkstemp(suffix=suffix)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return path, True

    if s.startswith("data:"):
        header, sep, b64 = s.partition(",")
        if not sep:
            raise ValueError("data: URL 缺少逗号分隔的负载")
        mime = header[5:].split(";")[0] if len(header) > 5 else ""
        ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
               "image/bmp": ".bmp", "image/tiff": ".tif"}.get(mime, ".png")
        raw = base64.b64decode(b64)
        if len(raw) > _MAX_INPUT:
            raise ValueError(f"输入超过 {_MAX_INPUT // (1024 * 1024)}MB 上限")
        fd, path = tempfile.mkstemp(suffix=ext)
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        return path, True

    if os.path.isfile(s):  # 服务端路径（注意：是「服务端」的路径，跨机调用请用 URL/base64）
        if os.path.splitext(s)[1].lower() not in _IMG_EXT:
            raise ValueError(f"只支持图片 {sorted(_IMG_EXT)}，不支持 PDF 等其他格式")
        return s, False

    # 退回 base64
    try:
        raw = base64.b64decode("".join(s.split()), validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(
            "无法识别输入：须为服务端存在的文件路径、http(s) URL、data: URL 或 base64 图片"
        ) from exc
    if not raw:
        raise ValueError("base64 解码结果为空")
    if len(raw) > _MAX_INPUT:
        raise ValueError(f"输入超过 {_MAX_INPUT // (1024 * 1024)}MB 上限")
    fd, path = tempfile.mkstemp(suffix=".png")
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    return path, True


async def _infer(path: str):
    """串行推理（共享引擎），返回 (result, 秒)。"""
    assert ENGINE is not None
    async with _LOCK:
        t = time.perf_counter()
        res = await asyncio.to_thread(ENGINE, path)
        return res, time.perf_counter() - t


def _warmup(engine: RapidOCR) -> None:
    """启动时预热：造一张带大字的图跑一遍，把模型加载与 CUDA 算法搜索都做掉。"""
    img = Image.new("RGB", (640, 160), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=64)
    except TypeError:  # 旧版 Pillow 没有 size 参数
        font = ImageFont.load_default()
    draw.text((24, 40), "OCR WARMUP 12345", fill="black", font=font)
    res = engine(np.asarray(img))
    n = len(list(res.txts or []))
    print(f"[rapidocr] warmup 完成，识别到 {n} 行"
          + ("" if n else "（0 行，仅完成加载，首次真实请求可能稍慢）"), flush=True)


# ---------------------------------------------------------------- HTTP 端点

@MCP.custom_route("/health", methods=["GET"])
async def health(request: Request):  # noqa: ARG001
    cfg = _PROFILES[ARGS.profile]
    return JSONResponse(
        {
            "status": "ok" if _STARTED else "starting",
            "service": "rapidocr",
            "model": "PP-OCRv6",
            "profile": ARGS.profile,
            "tier": cfg["tier"],
            "device": "gpu" if cfg["gpu"] else "cpu",
            "tuned": bool(cfg["tuned"]),
            "mcp_endpoint": "/mcp",
            "rest_endpoints": ["/ocr"],
        }
    )


@MCP.custom_route("/ocr", methods=["POST"])
async def ocr_rest(request: Request):
    form = await request.form()
    up = form.get("file")
    if up is None:
        return JSONResponse({"error": "缺少 multipart 字段 file"}, status_code=400)
    output_mode = (form.get("output_mode") or "simple").lower()
    data = await up.read()
    if len(data) > _MAX_INPUT:
        return JSONResponse({"error": f"输入超过 {_MAX_INPUT // (1024 * 1024)}MB 上限"},
                            status_code=413)
    suffix = os.path.splitext(getattr(up, "filename", "") or "")[1] or ".png"
    if suffix.lower() == ".pdf":
        return JSONResponse({"error": "只支持图片，不支持 PDF（58/231 的 PaddleOCR 版才收 PDF）"},
                            status_code=400)
    if suffix.lower() not in _IMG_EXT:
        suffix = ".png"
    fd, path = tempfile.mkstemp(suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            res, dt = await _infer(path)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": f"OCR 失败：{exc}"}, status_code=500)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass

    detailed = output_mode == "detailed"
    formatted = _format(res, detailed=detailed)
    if detailed:
        return JSONResponse({"result": json.loads(formatted),
                             "seconds": round(dt, 2), "mode": output_mode})
    return JSONResponse({"text": formatted, "seconds": round(dt, 2), "mode": output_mode})


# ---------------------------------------------------------------- MCP 工具

async def _tool_ocr(input_data: str, output_mode: str = "simple") -> str:
    """RapidOCR 识别图片文字（与 REST /ocr 同一口径）。

    Args:
        input_data: 图片。四种形式：http(s):// URL、**服务端**绝对路径、base64 字符串、
            data: URL。只支持图片（png/jpg/bmp/webp/tif/gif），不支持 PDF。
            ⚠️ 绝对路径是「服务端」的路径；跨机调用请用 URL 或 base64。
        output_mode: ``simple``（默认，纯文本 + 置信度尾行）/ ``detailed``
            （JSON：text / confidence / text_lines[{text, confidence, bbox}]）。
    """
    path, is_tmp = _materialize(input_data)
    try:
        res, _dt = await _infer(path)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"OCR 失败：{exc}") from exc
    finally:
        if is_tmp:
            try:
                os.unlink(path)
            except OSError:
                pass
    return _format(res, detailed=(output_mode or "simple").lower() == "detailed")


MCP.tool("ocr", description=(
    "RapidOCR OCR 工具。对图片做文字识别，返回简单文本或带置信度/文本框的 JSON。"
    " 输入支持 URL、服务端路径、base64、data: URL（仅图片，不支持 PDF）。"
))(_tool_ocr)

APP = MCP.http_app(path="/mcp", transport="streamable-http")


async def _serve() -> None:
    global ENGINE, _STARTED
    ENGINE = RapidOCR(params=_build_params(ARGS.profile))
    await asyncio.to_thread(_warmup, ENGINE)
    _STARTED = True
    config = uvicorn.Config(APP, host=ARGS.host, port=ARGS.port, log_level="info")
    server = uvicorn.Server(config)
    print(f"[rapidocr] profile={ARGS.profile} tier={_PROFILES[ARGS.profile]['tier']} "
          f"device={'gpu' if _PROFILES[ARGS.profile]['gpu'] else 'cpu'} "
          f"-> {ARGS.host}:{ARGS.port}", flush=True)
    await server.serve()


if __name__ == "__main__":
    asyncio.run(_serve())
