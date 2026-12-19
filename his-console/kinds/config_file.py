"""受管配置文件：查看版本 / 发布候选 / 回滚（C2 / 方案 §4.5）。

契约（方案 §4.5）：
- 查看：组件声明的可见字段 + 生效版本（内容哈希）+ 最近变更；
- 发布：基于当前版本生成候选 → 展示差异 → 归属组件校验 → 二次确认 →
  保存旧版本 → 发布 → 核验实际生效 → 失败恢复旧版本并再次核验；
- 回滚也是受控写动作；
- **唯一配置真值仍由归属组件维护**：本 kind 只对组件的配置文件做受控读写，
  不另存可独立生效的配置。

校验命令 `check_command` 里的 `{path}` 会替换成配置路径；命令失败即视为
「生效失败」，自动恢复旧版本（不自动重试）。
"""

import hashlib
import json
import os
import time

import adapters

from .base import Kind
from .registry import register


def _merge(base, override):
    """递归合并：候选只覆盖显式给出的字段，未给的保留。"""
    if not isinstance(base, dict) or not isinstance(override, dict):
        return override
    out = dict(base)
    for key, value in override.items():
        out[key] = _merge(out.get(key), value) if key in out else value
    return out


@register
class ConfigManagement(Kind):
    name = "config_management"
    label = "受管配置"
    summary = "查看版本/差异、发布候选（备份→写→校验→失败恢复）、回滚（C2）"
    params = {"path": "str"}
    actions = {
        "status": {"label": "当前版本", "readonly": True, "note": "版本哈希 + 字段摘要"},
        "publish": {"label": "发布候选", "readonly": False, "confirm": True, "params": True,
                     "note": "备份→写入候选→校验；失败自动恢复；需要 params（候选字段）"},
        "rollback": {"label": "回滚上一版", "readonly": False, "confirm": True,
                      "note": "恢复最近一次备份并校验"},
    }

    # ------------------------------------------------------------ 内部
    def _load(self, path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def _version(self, data):
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:12]

    def _backup_dir(self, spec, path):
        return spec.get("backup_dir") or os.path.join(
            os.path.dirname(os.path.abspath(path)), "hisc-config-backups")

    def _backups(self, spec, path):
        folder = self._backup_dir(spec, path)
        name = os.path.basename(path)
        try:
            items = [f for f in os.listdir(folder) if f.startswith(name + ".")
                     and f.endswith(".bak")]
        except OSError:
            return []
        items.sort(reverse=True)
        keep = int(spec.get("backup_keep", 10))
        return [os.path.join(folder, f) for f in items[:keep]]

    def _save_backup(self, spec, path, data):
        folder = self._backup_dir(spec, path)
        os.makedirs(folder, exist_ok=True)
        target = os.path.join(folder, "%s.%s.bak" % (os.path.basename(path),
                                                    self._version(data)))
        if not os.path.exists(target):
            adapters.write_json_atomic(target, data)
        return target

    def _run_check(self, spec, path, ctx):
        cmd = spec.get("check_command")
        if not cmd:
            return True, "（未配置校验命令，跳过自动校验）"
        argv = [str(x).replace("{path}", path) for x in cmd]
        proc = adapters.run_command(argv, timeout=int(spec.get("check_timeout", 30)),
                                    cfg=ctx["cfg"])
        text = ((proc.get("stdout") or "") + (proc.get("stderr") or "")).strip()[:300]
        return bool(proc.get("ok")), text

    def _restart(self, spec, ctx):
        """经受限执行端重启组件（仅当 spec.restart_unit 配了）。"""
        unit = spec.get("restart_unit")
        if not unit:
            return True, ""
        helper = str(spec.get("helper") or "/usr/local/bin/his-view-ctl")
        proc = adapters.run_command(
            ["sudo", "-n", helper, "restart", str(unit)],
            timeout=int(spec.get("restart_timeout", 60)), cfg=ctx["cfg"])
        text = ((proc.get("stdout") or "") + (proc.get("stderr") or "")).strip()[:200]
        return bool(proc.get("ok")), text

    def _healthy(self, spec, ctx):
        url = spec.get("health_url")
        if not url:
            return True, ""
        deadline = time.time() + float(spec.get("health_timeout", 30))
        while time.time() < deadline:
            if adapters.http_get(url, timeout=3, cfg=ctx["cfg"], expect=200).get("ok"):
                return True, ""
            time.sleep(1.0)
        return False, "健康检查未通过"

    def _project(self, spec, data):
        fields = spec.get("fields") or []
        if not fields:
            return {"keys": sorted(data.keys()) if isinstance(data, dict) else []}
        out = {}
        for f in fields:
            key = f.get("key") if isinstance(f, dict) else None
            if key:
                out[key] = adapters.path_get(data, key, None)
        return out

    # ------------------------------------------------------------ 视图
    def build(self, res, ctx):
        missing = self.missing(res, self.params)
        if missing:
            return self.make(res, state="error", detail=missing)
        return self.status(res, ctx)

    def status(self, res, ctx):
        spec = res.get("spec") or {}
        path = spec["path"]
        if not os.path.isfile(path):
            return self.make(res, state="warn", detail="配置文件不存在：" + path)
        try:
            data = self._load(path)
        except (OSError, ValueError) as exc:
            return self.make(res, state="bad", detail="解析失败：" + adapters.redact(exc, ctx["cfg"]))
        backups = self._backups(spec, path)
        metrics = [
            self.metric("版本", self._version(data)),
            self.metric("字段", json.dumps(self._project(spec, data), ensure_ascii=False)[:120]),
            self.metric("备份数", len(backups), "ok" if backups else "muted"),
        ]
        return self.make(res, state="ok", detail="配置读取成功",
                         metrics=metrics, data={"version": self._version(data)})

    # ------------------------------------------------------------ 动作
    def action(self, res, action_id, ctx):
        spec = res.get("spec") or {}
        path = str(spec.get("path") or "")
        params = ctx.get("params") or {}
        if action_id == "status":
            return self.status(res, ctx)
        if action_id == "publish":
            return self._publish(res, ctx, spec, path, params)
        if action_id == "rollback":
            return self._rollback(res, ctx, spec, path)
        return {"ok": False, "error": "不支持的动作"}

    def _publish(self, res, ctx, spec, path, candidate):
        if not isinstance(candidate, dict) or not candidate:
            return {"ok": False, "error": "缺少候选参数（params 必须是对象）"}
        if not os.path.isfile(path):
            return {"ok": False, "error": "配置文件不存在：" + path}
        try:
            current = self._load(path)
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": "当前配置解析失败：" + adapters.redact(exc, ctx["cfg"])}
        merged = _merge(current, candidate)
        old_version = self._version(current)
        new_version = self._version(merged)
        if old_version == new_version:
            return {"ok": True, "notice": "候选与当前一致，未产生变更",
                    "version": new_version, "changed": False}
        backup = self._save_backup(spec, path, current)
        try:
            adapters.write_json_atomic(path, merged)
        except OSError as exc:
            return {"ok": False, "error": "写入失败：" + adapters.redact(exc, ctx["cfg"])}
        ok, detail = self._run_check(spec, path, ctx)
        # 生效：配了 restart_unit 就重启组件并等健康恢复（成功以健康为准）。
        if ok and spec.get("restart_unit"):
            rok, rdetail = self._restart(spec, ctx)
            if not rok:
                ok, detail = False, "重启失败：" + rdetail
            else:
                hok, hdetail = self._healthy(spec, ctx)
                if not hok:
                    ok, detail = False, "健康未恢复：" + hdetail
        if not ok:
            # 生效失败 → 自动恢复旧版本并再次核验（不自动重试发布）。
            try:
                adapters.write_json_atomic(path, current)
                recovered = True
            except OSError:
                recovered = False
            if recovered and spec.get("restart_unit"):
                self._restart(spec, ctx)      # 恢复旧版本后重启
                self._healthy(spec, ctx)      # 再次核验
            return {"ok": False, "unknown": not recovered,
                    "error": "生效失败，已恢复旧版本" if recovered else "生效失败且恢复失败",
                    "check": detail, "version": old_version, "restored": recovered}
        if not spec.get("restart_unit"):
            # 写了也校验了，但没有自动生效路径 → 标「未生效/待重启」，不谎报成功。
            return {"ok": True, "unknown": True, "applied": False,
                    "notice": "已写入并通过校验；未配置 restart_unit，需重启组件后生效",
                    "version": new_version, "previous": old_version,
                    "backup": backup, "changed": True, "check": detail}
        return {"ok": True, "notice": "已发布、校验通过并已重启生效",
                "version": new_version, "previous": old_version,
                "backup": backup, "changed": True, "check": detail, "applied": True}

    def _rollback(self, res, ctx, spec, path):
        backups = self._backups(spec, path)
        if not backups:
            return {"ok": False, "error": "没有可回滚的备份"}
        latest = backups[0]
        try:
            data = self._load(latest)
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": "备份解析失败：" + adapters.redact(exc, ctx["cfg"])}
        try:
            adapters.write_json_atomic(path, data)
        except OSError as exc:
            return {"ok": False, "error": "回滚写入失败：" + adapters.redact(exc, ctx["cfg"])}
        ok, detail = self._run_check(spec, path, ctx)
        if ok and spec.get("restart_unit"):
            rok, rdetail = self._restart(spec, ctx)
            if not rok:
                ok, detail = False, "重启失败：" + rdetail
            else:
                hok, hdetail = self._healthy(spec, ctx)
                if not hok:
                    ok, detail = False, "健康未恢复：" + hdetail
        return {"ok": bool(ok), "unknown": not ok, "notice": "已回滚到 " + latest,
                "version": self._version(data), "check": detail}
