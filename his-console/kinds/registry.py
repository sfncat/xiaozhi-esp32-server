"""kind 注册表。

加一类新数据源 = 在本目录加一个模块、用 @register 标一个 Kind 子类。
加一个新业务（已有数据源类型）= 只改 config.json，不碰这里。
"""

from .base import Kind

KINDS = {}


def register(cls):
    if not issubclass(cls, Kind) or not cls.name:
        raise ValueError("kind 必须继承 Kind 且声明 name")
    if cls.name in KINDS:
        raise ValueError("kind 重名: " + cls.name)
    KINDS[cls.name] = cls()
    return cls


def get(name):
    return KINDS.get(str(name or ""))


def describe():
    """给 /api/schema 用：前端据此知道有哪些 kind、每个 kind 能做什么。"""
    return [
        {
            "name": kind.name,
            "label": kind.label,
            "summary": kind.summary,
            "params": sorted(kind.params),
            "actions": [
                {
                    "id": action_id,
                    "label": meta.get("label", action_id),
                    "readonly": bool(meta.get("readonly", True)),
                    "confirm": bool(meta.get("confirm", False)),
                    "note": meta.get("note", ""),
                }
                for action_id, meta in kind.actions.items()
            ],
        }
        for kind in sorted(KINDS.values(), key=lambda x: x.name)
    ]


def load_all():
    """导入所有内置 kind 模块（导入即注册）。"""
    from . import access, audit, command, config_file, files, info_hub, notice, probe, stream, subscription, systemd  # noqa: F401
    return KINDS
