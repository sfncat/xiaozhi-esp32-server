"""his-console 适配器 kind 集合。导入即注册。"""

from . import registry  # noqa: F401
from .base import Kind
from .registry import KINDS, describe, get, load_all, register

load_all()

__all__ = ["Kind", "KINDS", "describe", "get", "load_all", "register"]
