"""流水时间线 kind：把多个 jsonl 事件源混排成一条可展开的时间线。

接收源（如 DailyStack 的 events.jsonl）与发送源（如通知出口审计、outbox）
格式不同，这里按 parser 归一化成统一条目；前端 app.js 用通用的 timeline
section 渲染，不认业务。新增一个源 = 在 config.json 的 sources 里加一条。
"""

import json
import os
import time
from datetime import datetime

import adapters

from .base import Kind
from .registry import register


def _read_tail_raw(path, lines, max_bytes=1000000):
    """读文件尾部原始行（不逐行脱敏——脱敏正则会把 JSON 闭合引号吃掉）。"""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            raw = handle.read()
    except OSError:
        return []
    return raw.decode("utf-8", "replace").splitlines()[-int(lines):]


def _redact_obj(obj, cfg):
    """递归脱敏后再序列化，保留 JSON 结构（不像逐行 redact 那样破坏引号）。"""
    if isinstance(obj, str):
        return adapters.redact(obj, cfg)
    if isinstance(obj, list):
        return [_redact_obj(item, cfg) for item in obj]
    if isinstance(obj, dict):
        return {key: _redact_obj(value, cfg) for key, value in obj.items()}
    return obj


def _parse_ts(value):
    """多种时间格式 → epoch 秒；解析不了返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.isdigit():
        num = int(text)
        return num / 1000.0 if num > 10 ** 12 else float(num)
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f",
                "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if dt.tzinfo is None:
            return time.mktime(dt.timetuple()) + dt.microsecond / 1e6
        return dt.timestamp()
    return None


def _fmt_ts(epoch):
    if not epoch:
        return "-"
    return time.strftime("%m-%d %H:%M:%S", time.localtime(epoch))


def _first(record, *keys):
    for key in keys:
        value = record.get(key)
        if value not in (None, ""):
            return value
    return None


def _guess_parser(record):
    if isinstance(record.get("payload"), dict) and ("seq" in record or "record_id" in record):
        return "ds_event"
    if "actor" in record and "action" in record:
        return "notice_audit"
    if "error" in record and "payload" in record:
        return "outbox"
    return "generic"


def _summary(record, parser):
    if parser == "ds_event":
        payload = record.get("payload") or {}
        title = _first(payload, "title", "name") or record.get("record_id") or "-"
        kind = record.get("kind") or "?"
        if record.get("op") == "delete" or record.get("deleted"):
            return "删除 {} · {}".format(kind, title)
        return "{} {} · {}".format(kind, record.get("op") or "upsert", title)
    if parser == "notice_audit":
        detail = record.get("detail") or {}
        bits = [str(record.get("action") or "")]
        if isinstance(detail, dict):
            for key in ("id", "channel"):
                if detail.get(key) not in (None, ""):
                    bits.append(str(detail[key]))
        if record.get("result"):
            bits.append(str(record["result"]))
        return " ".join(bit for bit in bits if bit)
    if parser == "outbox":
        return "发送失败 {} · {}".format(record.get("id") or "-",
                                       str(record.get("error") or "")[:40])
    action = _first(record, "action", "event", "type", "op")
    if action:
        return str(action)
    return json.dumps(record, ensure_ascii=False)[:80]


@register
class StreamLog(Kind):
    name = "stream_log"
    label = "流水时间线"
    summary = "读多个 jsonl 事件源，混排成一条可展开的时间线（接收 / 发送）"
    params = {"sources": "list"}
    actions = {}

    def _entries_from(self, source, cfg, lines):
        """读一个源的尾部若干行，返回统一条目列表。缺文件返回 (None, 说明)。"""
        path = str(source.get("path") or "")
        parser = str(source.get("parser") or "auto")
        label = str(source.get("label") or os.path.basename(path) or path)
        direction = str(source.get("direction") or "receive")
        if not path:
            return None, "源缺少 path"
        if not os.path.isfile(path):
            return None, "文件不存在：" + path
        rows = _read_tail_raw(path, lines)
        entries = []
        for row in rows:
            row = row.strip()
            if not row:
                continue
            try:
                record = json.loads(row)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            used = parser if parser != "auto" else _guess_parser(record)
            ts = _parse_ts(_first(record, "ts", "received_at", "updated_at", "time"))
            entries.append({
                "_ts": ts or 0.0,
                "time": _fmt_ts(ts),
                "direction": direction,
                "source": label,
                "summary": _summary(record, used),
                "_record": record,
            })
        return entries, None

    @staticmethod
    def _select(entries, max_entries, min_per_source):
        """全局时间倒序，但每个源至少保留 min_per_source 条最新记录。

        否则两个源都很活跃时，时间上更近的那个源会挤掉另一个源的全部条目。
        """
        if min_per_source <= 0 or len(entries) <= max_entries:
            return entries[:max_entries]
        selected, counts, rest = [], {}, []
        for entry in entries:
            source = entry["source"]
            if counts.get(source, 0) < min_per_source:
                selected.append(entry)
                counts[source] = counts.get(source, 0) + 1
            else:
                rest.append(entry)
        for entry in rest:
            if len(selected) >= max_entries:
                break
            selected.append(entry)
        selected.sort(key=lambda item: item["_ts"], reverse=True)
        return selected[:max_entries]

    def build(self, res, ctx):
        spec = res.get("spec") or {}
        sources = [s for s in (spec.get("sources") or []) if isinstance(s, dict)]
        cfg = ctx["cfg"]
        lines = int(spec.get("lines_per_source", 60) or 60)
        max_entries = int(spec.get("max_entries", 120) or 120)
        min_per_source = int(spec.get("min_per_source", 15) or 0)
        detail_max = int(spec.get("detail_max_chars", 1200) or 1200)
        title = str(spec.get("title") or "收发流水（按时间倒序）")

        metrics, entries, missing = [], [], []
        for source in sources:
            label = str(source.get("label") or os.path.basename(str(source.get("path") or "")) or "源")
            found, note = self._entries_from(source, cfg, lines)
            if found is None:
                missing.append("{}（{}）".format(label, note))
                metrics.append(self.metric(label, "缺失", "warn"))
                continue
            entries.extend(found)
            metrics.append(self.metric(label, len(found), "ok" if found else "muted"))

        entries.sort(key=lambda item: item["_ts"], reverse=True)
        entries = self._select(entries, max_entries, min_per_source)

        items = []
        for entry in entries:
            detail = json.dumps(
                _redact_obj(entry["_record"], cfg), ensure_ascii=False)
            items.append({
                "time": entry["time"],
                "direction": entry["direction"],
                "source": entry["source"],
                "summary": entry["summary"],
                "detail": detail[:detail_max],
            })

        if entries:
            span = "{} ~ {}".format(items[-1]["time"], items[0]["time"])
        else:
            span = "-"
        metrics.insert(0, self.metric("条目", len(items), "ok" if items else "warn"))
        metrics.append(self.metric("时间范围", span, "muted"))

        if not sources:
            state, detail = "warn", "未配置 sources"
        elif not entries and missing:
            state, detail = "warn", "；".join(missing)
        elif missing:
            state, detail = "ok", "部分源缺失：" + "；".join(missing)
        else:
            state, detail = "ok", "读取成功"

        return self.make(
            res, state=state, detail=detail, metrics=metrics,
            sections=[{"title": title, "type": "timeline", "items": items}],
            data={"entries": len(items), "sources": len(sources)},
        )
