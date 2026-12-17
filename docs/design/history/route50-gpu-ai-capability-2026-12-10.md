> ⚠️ **历史参考（已归档）**：本文只保留当时的规划、决策与实测记录，**不再作为 222 模型部署现状依据**。当前唯一真值见 [`../222模型层部署真值.md`](../222模型层部署真值.md)。

# route50（ZOTAC ZBOX / GTX 970M）AI 能力评估（2026-12-10）

- **目标机器**：route50 / 192.168.5.50（ZOTAC ZBOX，i5-5200U + GTX 970M 3GB + 16G）
- **评估人**：本地管理马
- **状态**：实测完成，**未在 50 上执行任何变更**；实测在 231（同架构弱一档的 GTX 965M 2GB）上进行
- **一句话结论**：970M 3GB 能跑 3B-4B 级小模型、全部 OCR/ASR/TTS/CLIP 任务，实测 2GB 的 965M 已能到 19-37 tok/s；唯一的硬限制是 PaddleOCR 的 GPU 版（要求 CC 6.0+）。

---

## 1. 硬件

| 项 | 值 |
|---|---|
| 主机 | ZOTAC ZBOX EN970（DMI product_name = ZBOX） |
| CPU | Intel Core **i5-5200U**，2C/4T，2.2-2.7GHz，L3 3MB，Broadwell |
| 内存 | 16G（15.6G 可用） |
| GPU | **NVIDIA GeForce GTX 970M**（GM204M，PCI 10de:13d8，ZOTAC 子系统） |
| 显存 | **3GB GDDR5**（按 ZBOX EN970 官方规格；待装驱动后用 nvidia-smi 复核） |
| GPU 算力 | 约 3.3 TFLOPS FP32，显存带宽约 120 GB/s，**Compute Capability 5.2** |
| 存储 | 500G SSD（840 PRO）+ 149G HDD + 8T USB |
| 当前系统 | iStoreOS 24.10.8（OpenWrt，**无 CUDA 环境**） |

> 说明：系统里没装 NVIDIA 驱动（`无 nvidia-smi`），显存取自机型规格；装 Linux 发行版 + 驱动后可用 `nvidia-smi --query-gpu=memory.total` 精确确认。

---

## 2. 实测方法

50 现在跑 iStoreOS，没有 CUDA 环境，无法直接测。因此在本机 231（**GTX 965M，2048 MiB，CC 5.2**，同 Maxwell 架构但显存更小、性能更低）上做代理实测：

- 结论对 970M 是**保守下限**：965M 能跑的速度/模型，970M（3GB、带宽更高）只会更好
- 测了三类：ollama（llama.cpp CUDA 路线）、ONNX Runtime（CLIP）、现有服务栈盘点

---

## 3. 实测结果

### 3.1 ollama 小模型（实测，231 / 965M 2GB）

环境：ollama serve active，自带 `/usr/local/lib/ollama/cuda_v12/`（libcublasLt 717M、libcublas 111M、cudart、libggml-cuda 511M）。

| 模型 | 权重 | 显存占用 | GPU/CPU 分布 | 生成速度 |
|---|---|---|---|---|
| **qwen3:1.7b**（Q4） | 1.4GB | 1012 MiB / 2048 | **44% GPU / 56% CPU** | **19.4 tok/s** |
| **qwen3:0.6b**（Q4） | 522MB | 1222 MiB / 2048 | **85% GPU / 15% CPU** | **37.3 tok/s** |

关键观察：
1. **Maxwell CC 5.2 的 GPU 推理可用**（llama.cpp CUDA 后端编译了 sm_52），不是"老卡完全没戏"
2. 2GB 显存装不下 1.7B 的完整装载（2.0GB 含 KV cache），所以只有 44% 层上 GPU；**970M 的 3GB 可全量装载 1.7B**
3. 速度瓶颈是显存容量而非算力——0.6B 在 85% GPU 时已达 37.3 tok/s

### 3.2 ONNX Runtime（CLIP vision_model）— 未完成，原因明确

模型：`/home/kali/t2/runspace/framestory/tmp/clip-test/vision_model_fp16.onnx`（165M，输入 pixel_values，输出 image_embeds 512 维）

- ORT 1.19.2 有 `CUDAExecutionProvider`，但加载失败：
  1. 缺 `libcublasLt.so.12` → 用 ollama 自带库解决
  2. 补上后仍缺 **`libcudnn.so.9`** → ORT 要求 CUDA 12 + cuDNN 9，系统未装
- 失败后 ORT 自动回落 CPU，所以 "CUDA" 组结果实为 CPU 成绩（mean 283.5ms vs CPU 287.8ms），不可作为 GPU 数据引用
- `pip install nvidia-cudnn-cu12` 尝试失败（600 秒超时，未下载完成）

**判断**：ORT 的 CUDA EP 支持 CC 5.0+，装齐 cuDNN 9 后 Maxwell 可用；这是 231 的环境缺库问题，不是架构不支持。

### 3.3 231 现有 AI 服务的真实后端（全部 CPU）

| 服务 | 路径 | 后端 | 实际跑在哪 |
|---|---|---|---|
| OCR | `/home/kali/t2/runspace/paddleocr-mcp`（FastMCP，:23104） | PaddleOCR | **CPU** |
| ASR | `voiceserver/xiaozhi-server` → FunASR SenseVoiceSmall | torch **2.2.2+cpu** | **CPU** |
| VAD | SileroVAD | onnxruntime CPU | CPU |
| TTS | EdgeTTS（云端）/ Piper `zh_CN-huayan-medium.onnx`（61M） | onnxruntime **1.23.2 CPU** | CPU / 云端 |
| 图形搜索 | `framestory/fsembed_server` → CLIP `vision_model_fp16.onnx` | onnxruntime 1.19.2（CUDA EP 加载失败） | **CPU** |

结论：这套栈现在完全靠 CPU 撑起，GPU 是闲置的（52 MiB / 2048）。

---

## 4. 能力矩阵（970M 3GB，基于实测外推）

| 任务 | 推荐模型 | 显存 | 预期速度 | 结论 |
|---|---|---|---|---|
| LLM 对话 | qwen3:1.7b Q4 / qwen3:4b Q4 | 1.5-2.8G | 30-45 / 15-25 tok/s | ✅ 可全量 GPU |
| LLM 对话 | 7B Q4（4.1G） | 超 3G | — | ❌ 塞不下；Q2 勉强但质量差 |
| OCR | RapidOCR（ONNX RT） | <0.5G | 0.2-0.4s/张 | ✅ |
| OCR | PaddleOCR（Paddle GPU） | — | — | ❌ **Paddle 3.x 要求 CC 6.0+** |
| ASR | FunASR SenseVoice / whisper.cpp small-medium | 0.5-2G | 实时率 2-5x | ✅ |
| TTS | Piper / Kokoro（ONNX） | <0.5G | 实时率 10-20x | ✅ |
| 图形搜索 | CLIP ViT-B/32（ONNX RT） | ~0.4G | 0.03-0.1s/张 | ✅ |
| 进阶 TTS | GPT-SoVITS / CosyVoice / F5-TTS | 2-4G+ | — | ❌ 显存不够或极勉强 |
| 大模型推理框架 | vLLM | — | — | ❌ 要求 CC 7.0+ |

---

## 5. Maxwell（CC 5.2）软件栈约束清单

| 框架 | 支持情况 | 说明 |
|---|---|---|
| llama.cpp / ollama（CUDA） | ✅ | 实测可用，编译含 sm_52 |
| ONNX Runtime GPU | ✅（需 CUDA 12 + **cuDNN 9**） | 本项目已验证缺 cudnn 是唯一障碍 |
| PyTorch 2.x（CUDA 11.8/12.x 官方 wheel） | ✅ | 老版本更稳；2.4+ 可能收缩架构列表，需实测 |
| PaddlePaddle GPU | ❌ | 要求 CC 6.0+ |
| CTranslate2 / faster-whisper | ⚠️ 要求 CC 5.3+ | 5.2 大概率报 "no kernel image is available" |
| vLLM / FlashAttention | ❌ | 要求 CC 7.0+ |
| TensorRT | ⚠️ | 有 EP 但 Maxwell 的 TRT 支持已停止，不建议 |

---

## 6. 落地方案（如果决定把 50 改成 AI 工具机）

50 当前是 iStoreOS（OpenWrt），**没有 CUDA 环境，必须先换系统**。

### 6.1 装系统

- 推荐 **Debian 12**（与 50 现有生态兼容，驱动好装）
- 需要：U 盘装系统 → 装 `nvidia-driver` 535 或 550（570 起 NVIDIA 已弃 Maxwell）

```bash
# Debian 12 上装驱动（Maxwell 最后支持分支 535/550）
sudo apt install -y nvidia-driver firmware-misc-nonfree
nvidia-smi --query-gpu=name,memory.total,compute_cap --format=csv
```

### 6.2 装运行环境

```bash
# 1) ollama（最省事，llama.cpp 路线已实测可用）
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen3:1.7b
ollama run qwen3:1.7b

# 2) ONNX Runtime GPU（OCR/TTS/CLIP 用）
python3 -m venv /opt/ai/venv && /opt/ai/venv/bin/pip install onnxruntime-gpu
# 注意：ORT 需要 CUDA 12 + cuDNN 9，装 nvidia-cudnn-cu12 或系统包，并把库加入 LD_LIBRARY_PATH

# 3) OCR（避开 Paddle-GPU）
/opt/ai/venv/bin/pip install rapidocr-onnxruntime

# 4) ASR
#   方案 A：whisper.cpp（CUDA，编译 sm_52）
#   方案 B：sherpa-onnx + SenseVoice（中文强）
# 5) TTS
#   piper（ONNX，CPU 都能实时）
```

### 6.3 建议的服务组合

| 用途 | 组件 |
|---|---|
| 本地小模型对话 | ollama + qwen3:1.7b（或 4B） |
| 文档/截图 OCR | RapidOCR（ONNX RT GPU） |
| 语音转文字 | sherpa-onnx + SenseVoice，或 whisper.cpp small |
| 文本朗读 | Piper（zh_CN-huayan-medium） |
| 以图搜图 | CLIP ONNX + FAISS/向量库（参照 231 的 fsembed_server） |

---

## 7. 与其它机器的对比

| 机器 | CPU | GPU | 定位 |
|---|---|---|---|
| **50（ZBOX）** | i5-5200U 2C4T | **GTX 970M 3GB** | 单核强 + 唯一有独显，适合小模型/OCR/转码 |
| 208（J4125） | J4125 4C4T | 无（UHD 600 核显） | 4 核 + 低功耗 + 4×2.5G，适合路由/NAS |
| 231（笔记本） | i7-4720HQ 4C8T | GTX 965M 2GB | 工作机，实测基准来源 |

结论：**想要本地跑 AI 小模型，50 是家里唯一合适的设备**（有独显）；208 适合做路由。

---

## 8. 未完成/待验证

1. 970M 的显存实数（装驱动后 `nvidia-smi` 复核；官方规格 3GB，待确认是 3GB 还是 6GB 版本）
2. ORT + cuDNN 9 在 CC 5.2 上的实际加速比（231 上补装 cudnn 后可测）
3. 1.7B 在 970M 全量 GPU 下的真实 tok/s（预计 30-45，需实测）
4. PaddleOCR 换 RapidOCR 后的识别质量对比（中文场景）

---

## 附录：原始实测数据（可复核）

### A.1 231 GPU
```
nvidia-smi --query-gpu=name,memory.total,compute_cap --format=csv,noheader
NVIDIA GeForce GTX 965M, 2048 MiB, 5.2
Driver Version: 580.196.07    CUDA Version: 13.0
```

### A.2 ollama 1.7b
```
curl http://127.0.0.1:11434/api/generate -d '{"model":"qwen3:1.7b","prompt":"用一句话介绍你自己","stream":false,"options":{"num_predict":128}}'
eval_count: 128  eval_ms: 6590.1  → 19.4 tok/s
ollama ps: qwen3:1.7b  2.0 GB  56%/44% CPU/GPU  context 4096
nvidia-smi: 1012 MiB / 2048 MiB
```

### A.3 ollama 0.6b
```
eval_count: 128  eval_ms: 3431.5  → 37.3 tok/s
ollama ps: qwen3:0.6b  1.2 GB  85%/15% CPU/GPU
nvidia-smi: 1222 MiB / 2048 MiB
```

### A.4 CLIP ORT 测试
```
模型: vision_model_fp16.onnx (165M)，输入 pixel_values，输出 image_embeds[512]
首次: Failed to load libonnxruntime_providers_cuda.so: libcublasLt.so.12: cannot open shared object file
加 LD_LIBRARY_PATH=/usr/local/lib/ollama/cuda_v12 后: libcudnn.so.9: cannot open shared object file
→ Failed to create CUDAExecutionProvider. Require cuDNN 9.* and CUDA 12.*
（CUDA 组实为 CPU 回落：mean 283.5ms，CPU 组 mean 287.8ms）
```

### A.5 231 服务与模型
```
paddleocr-mcp: /home/kali/t2/runspace/paddleocr-mcp/.venv/bin/python server.py --host
xiaozhi-server venv: torch 2.2.2+cpu, cuda_available False
piper venv: onnxruntime 1.23.2 ['AzureExecutionProvider','CPUExecutionProvider']
fsembed venv: onnxruntime 1.19.2 ['TensorrtExecutionProvider','CUDAExecutionProvider','CPUExecutionProvider']
模型: zh_CN-huayan-medium.onnx (61M) / SenseVoiceSmall/model.pt (894M) / vision_model_fp16.onnx (165M)
ollama: active, qwen3:1.7b (1.4GB), qwen3:0.6b (522MB)
ollama CUDA 库: /usr/local/lib/ollama/cuda_v12/ (libcublasLt 717M, libcublas 111M, libcudart, libggml-cuda 511M)
```
