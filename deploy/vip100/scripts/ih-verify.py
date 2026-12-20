#!/usr/bin/env python3
"""InfoHub 上线 / 漂移后的只读验证（不改任何状态；只打印结论，不打印令牌）。

用法（生产机上；要读受管 env 得是 root）：
    sudo bash -c 'set -a; . /etc/his-info-hub.env; set +a; python3 deploy/vip100/scripts/ih-verify.py'
    注意必须 `set -a`：只 `. 文件` 不会导出变量，脚本会拿不到令牌、全部 401。

环境变量（都可缺省）：
    IH_BASE          本机基址，默认 http://127.0.0.1:10098
    IH_PUBLIC_HOST   对外域名（走反代验证门铃不被缓冲），默认 ih.669915.xyz；设为空串跳过
    IH_WAKE_DPORT    上游变更订阅的对端端口（看 IH 进程有没有挂着长连接），默认 10091
    IH_UNIT          systemd unit，默认 his-info-hub
    SSE_SECONDS      门铃观察窗口（秒），默认 40——要跨过一个 30s 心跳
    EXPECT_SOURCES   期望的源数，默认 7

脚本不在生产机的 runspace 里（那里只有发布出来的服务目录）：从仓库拷到临时目录再跑，跑完删掉——
    scp deploy/vip100/scripts/ih-verify.py <vip>:/tmp/ih-verify/ && ssh <vip> \
      "sudo bash -c 'set -a; . /etc/his-info-hub.env; set +a; python3 /tmp/ih-verify/ih-verify.py'; rm -rf /tmp/ih-verify"

退出码：全部通过 0，否则 1。覆盖面对应 deploy/vip100/README.md §11.4「验证」。
"""
import http.client
import json
import os
import socket
import ssl
import subprocess
import sys
import time

BASE = os.environ.get("IH_BASE", "http://127.0.0.1:10098")
PUBLIC_HOST = os.environ.get("IH_PUBLIC_HOST", "ih.669915.xyz")
WAKE_DPORT = os.environ.get("IH_WAKE_DPORT", "10091")
UNIT = os.environ.get("IH_UNIT", "his-info-hub")
SSE_SECONDS = int(os.environ.get("SSE_SECONDS", "40"))
EXPECT_SOURCES = int(os.environ.get("EXPECT_SOURCES", "7"))

HB = os.environ.get("HIS_INFO_HB_TOKEN", "")
VOICE = os.environ.get("HIS_INFO_VOICE_TOKEN", "")
CONSOLE = os.environ.get("HIS_INFO_CONSOLE_TOKEN", "")
if not (HB and VOICE and CONSOLE):
    sys.exit("缺少消费方令牌（HIS_INFO_HB_TOKEN / HIS_INFO_VOICE_TOKEN / HIS_INFO_CONSOLE_TOKEN）："
             "env 没加载？")

fails = []


def ok(cond, label, detail=""):
    print(("PASS " if cond else "FAIL ") + label + (" ｜ " + str(detail)[:220] if detail else ""))
    if not cond:
        fails.append(label)


def _connect(base, timeout):
    """base 形如 http://127.0.0.1:10098 或 https://host（只支持这两种写法）。"""
    scheme, _, rest = base.partition("://")
    host, _, port = rest.partition(":")
    if scheme == "https":
        return http.client.HTTPSConnection(host or rest, 443, timeout=timeout,
                                           context=ssl.create_default_context())
    return http.client.HTTPConnection(host, int(port or 80), timeout=timeout)


def get(path, token, base=BASE, timeout=8):
    c = _connect(base, timeout)
    try:
        c.request("GET", path, headers={"Authorization": "Bearer " + token})
        r = c.getresponse()
        body = r.read().decode("utf-8")
        hdrs = {k.lower(): v for k, v in r.getheaders()}
    finally:
        c.close()
    try:
        return r.status, json.loads(body), hdrs
    except ValueError:
        return r.status, body, hdrs


def stream(path, token, base, seconds):
    """读 SSE 到窗口结束：返回 (status, headers, [(event, 到达秒, data)])。窗口靠下一行或超时收口。"""
    c = _connect(base, seconds)
    t0 = time.time()
    try:
        c.request("GET", path, headers={"Authorization": "Bearer " + token,
                                        "Accept": "text/event-stream"})
        r = c.getresponse()
        hdrs = {k.lower(): v for k, v in r.getheaders()}
        events, ev, data = [], None, []
        try:
            while time.time() - t0 < seconds + 60:
                raw = r.fp.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line.startswith(":"):
                    events.append(("ping", round(time.time() - t0, 1), {}))
                    continue
                if line.startswith("event:"):
                    ev = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())
                elif not line and ev:
                    try:
                        d = json.loads("".join(data) if data else "{}")
                    except ValueError:
                        d = {}
                    events.append((ev, round(time.time() - t0, 1), d))
                    ev, data = None, []
                if time.time() - t0 >= seconds:
                    break
        except (socket.timeout, TimeoutError, OSError):
            pass
        return r.status, hdrs, events
    finally:
        c.close()


def counts(frames):
    return {k: [f[0] for f in frames].count(k) for k in sorted({f[0] for f in frames})}


# ── 1. 健康与源 ─────────────────────────────────────────────────────
st, h, _ = get("/health", "")
ok(st == 200 and h.get("ok") is True and h.get("mode") == "production", "health ok / production",
   (h.get("version"), h.get("mode")))
def ver(value):
    out = []
    for part in str(value or "").split("."):
        if part.isdigit():
            out.append(int(part))
        else:
            break
    return tuple(out)


ok(ver(h.get("version")) >= (1, 2), "health version ≥ 1.2.0", h.get("version"))

st, srcs, _ = get("/api/info/sources", CONSOLE)
lst = srcs.get("sources") if isinstance(srcs, dict) else srcs
if isinstance(lst, dict):
    lst = [{"id": k, **v} for k, v in lst.items()]
by = {s.get("id") or s.get("source"): s for s in (lst or [])}
ok(len(by) == EXPECT_SOURCES, "sources = %d" % EXPECT_SOURCES, sorted(by))
for sid, s in by.items():
    # freshness ∈ ok / stale（上次失败，沿用旧快照）/ error / never_synced
    ok(s.get("enabled", True) and s.get("freshness") == "ok", "source %s ok" % sid,
       {k: s.get(k) for k in ("freshness", "last_error", "age_s", "counts") if k in s})

# ── 2. 预设内容 ─────────────────────────────────────────────────────
st, w, _ = get("/api/info/preset/home_weather", HB)
items = w.get("items", []) if isinstance(w, dict) else []
ok(st == 200 and len(items) == 1, "home_weather = 1 条",
   (st, len(items), w.get("total") if isinstance(w, dict) else w))
if items:
    it, a = items[0], items[0].get("attributes", {})
    ok(it["kind"] == "weather" and it["source"] == "weather_view", "home_weather kind/source",
       (it["kind"], it["source"]))
    ok(isinstance(a.get("today"), dict) and isinstance(a.get("tomorrow"), dict), "weather today/tomorrow 透传",
       json.dumps(a, ensure_ascii=False)[:200])
    print("     summary:", it["summary"])

st, air, _ = get("/api/info/preset/home_air", HB)
air_items = air.get("items", []) if isinstance(air, dict) else []
link = air_items[0].get("attributes", {}).get("linkage") if air_items else None
ok(air_items and isinstance(link, dict), "home_air linkage 透传", sorted(link) if isinstance(link, dict) else link)
ok(isinstance(link, dict) and {"ventilation", "reasons", "outdoor_weather", "temp_suitable"} <= set(link),
   "linkage 含 ventilation/reasons/outdoor_weather/temp_suitable")

st, ds, _ = get("/api/info/preset/discount_shows", HB)
d_items = ds.get("items", []) if isinstance(ds, dict) else []
ok(st == 200 and d_items and all(i["source"] == "shows_motianlun" for i in d_items),
   "discount_shows 全部来自 shows_motianlun", (len(d_items), ds.get("total") if isinstance(ds, dict) else ds))

st, rs, _ = get("/api/info/preset/recent_shows", HB)
r_items = rs.get("items", []) if isinstance(rs, dict) else []
ok(r_items and all(i["source"] == "culture_feishu" for i in r_items), "recent_shows 只含 culture_feishu",
   (len(r_items), rs.get("total") if isinstance(rs, dict) else rs))

st, ps, _ = get("/api/info/preset/pending_schedule", HB)
ok(st == 200 and isinstance(ps.get("latest_seq"), int), "pending_schedule + latest_seq",
   (len(ps.get("items", [])), ps.get("latest_seq")))
latest = ps.get("latest_seq", 0)
# 已登记消费方（HomeBrief 要求单 §1 第 4 项）点名的另外两个预设：在、且来源归属不变
for name, source in (("upcoming_exhibitions", "expo_feishu"), ("recent_games", "games_feishu")):
    st, ex, _ = get("/api/info/preset/" + name, HB)
    ex_items = ex.get("items", []) if isinstance(ex, dict) else []
    ok(st == 200 and ex_items and all(i["source"] == source for i in ex_items),
       "%s 全部来自 %s" % (name, source), len(ex_items))

for label, path in (("voice home_weather", "/api/info/voice/answer?preset=home_weather"),
                    ("voice kind=天气（别名）", "/api/info/voice/answer?kind=%E5%A4%A9%E6%B0%94")):
    st, va, _ = get(path, VOICE)
    ok(st == 200 and isinstance(va, dict) and va.get("ok") and va.get("answer"),
       label, (va.get("answer") if isinstance(va, dict) else va))

# ── 3. 变更门铃 ─────────────────────────────────────────────────────
for base, tag in ((BASE, "本机"), ("https://" + PUBLIC_HOST if PUBLIC_HOST else None, "对外域名")):
    if base is None:
        continue
    st, hdrs, frames = stream("/api/info/events?since=%d&source=schedule_view" % latest, HB, base, SSE_SECONDS)
    ready = [f for f in frames if f[0] == "ready"]
    ok(st == 200 and (hdrs.get("content-type") or "").startswith("text/event-stream"),
       "%s｜门铃 200 + SSE 头" % tag, (hdrs.get("content-type"), hdrs.get("server")))
    ok(ready and ready[0][1] < 3 and ready[0][2].get("cursor") == latest,
       "%s｜ready 即到、cursor=latest" % tag, ready[:1])
    pings = [f[1] for f in frames if f[0] == "ping"]
    steady = bool(pings) and 28 <= pings[0] <= 34 and all(28 <= b - a <= 34 for a, b in zip(pings, pings[1:]))
    ok(steady, "%s｜30s 心跳即到（反代不缓冲）" % tag, pings)
    kinds = counts(frames)
    ok(set(kinds) <= {"ready", "ping", "change"}, "%s｜过滤连接帧型合法" % tag, kinds)
    if tag == "本机":
        ok(hdrs.get("x-accel-buffering") == "no",
           "本机｜响应头带 X-Accel-Buffering: no（给 nginx 看的内部控制头）")

st, _, frames2 = stream("/api/info/events?since=%d" % latest, HB, BASE, SSE_SECONDS)
chg = [f for f in frames2 if f[0] == "change"]
kinds2 = counts(frames2)
ok("ready" in kinds2 and set(kinds2) <= {"ready", "ping", "change"}, "本机｜不过滤：帧型合法", kinds2)
ok(all(set(f[2]) == {"seq", "source", "kind", "op", "observed_at"} for f in chg),
   "本机｜change 帧只带 seq/source/kind/op/observed_at", [(f[1], f[2].get("source")) for f in chg][:4])

for path, status, code in (("/api/info/events?source=nope", 400, "BAD_SOURCE"),
                           ("/api/info/events?kind=nope", 400, "BAD_KIND"),
                           ("/api/info/events?since=abc", 400, "BAD_SINCE")):
    st, e, _ = get(path, HB)
    got = e.get("error", {}).get("code") if isinstance(e, dict) else None
    ok(st == status and got == code, "events %s → %d %s" % (path.split("?", 1)[1], status, code), (st, got))
st, _, _ = get("/api/info/events", "")
ok(st == 401, "events 无令牌 → 401", st)

# ── 4. 订阅连接、日志、邻居 ────────────────────────────────────────
def sh(*args):
    return subprocess.run(list(args), capture_output=True, text=True).stdout


pid = sh("systemctl", "show", UNIT, "-p", "MainPID", "--value").strip()
ss = sh("ss", "-tnp", "state", "established", "( dport = :%s )" % WAKE_DPORT)
ok(pid != "0" and ("pid=%s," % pid) in ss, "wake：IH(pid %s) → :%s 有 ESTABLISHED 连接" % (pid, WAKE_DPORT),
   [l.split()[3] for l in ss.splitlines()[1:]])

j = sh("journalctl", "-u", UNIT, "--since", "-60min", "--no-pager")
def classify(line):
    """→ 'error' / 'ok'（出过失败、但该源现已恢复）/ None（无关行）。"""
    if "sync failed " in line:
        sid = line.split("sync failed ", 1)[1].split(":", 1)[0].strip()
        return "ok" if (by.get(sid) or {}).get("freshness") == "ok" else "error"
    if "wake schedule_view:" in line:
        return "ok" if "recovered" in line else "error"     # 上游重启后的 recovered 是恢复行
    if any(k in line for k in ("Traceback", "events stream error", "scheduler error", "purge failed")):
        return "error"
    return None


bad = [l for l in j.splitlines() if classify(l) == "error"]
blips = [l for l in j.splitlines() if classify(l) == "ok"]
ok(not bad, "journal 近 60 分钟无未恢复的错误", (bad or blips)[:3])

units = ["his-info-hub", "his-console", "his-feishu-gateway", "his-schedule-view",
         "his-airmonitor-view", "his-dailystack-subscriber"]
act = {u: sh("systemctl", "is-active", u).strip() for u in units}
ok(all(v == "active" for v in act.values()), "HIS 全族 unit active", act)

print("\nRESULT:", "ALL PASS" if not fails else "FAILED: %s" % fails)
sys.exit(1 if fails else 0)
