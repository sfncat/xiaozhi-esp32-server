#!/usr/bin/env python3
"""拿 e2e 创建的 session，用合成输入复测：区分「session 配置」还是「输入数据」"""
import time
import numpy as np
from rapidocr import RapidOCR, EngineType, ModelType, OCRVersion

p = {"Det.engine_type": EngineType.ONNXRUNTIME, "Rec.engine_type": EngineType.ONNXRUNTIME,
     "Det.ocr_version": OCRVersion.PPOCRV6, "Rec.ocr_version": OCRVersion.PPOCRV6,
     "Det.model_type": ModelType.TINY, "Rec.model_type": ModelType.TINY,
     "EngineConfig.onnxruntime.use_cuda": True,
     "EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search": "EXHAUSTIVE"}
e = RapidOCR(params=p)
e("ref/Unifont点阵黑.png")  # 触发所有 session 创建

sessions = []


def walk(o, seen=None, d=0):
    seen = seen or set()
    if id(o) in seen or d > 8:
        return
    seen.add(id(o))
    if hasattr(o, "get_providers") and hasattr(o, "run"):
        sessions.append(o)
    for v in getattr(o, "__dict__", {}).values():
        walk(v, seen, d + 1)


walk(e)
print(f"找到 {len(sessions)} 个 session")
for s in sessions:
    if not hasattr(s, "get_inputs"):
        print(f"  (跳过无 get_inputs 的对象: {type(s).__name__})")
        continue
    inp = s.get_inputs()[0]
    print(f"  input={inp.name} shape={inp.shape} dtype={inp.type} providers={s.get_providers()}")
    # 只对 rec 形状 [N,3,48,W]（W 动态）做合成复测
    shp = inp.shape
    is_rec = len(shp) == 4 and shp[1] == 3 and shp[2] == 48 and not isinstance(shp[3], int)
    if not is_rec:
        print("    (跳过)")
        continue
    for (b, w) in [(6, 320), (6, 973), (12, 913)]:
        x = np.random.randn(b, 3, 48, w).astype(np.float32)
        for _ in range(2):
            s.run(None, {inp.name: x})
        t = time.time()
        for _ in range(3):
            s.run(None, {inp.name: x})
        print(f"    synthetic b={b} w={w} -> {(time.time()-t)/3*1000:8.1f} ms")
