#!/usr/bin/env python3
"""rec 模型 batch 维度伸缩测试：batch=1/2/4/8/12 × CPU/GPU"""
import time
import numpy as np
import onnxruntime as ort
from pathlib import Path

M = Path("/home/kali/runspace/hif_models/rapidocr/.venv/lib/python3.12/site-packages/rapidocr/models/PP-OCRv6_rec_tiny.onnx")
W = 913
H = 48


def bench(providers, batch, label, warm=2, runs=3):
    so = ort.SessionOptions()
    so.log_severity_level = 3
    try:
        sess = ort.InferenceSession(str(M), sess_options=so, providers=providers)
    except Exception as e:
        print(f"{label} b={batch}: INIT FAIL {str(e)[:100]}")
        return
    name = sess.get_inputs()[0].name
    x = np.random.randn(batch, 3, H, W).astype(np.float32)
    for _ in range(warm):
        sess.run(None, {name: x})
    t = time.time()
    for _ in range(runs):
        sess.run(None, {name: x})
    print(f"{label} b={batch:2d} ({batch}x{W}): {(time.time()-t)/runs*1000:8.1f} ms/run")


cfg = {"device_id": 0, "arena_extend_strategy": "kNextPowerOfTwo",
       "cudnn_conv_algo_search": "EXHAUSTIVE", "do_copy_in_default_stream": True}

for b in (1, 2, 4, 8, 12):
    bench(["CPUExecutionProvider"], b, "CPU           ")
    bench([("CUDAExecutionProvider", cfg)], b, "GPU EXHAUSTIVE")
    print()
