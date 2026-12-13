#!/usr/bin/env python3
"""隔离测量：同一个 det ONNX，CPU EP vs CUDA EP 纯推理耗时（随机输入）"""
import time
import numpy as np
import onnxruntime as ort
from pathlib import Path

MODEL = Path.home() / ".venv_none"  # placeholder, 用下面的路径
MODEL = Path("/home/kali/runspace/hif_models/rapidocr/.venv/lib/python3.12/site-packages/rapidocr/models/PP-OCRv6_det_tiny.onnx")

x = np.random.randn(1, 3, 960, 960).astype(np.float32)


def bench(providers, label, extra=None):
    so = ort.SessionOptions()
    so.log_severity_level = 3
    try:
        sess = ort.InferenceSession(str(MODEL), sess_options=so, providers=providers)
    except Exception as e:
        print(f"{label}: INIT FAIL {e}")
        return
    name = sess.get_inputs()[0].name
    for _ in range(3):
        sess.run(None, {name: x})
    t = time.time()
    n = 10
    for _ in range(n):
        sess.run(None, {name: x})
    dt = (time.time() - t) / n
    print(f"{label}: {dt*1000:.1f} ms/run  providers={sess.get_providers()}")


bench(["CPUExecutionProvider"], "CPU            ")
cfg = {"device_id": 0, "arena_extend_strategy": "kNextPowerOfTwo",
       "cudnn_conv_algo_search": "EXHAUSTIVE", "do_copy_in_default_stream": True}
bench([("CUDAExecutionProvider", cfg)], "GPU EXHAUSTIVE ")
cfg2 = dict(cfg, cudnn_conv_algo_search="DEFAULT")
bench([("CUDAExecutionProvider", cfg2)], "GPU DEFAULT    ")
cfg3 = dict(cfg, cudnn_conv_algo_search="NO_WORKSPACE")
bench([("CUDAExecutionProvider", cfg3)], "GPU NO_WORKSPACE")
