#!/usr/bin/env python3
"""质量指标：拼接全文的字符级相似度 + 关键串命中（消除行分割差异的干扰）"""
import difflib
import json
import re
from pathlib import Path

R = Path(__file__).resolve().parent / "results"


def load(n):
    d = json.load(open(R / n))
    return {i["image"]: i for i in d["images"]}


sets = {"58": load("remote_paddle_58.json"), "231": load("remote_paddle_231.json")}
for v in ("cpu_tiny", "cpu_small", "gpu_tiny", "gpu_small"):
    sets[v] = load(f"rapidocr_{v}.json")


def norm(t):
    return re.sub(r"\s+", "", "".join(t))


KEY = ["斗鱼追光体", "白无常可可体", "Unifont点阵黑", "明天18°~20°", "今天20°~26°",
       "2026年12月9日", "PM2.5", "26.7°", "限行暂无数据", "日程暂无数据"]
imgs = list(sets["231"].keys())
ref = {i: norm(sets["231"][i]["text"]) for i in imgs}

print(f"{'版本':<12}" + "".join(f"{i[:8]:>11}" for i in imgs) + f"{'关键串命中':>12}")
for v, data in sets.items():
    sims, hits = [], 0
    for i in imgs:
        t = norm(data[i]["text"])
        sims.append(difflib.SequenceMatcher(None, ref[i], t).ratio())
        hits += sum(1 for k in KEY if k in t)
    print(f"{v:<12}" + "".join(f"{s:11.3f}" for s in sims) + f"{hits:>9}/30")
