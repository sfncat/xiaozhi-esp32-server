# RapidOCR (route50 / 222) 运行环境
# 目录：/home/kali/runspace/hif_models/rapidocr
# CUDA 运行库来自 venv 内的 nvidia-* wheel（不依赖系统 CUDA toolkit）
export HIF_RAPIDOCR_DIR=/home/kali/runspace/hif_models/rapidocr
export LD_LIBRARY_PATH="$(ls -d $HIF_RAPIDOCR_DIR/.venv/lib/python3.12/site-packages/nvidia/*/lib 2>/dev/null | tr '\n' ':')${LD_LIBRARY_PATH:-}"
