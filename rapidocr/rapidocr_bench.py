#!/usr/bin/env python3
"""RapidOCR 基准脚本（route50 / 222）

用法：
  python bench.py --engine gpu --tier tiny   # GPU + PP-OCRv6 tiny（对齐 58/231 的 fast 档）
  python bench.py --engine gpu --tier small  # GPU + PP-OCRv6 small（rapidocr 默认档）
  python bench.py --engine cpu --tier tiny   # 同机 CPU，用于分离「引擎 / 硬件」两个变量

输出：results/rapidocr_<engine>_<tier>.json
"""
import argparse
import json
import statistics
import time
from pathlib import Path

from rapidocr import EngineType, ModelType, OCRVersion, RapidOCR

DIR = Path(__file__).resolve().parent
REF = DIR / "ref"
OUT = DIR / "results"


def find_sessions(obj, seen=None, depth=0):
    """递归找出对象图里的 onnxruntime InferenceSession，用于确认 CUDA EP 是否真生效。"""
    if seen is None:
        seen = set()
    if id(obj) in seen or depth > 10:
        return []
    seen.add(id(obj))
    found = []
    if hasattr(obj, "get_providers") and callable(obj.get_providers):
        try:
            found.append((type(obj).__name__, obj.get_providers()))
        except Exception:
            pass
    for v in getattr(obj, "__dict__", {}).values():
        found.extend(find_sessions(v, seen, depth + 1))
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=["gpu", "cpu"], default="gpu")
    ap.add_argument("--tier", choices=["tiny", "small"], default="tiny")
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()

    params = {
        "Det.engine_type": EngineType.ONNXRUNTIME,
        "Rec.engine_type": EngineType.ONNXRUNTIME,
        "Det.ocr_version": OCRVersion.PPOCRV6,
        "Rec.ocr_version": OCRVersion.PPOCRV6,
        "Det.model_type": ModelType.TINY if args.tier == "tiny" else ModelType.SMALL,
        "Rec.model_type": ModelType.TINY if args.tier == "tiny" else ModelType.SMALL,
    }
    if args.engine == "gpu":
        # 注意：开关在 EngineConfig.onnxruntime.use_cuda（不是 Det.use_cuda）
        # EXHAUSTIVE 在 sm_52 上病态慢（端到端 5.7s），必须用 DEFAULT
        params["EngineConfig.onnxruntime.use_cuda"] = True
        params["EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search"] = "DEFAULT"
    t0 = time.time()
    engine = RapidOCR(params=params)
    init_s = time.time() - t0

    images = sorted(REF.glob("*.png"))
    if not images:
        raise SystemExit(f"ref 下没有 png：{REF}")

    engine(str(images[0]))  # 触发懒加载 + 预热
    sessions = find_sessions(engine)
    provs = sorted({p for _, ps in sessions for p in ps})
    print(f"[init] {init_s:.2f}s  provider集合={provs}", flush=True)

    out = {"engine": args.engine, "tier": args.tier, "init_s": round(init_s, 2),
           "sessions": [p for _, p in sessions], "images": []}

    for img in images:
        # warmup（首跑含模型加载/内存分配）
        engine(str(img))
        runs = []
        last_txts = None
        for _ in range(args.runs):
            t = time.time()
            res = engine(str(img))
            runs.append(time.time() - t)
            last_txts = list(res.txts) if res.txts else []
        rec = {
            "image": img.name,
            "runs_s": [round(x, 3) for x in runs],
            "avg_s": round(statistics.mean(runs), 3),
            "min_s": round(min(runs), 3),
            "lines": len(last_txts),
            "text": last_txts,
        }
        out["images"].append(rec)
        print(f"[{img.name}] avg={rec['avg_s']}s min={rec['min_s']}s lines={rec['lines']}", flush=True)

    OUT.mkdir(exist_ok=True)
    path = OUT / f"rapidocr_{args.engine}_{args.tier}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"-> {path}")


if __name__ == "__main__":
    main()
