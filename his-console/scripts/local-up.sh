#!/usr/bin/env bash
# his-console 本地运行：首次引导口令 / 会话密钥 / 运行配置，之后一条命令起管理台。
#
#   bash his-console/scripts/local-up.sh
#
# 可选环境变量：
#   HIS_CONSOLE_PORT       覆盖监听端口（默认取 config.json 的 console.port）
#   HIS_CONSOLE_BIND       覆盖绑定地址（默认 127.0.0.1；LAN 访问改这里）
#   HIS_CONSOLE_PYTHON     指定解释器（默认优先主仓 .venv，回退系统 python3）
#   HIS_CONSOLE_ENV_FILE   凭据文件路径（默认 ~/.config/his-console/env，600）
#   HIS_CONSOLE_CONFIG     运行配置路径（默认 his-console/run/config.json）
#   HIS_CONSOLE_PASSWORD   非交互引导口令（仅首次生成 hash 用，之后可删）
#
# 只在本地引导时读口令；不写仓库、不进 shell history（read -s）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$(cd "$ROOT/.." && pwd)"
ENV_FILE="${HIS_CONSOLE_ENV_FILE:-$HOME/.config/his-console/env}"
CONFIG="${HIS_CONSOLE_CONFIG:-$ROOT/run/config.json}"
RUN_DIR="$(dirname "$CONFIG")"

if [ -n "${HIS_CONSOLE_PYTHON:-}" ]; then
  PY="$HIS_CONSOLE_PYTHON"
elif [ -x "$REPO/main/xiaozhi-server/.venv/bin/python" ]; then
  PY="$REPO/main/xiaozhi-server/.venv/bin/python"
else
  PY="$(command -v python3)"
fi
[ -n "$PY" ] && [ -x "$PY" ] || { echo "找不到可用的 python 解释器" >&2; exit 2; }

hash_stdin() {
  # 用 -c 传程序，stdin 留给口令；heredoc 会把 stdin 当源码，导致读到空串。
  "$PY" -c 'import sys; sys.path.insert(0, sys.argv[1]); import auth; print(auth.hash_password(sys.stdin.readline().rstrip("\n")))' "$ROOT"
}

mkdir -p "$RUN_DIR"

# 1) 凭据：口令 hash + 会话密钥（只落 600 文件，仓库里没有）
if [ ! -f "$ENV_FILE" ]; then
  mkdir -p "$(dirname "$ENV_FILE")"
  chmod 700 "$(dirname "$ENV_FILE")" 2>/dev/null || true
  if [ -n "${HIS_CONSOLE_PASSWORD:-}" ]; then
    HASH="$(printf '%s\n' "$HIS_CONSOLE_PASSWORD" | hash_stdin)"
  else
    printf '设置管理口令（不回显）: '
    IFS= read -rs PW
    printf '\n再输一次: '
    IFS= read -rs PW2
    printf '\n'
    if [ -z "$PW" ] || [ "$PW" != "$PW2" ]; then
      echo '口令为空或两次不一致' >&2
      exit 2
    fi
    HASH="$(printf '%s\n' "$PW" | hash_stdin)"
    unset PW PW2
  fi
  SECRET="$("$PY" -c 'import secrets; print(secrets.token_urlsafe(48))')"
  umask 077
  {
    printf '# his-console 本地凭据（600）。删掉本文件即可重设口令。\n'
    printf '# 值必须加单引号：pbkdf2 hash 里含 $，shell source 时会被当变量展开。\n'
    printf "HIS_CONSOLE_PASSWORD_HASH='%s'\n" "$HASH"
    printf "HIS_CONSOLE_SESSION_SECRET='%s'\n" "$SECRET"
  } >"$ENV_FILE"
  chmod 600 "$ENV_FILE"
  echo "已生成凭据：$ENV_FILE"
else
  echo "复用凭据：$ENV_FILE"
fi

# 2) 运行配置：样例复制成实例（实例不入库）
if [ ! -f "$CONFIG" ]; then
  cp "$ROOT/config.example.json" "$CONFIG"
  echo "已生成运行配置：$CONFIG"
fi

# 3) 先体检再起服务（配置有问题会逐条列出并返回 1）
"$PY" "$ROOT/console_server.py" --check-config --config "$CONFIG"

# 4) 起服务（前台，Ctrl-C 停止）
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a
if [ -n "${HIS_CONSOLE_EXTRA_ENV:-}" ] && [ -f "$HIS_CONSOLE_EXTRA_ENV" ]; then
  # shellcheck disable=SC1090
  set -a; . "$HIS_CONSOLE_EXTRA_ENV"; set +a
  echo "已追加 env：$HIS_CONSOLE_EXTRA_ENV"
fi

ARGS=(--config "$CONFIG")
[ -n "${HIS_CONSOLE_PORT:-}" ] && ARGS+=(--port "$HIS_CONSOLE_PORT")
[ -n "${HIS_CONSOLE_BIND:-}" ] && ARGS+=(--bind "$HIS_CONSOLE_BIND")

PORT="$("$PY" - "$CONFIG" <<'PY'
import json, sys
print(int(json.load(open(sys.argv[1])).get("console", {}).get("port", 10067)))
PY
)"
echo "→ http://127.0.0.1:${HIS_CONSOLE_PORT:-$PORT}/"
exec "$PY" "$ROOT/console_server.py" "${ARGS[@]}"
