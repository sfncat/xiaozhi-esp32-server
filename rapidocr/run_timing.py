#!/usr/bin/env python3
"""钻到 session.run 层：哪个模型调用慢、输入什么形状、耗时多少"""
import sys
import time
import numpy as np

from rapidocr import RapidOCR, EngineType, ModelType, OCRVersion
from rapidocr.inference_engine.onnxruntime import main as ortmain

log = []
_orig = ortmain.OrtInferSession.__call__


def timed(self, input_dict):
    if isinstance(input_dict, dict):
        shapes = {k: getattr(v, "shape", None) for k, v in input_dict.items()}
    else:
        shapes = {"_arr": getattr(input_dict, "shape", None)}
    t = time.perf_counter()
    out = _orig(self, input_dict)
    ms = (time.perf_counter() - t) * 1000
    log.append((str(getattr(self, "model_path", "?")).split("/")[-1], shapes, ms))
    return out


ortmain.OrtInferSession.__call__ = timed

algo = sys.argv[1] if len(sys.argv) > 1 else "EXHAUSTIVE"
p = {"Det.engine_type": EngineType.ONNXRUNTIME, "Rec.engine_type": EngineType.ONNXRUNTIME,
     "Det.ocr_version": OCRVersion.PPOCRV6, "Rec.ocr_version": OCRVersion.PPOCRV6,
     "Det.model_type": ModelType.TINY, "Rec.model_type": ModelType.TINY,
     "EngineConfig.onnxruntime.use_cuda": True,
     "EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search": algo}

e = RapidOCR(params=p)
img = sys.argv[2] if len(sys.argv) > 2 else "ref/Unifont点阵黑.png"
for run in range(3):
    log.clear()
    t = time.perf_counter()
    r = e(img)
    total = (time.perf_counter() - t) * 1000
    print(f"run{run}: total={total:.0f}ms lines={len(r.txts)}")
    for model, shapes, ms in log:
        if ms > 30:
            print(f"    {ms:8.1f}ms  {model:<32} {shapes}")
