#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DailyStack 增量订阅器。

不修改 DailyStack：复用它已有的 ``/api/sync/pull?since=<seq>&databaseId=<id>``
游标接口（服务端无状态、seq 单调递增、删除也有 change 行），HIS 侧保存游标，
把「日程 / 待买」两类变更归一化后追加到 JSONL 事件日志。

设计依据见 ``docs/design/dailystack-日程待办接入.md`` §8。
只用标准库；凭据从环境变量取，不进配置、不入库。

**DB_PLAN 只订待办（kind=todo）**：DS 1.9.6 起（订阅指南 v1.4）``/api/sync/pull`` 与
``/api/sync/events`` 支持可选 ``kind`` 参数（``todo`` / ``note`` / ``*``），DB_PLAN 里
「待办 / 记录」两类可以分开订阅。本订阅器**只订 ``kind=todo``**（``PLAN_TODO``），
不订 ``PLAN_NOTE``：HIS 只要待办，记录类不进事件流。详见 ``docs/design/dailystack-日程待办接入.md`` §9。
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import sse

CST = timezone(timedelta(hours=8))

#: DS 里唯一支持 kind 细分的库（DB_PLAN 日程统筹），与 DS 服务端 `_PLAN_DB_ID` 一致
PLAN_DB_ID = "kfcOwpte1qIqLkJaUI4Tnf"

#: 合法的 kind 取值（与 DS 服务端一致：todo / note / *）
VALID_KINDS = ("todo", "note", "*")

#: SSE 模式的默认参数（config.json 可逐项覆盖）
SSE_DEFAULTS = {
    "reconnect_min_s": 1.0,      # 正常断开（bye）后的重连间隔
    "reconnect_max_s": 30.0,     # 异常断开时的退避上限
    "batch_delay_s": 1.0,        # 收到推送后批量落盘的等待窗口
    "fallback_poll_s": 60.0,     # 兜底轮询周期（SSE 总线是进程内的，HA 切备推不过来）
    "connect_timeout_s": 90.0,   # 单条 SSE 连接的读超时（DS 30s 一次 : ping 保活）
}


def now_iso():
    return datetime.now(CST).isoformat(timespec="seconds")


# ------------------------------------------------------------------- config ---
def parse_subscription(name, value):
    """把配置里的一项订阅解析成 ``(sub_key, database_id, kind)``。

    两种写法都收：

    - ``"schedule": "kfcOwpte1qIqLkJaUI4Tnf"`` —— 旧写法，**全取**（含记录类）。
    - ``"schedule": "kfcOwpte1qIqLkJaUI4Tnf?kind=todo"`` —— **只取待办**（DS 指南 v1.4
      的 ``PLAN_TODO`` 写法）。这就是本订阅器在用的写法。
    - ``"schedule": {"database_id": "...", "kind": "todo"}`` —— 结构化写法。

    ``sub_key`` 与 DS 指南示例一致（库 ID 可带 ``?kind=``），同时用作**游标 key**：
    同一库的不同 kind 各有各的位点，互不干扰。
    """
    kind = None
    if isinstance(value, dict):
        db_id = str(value.get("database_id") or value.get("databaseId") or "").strip()
        kind = value.get("kind")
    else:
        raw = str(value or "").strip()
        db_id, _, query = raw.partition("?")
        for part in query.split("&"):
            key, _, val = part.partition("=")
            if key.strip() == "kind":
                kind = val.strip()
    db_id = db_id.strip()
    if not db_id:
        raise ValueError("订阅 %s 缺少 databaseId" % name)
    kind = (str(kind).strip() if kind is not None else "") or None
    if kind is not None and kind not in VALID_KINDS:
        raise ValueError("订阅 %s 的 kind 只能是 %s 或不填（收到 %r）"
                         % (name, "/".join(VALID_KINDS), kind))
    sub_key = db_id if (kind is None or kind == "*") else "%s?kind=%s" % (db_id, kind)
    return sub_key, db_id, kind


def parse_subscriptions(cfg):
    """把 ``cfg["databases"]`` 解析成 ``[(name, sub_key, database_id, kind), ...]``。"""
    out = []
    for name, value in cfg["databases"].items():
        sub_key, db_id, kind = parse_subscription(name, value)
        out.append((name, sub_key, db_id, kind))
    return out


def derive_kind(db_id, data):
    """按 DS 服务端同一规则从记录内容派生 kind。

    DS 前端把子类存成中文列名 ``种类`` = ``待办`` / ``记录``；
    判不出（不是 DB_PLAN / 没有该字段）返回 None = 该库不支持 kind 细分。
    """
    if db_id != PLAN_DB_ID or not isinstance(data, dict):
        return None
    zh_kind = str(data.get("种类") or "").strip()
    if zh_kind == "待办":
        return "todo"
    if zh_kind == "记录":
        return "note"
    return None


def kind_matches(change, db_id, kind):
    """变更帧是否匹配 kind 过滤器（**与 DS 服务端规则逐条对齐**）。

    - ``kind`` 为空 / ``*`` → 全通过。
    - **delete 帧一律通过**（与 DS 一致）：订待办的人也应该看到某条待办被删了。
    - 判不出 kind 的记录 → 通过（历史数据没有「种类」字段，DS 侧同样放行）。

    这是**第二道防线**：DS 1.9.7 起服务端已按 kind 过滤，记录类连数据都不过网。
    本地这层保证「即使服务端行为退化，也不会把记录类写进事件流」。
    """
    if not kind or kind == "*":
        return True
    if change.get("op") == "delete" or change.get("deleted"):
        return True
    actual = derive_kind(db_id, change.get("data"))
    if actual is None:
        return True
    return actual == kind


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
    parse_subscriptions(cfg)          # 早失败：kind 写错就别等运行期才炸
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
        # B6 手动拉取控制文件（管理台写、常驻订阅器读）；缺省 run/pull-request.json。
        "control_file": rp(cfg.get("control_file") or "run/pull-request.json"),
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
    """每个**订阅**一个 seq 位点；只在事件成功落盘后才推进。

    key 用订阅标识 ``sub_key``（库 ID，或 ``库 ID?kind=todo``）——
    同一库的不同 kind 各有各的位点，互不干扰（DS 指南 v1.4 的建议）。

    向后兼容：旧配置按**裸库 ID** 存位点。读到 ``sub_key`` 不存在但裸库 ID 存在时，
    **继承**旧位点（安全：旧位点表示"已处理到 seq N"，N 之前的变更——含记录类——都已处理过，
    从 N 之后只取待办不会漏）。继承值在 commit 时写回新 key，**旧 key 保留**（可随时回退旧配置）。

    SSE 模式下有多个线程（每库一条 SSE 连接 + 落盘主线程）会碰它，故加锁。
    """

    def __init__(self, path):
        self.path = path
        self.data = {}
        self._lock = threading.Lock()

    def load(self):
        with self._lock:
            if not os.path.exists(self.path):
                self.data = {}
                return self.data
            with open(self.path, encoding="utf-8") as f:
                obj = json.load(f)
            if not isinstance(obj, dict):
                raise ValueError("游标文件不是 JSON 对象: %s" % self.path)
            self.data = {str(k): int(v) for k, v in obj.items()}
            return self.data

    def get(self, sub_key, db_id=None):
        """取该订阅的位点；``sub_key`` 没有时按 ``db_id``（裸库 ID）回退继承。"""
        with self._lock:
            if sub_key in self.data:
                return int(self.data[sub_key])
            if db_id and db_id != sub_key and db_id in self.data:
                return int(self.data[db_id])
            return 0

    def commit(self, updates):
        with self._lock:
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

    def pull(self, since, database_id, limit=200, kind=None):
        """按位点拉增量。``kind`` 非空时服务端只给该子类型（DS 1.9.6+）。

        服务端把 POST body 当作 pull 的 payload（``server.py`` 的 ``read_payload()``），
        所以 ``kind`` 放 body 里与放 query 等价。
        """
        url = self.base_url + "/api/sync/pull"
        payload = {"since": int(since), "limit": int(limit), "databaseId": database_id}
        if kind:
            payload["kind"] = kind
        req = urllib.request.Request(url, data=json.dumps(
            payload, ensure_ascii=False).encode("utf-8"), method="POST", headers={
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


def normalize_change(change, kind, received_at=None, sub=None):
    """把 DS 的 change 行归一化为 HIS 事件；删除行不带 payload。

    ``kind`` 是**事件类别**（配置里的订阅名：schedule / shopping），不是 DS 的
    ``kind`` 子类型（todo / note）——后者在订阅层就已经过滤掉了，这里只做二次防御。
    ``sub`` 是订阅标识（``库 ID?kind=todo``），写进事件便于溯源。
    """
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
    if sub:
        ev["sub"] = sub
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
def poll_once(cfg, paths, client, store, dry=False, kinds=None):
    """每个订阅各拉到游标末端；先写事件，再提交游标；失败写审计且不推进。

    ``kinds`` 限定本次要拉的订阅（None = 全部）。SSE 模式下按订阅分别触发，
    避免一个库的变更把另一个库也拉一遍。

    **带 kind 的订阅只发带 kind 的请求，绝不发「不带 kind」的请求。**
    带 kind=todo 的订阅在服务端就被限制成只回待办（记录类连数据都不过网），
    本地这层 ``kind_matches()`` 只是第二道防线。

    位点停滞问题由 DS 服务端解决（1.9.7）：``nextSeq`` 改为按**扫描边界**算
    （扫到的最后一条变更的 seq），不再按 kind 过滤后的列表末尾算。
    于是「这一批全是记录类」时服务端返回 ``changes=[]`` 但 ``nextSeq`` 照常推进，
    客户端水位不会卡在原地 —— 也就**不需要**再靠「不带 kind 的整批拉取」去推水位。
    那条老路正是「取记录」，已删除。
    """
    limit = int(cfg.get("max_events_per_poll", 200))
    max_batches = int(cfg.get("max_batches_per_poll", 10))
    subscriptions = parse_subscriptions(cfg)
    events = []
    cursors = {}
    try:
        for name, sub_key, db_id, kind in subscriptions:
            if kinds is not None and name not in kinds:
                continue
            start = store.get(sub_key, db_id)
            since = start
            collected = []
            batches = 0
            while True:
                resp = client.pull(since=since, database_id=db_id, limit=limit, kind=kind)
                raw = resp.get("changes") or []
                # 本地再过滤一次：服务端已过滤，这里是第二道防线
                changes = [c for c in raw if kind_matches(c, db_id, kind)]
                collected.extend(normalize_change(c, name, sub=sub_key) for c in changes)
                next_seq = int(resp.get("nextSeq") or since)
                batches += 1
                if next_seq <= since:
                    # 服务端回了数据却不推进位点 → 自相矛盾，上游行为异常。
                    # 这里**不**退回「不带 kind 的拉取」——那会把记录类拉回来。
                    # 记审计留痕，让水位停滞可观测。
                    # dry-run（管理台预览）不得写业务审计（2026-12-18 评审 P0-3）：
                    # 纯预览在成功、停滞、异常三条路径上都不留持久副作用。
                    if raw and not dry:
                        audit(paths["audit_log"], "poll_stalled",
                              {"sub": sub_key, "database_id": db_id, "kind": kind,
                               "since": since, "next_seq": next_seq,
                               "pending": len(raw)},
                              ok=False)
                    # raw 为空且位点不动 = **正常空转**（确实没有新变更）。
                    # 不记审计：SSE 兜底轮询每 60s 一轮，记了就是刷屏。
                    # 位点是否卡住看每次 poll 审计里的 cursors.from/to 即可。
                    break
                since = next_seq
                if not resp.get("hasMore"):
                    break
                if batches >= max_batches:
                    raise RuntimeError("%s 连续 hasMore，超过 %d 批，拒绝继续" % (name, max_batches))
            cursors[name] = {
                "sub": sub_key, "database_id": db_id, "kind": kind,
                "from": start, "to": since, "count": len(collected),
            }
            events.extend(collected)
        if dry:
            return {"dry": True, "events": events, "cursors": cursors}

        if events:
            _append_lines(paths["event_log"], events)
        updates = {v["sub"]: v["to"] for v in cursors.values()}
        store.commit(updates)
        audit(paths["audit_log"], "poll", {"cursors": cursors, "events": len(events)}, ok=True)
        return {"dry": False, "events": len(events), "cursors": cursors}
    except Exception as exc:  # 失败也留痕，且绝不推进游标
        # dry-run 同样不写审计（评审 P0-3）：异常路径不留持久副作用。
        if not dry:
            audit(paths["audit_log"], "poll",
                  {"error": "%s: %s" % (type(exc).__name__, exc)}, ok=False)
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


# -------------------------------------------------------------------- sse ----
class SseCoordinator:
    """SSE 主通道 + pull 兜底。

    - **每订阅一条 SSE 连接，各自位点**（需求单 09 §八 的「HIS 实现按后者」：
      不采用指南示例的多库共用一条连接，省掉 max/min 位点推理，也避免一库
      gap 拖垮另一库）。
    - **SSE 帧只当闹钟**：收到 ``change`` 帧只把该订阅标记 dirty，落盘仍走 pull。
      原因见 ``sse.py`` 头注：DS 的 ``log_change`` 异常路径会发无 data 的骨架帧，
      直接落盘会写出 payload 全空的 upsert。
    - **重连前先追平**：DS 指南要求启动与重连时先用 pull 追平；gap 同理。
    - **周期性兜底 pull**：SSE 总线是 DS **进程内**的，HA 切备时别的进程写的
      变更不会实时推过来，所以再留一条低频 pull 兜底。
    - **kind 参数**：DB_PLAN 只订 ``kind=todo``（不订记录类），连接 URL 与 pull 一致。
    """

    def __init__(self, cfg, paths, client, store, token, stream_factory=None):
        self.cfg = cfg
        self.paths = paths
        self.client = client
        self.store = store
        self.token = token
        self.opts = dict(SSE_DEFAULTS)
        for key in SSE_DEFAULTS:
            if cfg.get(key) is not None:
                self.opts[key] = cfg[key]
        self._dirty = set()
        self._dirty_lock = threading.Lock()
        self._poll_lock = threading.Lock()
        self._revoked = set()
        self._stop = threading.Event()
        self._threads = []
        # B6：手动拉取控制文件与已处理的 nonce（幂等，重复请求不重复拉）。
        self._control_file = paths.get("control_file")
        self._last_manual = None
        # 注入点：离线用例用假流替代真实 SSE 连接（签名与 sse.SseStream 一致）
        self._stream_factory = stream_factory or (
            lambda base_url, token, database_id, since, timeout, kind=None:
            sse.SseStream(base_url, token, database_id, since, timeout=timeout, kind=kind))

    # ---- 内部 ----
    def poll(self, kinds=None):
        """落盘入口：串行化，避免两个线程同时写 events.jsonl / cursor.json。"""
        with self._poll_lock:
            return poll_once(self.cfg, self.paths, self.client, self.store, kinds=kinds)

    def mark_dirty(self, kind):
        with self._dirty_lock:
            self._dirty.add(kind)

    def take_dirty(self):
        with self._dirty_lock:
            kinds = set(self._dirty)
            self._dirty.clear()
            return kinds

    def _check_manual_pull(self):
        """B6：读管理台写入的控制文件；有新 nonce 就把全部订阅标记 dirty。

        - 真正的落盘仍走 `poll()`（`_poll_lock` 串行），与 SSE 唤醒 / 周期兜底同路；
        - 只**触发**，不直接拉、不写回上游；重复 nonce 不重复触发（幂等）。
        """
        path = self._control_file
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as fh:
                obj = json.load(fh)
        except (OSError, ValueError):
            return
        if not isinstance(obj, dict):
            return
        nonce = str(obj.get("nonce") or "")
        if not nonce or nonce == self._last_manual:
            return
        self._last_manual = nonce
        audit(self.paths["audit_log"], "manual_pull_requested",
              {"nonce": nonce, "ts": obj.get("ts")}, ok=True)
        for name, _sub_key, _db_id, _kind in parse_subscriptions(self.cfg):
            self.mark_dirty(name)

    def stop(self):
        self._stop.set()

    # ---- SSE 线程（每订阅一条）----
    def _worker(self, name, sub_key, db_id, kind):
        opts = self.opts
        min_s = float(opts["reconnect_min_s"])
        max_s = float(opts["reconnect_max_s"])
        backoff = min_s
        while not self._stop.is_set():
            if name in self._revoked:
                return
            failed = False
            since = self.store.get(sub_key, db_id)
            try:
                stream = self._stream_factory(
                    self.cfg["base_url"], self.token, db_id, since,
                    float(opts["connect_timeout_s"]), kind)
                audit(self.paths["audit_log"], "sse_connect",
                      {"kind": name, "sub": sub_key, "database_id": db_id,
                       "since": since, "record_kind": kind})
                for frame in stream.frames():
                    if self._stop.is_set():
                        break
                    if frame.name == sse.FRAME_CHANGE:
                        self.mark_dirty(name)
                    elif frame.name == sse.FRAME_GAP:
                        payload = sse.frame_payload(frame) or {}
                        audit(self.paths["audit_log"], "sse_gap",
                              {"kind": name, "since": payload.get("since"),
                               "pending": payload.get("pending"),
                               "truncated": payload.get("truncated"),
                               "reason": payload.get("reason")})
                        self.mark_dirty(name)
                        break
                    elif frame.name == sse.FRAME_BYE:
                        audit(self.paths["audit_log"], "sse_bye", {"kind": name})
                        break
                    elif frame.name == sse.FRAME_REVOKED:
                        audit(self.paths["audit_log"], "sse_revoked",
                              {"kind": name, "reason": "device token revoked"}, ok=False)
                        self._revoked.add(name)
                        return
            except Exception as exc:  # noqa: BLE001 网络异常 → 退避重连
                failed = True
                audit(self.paths["audit_log"], "sse_error",
                      {"kind": name, "error": "%s: %s" % (type(exc).__name__, exc)},
                      ok=False)
            # 重连前追平（gap / 断连 / bye 一律先 pull 补平再连）
            try:
                self.poll(kinds={name})
            except Exception as exc:  # noqa: BLE001 poll_once 内部已写审计
                audit(self.paths["audit_log"], "sse_catchup_failed",
                      {"kind": name, "error": "%s: %s" % (type(exc).__name__, exc)},
                      ok=False)
            if failed:
                wait = backoff
                backoff = min(backoff * 2, max_s)
            else:
                wait = min_s
                backoff = min_s
            if self._stop.wait(wait):
                return

    # ---- 主线程 ----
    def run(self):
        for name, sub_key, db_id, kind in parse_subscriptions(self.cfg):
            thread = threading.Thread(target=self._worker, args=(name, sub_key, db_id, kind),
                                      name="sse-%s" % name, daemon=True)
            thread.start()
            self._threads.append(thread)
        last_fallback = time.time()
        while not self._stop.is_set():
            self._stop.wait(float(self.opts["batch_delay_s"]))
            self._check_manual_pull()
            kinds = self.take_dirty()
            if kinds:
                try:
                    self.poll(kinds=kinds)
                except Exception:  # noqa: BLE001 poll_once 内部已写审计
                    pass
            now = time.time()
            if now - last_fallback >= float(self.opts["fallback_poll_s"]):
                last_fallback = now
                try:
                    self.poll()
                except Exception:  # noqa: BLE001
                    pass


def cmd_status(cfg, paths):
    store = CursorStore(paths["state_file"])
    store.load()
    n = 0
    if os.path.exists(paths["event_log"]):
        with open(paths["event_log"], encoding="utf-8") as f:
            n = sum(1 for _ in f)
    cursors = {}
    for name, sub_key, db_id, kind in parse_subscriptions(cfg):
        cursors[name] = {
            "sub": sub_key, "database_id": db_id, "record_kind": kind,
            "seq": store.get(sub_key, db_id),
        }
    return {
        "state_file": paths["state_file"],
        "event_log": paths["event_log"],
        "event_count": n,
        "mode": cfg.get("mode", "sse"),
        "cursors": cursors,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="DailyStack 日程/待买增量订阅器（游标拉取，不改上游）")
    ap.add_argument("--config", required=True, help="config.json 路径（部署目录，不入库）")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="拉一轮就退出（默认）")
    mode.add_argument("--daemon", action="store_true", help="常驻，按 poll_interval_s 循环")
    mode.add_argument("--status", action="store_true", help="只读：打印游标与事件数")
    ap.add_argument("--dry-run", action="store_true", help="只拉并打印事件，不写状态/事件/审计")
    ap.add_argument("--mode", choices=("sse", "poll"),
                    help="daemon 模式：sse=订阅主通道+pull 兜底（默认）；poll=纯轮询")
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
        run_mode = args.mode or cfg.get("mode", "sse")
        if run_mode == "sse":
            coordinator = SseCoordinator(cfg, paths, client, store, token)
            try:
                coordinator.run()
            except KeyboardInterrupt:
                coordinator.stop()
            return 0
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
