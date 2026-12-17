# RapidOCR 部署（route50 / 222，`pc-zoc`）

> **真值位置**：代码与本文档的仓库副本在 `homeinfoserver/rapidocr/`（231 开发机）；本目录 `/home/kali/runspace/hif_models/rapidocr` 是**部署副本**——venv、模型、运行日志只在这边，改代码先改仓库再同步过来。
> 装机：2026-12-12；服务上线：2026-12-13。
> 对比对象：58 / 231 上的 PaddleOCR 服务（`PP-OCRv6` fast/tiny 档，REST `POST /ocr`；**已于 2026-12-13 停止，仅作历史基线**），调用口径见 `ref/CALL.md`。

## 开发纪律

- **端口是配置项，不是常量**：走 `--port` / `RAPIDOCR_SERVER_PORT`，代码不写死。**222 = 20003（全家族唯一入口）；231 / 58 的原 10201 服务已于 2026-12-13 停止**；改号只改 `run_server.sh` 入参或 unit 的 `EnvironmentFile`，不动代码。
- **REST 契约与 58/231 的 `paddleocr-mcp` 同款，不许改形状**：`POST /ocr` 返回 `{"text","seconds","mode"}`，外部脚本与 MCP 客户端按这个字段名解析。要加字段只能加，不改名、不改类型（口径见 `ref/CALL.md`）。
- **REST 与 MCP 必须同端口同进程**：`/ocr` + `/mcp` 由 `fastmcp` 挂在同一个 uvicorn 上，`/health` 报 `mcp_endpoint`。拆成两个号就是把一个服务打散成两个。
- **档位在进程启动时定死**：`--profile tiny-gpu|small-gpu|...` 决定加载哪套模型，**不支持运行期热切**；换档 = 重启。
- **Maxwell（sm_52）三件套一律不许升**：ORT 只能 **1.20.2**、cuDNN **≤ 9.10.2**、`cudnn_conv_algo_search` 必须 **DEFAULT**。任一越界 = 白屏或端到端慢 6×（§四）。
- **CUDA 开关键名是 `EngineConfig.onnxruntime.use_cuda`**：写成 `Det.use_cuda` 会被**静默忽略**——跑出来其实是 CPU，且不报错、不查日志查不出来。
- **仓库副本与部署副本分离**：仓库真值是本目录；222 的 `/home/kali/runspace/hif_models/rapidocr` 是部署副本（venv / 模型 / 日志只在那侧）。**改代码先改仓库再同步过去**，不要反向修改。
- **不进主工程的 uv 依赖**：rapidocr 用自己那份 venv（部署侧建，不入库），`pyproject.toml` / `uv.lock` **不登记**它的任何包；这里的安装只走 `.venv/bin/pip`。
- **`results/*.json` 不入库**：根 `.gitignore` 全局忽略 `*.json`，profile dump 与逐轮 bench 结果都别提交；要留结论就写进 `results/comparison.md`。
- **`LD_LIBRARY_PATH` 由 `rapidocr_env.sh` 设**：cu12 运行库在 venv 里、不在系统；unit 只注入端口与档位，不写死库路径。

## 一、怎么跑

```bash
cd /home/kali/runspace/hif_models/rapidocr
source rapidocr_env.sh          # 设 LD_LIBRARY_PATH（CUDA 运行库在 venv 里）

# 常驻服务（REST + MCP，见 §二；222 上由 hif-ocr.service 托管，:20003）
./run_server.sh --port 20003    # 默认 small-gpu 档，222 用 20003（231/58 原 10201 已停）
.venv/bin/python test_server.py # 契约冒烟 16 项

# 基准 / 对比
.venv/bin/python rapidocr_bench.py --engine cpu --tier tiny   # 也可 cpu/gpu × tiny/small
.venv/bin/python rapidocr_remote_bench.py                     # 打远端取基线（58/231 已停，需改脚本目标）
.venv/bin/python compare.py       # 出 results/comparison.md
.venv/bin/python metric.py        # 字符级相似度 + 关键串命中
```

结果落 `results/*.json`；审计日志 `install.log`（装机与模型清单）。

## 二、服务（REST + MCP，2026-12-13 上线）

一个端口同时给 REST 和 MCP，**契约与原 58/231 的 `paddleocr-mcp/server.py` 完全同款（58/231 已停）**（调用口径见 `ref/CALL.md`），引擎换成 RapidOCR。

```bash
./run_server.sh --port 20003              # 222 固定 20003（231/58 原 10201 已停）
./run_server.sh --profile tiny-cpu         # 换档（也可用 RAPIDOCR_SERVER_PROFILE），进程启动时定死
.venv/bin/python test_server.py            # 契约冒烟 16 项，全绿退出 0
RAPIDOCR_TEST_BASE=http://192.168.5.222:20003 .venv/bin/python test_server.py   # 跨机验
```

| 档位 | 实测速度 | 显存峰值 | 关键串 | 用途 |
|---|---|---|---|---|
| **small-gpu（默认）** | 1.04s | 532MB | **23/30** | 质量优先，推荐 |
| tiny-gpu | 0.92s | 787MB | 19/30 | 快一点但更吃显存 |
| tiny-cpu | **0.72s** | 0 | 19/30 | 显存吃紧时的退路 |
| small-cpu | 3.7s | 0 | 22/30 | 不想碰 GPU 时 |

端点：`GET /health`、`POST /ocr`（multipart 字段 `file`，可选 `output_mode=simple|detailed`）、MCP Streamable HTTP `POST /mcp`（工具 `ocr`，入参 `input_data` + `output_mode`）。

**与 58/231 的差异只有两点**：

- **不收 PDF**（rapidocr 不解析 PDF），PDF 返回 400 并说明差异；图片的 simple/detailed 口径、置信度尾行、`No text detected` 全部一致
- detailed 的 `bbox` 是轴对齐 `[x1,y1,x2,y2]`（rapidocr 原生 4 角点取 min/max 压平），与 58/231 实际返回形状一致

服务端依赖版本对齐 58/231 的 paddle 服务：`fastmcp 4.2.3`、`uvicorn 0.54.0`、`starlette 1.10.0`、`mcp 2.3.0`、`python-multipart 0.0.34`。

验证记录（2026-12-13，审计见 `install.log`）：本机冒烟 16/16 通过；跨机从 231 调通（当时 10201，**1.14s/张**含 HTTP 开销）；**2026-12-13 起 222 改 20003**（`hif-ocr.service`），10201 已不监听；**同日 231/58 的 PaddleOCR 一并停止**，222:20003 为唯一入口。

**systemd 托管（仓库真值）**：`systemd/hif-ocr.service` + `conf/server.env`，部署位分别在 `/etc/systemd/system/hif-ocr.service` 与 `$HIF_ROOT/rapidocr/conf/server.env`。端口/档位/host 全走 `EnvironmentFile=`，unit 里不写死数字；`LD_LIBRARY_PATH` 由 `run_server.sh` 调 `rapidocr_env.sh` 注入（CUDA 运行库在 venv 的 `nvidia-*` wheel 里，不在系统）。两件与 222 实况**逐字节一致**（`0f61fcb3…` / `bce7e2e0…`）。231 已按同路径同端口预置但 `disabled`、不监听，见 `qwen/README.md` §八。

## 三、组成

| 项 | 版本 | 说明 |
|---|---|---|
| Python | 3.12.3（venv） | 系统包 `python3.12-venv` 提供 |
| rapidocr | 3.10.1 | 新包（**不是** `rapidocr-onnxruntime` 旧包），默认档 PP-OCRv6 small |
| onnxruntime-gpu | **1.20.2** | 见下方硬约束，不能升 |
| CUDA 运行库 | cu12 12.9 系 wheel | `nvidia-cuda-runtime/cublas/curand/cufft/cuda-nvrtc-cu12` |
| **cuDNN** | **9.10.2.21** | 见下方硬约束，不能升 |
| 模型 | PP-OCRv6 tiny + small det/rec、cls mobile | 共 ~37MB，随包/自动下载 |

磁盘占用 3.7G（大头是 nvidia wheel）。**不动系统 Python、不装系统 CUDA toolkit、不碰驱动。**

## 四、Maxwell（sm_52）硬约束 —— 这台机器的三道坑，别踩

1. **ORT 只能 1.20.2**
   - 1.23.2 起 PyPI 包删掉 sm_52 cubin；1.27 起默认 CUDA 13 构建（CUDA 13 直接砍掉 Maxwell/Pascal/Volta）
   - 实测带 sm_52 的版本：`1.18.1`、`1.20.2`；不带：`1.23.2`、`1.26.0`、`1.32.0`
2. **cuDNN 只能 ≤ 9.10.2**
   - 9.11.0 起官方砍掉 SM<7.5（Maxwell/Pascal/Volta），9.29 跑起来报 `CUDNN_STATUS_EXECUTION_FAILED_CUDART`（Conv 直接失败）
   - 9.10.2 是最后支持 CC 5.0 的版本（PyTorch 2.9 cu126 包同款）
3. **`cudnn_conv_algo_search` 必须 `DEFAULT`**
   - 默认的 `EXHAUSTIVE` 在这张卡上病态慢：端到端 5.7s（同配置 DEFAULT 0.9s）——算法搜索缓存被反复打掉，profile 里 36 次 Conv 单次 >100ms
   - 另：**CUDA 开关的键名是 `EngineConfig.onnxruntime.use_cuda`**，写 `Det.use_cuda` 会被静默忽略（结果其实是 CPU，还查不出来）

## 五、与 58 / 231 的对比（三张 `ref/` 图，各跑 3 次取均值）

### 速度

| 方案 | Unifont点阵黑 | 斗鱼追光体 | 白无常可可体·粗 |
|---|---|---|---|
| **58** Paddle v6 tiny（16 线程 CPU） | 4.59s | 4.71s | 4.75s |
| **231** Paddle v6 tiny（8 线程 CPU） | 2.59s | 2.42s | 2.42s |
| **222** RapidOCR v6 **tiny / CPU** | **0.75s** | **0.72s** | **0.69s** |
| **222** RapidOCR v6 tiny / GPU | 0.83s | 0.98s | 0.94s |
| **222** RapidOCR v6 **small / GPU（默认 det）** | 1.69s | 1.89s | 1.84s |
| **222** RapidOCR v6 **small / GPU（调优）** ⭐ | **1.02s** | **1.11s** | **0.99s** |
| 222 RapidOCR v6 small / CPU | 3.62s | 4.18s | 4.08s |

- 58 与 231 返回文本**逐字一致**（同一份 `server.py`，只是线程数不同）
- **tiny 档 CPU 最快**（0.7s，比 231 快 3.5 倍）；**small 档才用 GPU**（默认 1.8s → 调优 1.04s，比 CPU 的 4.1s 快 4 倍）
- 结论：**GPU 在 tiny 档不赚反亏**（0.83 vs 0.75s，多一层 CUDA 开销）；加速比不是文档 §8.2 猜的"GPU 一律快"
- **调优三件套**（arena `kSameAsRequested` + `gpu_mem_limit=384MB` + `Det limit_type=max side=736`）让 small/GPU **显存 1469→532MB、速度 1810→1042ms**，已固化进 `server.py` 的 small-gpu 档

### 质量（字符级，消除行分割差异）

| 方案 | Unifont | 斗鱼追光体 | 白无常·粗 | 关键串命中 |
|---|---|---|---|---|
| 58 / 231 Paddle tiny | 1.000（基准） | 1.000 | 1.000 | **20/30** |
| 222 RapidOCR tiny | 0.900 | 0.854 | 0.944 | 19/30 |
| 222 RapidOCR **small**（默认 det） | **0.980** | 0.876 | 0.944 | **22/30** |
| 222 RapidOCR **small（调优 det max/736）** | 0.962 | **0.909** | **1.000** | **23/30** ⭐ |

- 关键串 = 30 个已知正确片段（字体名 / 温度 / 日期 / 限行等），谁读对了算谁的
- **small 档 22/30、调优后 23/30 > 现网 tiny 20/30**：现网把 `明天18°~20°` 读成 `明天I日°~20°`、`今天20°~26°` 读成 `今天200~26°`，RapidOCR small 都读对
- tiny 档 19/30，略逊于现网；行分割也不同（12 行 vs 14 行，会把相邻两行并成一行）
- **58/231 的文本不是金标准**：它们自己也有识别错

### 建议档位

| 场景 | 用法 |
|---|---|
| 要快（语音链路"看一眼"） | `--engine cpu --tier tiny`，0.7s |
| 要准（文档/截图转写） | `--engine gpu --tier small`（服务默认档），1.04s，关键串 23/30 |

## 六、脚本

| 文件 | 用途 |
|---|---|
| **`server.py`** | **REST + MCP 服务**（契约同 `paddleocr-mcp/server.py`，档位预设见 §二） |
| **`run_server.sh`** | 起服务（先 source env 再 exec，支持 `--profile`） |
| **`test_server.py`** | 契约冒烟 16 项（health/simple/detailed/空图/PDF + MCP 三种输入） |
| `rapidocr_env.sh` | 环境（LD_LIBRARY_PATH），**跑之前先 source** |
| `rapidocr_bench.py` | 本机基准（engine × tier，出 `results/rapidocr_*.json`） |
| `rapidocr_remote_bench.py` | 打远端 REST `/ocr` 取基线（默认目标原是 58/231，**两台已停**，跑前改目标地址） |
| `compare.py` | 逐行差异 → `results/comparison.md` |
| `metric.py` | 拼接全文字符级相似度 + 关键串命中 |
| `micro_*.py` / `*_timing.py` / `profile_e2e.py` | 排障用的隔离测量与 profiling（当时定位 GPU 慢的工具） |

## 七、已知问题 / 待办

- ~~服务还没常驻化~~ → **已完成**：`hif-ocr.service`（222，`:20003`），日志 `logs/server.log`，参数在 `conf/server.env`；端口待登进 230 的 `/etc/ha-ports.registry`
- **默认档 small-gpu 的 det 限尺寸（`max/736`）只在字体样本上验证过**，密排 UI 小字未测（规划 P1；CALL.md 里 231 的 6.7s 密排样本口径本轮未复测）——**未过前不建议把 222 的 20003 当唯一 OCR**
- 文档 `docs/design/history/route50-gpu-ai-capability-2026-12-10.md` §6.2 写的 `rapidocr-onnxruntime` 是旧包（只到 v4），§8.2 / §8.4 两条待办已被本目录实测覆盖，**待回填**；222 当前部署状态以 `docs/design/222模型层部署真值.md` 为准
