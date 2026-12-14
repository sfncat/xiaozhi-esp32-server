"""探针类 kind：HTTP 端点与 TCP 端口。这两类最常用，接新业务通常零代码。"""

import adapters

from .base import Kind
from .registry import register


@register
class HttpEndpoint(Kind):
    name = "http_endpoint"
    label = "HTTP 端点"
    summary = "GET 一个地址并按期望状态码判活；可当任意业务服务的健康检查"
    params = {"url": "str"}
    actions = {"probe": {"label": "探测", "readonly": True, "note": "只发 GET"}}

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        spec = res["spec"]
        expect = int(spec.get("expect", 200))
        resp = adapters.http_get(
            spec["url"],
            headers=spec.get("headers") or {},
            timeout=int(spec.get("timeout", 5)),
            cfg=ctx["cfg"],
            expect=expect,
        )
        state = "ok" if resp["ok"] else "bad"
        metrics = [
            self.metric("状态码", resp.get("status") or "不可达", state),
            self.metric("耗时", "{}ms".format(resp.get("latency_ms", "-"))),
        ]
        if resp["ok"]:
            detail = "HTTP {} 符合期望".format(resp.get("status"))
        elif resp.get("status"):
            detail = "HTTP {} ≠ 期望 {}".format(resp["status"], expect)
        else:
            detail = resp["body"][:160]
        return self.make(res, state=state, detail=detail, metrics=metrics,
                         sections=[self.log_section("响应片段", resp["body"][:1200])],
                         data={"status": resp.get("status"), "latency_ms": resp.get("latency_ms")})

    def action(self, res, action_id, ctx):
        if action_id != "probe":
            return {"ok": False, "error": "不支持的动作"}
        view = self.build(res, ctx)
        return {
            "ok": view["state"] == "ok",
            "notice": "只发 GET，不改服务状态",
            "output": view["detail"],
            "data": view["data"],
        }


@register
class TcpPort(Kind):
    name = "tcp_port"
    label = "TCP 端口"
    summary = "TCP 连一下看端口是否在听；用于端口台账巡检"
    params = {"host": "str", "port": "int"}
    actions = {"probe": {"label": "探测", "readonly": True, "note": "只建立 TCP 连接"}}

    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        spec = res["spec"]
        open_, ms = adapters.probe_tcp(spec["host"], spec["port"],
                                       timeout=float(spec.get("timeout", 1.0)))
        return self.make(
            res,
            state="ok" if open_ else "bad",
            detail="端口在听" if open_ else "连接失败",
            metrics=[
                self.metric("端口", "{}:{}".format(spec["host"], spec["port"])),
                self.metric("状态", "可达" if open_ else "不可达", "ok" if open_ else "bad"),
                self.metric("耗时", "{}ms".format(ms)),
            ],
            data={"open": open_, "latency_ms": ms},
        )

    def action(self, res, action_id, ctx):
        if action_id != "probe":
            return {"ok": False, "error": "不支持的动作"}
        view = self.build(res, ctx)
        return {"ok": view["state"] == "ok", "notice": "只建立 TCP 连接",
                "output": view["detail"], "data": view["data"]}
