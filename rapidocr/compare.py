#!/usr/bin/env python3
"""质量对比：58 / 231 (Paddle v6 tiny) vs 222 RapidOCR 四种配置
输出 results/comparison.md，终端打摘要（相似度 + 差异行）
"""
import difflib
import json
from pathlib import Path

D = Path(__file__).resolve().parent
R = D / "results"

variants = {
    "58-Paddle": json.load(open(R / "remote_paddle_58.json")),
    "231-Paddle": json.load(open(R / "remote_paddle_231.json")),
}
for name in ("cpu_tiny", "cpu_small", "gpu_tiny", "gpu_small"):
    p = R / f"rapidocr_{name}.json"
    if p.exists():
        variants[f"222-{name}"] = json.load(open(p))

images = [i["image"] for i in variants["231-Paddle"]["images"]]
lines_out = []
summary = []

for img in images:
    texts = {}
    times = {}
    for vn, data in variants.items():
        item = next((x for x in data["images"] if x["image"] == img), None)
        if item:
            texts[vn] = "\n".join(item["text"])
            times[vn] = item["avg_s"]
    ref_name = "231-Paddle"
    ref = texts.get(ref_name, "")
    lines_out.append(f"\n## {img}\n")
    lines_out.append("| 版本 | 耗时 | 行数 | 与231相似度 |")
    lines_out.append("|---|---|---|---|")
    for vn in variants:
        if vn not in texts:
            continue
        t = texts[vn]
        ratio = difflib.SequenceMatcher(None, ref, t).ratio()
        nlines = t.count("\n") + 1 if t else 0
        lines_out.append(f"| {vn} | {times[vn]:.2f}s | {nlines} | {ratio:.3f} |")
        summary.append((img, vn, times[vn], ratio, nlines))

    # 逐行差异（只列与 231 不同的版本）
    for vn, t in texts.items():
        if vn in (ref_name,):
            continue
        if t == ref:
            continue
        lines_out.append(f"\n### {vn} vs {ref_name} 差异\n")
        a, b = ref.split("\n"), t.split("\n")
        for i, (x, y) in enumerate(zip(a + [""] * len(b), b + [""] * len(a))):
            if x != y:
                lines_out.append(f"- 行{i+1}: 231=`{x}` | {vn}=`{y}`")
        if len(a) != len(b):
            lines_out.append(f"- 行数不同: 231={len(a)} {vn}={len(b)}")

out = R / "comparison.md"
out.write_text("# OCR 质量对比（58 / 231 / 222）\n" + "\n".join(lines_out) + "\n")
print(f"-> {out}\n")
print(f"{'图':<24}{'版本':<16}{'耗时':>8}{'相似度':>9}{'行数':>6}")
for img, vn, t, r, n in summary:
    print(f"{img[:22]:<24}{vn:<16}{t:7.2f}s{r:9.3f}{n:6d}")
