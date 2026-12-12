# route50 部署形态规划（AI 推理机）

> 状态：**规划稿，未实施**。50 当前为 iStoreOS、**已下电备用**（2026-12-11 起网关由 208 接棒），等路由器切换观察期结束才重装。
> 依据：`route50-gpu-ai-capability-2026-12-10.md`（硬件与实测能力，本文全部数字来自该文）、`docs/architecture.md`（L0–L3 分层）。
> 本文只回答「50 重装后长什么样、接在哪」，不回答「什么时候动手」。

## 1. 一句话

把 50 做成**家庭常驻的 L2 推理机**：一台低功耗独显小盒，24×7 跑小模型 + OCR + 可选的 CLIP / ASR / TTS，让 HomeInfoServer 的 L2 不再依赖 231 那台会关机的笔记本；58 继续做 L3 兜底。

## 2. 为什么是 50（而不是继续用 231）

| 机 | 现状 | 问题 / 优势 |
|---|---|---|
| 231（i7-4720HQ + 965M 2GB） | 现网 L2 就在这（`ollama` qwen3:0.6b/1.7b），同时是开发机 | 笔记本，会关机/合盖；L2 一停，语音工具链全哑 |
| **50（i5-5200U + 970M 3GB）** | 下电备用，原网关角色已由 208 接走 | 独显、3GB 显存、盒式可长期通电；没有别的职责 |
| 58（2080Ti 22G） | L3（58381 Strata 125B） | 大模型专用，不该拿来做 1.7B 的活 |
| 59（HX370 + 890M） | VLM 实验线 | 移动端形态，电源策略不确定 |
| NAS TS-464C | 规划中（Qwen 0.5B/3B/7B/VL-4B） | 无独显，走 CPU/核显，档位不同 |

结论：50 是家里**唯一空闲且带独显**的机器，把它固定成 L2 机位，是对现有资产最省的一次安排。

## 3. 硬件与硬限制（照抄能力评估，不重测）

| 项 | 值 | 对本规划的含义 |
|---|---|---|
| GPU | GTX 970M **3GB**（CC 5.2，~3.3 TFLOPS，120GB/s） | 1.7B Q4 可全量上卡；7B 塞不下 |
| CPU | i5-5200U 2C/4T | OCR 预处理、ASR 解码会跟 ollama 抢核 → 串行化 |
| 内存 | 16G | 够：模型 1.4G + OCR <0.5G + OS |
| 盘 | 500G SSD（系统+模型）+ 149G HDD + 8T USB | SSD 放模型，HDD/USB 用途另定 |
| 算力边界 | PaddleOCR GPU ❌（CC 6.0+）、vLLM ❌、CTranslate2 ⚠️（CC 5.3+） | OCR 只能 **RapidOCR(ONNX) 或 CPU 版 Paddle**；ASR 用 sherpa-onnx，不用 faster-whisper |

**未复核项**：显存实数（官方规格 3GB，装驱动后 `nvidia-smi --query-gpu=memory.total` 定案；若是 6GB 版，4B 档可放宽）。

## 4. 软件栈（Debian 12）

| 层 | 组件 | 说明 |
|---|---|---|
| OS | Debian 12 | 与 50 现有生态兼容，驱动好装 |
| 驱动 | `nvidia-driver` **535 或 550** | 570 起 NVIDIA 已弃 Maxwell，不要用 latest |
| LLM | ollama（systemd）+ qwen3:1.7b / 0.6b | llama.cpp CUDA 已实测 sm_52 可用 |
| OCR | RapidOCR + onnxruntime-gpu | 需 CUDA 12 + **cuDNN 9**（231 上缺的正是这个，不是架构不支持） |
| Python 侧 | **uv 0.13.8** 管 venv | 与本仓口径一致；不在系统 Python 里 pip |
| 可选 | Piper（TTS 备链）、sherpa-onnx（ASR 备链）、CLIP（L1 encoder 验证） | 按需起，别一次全上 |

部署纪律沿用本仓与网络仓的硬约束：**端点配置化**、**凭据走受管文件**、**会改状态的动作留审计**（时间/来源/动作/结果，落持久路径，禁 `/tmp`）、**单机服务不挂 VIP**。

## 5. 端口（先查台账再登记，machine = `route50`）

| 端口 | 服务 | 绑定 | 状态 |
|---|---|---|---|
| 11434/tcp | ollama | `192.168.5.50`（仅 LAN） | 建议值，**需登记** `/etc/ha-ports.registry` |
| 10201/tcp | RapidOCR REST | `0.0.0.0`（LAN，wan 不放行） | 沿用现网 OCR 口径（10201 原在 231，规划迁到 50） |
| 待定 | Piper / CLIP / ASR 备链 | — | 起哪个再登记哪个，不预先占号 |

冲突自查：`awk -F'|' '!/^#/ && NF>2 {print $1"/"$2"/"$5}' /etc/ha-ports.registry | sort | uniq -d` 有输出即冲突。

## 6. 模型档位（显存预算 3.0G，给系统留 0.4G）

| 档 | 模型 | 权重 | 预期 | 用途 |
|---|---|---|---|---|
| 主力 | qwen3:1.7b Q4 | ~1.4G | 30–45 tok/s（外推，231 的 965M 2GB 实测 19.4） | L2 function calling 主力 |
| 轻量 | qwen3:0.6b Q4 | 522MB | 37+ tok/s（231 实测即 37.3，85% 上卡） | 低延迟工具选择 / 并发退路 |
| 实验 | qwen3:4b Q4 | ~2.8G | 未测 | 只做单请求实验，KV 空间紧 |
| 不装 | 7B 级 | 4.1G+ | — | 显存不够，Q2 质量不可接受 |

## 7. 与 HomeInfoServer 的接线（改的都是配置，不改代码）

| 消费方 | 指向 | 配置位置 |
|---|---|---|
| 小智 L2 LLM | `http://192.168.5.50:11434/v1`（OpenAI 兼容） | `data/.config.yaml` 的 `selected_module.LLM` + provider 的 `base_url` |
| OCR 工具（REST 插件） | `http://192.168.5.50:10201/...` | 插件配置项 `ocr.base_url`（**端点必须可配**，规范 C10） |
| L3 兜底 | 仍 58:58381 | 不变 |
| 语义召回（L1，未验证） | 待定 | 先用现成 fsembed 10055 做区分度实验，别为它先起服务 |

附带收益：`reasoning_effort=none` 那条补丁只对 qwen3 生效，L2 固定在 50 后，qwen3 的版本与参数就有了单一机位，评测不再受"231 是否开机"干扰。

## 8. 验收门槛（重装后逐条实跑，不接受"看起来正常"）

1. `nvidia-smi --query-gpu=name,memory.total,compute_cap --format=csv` → 确认 3GB/6GB 与 CC 5.2。
2. `ollama ps` + `/api/generate` 128 token：qwen3:1.7b **≥25 tok/s**（低于 231 的 19.4 就没意义）。
3. RapidOCR：1080p 截图 p50 ≤0.5s，中文识别抽 10 张人工核对。
4. 断电重启：`ollama` / OCR 两个 unit 自起，`/api/tags` 与 `/health` 均 200，无需人工介入。
5. 常态显存 ≤2.6G/3.0G，连续跑 2 小时无 OOM、无 unit 重启。
6. 审计：任何 `pull` / `rm` 模型、开关服务的动作都有日志；只读探活不写。

## 9. 回退

- 重装前先导出 iStoreOS 配置（network 仓 `route50-config/` 已有此子项目），留回刷路径。
- 驱动或 CUDA 不稳 → 降级纯 CPU 跑 qwen3:0.6b（慢但能用），L2 临时指回 231。
- 50 不承担网关、不挂 VIP、不参与双机 HA：**回退只影响推理机位，不影响组网**，这是选它的另一个理由。

## 10. 未定项（等 50 上电再定，别现在拍）

1. 显存实数（3GB vs 6GB）——决定 4B 档能不能进主力。
2. 149G HDD / 8T USB 的用途（模型仓 / 照片缓存 / 备份）。
3. cuDNN 9 在 CC 5.2 上的实际加速比（231 补装后可先测，不必等 50）。
4. 50 长期通电的功耗与噪音实测（ZBOX 小机箱，风扇曲线未知）。
5. 是否把现网 `voiceserver` 的 TTS/ASR 一并迁到 50，还是只迁 LLM + OCR（**建议先只迁这两个**，piper 在 231 上已经稳）。
