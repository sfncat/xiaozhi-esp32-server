"""脚本类 kind：只允许 dry-run。

真实推送/启停不进管理页；配置里给的 argv 也会先过 strip_forbidden，
--push 这类开关到不了进程。
"""

import os

import adapters

from .base import Kind
from .registry import register


@register
class ScriptDryRun(Kind):
    name = "script_dryrun"
    label = "脚本 dry-run"
    summary = "跑一次不带 --push 的脚本命令；用于 cron 脚本的预览与排障"
    params = {"argv": "list"}
    actions = {
        "dry-run": {"label": "试跑（剥 --push）", "readonly": True,
                    "note": "argv 里的 --push 会被剔除"},
    }

    def _argv(self, res, ctx):
        spec = res.get("spec") or {}
        strip = spec.get("strip") or ["--push"]
        return adapters.strip_forbidden(spec.get("argv") or [], strip)

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        argv = self._argv(res, ctx)
        raw = list((res.get("spec") or {}).get("argv") or [])
        removed = [str(x) for x in raw if str(x) not in argv]
        target = ""
        for arg in argv:
            if os.path.isfile(arg):
                target = arg
                break
        state = "ok" if (not target or os.path.isfile(target)) else "bad"
        detail = "命令就绪（{}）".format(os.path.basename(target)) if target else "命令就绪"
        sections = [self.log_section("实际执行 argv", " ".join(argv) or "（空）")]
        if removed:
            sections.append(self.log_section("已被剔除的参数", " ".join(removed)))
        return self.make(
            res, state=state, detail=detail,
            metrics=[self.metric("去 push 后参数", len(argv)),
                     self.metric("被剔除", len(removed), "warn" if removed else "muted")],
            sections=sections,
            data={"argv": argv, "removed": removed},
        )

    def action(self, res, action_id, ctx):
        if action_id != "dry-run":
            return {"ok": False, "error": "不支持的动作"}
        missing = self.missing(res, self.params)
        if missing:
            return {"ok": False, "error": missing}
        argv = self._argv(res, ctx)
        if not argv:
            return {"ok": False, "error": "剥离 push 后命令为空"}
        proc = adapters.run_command(
            argv,
            timeout=int((res.get("spec") or {}).get("timeout", 45)),
            cfg=ctx["cfg"],
        )
        proc["notice"] = "dry-run：已剔除 --push，不会真推"
        return proc
