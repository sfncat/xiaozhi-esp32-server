#!/usr/bin/env python3
"""det 限尺寸实验：limit_type=max/limit_side_len=960 对显存、速度、识别结果的影响"""
import difflib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from rapidocr import RapidOCR, EngineType, ModelType, OCRVersion

D = Path(__file__).resolve().parent
IMGS = sorted((D / "ref").glob("*.png"))


def gpu_mb():
    return int(subprocess.run(["nvidia-smi", "--query-gpu=memory.used",
                               "--format=csv,noheader,nounits"],
                              capture_output=True, text=True).stdout.strip())


def norm(t):
    return re.sub(r"\s+", "", "".join(t))


variant = sys.argv[1] if len(sys.argv) > 1 else "full"
p = {"Det.engine_type": EngineType.ONNXRUNTIME, "Rec.engine_type": EngineType.ONNXRUNTIME,
     "Det.ocr_version": OCRVersion.PPOCRV6, "Rec.ocr_version": OCRVersion.PPOCRV6,
     "Det.model_type": ModelType.SMALL, "Rec.model_type": ModelType.SMALL,
     "EngineConfig.onnxruntime.use_cuda": True,
     "EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search": "DEFAULT",
     "EngineConfig.onnxruntime.cuda_ep_cfg.arena_extend_strategy": "kSameAsRequested",
     "EngineConfig.onnxruntime.cuda_ep_cfg.gpu_mem_limit": 384 * 1024 * 1024}
if variant == "max960":
    p["Det.limit_type"] = "max"
    p["Det.limit_side_len"] = 960
elif variant == "max736":
    p["Det.limit_type"] = "max"
    p["Det.limit_side_len"] = 736

e = RapidOCR(params=p)
e(str(IMGS[0]))
loaded = gpu_mb()
times, texts = [], {}
for img in IMGS:
    t = time.time()
    r = e(str(img))
    times.append((time.time() - t) * 1000)
    texts[img.name] = list(r.txts)
peak = gpu_mb()

# 质量基线 = 58/231 的文本（来自 remote_paddle_231.json）
ref = {i["image"]: norm("\n".join(i["text"])) for i in
       json.load(open(D / "results" / "remote_paddle_231.json"))["images"]}
sims = [difflib.SequenceMatcher(None, ref[img.name], norm("\n".join(texts[img.name]))).ratio()
        for img in IMGS]

KEY = ["斗鱼追光体", "白无常可可体", "Unifont点阵黑", "明天18°~20°", "今天20°~26°",
       "2026年12月9日", "PM2.5", "26.7°", "限行暂无数据", "日程暂无数据"]
hits = sum(1 for img in IMGS for k in KEY if k in norm("\n".join(texts[img.name])))

# 存一份，供 metric.py 复用
out = {"engine": "gpu", "tier": f"small_{variant}", "images": [
    {"image": img.name, "avg_s": round(t / 1000, 3), "text": texts[img.name]}
    for img, t in zip(IMGS, times)]}
(D / "results" / f"rapidocr_gpu_small_{variant}.json").write_text(
    json.dumps(out, ensure_ascii=False, indent=2))

print(f"{variant:<8} 加载={loaded:4d}MB 峰值={peak:4d}MB  "
      + " ".join(f"{t:6.0f}ms" for t in times)
      + f"  avg={sum(times)/len(times):5.0f}ms  相似度=" + " ".join(f"{s:.3f}" for s in sims)
      + f"  关键串={hits}/30")
