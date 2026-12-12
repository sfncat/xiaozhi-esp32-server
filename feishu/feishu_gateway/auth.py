# -*- coding: utf-8 -*-
"""令牌缓存 + 飞书 OpenAPI 客户端（标准库）。"""
import json
import time
import urllib.request
import urllib.error


def open_base(domain):
    d = (domain or "feishu").lower()
    return "https://open.larksuite.com" if "lark" in d else "https://open.feishu.cn"


class FeishuAuth:
    """多 app 的 tenant_access_token 缓存（过期前 120s 自动刷新）。"""

    def __init__(self, apps, default_app):
        # apps: {name: {"domain","app_id","app_secret"}}
        self.apps = apps or {}
        self.default_app = default_app or next(iter(self.apps), None)
        self._cache = {}  # name -> (token, expires_at)

    def base(self, name=None):
        return open_base((self.apps.get(name or self.default_app) or {}).get("domain"))

    def token(self, name=None):
        name = name or self.default_app
        app = self.apps.get(name)
        if not app:
            raise KeyError("未配置 app: %s（可选：%s）" % (name, list(self.apps)))
        tok, exp = self._cache.get(name, (None, 0))
        if tok and time.time() < exp - 120:
            return tok
        body = json.dumps({"app_id": app.get("app_id"), "app_secret": app.get("app_secret")}).encode()
        req = urllib.request.Request(
            open_base(app.get("domain")) + "/open-apis/auth/v3/tenant_access_token/internal",
            data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            resp = json.loads(r.read())
        if resp.get("code") != 0 or not resp.get("tenant_access_token"):
            raise RuntimeError("tenant_access_token 获取失败(%s): %s" % (name, resp))
        self._cache[name] = (resp["tenant_access_token"],
                             time.time() + int(resp.get("expire", 7200)))
        return resp["tenant_access_token"]

    def client(self, name=None):
        name = name or self.default_app
        return ApiClient(self.base(name), self.token(name))


class ApiClient:
    """绑定某 app 的 base+token 的极简 OpenAPI 客户端。返回解析后的 JSON dict。"""

    def __init__(self, base, token):
        self.base = base.rstrip("/")
        self.token = token

    def _req(self, method, path, body=None, timeout=30):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": "Bearer " + self.token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                return json.loads(e.read())
            except Exception:
                return {"code": -1, "msg": "HTTP %s" % e.code}

    def get(self, path, **q):
        if q:
            from urllib.parse import urlencode
            path = path + ("&" if "?" in path else "?") + urlencode(q)
        return self._req("GET", path)

    def post(self, path, body):
        return self._req("POST", path, body)


def ok(resp):
    return isinstance(resp, dict) and resp.get("code") == 0
