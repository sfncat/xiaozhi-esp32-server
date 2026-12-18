"""文件类 kind：日志尾部、JSON 快照、行数统计。"""

import json
import os
import time

import adapters

from .base import Kind
from .registry import register


def _mtime(path):
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime(path)))
    except OSError:
        return None


@register
class LogTail(Kind):
    name = "log_tail"
    label = "日志尾部"
    summary = "读任意文本文件尾部；cron 脚本、网关、系统日志都能挂"
    params = {"path": "str"}
    actions = {}

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        spec = res["spec"]
        path = spec["path"]
        lines = adapters.tail_file(path, int(spec.get("lines", 40)), cfg=ctx["cfg"])
        exists = os.path.isfile(path)
        return self.make(
            res,
            state="ok" if exists else "warn",
            detail=("读取 {} 行".format(len(lines)) if exists else "文件不存在"),
            metrics=[
                self.metric("文件", "存在" if exists else "缺失", "ok" if exists else "warn"),
                self.metric("更新时间", _mtime(path) or "-"),
                self.metric("尾部行数", len(lines)),
            ],
            sections=[self.log_section("尾部", lines)],
            data={"exists": exists, "path": path},
        )


@register
class CountFile(Kind):
    name = "count_file"
    label = "行数统计"
    summary = "数 jsonl/日志的行数（只扫尾部，大文件也不卡）"
    params = {"path": "str"}
    actions = {}

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        path = res["spec"]["path"]
        count = adapters.count_lines(path)
        exists = os.path.isfile(path)
        return self.make(
            res,
            state="ok" if exists else "warn",
            detail=("{} 行".format(count) if count is not None else "文件不存在"),
            metrics=[
                self.metric(res["spec"].get("unit", "条数"), count if count is not None else "-",
                            "ok" if exists else "warn"),
                self.metric("更新时间", _mtime(path) or "-"),
            ],
            data={"count": count, "exists": exists},
        )


@register
class JsonFile(Kind):
    name = "json_file"
    label = "JSON 快照"
    summary = "读一个 JSON 文件，按键投影展示；配了 fields 就只显示关心的值"
    params = {"path": "str"}
    actions = {}

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        path = res["spec"]["path"]
        if not os.path.isfile(path):
            return self.make(res, state="warn", detail="文件不存在",
                             metrics=[self.metric("文件", "缺失", "warn")])
        try:
            data = adapters.read_json(path)
        except (OSError, ValueError) as exc:
            return self.make(res, state="bad", detail="解析失败：" + adapters.redact(exc, ctx["cfg"]))
        keys = res["spec"].get("keys") or []
        show_content = bool(res["spec"].get("show_content"))
        projected = data
        if keys and isinstance(data, dict):
            projected = {k: data.get(k) for k in keys}
        top = len(data) if isinstance(data, (dict, list)) else 1
        metrics = [self.metric("顶层条目", top), self.metric("更新时间", _mtime(path) or "-")]
        sections = []
        if keys or show_content:
            metrics.append(self.metric(
                "内容展示", "投影" if keys else "原文",
                "muted" if keys else "warn"))
            sections.append(self.json_section(
                res["spec"].get("title") or "内容", projected, ctx["cfg"]))
        else:
            # 默认不回传原文（评审 P0-6）：只给摘要，配 keys 投影或 show_content 才展示。
            metrics.append(self.metric(
                "内容展示", "已隐藏", "muted", "配 keys 投影或 show_content 才展示原文"))
        return self.make(
            res,
            state="ok",
            detail="解析成功",
            metrics=metrics,
            sections=sections,
            data=data if isinstance(data, dict) else {"value": data},
        )
