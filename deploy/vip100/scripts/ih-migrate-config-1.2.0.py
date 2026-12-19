#!/usr/bin/env python3
"""InfoHub 生产配置迁移：1.1.0 → 1.2.0（2026-12-19；幂等，可重复跑）。

用法：ih-migrate-config-1.2.0.py <生产 config.json> <仓库 info-hub/config.real-sources.example.json> <输出路径>
          [--port N] [--db-path P] [--snapshot-path P] [--rehearsal]

做什么（**只增不减**；新源 / 新预设的默认值取自仓库样例配置，脚本里不写死地址）：
  kinds      + weather
  sources    schedule_view.poll_every_s 120→60，另加 wake（地址由该源现有 url 推导：
             …/api/schedule?scope=pending → …/api/schedule/events）；air_view.poll_every_s 120→15；
             + weather_view、+ shows_motianlun（enabled=true）
  presets    recent_shows 显式只含 culture_feishu（输出不变）；+ home_weather、+ discount_shows
  consumers  非 admin 消费方的 kinds / sources / fields 白名单放宽；admin_sync.allowed_sources 放宽
  --rehearsal  给「生产机上起临时实例预演」用：关掉飞书三源 / 投递闸门 / fact / 管理同步，
               临时实例不可能发通知、不可能收 fact。正式部署不带这个开关。

输出写到一个新文件：先拿它跑 `server.py --config <输出> --check-config`，通过后再替换生产配置。
"""
import argparse
import copy
import json
import re
import sys
from urllib.parse import urlparse


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def insert_after(d, after_key, new_key, value):
    """在 after_key 之后插入 new_key（保持键序）；已存在则覆盖值不重复插。"""
    if new_key in d:
        d[new_key] = value
        return
    out = {}
    for k, v in d.items():
        out[k] = v
        if k == after_key:
            out[new_key] = value
    d.clear()
    d.update(out)


def wake_url_from(source_url, fallback):
    """上游变更流地址从该源现有 url 推导（快照路径 + /events）；推不出来用样例配置里的。"""
    p = urlparse(source_url or "")
    if p.scheme in ("http", "https") and p.netloc and p.path.rstrip("/"):
        return "%s://%s%s/events" % (p.scheme, p.netloc, p.path.rstrip("/"))
    return fallback


def transform(cfg, example, port=None, db_path=None, snapshot_path=None, rehearsal=False):
    if port is not None:
        cfg["server"]["port"] = int(port)
    if db_path is not None:
        cfg["db_path"] = db_path
    # kinds：weather（今明两天预报）
    insert_after(cfg["kinds"], "schedule", "weather", copy.deepcopy(example["kinds"]["weather"]))
    src = cfg["sources"]
    src["air_view"]["poll_every_s"] = 15            # 对齐空气视图自身 15s 缓存（上游没有 SSE）
    sv = src["schedule_view"]
    sv["poll_every_s"] = 60                          # 轮询只做兜底，主通道是下面的上游订阅
    sv["wake"] = {"url": wake_url_from(sv.get("url"), example["sources"]["schedule_view"]["wake"]["url"])}
    weather = copy.deepcopy(example["sources"]["weather_view"])
    weather["enabled"] = True
    insert_after(src, "air_view", "weather_view", weather)
    mt = copy.deepcopy(example["sources"]["shows_motianlun"])
    mt["enabled"] = True
    if snapshot_path:
        mt["path"] = snapshot_path
    insert_after(src, "culture_feishu", "shows_motianlun", mt)
    # 预设：recent_shows 原本只有速报一个源 → 显式收窄，输出不变；摩天轮另给预设
    cfg["presets"]["recent_shows"]["source"] = "culture_feishu"
    cfg["presets"]["home_weather"] = copy.deepcopy(example["presets"]["home_weather"])
    cfg["presets"]["discount_shows"] = copy.deepcopy(example["presets"]["discount_shows"])
    for c in cfg["consumers"]:
        if c.get("admin"):
            continue
        for k in ("weather",):
            if k not in c["kinds"]:
                c["kinds"].append(k)
        for s in ("weather_view", "shows_motianlun"):
            if s not in c["sources"]:
                c["sources"].append(s)
        for f in ("attributes.today", "attributes.tomorrow", "attributes.discount",
                  "attributes.min_price", "attributes.yield_to_feishu", "attributes.feishu_price"):
            if f not in c["fields"]:
                c["fields"].append(f)
    gate = cfg.get("admin_sync")
    if gate and gate.get("allowed_sources"):
        for s in ("weather_view", "shows_motianlun"):
            if s not in gate["allowed_sources"]:
                gate["allowed_sources"].append(s)
    if rehearsal:
        for sid in ("expo_feishu", "culture_feishu", "games_feishu"):
            src[sid]["enabled"] = False
        for section in ("delivery", "fact", "admin_sync"):
            if isinstance(cfg.get(section), dict):
                cfg[section]["enabled"] = False
    return cfg


def main():
    ap = argparse.ArgumentParser(description="InfoHub 生产配置迁移 1.1.0 → 1.2.0（幂等）")
    ap.add_argument("config")
    ap.add_argument("example")
    ap.add_argument("out")
    ap.add_argument("--port", type=int)
    ap.add_argument("--db-path")
    ap.add_argument("--snapshot-path")
    ap.add_argument("--rehearsal", action="store_true")
    a = ap.parse_args()
    text = open(a.config, encoding="utf-8").read()
    m = re.search(r'\n( +)"', text)
    indent = len(m.group(1)) if m else 2          # 沿用原文件的缩进，重跑不产生无关 diff
    cfg = transform(load(a.config), load(a.example), port=a.port, db_path=a.db_path,
                    snapshot_path=a.snapshot_path, rehearsal=a.rehearsal)
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=indent)
        fh.write("\n")
    print(json.dumps({"ok": True, "out": a.out, "kinds": sorted(cfg["kinds"]),
                      "sources": {k: v.get("enabled", True) for k, v in cfg["sources"].items()},
                      "presets": sorted(cfg["presets"]),
                      "delivery": (cfg.get("delivery") or {}).get("enabled"),
                      "fact": (cfg.get("fact") or {}).get("enabled"),
                      "admin_sync": (cfg.get("admin_sync") or {}).get("enabled")},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
