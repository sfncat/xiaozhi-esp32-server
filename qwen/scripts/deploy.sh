#!/usr/bin/env bash
# 222 模型层 —— Qwen3-1.7B / Qwen3-0.6B 两个 llama-server 的落地脚本。
#
# 真值是本目录的 conf/ 与 systemd/，本脚本把它们推到目标机并重启 unit。
# 幂等：重复执行结果一致；改之前远端每个文件各留一份 .bak-<时间戳>。
#
# 用法：
#   ./deploy.sh            部署（同步 conf + unit → daemon-reload → restart → 验收）
#   ./deploy.sh --check    只读体检：连通性、文件齐不齐、unit 状态、/health（不写任何东西）
#   ./deploy.sh --verify   只跑验收（一条 chat completion，证明不是"进程活着就算通"）
#
# 环境变量（都可覆盖，地址不写死在代码里 —— 规范 C10）：
#   HIF_SSH    ssh 别名或 host，默认 linux222（走 ~/.ssh/config 的免密配置）
#   HIF_ROOT   远端模型根目录，默认 /home/kali/runspace/hif_models
set -euo pipefail

MODE="deploy"
case "${1:-}" in
  "")           MODE="deploy" ;;
  --check)      MODE="check" ;;
  --verify)     MODE="verify" ;;
  -h|--help)    sed -n '2,18p' "$0"; exit 0 ;;
  *)            echo "未知参数: $1（可用 --check / --verify / --help）" >&2; exit 2 ;;
esac

HIF_SSH="${HIF_SSH:-linux222}"
HIF_ROOT="${HIF_ROOT:-/home/kali/runspace/hif_models}"
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=8 "$HIF_SSH")
SCP=(scp -q -o BatchMode=yes -o ConnectTimeout=8)
HERE="$(cd "$(dirname "$0")" && pwd)"

# 端口从 conf 读，不在脚本里再抄一遍，避免两处漂移。
port_of() { grep -E "^$2=" "$HERE/../conf/$1" | cut -d= -f2; }
P17="$(port_of llm-17b.env HIF_LLM17B_PORT)"
P06="$(port_of llm-06b.env HIF_LLM06B_PORT)"

info() { printf '%s\n' "$*"; }
fail() { printf '✗ %s\n' "$*" >&2; exit 1; }

# ── 远端公共片段：前置文件检查 ───────────────────────────────────────────────
remote_prereq() {
  "${SSH[@]}" "HIF_ROOT='$HIF_ROOT' bash -s" <<'EOS'
set -u
miss=0
for p in "$HIF_ROOT/.bin/llama-b13171/llama-server" \
         "$HIF_ROOT/.bin/cudart-llama-b13171-bin-ubuntu-cuda-12.8-x64" \
         "$HIF_ROOT/llm-17b/models/qwen3-1.7b-q4_k_m.gguf" \
         "$HIF_ROOT/llm-06b/models/qwen3-0.6b-q4_k_m.gguf"; do
  [ -e "$p" ] || { echo "MISSING $p"; miss=1; }
done
[ "$miss" = 0 ] || exit 3
echo "PREREQ_OK"
EOS
}

# ── --check：只读 ────────────────────────────────────────────────────────────
if [ "$MODE" = "check" ]; then
  info "== 目标 $HIF_SSH:$HIF_ROOT =="
  "${SSH[@]}" true 2>/dev/null || fail "ssh 连不上 $HIF_SSH"
  remote_prereq || fail "前置文件缺失（见上面 MISSING 行：llama.cpp 二进制或 gguf 不在位）"
  info "  前置文件：齐"
  "${SSH[@]}" "systemctl is-enabled hif-llm-17b hif-llm-06b; echo '---'; systemctl is-active hif-llm-17b hif-llm-06b; echo '---'; for p in $P17 $P06; do printf '%s ' \$p; curl -s -m 5 http://127.0.0.1:\$p/health || echo UNREACHABLE; echo; done" \
    || fail "状态查询失败"
  info "（--check 未做任何修改）"
  exit 0
fi

# ── 部署：备份 → 推文件 → reload → restart ──────────────────────────────────
if [ "$MODE" = "deploy" ]; then
  info "== 目标 $HIF_SSH:$HIF_ROOT =="
  remote_prereq || fail "前置文件缺失，不部署（先按 README §二 装 llama.cpp 与 gguf）"

  TS="$(date +%Y%m%d-%H%M%S)"
  info "-- 备份远端现有 conf / unit（后缀 .bak-$TS）"
  "${SSH[@]}" "HIF_ROOT='$HIF_ROOT' TS='$TS' bash -s" <<'EOS'
set -u
for d in llm-17b llm-06b; do
  f="$HIF_ROOT/$d/conf/server.env"
  [ -f "$f" ] && cp -a "$f" "$f.bak-$TS" || true
  mkdir -p "$HIF_ROOT/$d/logs"
done
for u in hif-llm-17b hif-llm-06b; do
  f="/etc/systemd/system/$u.service"
  [ -f "$f" ] && sudo cp -a "$f" "/etc/systemd/system/$u.service.bak-$TS" || true
done
echo BACKUP_OK
EOS

  info "-- 推送 conf"
  "${SCP[@]}" "$HERE/../conf/llm-17b.env" "$HIF_SSH:$HIF_ROOT/llm-17b/conf/server.env"
  "${SCP[@]}" "$HERE/../conf/llm-06b.env" "$HIF_SSH:$HIF_ROOT/llm-06b/conf/server.env"

  info "-- 推送 unit"
  "${SCP[@]}" "$HERE/../systemd/hif-llm-17b.service" "$HIF_SSH:/tmp/hif-llm-17b.service"
  "${SCP[@]}" "$HERE/../systemd/hif-llm-06b.service" "$HIF_SSH:/tmp/hif-llm-06b.service"

  info "-- 安装 unit → daemon-reload → enable → restart"
  "${SSH[@]}" bash -s <<'EOS'
set -eu
sudo install -m 0644 /tmp/hif-llm-17b.service /etc/systemd/system/hif-llm-17b.service
sudo install -m 0644 /tmp/hif-llm-06b.service /etc/systemd/system/hif-llm-06b.service
rm -f /tmp/hif-llm-1*.service
sudo systemctl daemon-reload
sudo systemctl enable hif-llm-17b hif-llm-06b >/dev/null 2>&1 || true
sudo systemctl restart hif-llm-17b hif-llm-06b
echo RESTART_OK
EOS
fi

# ── 验收：两个端口各发一条真实请求，断言 content 非空 ───────────────────────
info "-- 验收（不是只看 /health：要真出字）"
"${SSH[@]}" "P17='$P17' P06='$P06' bash -s" <<'EOS'
set -u
rc=0
for pair in "17b:$P17" "06b:$P06"; do
  name="${pair%%:*}"; port="${pair##*:}"
  for i in $(seq 1 40); do
    curl -sf -m 3 "http://127.0.0.1:$port/health" >/dev/null 2>&1 && break
    sleep 1
  done
  body=$(curl -s -m 90 "http://127.0.0.1:$port/v1/chat/completions" \
    -H 'Content-Type: application/json' \
    -d '{"messages":[{"role":"user","content":"只回答两个字：正常"}],"max_tokens":16}')
  verdict=$(printf '%s' "$body" | python3 -c '
import sys, json
try:
    d = json.load(sys.stdin)
    m = d["choices"][0]["message"]
    c = (m.get("content") or "").strip()
    if not c:
        print("EMPTY content（reasoning 没关？看 conf 里的 LLAMA_ARG_REASONING）")
    elif m.get("reasoning_content"):
        print("HAS reasoning_content（content 也可能非空，但下游会读到思考）")
    else:
        print("OK content=%r tokens=%s" % (c[:20], d.get("usage", {}).get("completion_tokens")))
except Exception as e:
    print("PARSE_FAIL %r" % (e,))
')
  printf '  %-4s :%s  %s\n' "$name" "$port" "$verdict"
  case "$verdict" in OK*) ;; *) rc=1 ;; esac
done
exit $rc
EOS
VERIFY_RC=$?

# ── 审计（改变生产状态的动作必须留痕，落持久路径；失败也记）───────────────
# 只有 deploy 写：--verify 相当于一次 probe，按「只读不写审计」的规矩跳过。
RESULT=$([ "$VERIFY_RC" = 0 ] && echo ok || echo FAIL)
if [ "$MODE" = "deploy" ]; then
  "${SSH[@]}" "HIF_ROOT='$HIF_ROOT' bash -s" <<EOS
set -u
mkdir -p "\$HIF_ROOT/logs"
printf '%s | src=%s@%s | mode=$MODE | host=$HIF_SSH | ports=$P17,$P06 | result=$RESULT | verify_rc=$VERIFY_RC\n' \\
  "\$(date -Iseconds)" "\$(whoami)" "\$(hostname)" >> "\$HIF_ROOT/logs/deploy-audit.log"
EOS
fi

if [ "$VERIFY_RC" = 0 ]; then
  if [ "$MODE" = "deploy" ]; then
    info "✓ 部署完成，验收通过（审计：$HIF_ROOT/logs/deploy-audit.log）"
  else
    info "✓ 验收通过（--verify 未做任何写操作）"
  fi
else
  if [ "$MODE" = "deploy" ]; then
    fail "文件已推、unit 已重启，但验收失败 —— 看 $HIF_ROOT/logs/server.log，回滚见 README §六"
  else
    fail "验收失败 —— 服务当前不健康，看 $HIF_ROOT/logs/server.log"
  fi
fi
