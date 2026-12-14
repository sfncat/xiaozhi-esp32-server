# -*- coding: utf-8 -*-
"""HIS 侧共享基建：env 加载、飞书 tenant token、HTTP POST、审计与 outbox。

**为什么有这一个文件（2026-12-14 整改）**：改动前 `load_env()` 在本仓重复 5 份
（`expo_notify.py` / `nx2android_games.py` / `culture_push.py` /
`feishu_drive_upload.py` / `feishu_gateway.__main__`），tenant token 逻辑又重复 3 份，
只有 `feishu_gateway/auth.py` 是带提前 120s 刷新的成熟实现。本文件把公共部分收敛到一处，
**纯标准库、零第三方依赖**（本仓硬约束：不新增依赖）。

本文件同时是 **`feishu/` 与 `motianlun/` 唯一的共享底座**（跨源比价口径也在这），
两个子项目都只依赖本文件，不再互相 import（避免子项目之间的双向依赖）。

**纪律**：
- 凭据只从环境变量 / 600 受管文件读，**不得写进 config.json 或本文件**。
- 审计与 outbox 落**持久路径**，**禁止 `/tmp`**（AGENTS.md 硬约束）。
- 审计格式照 `dailystack-bridge/subscriber.py:116-123`：`ts/actor/action/detail/result`。
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

# ── env 加载 ──────────────────────────────────────────────────────

def load_env(path):
    """读 `KEY=VALUE` 风格的 env 文件；不存在返回空 dict。"""
    d = {}
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    d[k.strip()] = v.strip().strip('"').strip("'")
    return d


def load_env_into_environ(path):
    """加载 env 文件到 os.environ（不覆盖已有值）。返回读到的 dict。"""
    env = load_env(path)
    for k, v in env.items():
        os.environ.setdefault(k, v)
    return env


# ── 飞书 tenant token ─────────────────────────────────────────────

def feishu_base(domain=None):
    """飞书开放平台 base；domain 含 lark → 国际站。"""
    d = (domain or "feishu").lower()
    return "https://open.larksuite.com" if "lark" in d else "https://open.feishu.cn"


def tenant_token(app_id, app_secret, domain=None, timeout=15):
    """取 tenant_access_token。**不缓存**——调用方若需频繁取用请走 FeishuAuth。"""
    body = json.dumps({"app_id": app_id, "app_secret": app_secret}).encode("utf-8")
    req = urllib.request.Request(
        feishu_base(domain) + "/open-apis/auth/v3/tenant_access_token/internal",
        data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        resp = json.loads(r.read())
    if resp.get("code") != 0 or not resp.get("tenant_access_token"):
        raise RuntimeError("tenant_access_token 获取失败: %s" % resp)
    return resp["tenant_access_token"]


# ── HTTP POST ─────────────────────────────────────────────────────

def http_post_json(url, payload, headers=None, timeout=20):
    """POST JSON；成功返回 (True, 解析后的 dict 或 None)，失败返回 (False, 错误文本)。

    **载荷必须 UTF-8**——Windows 对接方用 GBK 发会被 HB 拒（400），本函数天然规避。
    """
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hdrs = {"Content-Type": "application/json; charset=utf-8"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, method="POST", headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            try:
                return True, json.loads(raw)
            except Exception:                      # noqa: BLE001 —— 2xx 但非 JSON 也算成功
                return True, None
    except urllib.error.HTTPError as e:
        try:
            detail = e.read()[:200].decode("utf-8", errors="replace")
        except Exception:                          # noqa: BLE001
            detail = ""
        return False, "HTTP %d %s" % (e.code, detail)
    except Exception as e:                         # noqa: BLE001 —— 网络/超时/证书
        return False, "%s: %s" % (type(e).__name__, e)


# ── 审计 / outbox ─────────────────────────────────────────────────

def _append_jsonl(path, obj):
    """追加一行 JSON 到文件（持久路径；先确保目录存在）。"""
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def audit(path, actor, action, detail, ok=True, reason=None):
    """写一行审计：时间 / 来源经手 / 动作与参数 / 结果。失败也记。

    格式照 `dailystack-bridge/subscriber.py:116-123`（ts/actor/action/detail/result）。
    """
    rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "actor": actor,
        "action": action,
        "detail": detail,
        "result": "ok" if ok else "fail",
    }
    if reason:
        rec["reason"] = reason
    try:
        _append_jsonl(path, rec)
    except Exception:                              # noqa: BLE001 —— 审计写失败不能拖垮主流程
        pass
    return rec


def outbox_append(path, notice_id, payload, error):
    """推送彻底失败时把载荷落 outbox（供人工 --replay-outbox 重放）。"""
    rec = {"ts": int(time.time()), "id": notice_id, "payload": payload, "error": error}
    _append_jsonl(path, rec)
    return rec


def outbox_read(path):
    """读 outbox 全部行（只读）。文件不存在返回空 list。"""
    out = []
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:                      # noqa: BLE001 —— 坏行跳过，不阻塞
                continue
    return out


# ── 跨源比价口径（2026-12-14 拍板：谁便宜谁做主）────────────────────
#
# 演出速报（飞书）与摩天轮折扣都推深圳演出，实测 3 条完全同名。裁决规则：
#   1. 两边都有**可比最低票价** → 价低者做主，价高者不推。
#   2. 一方**无价**（待查 / 免费 / 未报）→ **不参与裁决**，两边都保留。
#   3. 仅归一化后**不完全同名** → 两边都推（不做模糊匹配，宁可重复也不误杀）。
#
# 本节是**唯一实现**，两个子项目都从这里取，避免口径漂移。

SOURCE_FEISHU = "feishu-culture"
SOURCE_MOTIANLUN = "motianlun"

# 只去掉书名号、直角引号、空白、间隔号与中英文标点。
# **不做**同义词 / 模糊匹配 —— 宁可重复也不误杀（实测该口径 3/3 命中、零误伤）。
_PUNCT = re.compile(r"[《》“”\"'·：:，,。！!？?（）()\[\]【】、；;\-—\s]+")


def normalize_name(name):
    """演出名归一化，用于跨源精确匹配。"""
    if not name:
        return ""
    return _PUNCT.sub("", name).strip().lower()


def parse_price(text):
    """从票价文本解析最低票价（元）。解析不出来返回 None。

    实测飞书速报票价字段形态：`¥50 起` / `¥180 起` / `¥100 起（最低档 < ¥200）`
    / `待查（深交出品）` / `🆓 免费` / 空。

    **`🆓 免费` 解析成 0**（免费确实是最便宜），但 `0` 在裁决里视为
    「不可比」——免费展与收费演出不是同一场次的票价，不参与比价。
    """
    if not text:
        return None
    s = str(text).strip()
    if "免费" in s:
        return 0
    m = re.search(r"¥\s*(\d+(?:\.\d+)?)", s)
    if m:
        try:
            return int(float(m.group(1)))
        except ValueError:
            return None
    return None


def comparable_price(price):
    """把票价归一为「可比的最低票价」。

    返回 `None` = **无价 / 不可比**（不参与裁决）：
    - `None`（待查、未报）
    - `0`（免费展 —— 免费与收费演出不是同一场次，比价无意义）
    """
    if price is None:
        return None
    try:
        p = int(price)
    except (TypeError, ValueError):
        return None
    return p if p > 0 else None


def should_yield(mine, theirs):
    """比价裁决：本方（`mine`）是否应让位给对方（`theirs`）。

    - 任一方无价 / 不可比 → **不让位**（两边都保留，规则 2）。
    - 对方严格更便宜 → **让位**（对方做主，本方不推）。
    - 本方更便宜或等价 → **不让位**（本方做主）。

    `mine` / `theirs` 可以是 `None`。
    """
    a, b = comparable_price(mine), comparable_price(theirs)
    if a is None or b is None:
        return False
    return b < a


class PriceTable:
    """演出名 → 各源最低票价。持久化到 JSON，供两个 cron 源共享。

    **为什么需要它**：飞书速报与摩天轮折扣是两个独立 cron 进程，内存互查不到；
    靠共享文件才能做到「谁便宜谁做主」且与执行顺序无关。

    **结构（2026-12-14 修正）**：同一个演出名可能**两个源都报过价**，
    所以必须**按源分槽**存，不能一个 key 存一条 —— 否则后写的源会把先写的
    源的价覆盖掉，裁决必然失效。

    ```json
    {"shows": {"卡农经典名曲音乐会": {
        "feishu-culture": {"price": 180, "updated_at": 1736900000},
        "motianlun":      {"price": 166, "updated_at": 1736900100}}}}
    ```

    **TTL**：条目按 `updated_at` 判新鲜度，超期视为过期、不参与裁决
    （默认 14 天）；过期条目在保存时会被清掉。
    """

    TTL_DAYS = 14

    def __init__(self, path, ttl_days=None):
        self.path = path
        self.ttl = (self.TTL_DAYS if ttl_days is None else ttl_days) * 86400
        self.data = {}
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    raw = json.load(f)
                self.data = raw.get("shows", {})
            except Exception:                      # noqa: BLE001 —— 坏文件按空处理
                self.data = {}
        self._migrate_legacy()

    def _migrate_legacy(self):
        """迁移旧版「一名一槽」结构 → 「一名多槽（按源分槽）」。

        旧结构（2026-12-14 修正前）：`{name: {"price":..,"source":..,"updated_at":..}}`
        新结构：`{name: {source: {"price":..,"updated_at":..}}}`

        不迁移的话，同名演出的两个源会互相覆盖 → 裁决失效。
        """
        for name in list(self.data.keys()):
            rec = self.data[name]
            if not isinstance(rec, dict):
                del self.data[name]
                continue
            # 旧结构特征：直接带 price/source 键
            if "price" in rec and "source" in rec and "updated_at" in rec:
                source = rec.get("source") or "unknown"
                self.data[name] = {source: {
                    "price": rec.get("price"),
                    "show_id": rec.get("show_id"),
                    "updated_at": rec.get("updated_at", 0),
                }}

    def _fresh(self, rec):
        if not isinstance(rec, dict):
            return False
        try:
            return (time.time() - float(rec.get("updated_at", 0))) <= self.ttl
        except (TypeError, ValueError):
            return False

    def get(self, norm_name, source=None):
        """取某源（或任一源）的最低票价。

        - `source` 给出：取该源的价；该源无记录或已过期 → `None`。
        - `source` 为 `None`：取**任一未过期**源的价（用于「对方报过价没有」判断）。
        """
        rec = self.data.get(norm_name) or {}
        if not isinstance(rec, dict):
            return None
        if source is not None:
            sub = rec.get(source)
            if not self._fresh(sub):
                return None
            return sub.get("price")
        for sub in rec.values():
            if self._fresh(sub):
                return sub.get("price")
        return None

    def get_all(self, norm_name):
        """取该演出名所有未过期源的价：`{source: price}`。"""
        rec = self.data.get(norm_name) or {}
        if not isinstance(rec, dict):
            return {}
        return {s: v.get("price") for s, v in rec.items() if self._fresh(v)}

    def put(self, norm_name, price, source, show_id=None):
        """记录一条演出价（price 为 `None` 表示「无价」，不参与裁决）。

        **按源分槽**：不会覆盖同名的另一源的记录。
        """
        if not norm_name:
            return
        rec = self.data.get(norm_name)
        if not isinstance(rec, dict):
            rec = {}
            self.data[norm_name] = rec
        rec[source] = {
            "price": price,
            "show_id": show_id,
            "updated_at": int(time.time()),
        }

    def prune(self):
        """清掉过期条目（保存时自动调用）。"""
        now = time.time()
        for name in list(self.data.keys()):
            rec = self.data[name]
            if not isinstance(rec, dict):
                del self.data[name]
                continue
            for source in list(rec.keys()):
                sub = rec[source]
                if not isinstance(sub, dict) or \
                        now - float(sub.get("updated_at", 0)) > self.ttl:
                    del rec[source]
            if not rec:
                del self.data[name]

    def save(self):
        self.prune()
        d = os.path.dirname(self.path)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"shows": self.data}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)
