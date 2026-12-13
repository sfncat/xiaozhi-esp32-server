#!/usr/bin/env python3
"""rec 模型隔离测试：不同输入宽度 × CPU/GPU/算法搜索策略"""
import time
import numpy as np
import onnxruntime as ort
from pathlib import Path

M = Path("/home/kali/runspace/hif_models/rapidocr/.venv/lib/python3.12/site-packages/rapidocr/models/PP-OCRv6_rec_tiny.onnx")


def bench(providers, w, label, warm=3, runs=5):
    so = ort.SessionOptions()
    so.log_severity_level = 3
    try:
        sess = ort.InferenceSession(str(M), sess_options=so, providers=providers)
    except Exception as e:
        print(f"{label} w={w}: INIT FAIL {str(e)[:120]}")
        return
    name = sess.get_inputs()[0].name
    x = np.random.randn(1, 3, 48, w).astype(np.float32)
    for _ in range(warm):
        sess.run(None, {name: x})
    t = time.time()
    for _ in range(runs):
        sess.run(None, {name: x})
    print(f"{label} w={w}: {(time.time()-t)/runs*1000:7.1f} ms/run  {sess.get_providers()[0]}")


cfg_e = {"device_id": 0, "arena_extend_strategy": "kNextPowerOfTwo",
         "cudnn_conv_algo_search": "EXHAUSTIVE", "do_copy_in_default_stream": True}
cfg_d = dict(cfg_e, cudnn_conv_algo_search="DEFAULT")

for w in (320, 960, 1920):
    bench(["CPUExecutionProvider"], w, "CPU           ")
    bench([("CUDAExecutionProvider", cfg_e)], w, "GPU EXHAUSTIVE")
    bench([("CUDAExecutionProvider", cfg_d)], w, "GPU DEFAULT   ")
    print()
