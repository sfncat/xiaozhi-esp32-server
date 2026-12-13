#!/usr/bin/env python3
"""资源占用测量：small/tiny 档 × CPU/GPU
用法: python resource_usage.py small gpu
采样: 进程 RSS / GPU 显存 / CPU%（psutil 不装，读 /proc）
"""
import subprocess
import sys
import threading
import time
from pathlib import Path

import rapidocr.ch_ppocr_det.main  # noqa
from rapidocr import RapidOCR, EngineType, ModelType, OCRVersion

tier = sys.argv[1] if len(sys.argv) > 1 else "small"
engine = sys.argv[2] if len(sys.argv) > 2 else "cpu"

MT = ModelType.TINY if tier == "tiny" else ModelType.SMALL
p = {"Det.engine_type": EngineType.ONNXRUNTIME, "Rec.engine_type": EngineType.ONNXRUNTIME,
     "Det.ocr_version": OCRVersion.PPOCRV6, "Rec.ocr_version": OCRVersion.PPOCRV6,
     "Det.model_type": MT, "Rec.model_type": MT}
if engine == "gpu":
    p["EngineConfig.onnxruntime.use_cuda"] = True
    p["EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search"] = "DEFAULT"

IMGS = ["ref/Unifont点阵黑.png", "ref/斗鱼追光体.png", "ref/白无常可可体·粗.png"]


def rss_mb():
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return -1


def gpu_mb():
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5).stdout.strip()
        return int(out)
    except Exception:
        return -1


import os  # noqa: E402

print(f"== {tier}/{engine} == 加载前 RSS={rss_mb():.0f}MB GPU={gpu_mb()}MB")
e = RapidOCR(params=p)
e(IMGS[0])                      # 触发模型加载 + 预热
print(f"   加载后 RSS={rss_mb():.0f}MB GPU={gpu_mb()}MB")

# 连续推理 10 张，采样稳态
n = 0
t_total = 0.0
t0 = time.time()
while n < 10:
    for img in IMGS:
        t = time.time()
        e(img)
        t_total += time.time() - t
        n += 1
wall = time.time() - t0
# CPU 占用：用 /proc/stat 差分（进程级）
def proc_cpu_sec():
    with open("/proc/self/stat") as f:
        parts = f.read().split()
    return (int(parts[13]) + int(parts[14])) / os.sysconf("SC_CLK_TCK")


c0 = proc_cpu_sec()
w0 = time.time()
for i in range(6):
    e(IMGS[i % 3])
c1 = proc_cpu_sec()
w1 = time.time()
cpu_cores = (c1 - c0) / (w1 - w0)

print(f"   稳态: 10 张推理 {wall:.1f}s（均 {wall/n:.2f}s/张）")
print(f"   稳态 RSS={rss_mb():.0f}MB  GPU={gpu_mb()}MB")
print(f"   CPU 占用≈ {cpu_cores:.2f} 核（单进程，连续推理时）")
print(f"   累计推理耗时 {t_total:.1f}s")
