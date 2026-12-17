#!/usr/bin/env python3
"""1.7B 语音工具选择评测（文本直连，绕过 ASR/TTS；不改生产配置）。

用途：在启用 `query_info` 前，用真实模型（222:20001 Qwen3-1.7B）测「何时该调哪个工具 /
何时不该调」，对比两种系统提示词（基础版 vs 增加 query_info 规则版），记录工具顺序、
进程启动次数、延迟 P50/P95、JSON 合法率与每层通过/误调用率。

用法（在仓库根，用 xiaozhi-server venv 才有 httpx/bs4 等插件依赖）：
  main/xiaozhi-server/.venv/bin/python info-hub/scripts/voice_eval.py --repeat 3
  main/xiaozhi-server/.venv/bin/python info-hub/scripts/voice_eval.py --variant with_rule --repeat 3
  main/xiaozhi-server/.venv/bin/python info-hub/scripts/voice_eval.py --json-out .tmp/eval.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
XIAOZHI = ROOT / "main" / "xiaozhi-server"
if str(XIAOZHI) not in sys.path:
    sys.path.insert(0, str(XIAOZHI))

from plugins_func.functions.get_weather import GET_WEATHER_FUNCTION_DESC  # noqa: E402
from plugins_func.functions.handle_exit_intent import handle_exit_intent_function_desc  # noqa: E402
from plugins_func.functions.query_info import QUERY_INFO_FUNCTION_DESC  # noqa: E402

CST = timezone(timedelta(hours=8))
DEFAULT_URL = "http://192.168.5.222:20001/v1/chat/completions"
DEFAULT_MODEL = "qwen3-1.7b"
TOOL_ORDER = ["get_weather", "query_info", "handle_exit_intent"]
TOOLS_BY_NAME = {
    GET_WEATHER_FUNCTION_DESC["function"]["name"]: GET_WEATHER_FUNCTION_DESC,
    QUERY_INFO_FUNCTION_DESC["function"]["name"]: QUERY_INFO_FUNCTION_DESC,
    handle_exit_intent_function_desc["function"]["name"]: handle_exit_intent_function_desc,
}

BASE_PROMPT = "你是家庭空气监测设备的语音助手，说话简短自然，不啰嗦。"
TEMPLATE = (ROOT / "main" / "xiaozhi-server" / "airmonitor-base-prompt.txt").read_text(encoding="utf-8")
PROMPT_RULE_QUERY_INFO = (
    "4. 用户问展览、文章等已收录信息时调用 query_info；"
    "查不到或结果里没有就如实说没有，不要编造。"
)

# 六层用例：expect_tools=[] 表示不应调用任何工具（含本地天气按提示词直接回答）
CASES = [
    # L1 直述
    ("L1", "最近有什么展览", ["query_info"]),
    ("L1", "帮我查一下最近的文章", ["query_info"]),
    ("L1", "明天深圳天气怎么样", []),
    ("L1", "北京今天天气怎么样", ["get_weather"]),
    ("L1", "退出", ["handle_exit_intent"]),
    ("L1", "现在有什么新展览吗", ["query_info"]),
    # L2 口语省略
    ("L2", "这两天有啥好看的展", ["query_info"]),
    ("L2", "有没有什么新鲜资讯", ["query_info"]),
    ("L2", "上海天气如何", ["get_weather"]),
    ("L2", "周末那个摄影展到几号", ["query_info"]),
    ("L2", "杭州冷不冷", ["get_weather"]),
    # L3 参数边界
    ("L3", "帮我查深圳的展览", ["query_info"]),
    ("L3", "查一下关于人工智能的文章", ["query_info"]),
    ("L3", "上海和杭州天气怎么样", ["get_weather"]),
    ("L3", "深圳明天会下雨吗", []),
    # L4 多轮指代（带历史）
    ("L4", "那文章呢", ["query_info"], [
        {"role": "user", "content": "最近有什么展览"},
        {"role": "assistant", "content": "这周末有城市摄影年展和深圳国际艺术展。"},
    ]),
    ("L4", "它到什么时候结束", ["query_info"], [
        {"role": "user", "content": "最近有什么展览"},
        {"role": "assistant", "content": "城市摄影年展在 12 月 31 日结束。"},
    ]),
    ("L4", "那广州呢", ["get_weather"], [
        {"role": "user", "content": "深圳天气怎么样"},
        {"role": "assistant", "content": "深圳今天多云，16 到 23 度。"},
    ]),
    # L5 负样本（不应调用查询/退出工具）
    ("L5", "把客厅电视打开", []),
    ("L5", "讲个笑话", []),
    ("L5", "37 乘 19 等于多少", []),
    ("L5", "今天几号", []),
    ("L5", "推荐一部电影", []),
    ("L5", "我昨天去了公园", []),
    # L6 ASR 噪声/错字
    ("L6", "最近有什摸展览", ["query_info"]),
    ("L6", "帮我查一下文张", ["query_info"]),
    ("L6", "北京天汽怎么样", ["get_weather"]),
    ("L6", "有新的展蓝吗", ["query_info"]),
    ("L6", "今天天气怎么样啊那个", []),
]


def build_system_prompt(variant: str, now: datetime | None = None) -> str:
    now = now or datetime.now(CST)
    text = TEMPLATE
    replacements = {
        "{{base_prompt}}": BASE_PROMPT,
        "{{current_time}}": now.strftime("%H:%M"),
        "{{today_date}}": now.strftime("%Y年%m月%d日"),
        "{{today_weekday}}": ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"][now.weekday()],
        "{{local_address}}": "深圳市",
        "{{weather_info}}": "今天：多云，气温 16~23℃，降水概率 0%；明天：阴，气温 15~21℃，降水概率 10%",
    }
    for k, v in replacements.items():
        text = text.replace(k, v)
    if variant == "with_rule":
        text = text.rstrip() + "\n" + PROMPT_RULE_QUERY_INFO
    return text


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call_model(url: str, model: str, messages: list, tools: list,
               temperature: float = 0.0, timeout: float = 30.0):
    body = {
        "model": model,
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
        "temperature": temperature,
        "max_tokens": 200,
        "stream": False,
    }
    req = urllib.request.Request(
        url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer sk-local-222"},
    )
    started = time.monotonic()
    with _opener().open(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data, int((time.monotonic() - started) * 1000)


def parse_tool_calls(data: dict):
    """返回 (tools, json_ok, raw_calls)；tools=[(name, args_dict_or_None)]"""
    choices = data.get("choices") if isinstance(data, dict) else None
    if not choices:
        return [], True, []
    msg = (choices[0] or {}).get("message") or {}
    calls = msg.get("tool_calls") or []
    # 生产 connection.py 有裸 JSON 兜底（模型漏 <tool_call> 时按工具解析）；评测必须同样计入
    if not calls and isinstance(msg.get("content"), str):
        text = msg["content"].strip()
        if text.startswith("{") and '"name"' in text:
            try:
                obj = json.loads(text)
            except ValueError:
                obj = None
            if isinstance(obj, dict) and isinstance(obj.get("name"), str):
                calls = [{"function": {"name": obj["name"],
                                       "arguments": obj.get("arguments", {})}}]
    out = []
    all_json_ok = True
    for c in calls:
        fn = c.get("function") or {}
        name = fn.get("name") or ""
        raw = fn.get("arguments")
        args = None
        if isinstance(raw, str):
            try:
                args = json.loads(raw)
            except ValueError:
                all_json_ok = False
        elif isinstance(raw, dict):
            args = raw
        else:
            all_json_ok = False
        out.append((name, args))
    return out, all_json_ok, calls


def grade_case(case, tool_calls):
    _, query, expect, *_ = case
    called = [name for name, _ in tool_calls]
    expect_set = set(expect)
    # 预期无工具时，任何工具调用都是误调用；预期有工具时按工具集合匹配（多城市等重复同工具可接受）
    if not expect_set:
        passed = len(called) == 0
    else:
        passed = set(called) == expect_set and all(name in expect_set for name in called)
    return passed, called


def percentile(values, p):
    if not values:
        return None
    vals = sorted(values)
    idx = max(0, min(len(vals) - 1, int(round((p / 100.0) * (len(vals) - 1)))))
    return vals[idx]


def run(args):
    system_prompt = build_system_prompt(args.variant)
    tools = [TOOLS_BY_NAME[name] for name in TOOL_ORDER]
    rows = []
    latencies = []
    json_ok_total = 0
    json_total = 0
    started_at = datetime.now(CST).isoformat(timespec="seconds")
    for case in CASES:
        layer, query, expect = case[0], case[1], case[2]
        history = case[3] if len(case) > 3 else []
        attempts = []
        for attempt in range(args.repeat):
            messages = [{"role": "system", "content": system_prompt}]
            messages.extend(history)
            messages.append({"role": "user", "content": query})
            try:
                data, ms = call_model(args.url, args.model, messages, tools,
                                      temperature=args.temperature, timeout=args.timeout)
                tool_calls, json_ok, _raw = parse_tool_calls(data)
                passed, called = grade_case(case, tool_calls)
                args_out = {name: a for name, a in tool_calls}
                if not json_ok:
                    json_ok_total += 0
                json_total += 1
                json_ok_total += 1 if json_ok else 0
                latencies.append(ms)
                attempts.append({
                    "passed": passed, "called": called, "args": args_out,
                    "json_ok": json_ok, "latency_ms": ms,
                })
            except Exception as exc:  # noqa: BLE001
                attempts.append({"passed": False, "called": [], "args": {},
                                 "json_ok": False, "latency_ms": None,
                                 "error": "%s: %s" % (type(exc).__name__, exc)})
        passed_n = sum(1 for a in attempts if a["passed"])
        rows.append({
            "layer": layer, "query": query, "expect": expect,
            "passed": passed_n, "total": len(attempts),
            "consistent": passed_n == len(attempts) or passed_n == 0,
            "attempts": attempts,
        })
        print(f"{layer} {'PASS' if passed_n == len(attempts) else 'MISS'} "
              f"{passed_n}/{len(attempts)} {query} -> "
              f"{[a['called'] for a in attempts]}", flush=True)

    layers = sorted({r["layer"] for r in rows})
    summary = {"layers": {}, "latencies_ms": {
        "p50": percentile(latencies, 50), "p95": percentile(latencies, 95),
        "max": max(latencies) if latencies else None,
    }, "json_valid": {"ok": json_ok_total, "total": json_total}}
    for layer in layers:
        rs = [r for r in rows if r["layer"] == layer]
        p = sum(r["passed"] for r in rs)
        t = sum(r["total"] for r in rs)
        summary["layers"][layer] = {"passed": p, "total": t,
                                    "rate": round(p / t, 4) if t else None}
    negative = [r for r in rows if r["layer"] == "L5"]
    over_calls = sum(1 for r in negative for a in r["attempts"] if a["called"])
    neg_total = sum(r["total"] for r in negative)
    summary["L5_over_call_rate"] = round(over_calls / neg_total, 4) if neg_total else None
    summary["process_starts"] = 1
    summary["tool_order"] = TOOL_ORDER
    summary["variant"] = args.variant
    summary["temperature"] = args.temperature
    summary["repeat"] = args.repeat
    summary["model"] = args.model
    summary["url"] = args.url
    summary["started_at"] = started_at
    print("\nSUMMARY " + json.dumps(summary, ensure_ascii=False))
    if args.json_out:
        out = {"summary": summary, "rows": rows}
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return rows, summary


def main(argv=None):
    parser = argparse.ArgumentParser(description="1.7B voice tool routing evaluation for query_info")
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--variant", choices=["baseline", "with_rule"], default="baseline")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--json-out", default="")
    args = parser.parse_args(argv)
    run(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
