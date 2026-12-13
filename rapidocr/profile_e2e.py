#!/usr/bin/env python3
"""端到端 profiling：找出 GPU 路径慢在哪（per-op 耗时）"""
import json
import time
import glob
import os
import sys

import onnxruntime as ort
from rapidocr import RapidOCR, EngineType, ModelType, OCRVersion
from rapidocr.inference_engine.onnxruntime.main import OrtInferSession

PROFILE_DIR = "/home/kali/runspace/hif_models/rapidocr/results/profile"
os.makedirs(PROFILE_DIR, exist_ok=True)
for f in glob.glob(f"{PROFILE_DIR}/*.json"):
    os.remove(f)

_orig = OrtInferSession._init_sess_opts


def patched(cfg):
    so = _orig(cfg)
    so.enable_profiling = True
    so.profile_file_prefix = f"{PROFILE_DIR}/prof"
    return so


OrtInferSession._init_sess_opts = staticmethod(patched)

tier = sys.argv[1] if len(sys.argv) > 1 else "tiny"
algo = sys.argv[2] if len(sys.argv) > 2 else "EXHAUSTIVE"
img = sys.argv[3] if len(sys.argv) > 3 else "ref/Unifont点阵黑.png"

p = {
    "Det.engine_type": EngineType.ONNXRUNTIME, "Rec.engine_type": EngineType.ONNXRUNTIME,
    "Det.ocr_version": OCRVersion.PPOCRV6, "Rec.ocr_version": OCRVersion.PPOCRV6,
    "Det.model_type": ModelType.TINY if tier == "tiny" else ModelType.SMALL,
    "Rec.model_type": ModelType.TINY if tier == "tiny" else ModelType.SMALL,
    "EngineConfig.onnxruntime.use_cuda": True,
    "EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search": algo,
}
e = RapidOCR(params=p)
e(img)  # warmup
t = time.time()
r = e(img)
dt = time.time() - t
print(f"END2END {tier} {algo} {os.path.basename(img)}: {dt:.3f}s lines={len(r.txts)}")

# 关闭 profiling 并落盘
sess_list = []
def walk(o, seen=None, d=0):
    seen = seen or set()
    if id(o) in seen or d > 8:
        return
    seen.add(id(o))
    if hasattr(o, "end_profiling"):
        sess_list.append(o)
    for v in getattr(o, "__dict__", {}).values():
        walk(v, seen, d + 1)
walk(e)
for s in sess_list:
    try:
        s.end_profiling()
    except Exception:
        pass

files = sorted(glob.glob(f"{PROFILE_DIR}/*.json"), key=os.path.getmtime)
if not files:
    raise SystemExit("没有 profile 文件")
print(f"profile 文件数: {len(files)}")

# 汇总 per-op 耗时（跨所有 session）
agg = {}
for fp in files:
    for ev in json.load(open(fp)):
        if ev.get("cat") == "Node" and ev.get("args", {}).get("op_name"):
            key = (ev["args"]["op_name"], ev["args"].get("provider", "?"))
            agg[key] = agg.get(key, 0) + ev.get("dur", 0)
total = sum(agg.values())
print(f"\n总 node 耗时 {total/1000:.1f} ms（单次 run），top 15:")
for (op, prov), dur in sorted(agg.items(), key=lambda x: -x[1])[:15]:
    print(f"  {dur/1000:8.1f} ms  {dur/total*100:5.1f}%  {op:<28} {prov}")
