"""图片预处理：把上传图缩到 VLM 友好的尺寸（本地补丁 8，见 docs/PATCHES.md）。

现象：`core/api/vision_handler.py` 原先只卡 5MB 体积、不卡像素，原图直送 VLM。
实测数据（2026-12-12，Qwen3-VL-8B Q4_K_S @ 192.168.5.58:58382，--device Vulkan1，
同一张 377x837 截图、同一句提问）：

    送图尺寸              视觉+文本 token   prefill    端到端
    原图 377x837 PNG           334 tok       5.2s       7.6s
    长边 512 (231x512)         118 tok       1.9s       4.3s
    长边 1024（放大）          472 tok       8.3s      10.7s

    token 数 ≈ 像素面积 / 1000（Qwen3-VL 为 32x32 patch），故 4000x3000 手机照片
    ≈ 11700 视觉 token，按实测 62 tok/s 的 prefill 速度需要约 190s，且吃掉 16k
    上下文的大半。

为什么这样改：视觉 token 与像素面积近似线性，缩图是唯一能线性降 prefill 的手段；
且 llama.cpp 侧的 n_ctx 只有 16384，原图直送会直接撞上限。

开关：`server.vision_max_side`（默认 512；设 0 关闭预处理，回退原图直送）。
只缩不放：长边已 ≤ max_side 时原样返回，避免对截图做无谓的有损重编码。

依赖：只调用系统 ffmpeg/ffprobe（pydub 本就依赖 ffmpeg，现网已具备），不新增
Python 包；任一工具缺失时降级为原图，不阻断请求。
"""

import shutil
import subprocess

from config.logger import setup_logging

TAG = __name__
logger = setup_logging()

_FFMPEG = shutil.which("ffmpeg")
_FFPROBE = shutil.which("ffprobe")


def probe_image_size(data: bytes):
    """读取图片宽高，返回 (width, height)；探测不到返回 None。"""
    if not _FFPROBE:
        return None
    try:
        proc = subprocess.run(
            [
                _FFPROBE,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height",
                "-of",
                "csv=p=0",
                "pipe:0",
            ],
            input=data,
            capture_output=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        w, h = proc.stdout.decode().strip().split(",")[:2]
        return int(w), int(h)
    except (ValueError, UnicodeDecodeError):
        return None


def shrink_image(data: bytes, max_side: int = 512, quality: int = 4) -> bytes:
    """等比缩到长边 <= max_side 并转 JPEG；只缩不放，任何失败都原样返回。

    max_side <= 0 表示关闭预处理（补丁 8 的开关语义）。
    quality 为 ffmpeg 的 -q:v（2~31，越小越好，4 约等于 JPEG q85）。
    """
    if max_side <= 0:
        return data
    if not _FFMPEG:
        logger.bind(tag=TAG).warning("未找到 ffmpeg，跳过图片缩放，按原图送 VLM")
        return data

    size = probe_image_size(data)
    if size and max(size) <= max_side:
        return data

    vf = (
        f"scale=w='min({max_side},iw)':h='min({max_side},ih)'"
        ":force_original_aspect_ratio=decrease"
    )
    cmd = [
        _FFMPEG,
        "-v",
        "error",
        "-i",
        "pipe:0",
        "-frames:v",
        "1",  # GIF 等多帧图只取第一帧
        "-vf",
        vf,
        "-q:v",
        str(quality),
        "-pix_fmt",
        "yuvj420p",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, input=data, capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        logger.bind(tag=TAG).warning(f"图片缩放失败，按原图送 VLM: {e}")
        return data

    if proc.returncode != 0 or not proc.stdout:
        detail = proc.stderr.decode(errors="replace")[:200]
        logger.bind(tag=TAG).warning(
            f"图片缩放失败（rc={proc.returncode}），按原图送 VLM: {detail}"
        )
        return data

    logger.bind(tag=TAG).debug(
        f"图片缩放 {size} -> 长边≤{max_side}，{len(data)}B -> {len(proc.stdout)}B"
    )
    return proc.stdout
