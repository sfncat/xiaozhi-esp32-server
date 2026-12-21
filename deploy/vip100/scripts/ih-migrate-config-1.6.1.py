#!/usr/bin/env python3
"""InfoHub 生产配置迁移：1.6.0 → 1.6.1（2026-12-21；幂等，可重复跑）。

用法：ih-migrate-config-1.6.1.py <生产 config.json> <输出路径>

做什么（**只补缺，不覆盖已有别名**）：
  sources   给已知信息源补默认中文 display_name（界面可再编辑；留空/清空回退内部 ID）
            expo_feishu=飞书展览、culture_feishu=飞书活动、shows_motianlun=摩天轮演出、
            games_feishu=飞书游戏、air_view=空气监测、weather_view=天气预报、
            schedule_view=日程待办

输出写到一个新文件：先拿它跑 `server.py --config <输出> --check-config`，通过后再替换生产配置。
"""
import argparse
import json
import re
import sys

DEFAULT_DISPLAY_NAMES = {
    "expo_feishu": "飞书展览",
    "culture_feishu": "飞书活动",
    "shows_motianlun": "摩天轮演出",
    "games_feishu": "飞书游戏",
    "air_view": "空气监测",
    "weather_view": "天气预报",
    "schedule_view": "日程待办",
}


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def transform(cfg):
    sources = cfg.get("sources") or {}
    for sid, name in DEFAULT_DISPLAY_NAMES.items():
        src = sources.get(sid)
        if not isinstance(src, dict) or src.get("display_name"):
            continue
        # 放在源对象首位，方便人读；不改变其它键顺序
        updated = {"display_name": name}
        updated.update(src)
        sources[sid] = updated
    return cfg


def main():
    ap = argparse.ArgumentParser(description="InfoHub 生产配置迁移 1.6.0 → 1.6.1（幂等）")
    ap.add_argument("config")
    ap.add_argument("out")
    a = ap.parse_args()
    text = open(a.config, encoding="utf-8").read()
    m = re.search(r'\n( +)"', text)
    indent = len(m.group(1)) if m else 2          # 沿用原文件的缩进，重跑不产生无关 diff
    cfg = transform(load(a.config))
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=indent)
        fh.write("\n")
    print(json.dumps({
        "ok": True, "out": a.out,
        "display_names": {sid: (cfg["sources"].get(sid) or {}).get("display_name")
                          for sid in DEFAULT_DISPLAY_NAMES},
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
