"""受管 systemd unit 的查看、受限重启与手动触发（B4 / 评审 P0-1 / 方案 §5.4）。

- `status`：经**受限执行端**查 active（只读）。
- `restart`：经受限执行端重启，随后按 `health_url` 轮询到健康恢复（写动作）。
  执行端校验 unit 白名单 + MASTER + VIP；**成功以健康恢复为准**，超时标「结果未知」，
  不自动重放（评审 P0-1）。
- `start`：经受限执行端启动 oneshot 服务一次（写动作；用于手动触发推送，
  内容走唯一出口 + IH 投递闸门去重）。执行端校验白名单 + MASTER + VIP，返回 oneshot Result。
"""

import time

import adapters

from .base import Kind
from .registry import register

DEFAULT_HELPER = "/usr/local/bin/his-view-ctl"


@register
class SystemdUnit(Kind):
    name = "systemd_unit"
    label = "HIS 受管 unit"
    summary = "查看受管 unit 状态 / 经受限执行端发起重启（写动作，以健康恢复为准）"
    params = {"unit": "str"}
    actions = {
        "status": {"label": "状态", "readonly": True, "note": "经受限执行端查 active"},
        "restart": {"label": "重启", "readonly": False, "confirm": True,
                     "note": "经受限执行端重启；成功以健康恢复为准；与 HA 切换执行时刻校验"},
        "start": {"label": "手动触发", "readonly": False, "confirm": True,
                   "note": "经受限执行端启动 oneshot 服务一次（真推；走唯一出口 + 投递闸门去重）"},
    }

    def _helper(self, spec):
        return str(spec.get("helper") or DEFAULT_HELPER)

    def _status(self, res, ctx):
        spec = res.get("spec") or {}
        unit = str(spec.get("unit") or "")
        proc = adapters.run_command(
            ["sudo", "-n", self._helper(spec), "status", unit],
            timeout=int(spec.get("status_timeout", 10)), cfg=ctx["cfg"])
        text = (proc.get("stdout") or proc.get("stderr") or "?").strip()[:60]
        ok = bool(proc.get("ok")) and text == "active"
        return self.make(res, state="ok" if ok else "warn", detail=unit,
                         metrics=[self.metric("unit", unit),
                                  self.metric("状态", text, "ok" if ok else "warn")])

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        return self._status(res, ctx)

    def action(self, res, action_id, ctx):
        spec = res.get("spec") or {}
        unit = str(spec.get("unit") or "")
        if action_id == "status":
            return self._status(res, ctx)
        if action_id == "start":
            proc = adapters.run_command(
                ["sudo", "-n", self._helper(spec), "start", unit],
                timeout=int(spec.get("start_timeout", 180)), cfg=ctx["cfg"])
            return {
                "ok": bool(proc.get("ok")),
                "output": ((proc.get("stdout") or "") + (proc.get("stderr") or "")).strip()[:500],
                "notice": "已请求受限执行端触发一次；oneshot Result 见 output（真推走唯一出口 + 投递闸门去重）",
            }
        if action_id != "restart":
            return {"ok": False, "error": "不支持的动作"}
        proc = adapters.run_command(
            ["sudo", "-n", self._helper(spec), "restart", unit],
            timeout=int(spec.get("restart_timeout", 60)), cfg=ctx["cfg"])
        result = {
            "ok": bool(proc.get("ok")),
            "output": ((proc.get("stdout") or "") + (proc.get("stderr") or "")).strip()[:500],
            "notice": "已请求受限执行端重启；成功以健康恢复为准",
        }
        health = spec.get("health_url")
        if not proc.get("ok"):
            result["error"] = "受限执行端拒绝或失败（非 MASTER / VIP 不在本机 / unit 不在白名单）"
            return result
        if not health:
            result["healthy"] = None
            result["unknown"] = True      # 没有健康探针 → 结果未知，不谎报成功
            return result
        deadline = time.time() + float(spec.get("health_timeout", 30))
        recovered = False
        while time.time() < deadline:
            resp = adapters.http_get(health, timeout=3, cfg=ctx["cfg"], expect=200)
            if resp.get("ok"):
                recovered = True
                break
            time.sleep(1.0)
        result["healthy"] = recovered
        if not recovered:
            result["ok"] = False
            result["unknown"] = True      # 结果未知：不自动重放
        return result
