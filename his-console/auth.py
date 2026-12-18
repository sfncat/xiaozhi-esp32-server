"""his-console 登录与会话签名（只用标准库）。

凭据只从环境变量读取：
  HIS_CONSOLE_PASSWORD_HASH  pbkdf2_sha256$<iterations>$<salt_hex>$<hash_hex>
  HIS_CONSOLE_SESSION_SECRET 会话 cookie 的 HMAC 密钥

生成方法：python3 console_server.py --hash-password
"""

import base64
import hashlib
import hmac
import json
import secrets
import time

SESSION_COOKIE = "his_console_session"
PASSWORD_ENV = "HIS_CONSOLE_PASSWORD_HASH"
SECRET_ENV = "HIS_CONSOLE_SESSION_SECRET"


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def hash_password(password: str, iterations: int = 200000, salt: bytes = None) -> str:
    salt = salt or secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "pbkdf2_sha256${}${}${}".format(iterations, salt.hex(), derived.hex())


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_hex, hash_hex = encoded.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        derived = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(derived.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


def sign_session(secret: str, user: str, hours: int, iat: int = None) -> str:
    now = int(time.time())
    payload = {"u": user, "iat": now if iat is None else int(iat),
               "exp": now + int(hours) * 3600}
    body = _b64e(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    signature = _b64e(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    return body + "." + signature


def verify_session(secret: str, value: str, not_before: int = None):
    """校验会话；`not_before` 给出「撤销时刻」，iat 早于它的旧会话一律拒绝。"""
    if not value or "." not in value:
        return None
    body, signature = value.rsplit(".", 1)
    expected = _b64e(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        payload = json.loads(_b64d(body).decode("utf-8"))
        if int(payload.get("exp", 0)) <= int(time.time()):
            return None
        # 缺 iat 的旧令牌视为「早于任何撤销点」，撤销后立即失效。
        issued = int(payload.get("iat", 0))
        if not_before is not None and issued < int(not_before):
            return None
        user = payload.get("u")
        return user if isinstance(user, str) and user else None
    except (ValueError, TypeError, KeyError):
        return None
