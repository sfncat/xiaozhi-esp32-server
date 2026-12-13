#!/usr/bin/env python3
"""同进程同 session：真实输入 vs 合成输入 交替复测"""
import time
import numpy as np
from rapidocr import RapidOCR, EngineType, ModelType, OCRVersion
from rapidocr.inference_engine.onnxruntime import main as ortmain

captured = []
_orig = ortmain.OrtInferSession.__call__


def cap(self, input_dict):
    captured.append(input_dict)
    return _orig(self, input_dict)


ortmain.OrtInferSession.__call__ = cap

p = {"Det.engine_type": EngineType.ONNXRUNTIME, "Rec.engine_type": EngineType.ONNXRUNTIME,
     "Det.ocr_version": OCRVersion.PPOCRV6, "Rec.ocr_version": OCRVersion.PPOCRV6,
     "Det.model_type": ModelType.TINY, "Rec.model_type": ModelType.TINY,
     "EngineConfig.onnxruntime.use_cuda": True,
     "EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search": "EXHAUSTIVE"}
e = RapidOCR(params=p)
e("ref/Unifont点阵黑.png")

# 找 rec session（shape [N,3,48,W]）
rec_sess = rec_inp = None


def walk(o, seen=None, d=0):
    global rec_sess, rec_inp
    seen = seen or set()
    if id(o) in seen or d > 8:
        return
    seen.add(id(o))
    if hasattr(o, "get_inputs") and hasattr(o, "run"):
        try:
            inp = o.get_inputs()[0]
            shp = inp.shape
            if len(shp) == 4 and shp[1] == 3 and shp[2] == 48 and not isinstance(shp[3], int) is False:
                pass
            if len(shp) == 4 and shp[1] == 3 and shp[2] == 48 and isinstance(shp[3], str):
                rec_sess, rec_inp = o, inp
        except Exception:
            pass
    for v in getattr(o, "__dict__", {}).values():
        walk(v, seen, d + 1)


walk(e)
assert rec_sess is not None, "没找到 rec session"

# 真实输入（最后一次 rec 调用）
real = None
for arr in reversed(captured):
    a = arr if isinstance(arr, np.ndarray) else None
    if a is not None and a.ndim == 4 and a.shape[1] == 3 and a.shape[2] == 48:
        real = a
        break
assert real is not None, "没抓到真实 rec 输入"
print(f"真实输入: shape={real.shape} dtype={real.dtype} contig={real.flags['C_CONTIGUOUS']} "
      f"min={real.min():.4f} max={real.max():.4f} has_nan={np.isnan(real).any()} "
      f"abs<1e-6的个数={int((np.abs(real) < 1e-6).sum())} / {real.size}")

synth = np.random.randn(*real.shape).astype(np.float32)

for label, x in (("真实", real), ("合成", synth), ("真实", real), ("合成", synth)):
    rec_sess.run(None, {rec_inp.name: x[:1]})   # warmup 1 条
    t = time.time()
    for _ in range(3):
        rec_sess.run(None, {rec_inp.name: x})
    print(f"{label}输入 {x.shape}: {(time.time()-t)/3*1000:8.1f} ms")

# 再试：把真实输入复制一份（连续化）
real2 = np.ascontiguousarray(real)
t = time.time()
for _ in range(3):
    rec_sess.run(None, {rec_inp.name: real2})
print(f"真实(复制): {(time.time()-t)/3*1000:8.1f} ms")
