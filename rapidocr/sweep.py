#!/usr/bin/env python3
"""端到端配置扫描：arena / algo / CPU-GPU，找最快组合"""
import sys
import time
from rapidocr import RapidOCR, EngineType, ModelType, OCRVersion

IMGS = ["ref/Unifont点阵黑.png", "ref/斗鱼追光体.png", "ref/白无常可可体·粗.png"]


def run(label, params, warm=2):
    t0 = time.time()
    e = RapidOCR(params=params)
    for _ in range(warm):
        e(IMGS[0])
    times = []
    for img in IMGS:
        t = time.time()
        e(img)
        times.append((time.time() - t) * 1000)
    total = (time.time() - t0) * 1000
    print(f"{label:<42} " + "  ".join(f"{m:7.0f}ms" for m in times) +
          f"  | avg={sum(times)/len(times):6.0f}ms", flush=True)


base = {"Det.engine_type": EngineType.ONNXRUNTIME, "Rec.engine_type": EngineType.ONNXRUNTIME,
        "Det.ocr_version": OCRVersion.PPOCRV6, "Rec.ocr_version": OCRVersion.PPOCRV6,
        "Det.model_type": ModelType.TINY, "Rec.model_type": ModelType.TINY}

cpu = dict(base)
run("CPU (ORT)", cpu)

for arena in ("kNextPowerOfTwo", "kSameAsRequested"):
    for algo in ("EXHAUSTIVE", "DEFAULT"):
        p = dict(base, **{"EngineConfig.onnxruntime.use_cuda": True,
                          "EngineConfig.onnxruntime.cuda_ep_cfg.arena_extend_strategy": arena,
                          "EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search": algo})
        run(f"GPU arena={arena} algo={algo}", p)
