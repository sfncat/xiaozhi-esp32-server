"""本地补丁 8：视觉输入尺寸预处理的行为用例（规范 D8）。

覆盖三件事：
1. 大图一定被缩到长边上限，且转成 JPEG（VLM 送图格式）；
2. 小图不放大、不重编码（避免对截图做无谓的有损转换）；
3. 开关置 0 / 非法数据时降级为原图，不抛异常。

依赖系统 ffmpeg/ffprobe（现网由 pydub 带入），缺失则整体 skip。
"""

import shutil
import subprocess

import pytest

from core.utils.image_utils import probe_image_size, shrink_image

FFMPEG = shutil.which("ffmpeg")

pytestmark = pytest.mark.skipif(
    not FFMPEG, reason="需要系统 ffmpeg（现网由 pydub 依赖带入）"
)


def _make_png(width: int, height: int) -> bytes:
    """用 ffmpeg 的 lavfi 源造一张纯色 PNG，避免引入 Pillow 依赖。"""
    proc = subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=red:s={width}x{height}",
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-vcodec",
            "png",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )
    return proc.stdout


def test_large_image_shrunk_and_converted_to_jpeg():
    data = _make_png(1024, 768)
    out = shrink_image(data, 512)

    assert out is not data
    assert out.startswith(b"\xff\xd8\xff"), "缩图后必须是 JPEG（mjpeg 输出）"

    size = probe_image_size(out)
    assert size is not None
    assert max(size) == 512, f"长边应等于上限 512，实际 {size}"


def test_small_image_untouched():
    data = _make_png(300, 200)
    # 只缩不放：已经够小就原对象返回，不做有损重编码
    assert shrink_image(data, 512) is data


def test_disabled_switch_returns_original():
    data = _make_png(1024, 768)
    assert shrink_image(data, 0) is data


def test_invalid_data_degrades_to_original():
    bogus = b"not an image at all"
    assert shrink_image(bogus, 512) == bogus
