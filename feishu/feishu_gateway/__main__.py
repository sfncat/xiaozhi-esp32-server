# -*- coding: utf-8 -*-
"""入口：python -m feishu_gateway --config <config.json>"""
import os
import re
import sys
import json
import argparse

# feishu/ 不是包（无 __init__.py），网关以 `python3 -m feishu_gateway` 从 feishu/ 下启动；
# common.py 在上一级目录，这里按绝对路径补进 sys.path 后导入。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import common  # noqa: E402

from .auth import FeishuAuth  # noqa: E402
from .server import make_server  # noqa: E402

_ENV_RE = re.compile(r"\$\{([A-Za-z0-9_]+)\}")


def load_env(path):
    """读 env 文件（收敛到 feishu/common.py）。"""
    return common.load_env(path)


def _expand(obj, env):
    if isinstance(obj, str):
        return _ENV_RE.sub(lambda m: env.get(m.group(1), ""), obj)
    if isinstance(obj, dict):
        return {k: _expand(v, env) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_expand(x, env) for x in obj]
    return obj


def main(argv=None):
    ap = argparse.ArgumentParser(description="Feishu Doc Gateway")
    ap.add_argument("--config", default="config.json")
    args = ap.parse_args(argv)

    cfg_path = os.path.abspath(args.config)
    cfgdir = os.path.dirname(cfg_path)
    env = load_env(os.path.join(cfgdir, ".env"))
    for k, v in env.items():
        os.environ.setdefault(k, v)

    cfg = _expand(json.load(open(cfg_path, encoding="utf-8")), env)

    srv = cfg.get("server", {})
    host = srv.get("host", "127.0.0.1")
    port = int(srv.get("port", 8787))
    api_token = None
    tok_env = srv.get("api_token_env")
    if tok_env:
        api_token = env.get(tok_env) or os.environ.get(tok_env) or None

    auth = FeishuAuth(cfg.get("apps", {}), cfg.get("default_app"))

    gate = cfg.get("delivery_gate") or {}
    httpd = make_server(host, port, auth, api_token, cfg.get("notice"), gate)
    print("Feishu Doc Gateway 监听 http://%s:%d  （apps=%s, default=%s%s%s）"
          % (host, port, list(cfg.get("apps", {})), cfg.get("default_app"),
             ", api_token=on" if api_token else ", api_token=off",
             ", delivery_gate=on(ids=%s)" % gate.get("notice_ids") if gate.get("enabled")
             else ", delivery_gate=off"), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("bye", flush=True)
        httpd.shutdown()


if __name__ == "__main__":
    sys.exit(main())
