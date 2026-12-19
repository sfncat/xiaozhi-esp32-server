"""HISC 告警出口（D2 决策：全部送飞书；高级别送 HB）。

- **飞书**：webhook（凭据只从环境变量读，`console.alert_feishu_url_env` 指定 env 名，
  默认 `HIS_ALERT_FEISHU_URL`）；消息带关键词（默认 `homeinfoserver`）。
- **HB（高级别）**：走**唯一通知出口** `feishu_gateway.notifier.deliver_or_publish`
  （与 cron 同一函数；notice id `hisc-alert:*` 不在投递闸门白名单 → 本地 publish → HB）。
  路径可配（`console.alert_feishu_gateway_dir` / `alert_notice_config`）。

告警**尽力而为**：发送失败只记审计/日志，不影响主流程（告警本身也要可观测，
若飞书也失败，写 `state/alerts.log`）。
"""

import json
import os
import sys
import time
import urllib.request

import adapters

DEFAULT_KEYWORD = "homeinfoserver"
DEFAULT_HB_LEVEL = "high"


def _console(cfg):
    return (cfg or {}).get("console") or {}


def _env(cfg, key, default=""):
    return os.environ.get(str(_console(cfg).get(key) or default), "")


def _log(cfg, line):
    path = _console(cfg).get("alert_log")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("{} {}\n".format(adapters.now_iso(), line))
    except OSError:
        pass


def send_feishu(text, cfg):
    url = _env(cfg, "alert_feishu_url_env", "HIS_ALERT_FEISHU_URL")
    if not url:
        return {"ok": False, "error": "未配置 HIS_ALERT_FEISHU_URL"}
    keyword = _env(cfg, "alert_feishu_keyword_env", "HIS_ALERT_FEISHU_KEYWORD") or DEFAULT_KEYWORD
    body = json.dumps({"msg_type": "text",
                       "content": {"text": "[{}] {}".format(keyword, text)}},
                      ensure_ascii=False).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read(4096).decode("utf-8", "replace")
        ok = 200 <= resp.status < 300
        return {"ok": ok, "status": resp.status, "body": raw[:200]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:200]}


def build_hb_notice(level, text):
    return {
        "id": "hisc-alert:%d" % int(time.time()),
        "title": "HISC 告警（{}）".format(level),
        "body": text[:1000],
        "source": "HISC 管理台",
        "level": "red" if level == "high" else "yellow",
        "layout": "list",
        "items": [{"primary": text[:200]}],
        "ttl_s": 86400,
    }


def send_hb(notice, cfg):
    gateway_dir = _console(cfg).get("alert_feishu_gateway_dir") or ""
    notice_config = _console(cfg).get("alert_notice_config") or ""
    if not gateway_dir or not notice_config:
        return {"ok": False, "error": "未配置 HB 告警出口（alert_feishu_gateway_dir/alert_notice_config）"}
    if gateway_dir not in sys.path:
        sys.path.insert(0, gateway_dir)
    try:
        import feishu_gateway.notifier as outlet  # type: ignore
        with open(notice_config, encoding="utf-8") as fh:
            full = json.load(fh)
    except (OSError, ValueError, ImportError) as exc:
        return {"ok": False, "error": str(exc)[:200]}
    notice_cfg = full.get("notice") or {}
    gate_cfg = full.get("delivery_gate") or {}
    try:
        res = outlet.deliver_or_publish(notice, notice_cfg, gate_cfg)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:200]}
    return {"ok": bool(res.get("ok")), "channel": res.get("channel"), "via": res.get("via")}


def alert(level, text, cfg, notice=None):
    """发一条告警：全部飞书；`level == console.alert_hb_level`（默认 high）再加送 HB。"""
    level = str(level or "high")
    results = {"level": level, "feishu": send_feishu(text, cfg)}
    hb_level = _console(cfg).get("alert_hb_level", DEFAULT_HB_LEVEL)
    if level == hb_level:
        results["hb"] = send_hb(notice or build_hb_notice(level, text), cfg)
    # 飞书也失败 → 至少留本地告警日志（可追溯）
    if not results["feishu"].get("ok"):
        _log(cfg, "FEISHU_FAIL level=%s %s" % (level, results["feishu"].get("error")))
    if "hb" in results and not results["hb"].get("ok"):
        _log(cfg, "HB_FAIL level=%s %s" % (level, results["hb"].get("error")))
    return results
