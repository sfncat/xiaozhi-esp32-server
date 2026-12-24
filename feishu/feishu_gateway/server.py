# -*- coding: utf-8 -*-
"""HTTP 服务层：路由 + 鉴权 + JSON 响应（标准库 http.server）。"""
import os
import sys
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

from . import resolver, adapters, parsers, notifier

_PATHS = ["/health", "/resolve", "/read", "/schema", "/bitable/records", "/sheets/values",
          "/bitable/changes", "/docx/game-updates", "/expo/notify", "/admin/replay-outbox"]


class Handler(BaseHTTPRequestHandler):
    auth = None          # set in make_server
    api_token = None     # optional gateway access token
    notice_cfg = {}      # HomeBrief 推送配置（config.notice）
    delivery_gate = None # InfoHub 受控投递闸门（config.delivery_gate，可选）
    games_snapshot = None  # 游戏全表快照路径（算具体新增名单用）

    def log_message(self, fmt, *args):
        sys.stderr.write("[gw] %s %s\n" % (self.address_string(), fmt % args))

    # ---- helpers ----
    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _authed(self, q):
        if not self.api_token:
            return True
        tok = self.headers.get("X-API-Token") or (q.get("token") or [None])[0]
        return tok == self.api_token

    def _target(self, client, url, q):
        t = resolver.parse(url)
        if not t:
            raise ValueError("无法解析飞书链接（需形如 .../docx/<token>、/base/<app>?table=<id> 等）")
        if (q.get("table") or [None])[0]:
            t["table_id"] = q["table"][0]
        return resolver.resolve(client, t)

    # ---- routing ----
    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        path = u.path.rstrip("/") or "/"

        if path == "/health":
            try:
                from . import __version__ as v
            except Exception:
                v = "?"
            return self._send(200, {"ok": True, "version": v, "paths": _PATHS})

        if not self._authed(q):
            return self._send(401, {"ok": False, "error": "unauthorized"})

        app = (q.get("app") or [None])[0]
        url = (q.get("url") or [None])[0]
        try:
            client = self.auth.client(app)

            if path == "/resolve":
                t = self._target(client, url, q)
                return self._send(200, {"ok": True, "target": t})

            if path == "/read":
                t = self._target(client, url, q)
                res = adapters.get(t["obj_type"]).read(client, t)
                if "error" in res:
                    return self._send(400, {"ok": False, "target": _brief(t), "error": res["error"]})
                return self._send(200, {"ok": True, "target": _brief(t), "result": res})

            if path == "/schema":
                t = self._target(client, url, q)
                a = adapters.get(t["obj_type"])
                if not hasattr(a, "schema"):
                    return self._send(400, {"ok": False, "error": "该类型无 schema"})
                res = a.schema(client, t)
                return self._send(200 if "error" not in res else 400,
                                  {"ok": "error" not in res, "target": _brief(t), "result": res})

            if path == "/bitable/records":
                t = self._target(client, url, q)
                if t["obj_type"] != "bitable":
                    return self._send(400, {"ok": False, "error": "该链接不是多维表格"})
                ps = int((q.get("page_size") or ["100"])[0])
                res = adapters.get("bitable").records(client, t, page_size=ps)
                return self._send(200 if "error" not in res else 400,
                                  {"ok": "error" not in res, "result": res})

            if path == "/sheets/values":
                t = self._target(client, url, q)
                if t["obj_type"] != "sheet":
                    return self._send(400, {"ok": False, "error": "该链接不是电子表格"})
                rng = (q.get("range") or [None])[0]
                res = adapters.get("sheet").values(client, t, rng)
                return self._send(200 if "error" not in res else 400,
                                  {"ok": "error" not in res, "result": res})

            if path == "/bitable/changes":
                t = self._target(client, url, q)
                if t["obj_type"] != "bitable":
                    return self._send(400, {"ok": False, "error": "该链接不是多维表格"})
                days = (q.get("days") or [None])[0]
                days = int(days) if days else None
                ct = (q.get("type") or ["新增"])[0]
                parsed = parsers.parse_changes(client, t["token"], t.get("table_id"), days=days, change_type=ct)
                out = {"ok": True, "parsed": parsed}
                if (q.get("push") or ["0"])[0] in ("1", "true", "yes"):
                    notice = notifier.build_expo_notice(parsed, self.notice_cfg.get("source_expo", "展览雷达"))
                    out["push"] = notifier.publish(notice, self.notice_cfg) if notice else {"skipped": "无新增"}
                return self._send(200, out)

            if path == "/docx/game-updates":
                t = self._target(client, url, q)
                if t["obj_type"] not in ("docx", "doc"):
                    return self._send(400, {"ok": False, "error": "该链接不是文档(docx)"})
                do_push = (q.get("push") or ["0"])[0] in ("1", "true", "yes")
                # 只有真推才推进快照：先 dry-run 核对再加 push 不应吃掉这次增量。
                parsed = parsers.parse_game_updates(client, t["token"],
                                                    snapshot_path=self.games_snapshot,
                                                    save_snapshot=do_push)
                out = {"ok": True, "parsed": parsed}
                if do_push:
                    notice = notifier.build_games_notice(parsed, self.notice_cfg.get("source_games", "游戏雷达"))
                    if notice:
                        # 单发送者：命中闸门则委托 InfoHub，本进程不再直接 publish
                        out["push"] = notifier.deliver_or_publish(
                            notice, self.notice_cfg, self.delivery_gate)
                    else:
                        out["push"] = {"skipped": "旧批次已推，本次无新增且无工具发布"
                                       if parsed.get("already_pushed") else "本次无新增且无工具发布"}
                return self._send(200, out)

            if path == "/expo/notify":
                t = self._target(client, url, q)
                if t["obj_type"] != "bitable":
                    return self._send(400, {"ok": False, "error": "该链接不是多维表格"})
                od = (q.get("open_days") or [None])[0]
                nd = (q.get("new_days") or [None])[0]
                mx = (q.get("max") or [None])[0]
                od = int(od) if od else 7
                nd = int(nd) if nd else 7
                mx = int(mx) if mx else 20
                parsed = parsers.parse_expo_push(client, t["token"], t.get("table_id"),
                                                 open_days=od, new_days=nd, max_items=mx)
                out = {"ok": True, "count": parsed["count"], "scanned": parsed["scanned"], "items": parsed["items"]}
                if (q.get("push") or ["0"])[0] in ("1", "true", "yes"):
                    notices = notifier.build_expo_item_notices(parsed, self.notice_cfg.get("source_expo", "展览雷达"))
                    # 单发送者：命中闸门则委托 InfoHub，本进程不再直接 publish
                    results = [notifier.deliver_or_publish(n, self.notice_cfg, self.delivery_gate)
                               for n in notices]
                    out["pushed"] = len(notices)
                    out["push_ok"] = sum(1 for r in results if r.get("ok"))
                    out["push_via"] = sorted(set(r.get("via", "?") for r in results))
                return self._send(200, out)

            return self._send(404, {"ok": False, "error": "未知路径", "paths": _PATHS})
        except KeyError as e:
            return self._send(400, {"ok": False, "error": str(e)})
        except Exception as e:  # noqa
            return self._send(500, {"ok": False, "error": "%s: %s" % (type(e).__name__, e)})

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        path = u.path.rstrip("/") or "/"
        if path == "/admin/replay-outbox":
            # 人工触发的 outbox 重投（HISC「重推积压」按钮）：把双通道失败的载荷
            # 经唯一出口重投一次；不自动重放，必须显式调用（notifier.replay_outbox）。
            if not self._authed(q):
                return self._send(401, {"ok": False, "error": "unauthorized"})
            try:
                res = notifier.replay_outbox(self.notice_cfg)
            except Exception as e:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
            return self._send(200 if res.get("ok") else 502, res)
        # 其余 POST（/comment、/write 等，P3）未启用
        return self._send(501, {"ok": False, "error": "POST 接口（评论/写入）尚未启用"})


def _brief(t):
    return {k: t.get(k) for k in ("obj_type", "token", "title", "table_id", "space_id") if t.get(k) is not None}


def make_server(host, port, auth, api_token=None, notice_cfg=None, delivery_gate=None):
    Handler.auth = auth
    Handler.api_token = api_token
    Handler.notice_cfg = notice_cfg or {}
    Handler.delivery_gate = delivery_gate or {"enabled": False}
    # 游戏快照落 run 目录（与 outbox/审计同处，持久且非 /tmp）：优先显式配置，
    # 否则从 notice.outbox 同目录推导，两者都没配则不做快照 diff（只是不列名，不影响推送）。
    ncfg = Handler.notice_cfg
    snap = ncfg.get("games_snapshot")
    if not snap and ncfg.get("outbox"):
        snap = os.path.join(os.path.dirname(ncfg["outbox"]), "games-catalog.json")
    Handler.games_snapshot = snap
    return ThreadingHTTPServer((host, port), Handler)
