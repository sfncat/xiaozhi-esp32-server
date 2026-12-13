#!/usr/bin/env bash
# 起 RapidOCR REST+MCP 服务（部署目录：/home/kali/runspace/hif_models/rapidocr）
# 用法：./run_server.sh [--profile tiny-cpu] [--port 10201]
#   档位也可用环境变量：RAPIDOCR_SERVER_PROFILE=small-gpu
set -euo pipefail
cd "$(dirname "$0")"
# CUDA 运行库在 venv 内的 nvidia-* wheel 里，必须先设 LD_LIBRARY_PATH
[ -f rapidocr_env.sh ] && . ./rapidocr_env.sh
exec .venv/bin/python server.py "$@"
