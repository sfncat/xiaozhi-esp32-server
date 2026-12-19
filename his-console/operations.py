"""操作审计存储：以「操作 ID」关联持久意图与结果（评审 P0-2 / 方案 §5.4）。

契约
----
- **执行前** append 一条 ``phase=accepted``（flush + fsync）；写不进就不开始。
- **执行后** append 一条 ``phase=result``（``success`` / ``failed`` / ``unknown``）。
- **失联 / 异常** → ``status=unknown``，同时写 ``operations-alert.log``；**不自动重放**。
- **轮转**：超过 ``console.operations_max_records`` 行就重写保留尾部。
- **跨机**：操作落在执行节点的 state 目录；双机聚合归 HA 同步（D1 / 运维），本模块不假设跨机可查。

文件：``<config dir>/state/operations.jsonl``（600）。每条一个 JSON 对象。
``params`` 是参数摘要（已脱敏、截断），不记令牌 / 凭据。
"""

import hashlib
import json
import os
import socket
import threading
import time

import adapters


def _now():
    return adapters.now_iso()


class OperationStore:
    def __init__(self, directory, cfg=None, node=None):
        self.dir = directory
        self.path = directory / "operations.jsonl"
        self.alert_path = directory / "operations-alert.log"
        self.cfg = cfg or {}
        self.node = node or os.environ.get("HIS_CONSOLE_NODE") or socket.gethostname()
        self.lock = threading.Lock()

    # ------------------------------------------------------------ 内部
    def _max_records(self):
        return int((self.cfg.get("console") or {}).get("operations_max_records", 2000))

    def _append(self, record):
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            return True
        except OSError:
            return False

    def _prune(self):
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        max_records = self._max_records()
        if len(lines) <= max_records:
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text("\n".join(lines[-max_records:]) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
            os.chmod(self.path, 0o600)
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass

    def _alert(self, op_id, summary):
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with self.alert_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": _now(), "op_id": op_id,
                                     "summary": str(summary)[:300]},
                                    ensure_ascii=False) + "\n")
            os.chmod(self.alert_path, 0o600)
        except OSError:
            pass

    # ------------------------------------------------------------ 写
    def begin(self, actor, resource, action, params=None):
        """持久记录意图；返回操作 ID。写不进返回 None（调用方应拒绝执行）。"""
        op_id = os.urandom(8).hex()
        summary = adapters.redact(json.dumps(params or {}, ensure_ascii=False), self.cfg)
        record = {"op_id": op_id, "ts": _now(), "actor": actor, "node": self.node,
                  "phase": "accepted", "resource": resource, "action": action,
                  "params": summary[:500]}
        with self.lock:
            if not self._append(record):
                return None
            self._prune()
        return op_id

    def finish(self, op_id, status, summary="", ok=True):
        """持久记录核实结果；``status`` 为 success / failed / unknown。"""
        record = {"op_id": op_id, "ts": _now(), "node": self.node, "phase": "result",
                  "status": status, "ok": bool(ok),
                  "summary": adapters.redact(summary, self.cfg)[:500]}
        written = self._append(record)
        if status == "unknown":
            self._alert(op_id, summary)
        return written

    # ------------------------------------------------------------ 读
    def recent(self, limit=50, op_id=None):
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and (op_id is None or obj.get("op_id") == op_id):
                out.append(obj)
        return out[-int(limit):]

    def pending(self, limit=50):
        """已受理但没有结果、或结果为 unknown 的操作（供页面 / 告警消费）。"""
        accepted = {}
        result = {}
        for rec in self.recent(limit=100000):
            op_id = rec.get("op_id")
            if not op_id:
                continue
            if rec.get("phase") == "accepted":
                accepted[op_id] = rec
            elif rec.get("phase") == "result":
                result[op_id] = rec
        out = []
        for op_id, intent in accepted.items():
            res = result.get(op_id)
            if res is None or res.get("status") == "unknown":
                out.append(intent)
        return out[-int(limit):]


class ConfirmationStore:
    """短期一次性二次确认（评审 P0-2 / 方案 §5.4）。

    确认绑定**会话 + 对象 + 动作 + 参数摘要**，短时有效、只能消费一次；
    重复提交复用已存结果或拒绝，**不重复执行**。进程内、非持久（确认不需要跨机追查，
    执行结果由 OperationStore 持久）。
    """

    def __init__(self, ttl_s=60, max_entries=200):
        self.ttl_s = float(ttl_s)
        self.max_entries = int(max_entries)
        self.entries = {}
        self.lock = threading.Lock()

    @staticmethod
    def session_key(session_token):
        if not session_token:
            return ""
        return hashlib.sha256(session_token.encode("utf-8")).hexdigest()[:16]

    def _expire_locked(self):
        now = time.monotonic()
        for token in [t for t, e in self.entries.items()
                      if now - e["created"] > self.ttl_s]:
            del self.entries[token]

    def issue(self, session_key, resource, action, summary, params_digest=""):
        token = os.urandom(12).hex()
        with self.lock:
            self._expire_locked()
            if len(self.entries) >= self.max_entries:
                # 超出容量：丢掉最旧的一条（确认很短命，丢弃可接受）。
                oldest = min(self.entries, key=lambda t: self.entries[t]["created"])
                del self.entries[oldest]
            self.entries[token] = {"session": session_key, "resource": resource,
                                   "action": action, "summary": str(summary)[:200],
                                   "params": params_digest or "",
                                   "created": time.monotonic(), "consumed": False,
                                   "result": None}
        return token

    def peek_summary(self, token):
        with self.lock:
            entry = self.entries.get(token)
            return entry["summary"] if entry else None

    def consume(self, token, session_key, resource, action, params_digest=""):
        """返回 (复用结果 或 None, 错误 或 None)。"""
        with self.lock:
            entry = self.entries.get(token)
            if entry is None:
                return None, "确认无效或已过期"
            if entry["session"] != session_key:
                return None, "确认与当前会话不符"
            if entry["resource"] != resource or entry["action"] != action:
                return None, "确认与操作不符"
            if (entry.get("params") or "") != (params_digest or ""):
                return None, "确认与参数不符（参数已变，请重新发起）"
            if time.monotonic() - entry["created"] > self.ttl_s:
                del self.entries[token]
                return None, "确认已过期，请重新发起"
            if entry.get("result") is not None:
                return entry["result"], None          # 重复提交：复用结果，不重复执行
            if entry.get("consumed"):
                return None, "该确认已使用，正在执行或已完成"
            entry["consumed"] = True
            return None, None

    def store_result(self, token, result):
        with self.lock:
            entry = self.entries.get(token)
            if entry is not None:
                entry["result"] = result
