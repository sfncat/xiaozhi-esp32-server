#!/usr/bin/env python3
"""显存构成与压缩实验：小模型到底为什么要 1.5G？
分别测：CUDA context 底噪 / ORT arena 策略 / gpu_mem_limit 上限 / workspace 开关
"""
import subprocess
import time

from rapidocr import RapidOCR, EngineType, ModelType, OCRVersion

IMGS = ["ref/Unifont点阵黑.png", "ref/斗鱼追光体.png", "ref/白无常可可体·粗.png"]


def gpu_mb():
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used",
                          "--format=csv,noheader,nounits"],
                         capture_output=True, text=True, timeout=5).stdout.strip()
    return int(out)


BASE = gpu_mb()
print(f"空机基线: {BASE}MB\n")

mt = ModelType.SMALL


def scenario(label, extra, n=9):
    p = {"Det.engine_type": EngineType.ONNXRUNTIME, "Rec.engine_type": EngineType.ONNXRUNTIME,
         "Det.ocr_version": OCRVersion.PPOCRV6, "Rec.ocr_version": OCRVersion.PPOCRV6,
         "Det.model_type": mt, "Rec.model_type": mt,
         "EngineConfig.onnxruntime.use_cuda": True}
    p.update(extra)
    e = RapidOCR(params=p)
    e(IMGS[0])                                   # 加载 + 预热
    loaded = gpu_mb()
    t0 = time.time()
    for i in range(n):
        e(IMGS[i % 3])
    wall = (time.time() - t0) / n
    peak = gpu_mb()
    print(f"{label:<46} 加载后={loaded:5d}MB  稳态峰值={peak:5d}MB  {wall:.2f}s/张")
    return peak


import sys
CHOICES = {
    "A": ("默认 kNextPowerOfTwo", {"cudnn_conv_algo_search": "DEFAULT"}),
    "B": ("kSameAsRequested", {"cudnn_conv_algo_search": "DEFAULT",
                               "arena_extend_strategy": "kSameAsRequested"}),
    "C": ("kForceRelease", {"cudnn_conv_algo_search": "DEFAULT",
                            "arena_extend_strategy": "kForceRelease"}),
    "D": ("kSameAsRequested+gpu_mem_limit=512MB",
          {"cudnn_conv_algo_search": "DEFAULT",
           "arena_extend_strategy": "kSameAsRequested",
           "gpu_mem_limit": 512 * 1024 * 1024}),
    "E": ("kForceRelease+gpu_mem_limit=512MB",
          {"cudnn_conv_algo_search": "DEFAULT",
           "arena_extend_strategy": "kForceRelease",
           "gpu_mem_limit": 512 * 1024 * 1024}),
    "F": ("cudnn_conv_use_max_workspace=False",
          {"cudnn_conv_algo_search": "DEFAULT",
           "cudnn_conv_use_max_workspace": False}),
    "L256": ("kSameAsRequested+limit=256MB", {"cudnn_conv_algo_search": "DEFAULT",
           "arena_extend_strategy": "kSameAsRequested", "gpu_mem_limit": 256*1024*1024}),
    "L384": ("kSameAsRequested+limit=384MB", {"cudnn_conv_algo_search": "DEFAULT",
           "arena_extend_strategy": "kSameAsRequested", "gpu_mem_limit": 384*1024*1024}),
    "L448": ("kSameAsRequested+limit=448MB", {"cudnn_conv_algo_search": "DEFAULT",
           "arena_extend_strategy": "kSameAsRequested", "gpu_mem_limit": 448*1024*1024}),
    "TB": ("tiny+kSameAsRequested", {"cudnn_conv_algo_search": "DEFAULT",
           "arena_extend_strategy": "kSameAsRequested"}),
    "TD": ("tiny+kSameAsRequested+limit=384MB", {"cudnn_conv_algo_search": "DEFAULT",
           "arena_extend_strategy": "kSameAsRequested", "gpu_mem_limit": 384*1024*1024}),
    "T": ("tiny 默认", None),
}
key = sys.argv[1]
label, cfg = CHOICES[key]
if cfg is None or key.startswith("T"):
    mt = ModelType.TINY
    extra = {"EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search": "DEFAULT"}
else:
    mt = ModelType.SMALL
    extra = {f"EngineConfig.onnxruntime.cuda_ep_cfg.{k}": v for k, v in cfg.items()}
scenario(f"{key} {label}", extra)
