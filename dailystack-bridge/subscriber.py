#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DailyStack 增量订阅器。

不修改 DailyStack：复用它已有的 ``/api/sync/pull?since=<seq>&databaseId=<id>``
游标接口（服务端无状态、seq 单调递增、删除也有 change 行），HIS 侧保存游标，
把「日程 / 待买」两类变更归一化后追加到 JSONL 事件日志。

设计依据见 ``docs/design/dailystack-日程待办接入.md`` §8。
只用标准库；凭据从环境变量取，不进配置、不入库。
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))


def now_iso():
    return datetime.now(CST).isoformat(timespec="seconds")


# ------------------------------------------------------------------- config ---
def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    for key in ("base_url", "token_env", "databases", "event_log", "audit_log", "state_file"):
        if not cfg.get(key):
            raise ValueError("配置缺字段: %s" % key)
    if not str(cfg["base_url"]).startswith(("http://", "https://")):
        raise ValueError("base_url 必须是 http:// 或 https://")
    if not isinstance(cfg["databases"], dict) or not cfg["databases"]:
        raise ValueError("databases 必须是非空对象（kind -> databaseId）")
    return cfg


def resolve_paths(cfg, config_path):
    """配置里的相对路径以配置文件所在目录为基准（部署目录，不是代码目录）。"""
    base = os.path.dirname(os.path.abspath(config_path))

    def rp(value):
        return value if os.path.isabs(value) else os.path.normpath(os.path.join(base, value))

    return {
        "state_file": rp(cfg["state_file"]),
        "event_log": rp(cfg["event_log"]),
        "audit_log": rp(cfg["audit_log"]),
    }


def get_token(cfg):
    name = cfg["token_env"]
    token = os.environ.get(name, "").strip()
    if not token:
        raise RuntimeError("缺少环境变量 %s（放 unit Environment= 或 /etc/<biz>.env 600）" % name)
    return token


# ------------------------------------------------------------------ storage ---
def _atomic_json(path, obj):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _append_line(path, obj):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


class CursorStore:
    """每个 databaseId 一个 seq 位点；只在事件成功落盘后才推进。"""

    def __init__(self, path):
        self.path = path
        self.data = {}

    def load(self):
        if not os.path.exists(self.path):
            self.data = {}
            return self.data
        with open(self.path, encoding="utf-8") as f:
            obj = json.load(f)
        if not isinstance(obj, dict):
            raise ValueError("游标文件不是 JSON 对象: %s" % self.path)
        self.data = {str(k): int(v) for k, v in obj.items()}
        return self.data

    def get(self, db_id):
        return int(self.data.get(str(db_id), 0))

    def commit(self, updates):
        merged = dict(self.data)
        merged.update({str(k): int(v) for k, v in updates.items()})
        _atomic_json(self.path, merged)
        self.data = merged


def audit(path, action, detail, ok=True):
    _append_line(path, {
        "ts": now_iso(),
        "actor": "dailystack-bridge",
        "action": action,
        "detail": detail,
        "result": "ok" if ok else "fail",
    })


# ------------------------------------------------------------------ client ---
def _default_opener(req, timeout):
    return urllib.request.urlopen(req, timeout=timeout)


class DsClient:
    def __init__(self, base_url, token, timeout=3.0, opener=None):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = float(timeout)
        self._opener = opener or _default_opener

    def pull(self, since, database_id, limit=200):
        url = self.base_url + "/api/sync/pull"
        payload = json.dumps({
            "since": int(since), "limit": int(limit), "databaseId": database_id,
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=payload, method="POST", headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": "Bearer " + self.token,
        })
        with self._opener(req, timeout=self.timeout) as r:
            body = r.read().decode("utf-8")
        obj = json.loads(body)
        if not isinstance(obj, dict) or "changes" not in obj or "nextSeq" not in obj:
            raise RuntimeError("DS 返回形状异常: %s" % body[:200])
        return obj


# -------------------------------------------------------------- normalize ---
def _text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return _text(value.get("text") or value.get("value") or value.get("link"))
    if isinstance(value, list):
        return " ".join(_text(x) for x in value).strip()
    return str(value).strip()


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def normalize_change(change, kind, received_at=None):
    """把 DS 的 change 行归一化为 HIS 事件；删除行不带 payload。"""
    deleted = bool(change.get("deleted")) or change.get("op") == "delete"
    ev = {
        "seq": int(change.get("seq") or 0),
        "kind": kind,
        "op": "delete" if deleted else "upsert",
        "record_id": change.get("recordId"),
        "database_id": change.get("databaseId"),
        "rev": change.get("rev"),
        "device_id": change.get("deviceId"),
        "updated_at": change.get("updatedAt"),
        "received_at": received_at or now_iso(),
        "deleted": deleted,
    }
    if deleted:
        return ev

    data = change.get("data") or {}
    if kind == "schedule":
        date = _text(data.get("日期"))[:10]
        status = _text(data.get("状态")) or "待完成"
        item_kind = _text(data.get("种类")) or "待办"
        note = (item_kind == "记录" or status == "已记录")
        ev["payload"] = {
            "date": date,
            "title": _text(data.get("内容")),
            "list": _text(data.get("类型")) or "生活",
            "status": status,
            "item_kind": "note" if note else "todo",
            "done": (not note and status == "已完成"),
        }
    elif kind == "shopping":
        ev["payload"] = {
            "name": _text(data.get("物品名称")),
            "quantity": _text(data.get("数量")),
            "price": _number(data.get("预估价格")),
            "bought": (_text(data.get("是否已买")) == "已买"),
            "note": _text(data.get("备注")),
        }
    else:
        # 未登记的类型原样保留，避免将来新增库时丢数据。
        ev["payload"] = data
    return ev


# ------------------------------------------------------------------- poll ----
def poll_once(cfg, paths, client, store, dry=False):
    """每类各拉到游标末端；先写事件，再提交游标；失败写审计且不推进。"""
    limit = int(cfg.get("max_events_per_poll", 200))
    max_batches = int(cfg.get("max_batches_per_poll", 10))
    events = []
    cursors = {}
    try:
        for kind, db_id in cfg["databases"].items():
            start = store.get(db_id)
            since = start
            collected = []
            batches = 0
            while True:
                resp = client.pull(since=since, database_id=db_id, limit=limit)
                changes = resp.get("changes") or []
                collected.extend(normalize_change(c, kind) for c in changes)
                next_seq = int(resp.get("nextSeq") or since)
                batches += 1
                if not changes or next_seq <= since:
                    break
                since = next_seq
                if not resp.get("hasMore"):
                    break
                if batches >= max_batches:
                    raise RuntimeError("%s 连续 hasMore，超过 %d 批，拒绝继续" % (kind, max_batches))
            cursors[kind] = {"database_id": db_id, "from": start, "to": since, "count": len(collected)}
            events.extend(collected)
        if dry:
            return {"dry": True, "events": events, "cursors": cursors}

        if events:
            _append_lines(paths["event_log"], events)
        updates = {v["database_id"]: v["to"] for v in cursors.values()}
        store.commit(updates)
        audit(paths["audit_log"], "poll", {"cursors": cursors, "events": len(events)}, ok=True)
        return {"dry": False, "events": len(events), "cursors": cursors}
    except Exception as exc:  # 失败也留痕，且绝不推进游标
        audit(paths["audit_log"], "poll", {"error": "%s: %s" % (type(exc).__name__, exc)}, ok=False)
        raise


def _append_lines(path, events):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for ev in events:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def cmd_status(cfg, paths):
    store = CursorStore(paths["state_file"])
    store.load()
    n = 0
    if os.path.exists(paths["event_log"]):
        with open(paths["event_log"], encoding="utf-8") as f:
            n = sum(1 for _ in f)
    return {
        "state_file": paths["state_file"],
        "event_log": paths["event_log"],
        "event_count": n,
        "cursors": {name: {"database_id": db, "seq": store.get(db)}
                    for name, db in cfg["databases"].items()},
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="DailyStack 日程/待买增量订阅器（游标拉取，不改上游）")
    ap.add_argument("--config", required=True, help="config.json 路径（部署目录，不入库）")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="拉一轮就退出（默认）")
    mode.add_argument("--daemon", action="store_true", help="常驻，按 poll_interval_s 循环")
    mode.add_argument("--status", action="store_true", help="只读：打印游标与事件数")
    ap.add_argument("--dry-run", action="store_true", help="只拉并打印事件，不写状态/事件/审计")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    paths = resolve_paths(cfg, args.config)

    if args.status:
        print(json.dumps(cmd_status(cfg, paths), ensure_ascii=False, indent=2))
        return 0

    token = get_token(cfg)
    store = CursorStore(paths["state_file"])
    store.load()
    client = DsClient(cfg["base_url"], token, timeout=cfg.get("timeout_s", 3.0))

    if args.daemon:
        interval = float(cfg.get("poll_interval_s", 30))
        while True:
            try:
                result = poll_once(cfg, paths, client, store, dry=args.dry_run)
                print("[%s] %s" % (now_iso(), json.dumps(
                    {"events": result["events"], "cursors": result["cursors"]}, ensure_ascii=False)))
            except Exception as exc:  # noqa: BLE001 审计已在 poll_once 内写
                print("[%s] 拉取失败: %s: %s" % (now_iso(), type(exc).__name__, exc), file=sys.stderr)
            time.sleep(interval)

    result = poll_once(cfg, paths, client, store, dry=args.dry_run)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
