#!/usr/bin/env python3
"""对比 58 / 231 的 PaddleOCR 服务与本机 RapidOCR（三张 ref 图同口径）

用法：python bench_remote.py
输出：results/remote_paddle_<host>.json + 终端对照表
"""
import json
import time
from pathlib import Path

import requests

DIR = Path(__file__).resolve().parent
REF = DIR / "ref"
OUT = DIR / "results"
TARGETS = {
    "58": "http://192.168.5.58:10201/ocr",
    "231": "http://192.168.5.231:10201/ocr",
}


def main():
    OUT.mkdir(exist_ok=True)
    images = sorted(REF.glob("*.png"))
    for name, url in TARGETS.items():
        rec = {"target": name, "url": url, "images": []}
        for img in images:
            # warmup + 3 次计时（与本机 rapidocr 同口径）
            runs, detail = [], None
            for i in range(4):
                t = time.time()
                r = requests.post(url, files={"file": open(img, "rb")},
                                  data={"output_mode": "detailed"}, timeout=300)
                wall = time.time() - t
                r.raise_for_status()
                d = r.json()
                if i > 0:
                    runs.append(wall)
                detail = d
            lines = detail.get("result", {}).get("text_lines", [])
            item = {
                "image": img.name,
                "runs_s": [round(x, 3) for x in runs],
                "avg_s": round(sum(runs) / len(runs), 3),
                "min_s": round(min(runs), 3),
                "server_seconds": detail.get("seconds"),
                "lines": len(lines),
                "text": [l["text"] for l in lines],
                "confidence": round(sum(l.get("confidence", 0) for l in lines) / max(len(lines), 1), 4),
            }
            rec["images"].append(item)
            print(f"[{name}][{img.name}] avg={item['avg_s']}s server={item['server_seconds']}s "
                  f"lines={item['lines']} conf={item['confidence']}", flush=True)
        p = OUT / f"remote_paddle_{name}.json"
        p.write_text(json.dumps(rec, ensure_ascii=False, indent=2))
        print(f"-> {p}")


if __name__ == "__main__":
    main()
