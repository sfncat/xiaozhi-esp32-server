#!/usr/bin/env python3
"""逐阶段计时：det / 每次 rec 调用的耗时与输入宽度"""
import sys
import time
import numpy as np

from rapidocr import RapidOCR, EngineType, ModelType, OCRVersion
import rapidocr.ch_ppocr_rec.main as recmod
import rapidocr.ch_ppocr_det.main as detmod

stage = {"det": [], "rec": [], "cls": []}

_orig_rec = recmod.TextRecognizer.__call__


def timed_rec(self, args):
    imgs = [args.img] if isinstance(args.img, np.ndarray) else args.img
    w = max(i.shape[1] for i in imgs)
    h = imgs[0].shape[0]
    t = time.perf_counter()
    out = _orig_rec(self, args)
    stage["rec"].append((len(imgs), w, h, (time.perf_counter() - t) * 1000))
    return out


recmod.TextRecognizer.__call__ = timed_rec

_orig_det = detmod.TextDetector.__call__


def timed_det(self, img):
    t = time.perf_counter()
    out = _orig_det(self, img)
    stage["det"].append(((time.perf_counter() - t) * 1000, img.shape[1], img.shape[0]))
    return out


detmod.TextDetector.__call__ = timed_det

algo = sys.argv[1] if len(sys.argv) > 1 else "EXHAUSTIVE"
p = {"Det.engine_type": EngineType.ONNXRUNTIME, "Rec.engine_type": EngineType.ONNXRUNTIME,
     "Det.ocr_version": OCRVersion.PPOCRV6, "Rec.ocr_version": OCRVersion.PPOCRV6,
     "Det.model_type": ModelType.TINY, "Rec.model_type": ModelType.TINY,
     "EngineConfig.onnxruntime.use_cuda": True,
     "EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search": algo}

e = RapidOCR(params=p)
img = "ref/Unifont点阵黑.png"
for run in range(3):
    stage = {"det": [], "rec": [], "cls": []}
    t = time.perf_counter()
    r = e(img)
    total = (time.perf_counter() - t) * 1000
    rec_sum = sum(x[3] for x in stage["rec"])
    det_sum = sum(x[0] for x in stage["det"])
    print(f"run{run}: total={total:.0f}ms det={det_sum:.0f}ms rec_calls={len(stage['rec'])} rec_sum={rec_sum:.0f}ms "
          f"lines={len(r.txts)}")
    for i, (n, w, h, ms) in enumerate(stage["rec"]):
        if ms > 50:
            print(f"    rec#{i}: batch={n} w={w} h={h} {ms:.0f}ms")
