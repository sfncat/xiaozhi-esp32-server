"""审计摘要 kind：读多份审计/日志，产出计数与最近动作，**不返回原文**。

用于 A2「审计摘要」：把分散在各组件的审计/日志（部署、fact、通知、改密、订阅器）
聚合成一屏可见的摘要，避免把整份日志或通知载荷回传到管理页（评审 P0-6）。

配置形状：
    {"paths": ["<审计文件>", ...], "lines": 50}

每条仅提取结构化字段（时间 / 动作 / 结果），行文本不进视图；行内容先过
`adapters.redact()`（`tail_file` 已做），凭据不会外泄。
"""

import json

import adapters

from .base import Kind
from .registry import register

TS_KEYS = ("ts", "time", "timestamp", "updated_at", "occurred_at", "at")
ACTION_KEYS = ("action", "event", "op", "kind", "result")
FAIL_RESULTS = ("fail", "failed", "error", "denied", "conflict")
FAIL_TOKENS = ("fail", "failed", "error", "异常", "失败", "拒绝", "conflict")


def _parse_line(line):
    try:
        obj = json.loads(line)
    except (TypeError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def _first(obj, keys):
    for key in keys:
        value = obj.get(key)
        if value not in (None, ""):
            return value
    return None


def _is_failure(obj, line):
    if obj is None:
        return any(token in line.lower() for token in FAIL_TOKENS)
    if obj.get("ok") is False:
        return True
    result = obj.get("result")
    if isinstance(result, str) and result.lower() in FAIL_RESULTS:
        return True
    return any(token in line.lower() for token in FAIL_TOKENS)


@register
class AuditLog(Kind):
    name = "audit_log"
    label = "审计摘要"
    summary = "读多份审计/日志文件，产出文件数、条目数、失败数与最近动作；不返回原文"
    params = {"paths": "list"}
    actions = {}

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        spec = res["spec"]
        paths = [p for p in spec.get("paths") or [] if isinstance(p, str) and p]
        if not paths:
            return self.make(res, state="error", detail="spec.paths 为空")
        lines_n = int(spec.get("lines", 50))
        cfg = ctx["cfg"]

        rows = []
        total = 0
        failures = 0
        existing = 0
        last_ts = None
        last_action = None
        for path in paths:
            lines = adapters.tail_file(path, lines_n, cfg=cfg)
            count = len(lines)
            if count:
                existing += 1
            file_fail = 0
            file_last_ts = None
            structured_action = None
            raw_action = None
            for line in lines:
                obj = _parse_line(line)
                ts = _first(obj, TS_KEYS) if obj is not None else None
                if obj is not None:
                    action = _first(obj, ACTION_KEYS)
                    if action:
                        structured_action = str(action)[:80]
                else:
                    raw_action = line.strip()[:80]
                if _is_failure(obj, line):
                    file_fail += 1
                if ts:
                    file_last_ts = str(ts)
            # 优先给结构化动作名；整份都没有时才退回最后一行裸文本。
            file_last_action = structured_action or raw_action
            total += count
            failures += file_fail
            if file_last_ts:
                last_ts = file_last_ts
            if file_last_action:
                last_action = file_last_action
            rows.append([
                path,
                "存在" if count else "缺失",
                count,
                file_fail,
                file_last_ts or "-",
                file_last_action or "-",
            ])

        metrics = [
            self.metric("文件数", len(paths)),
            self.metric("可读文件", existing),
            self.metric("条目数", total),
            self.metric("失败数", failures, "bad" if failures else "ok"),
            self.metric("最近时间", last_ts or "-"),
            self.metric("最近动作", last_action or "-"),
        ]
        sections = [self.table_section(
            "审计摘要（不返回原文）",
            ("文件", "状态", "条目", "失败", "最近时间", "最近动作"), rows)]
        if existing == 0:
            state = "muted"
            detail = "配置的审计文件都不存在"
        elif failures:
            state = "warn"
            detail = "读取 %d 份审计，%d 条失败" % (existing, failures)
        else:
            state = "ok"
            detail = "读取 %d 份审计，共 %d 条" % (existing, total)
        return self.make(res, state=state, detail=detail, metrics=metrics,
                         sections=sections,
                         data={"files": len(paths), "existing": existing,
                               "entries": total, "failures": failures})
