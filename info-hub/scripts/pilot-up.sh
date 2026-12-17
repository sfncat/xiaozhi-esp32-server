#!/usr/bin/env bash
# HIS InfoHub 旁路试点本地启动：生成本地令牌 → 同步受控样例 → 起只读服务。
# 不接生产、不真实推送；run/ 不入库。
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CFG="$DIR/config.example.json"
RUN="$DIR/run"
ENV_FILE="$RUN/pilot.env"

mkdir -p "$RUN"
chmod 700 "$RUN"

if [ ! -f "$ENV_FILE" ]; then
  umask 077
  python3 - "$ENV_FILE" <<'PY'
import secrets, sys
path = sys.argv[1]
lines = [
    "HIS_INFO_HB_TOKEN=" + secrets.token_urlsafe(24),
    "HIS_INFO_VOICE_TOKEN=" + secrets.token_urlsafe(24),
    "HIS_INFO_CONSOLE_TOKEN=" + secrets.token_urlsafe(24),
]
with open(path, "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
PY
  chmod 600 "$ENV_FILE"
fi

set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a
export PYTHONPATH="$DIR${PYTHONPATH:+:$PYTHONPATH}"

echo "[info-hub] local tokens: $ENV_FILE"
echo "[info-hub] console(admin) token: $HIS_INFO_CONSOLE_TOKEN"
echo "[info-hub] hb token:            $HIS_INFO_HB_TOKEN"
echo "[info-hub] voice token:         $HIS_INFO_VOICE_TOKEN"
echo "[info-hub] open http://127.0.0.1:10098/ and paste a token (pilot readonly; no production push)"
exec python3 "$DIR/server.py" --config "$CFG" --sync-on-start --serve
