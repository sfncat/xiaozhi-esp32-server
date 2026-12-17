# Qwen 模型层部署（222）— `qwen/`

> **真值位置**：部署件（参数 + unit + 落地脚本）的仓库真值是本目录。
> 实际运行在 **222（`linux222`）的 `/home/kali/runspace/hif_models/`**——权重、二进制、日志只在那侧，不入库。
> **现状唯一真值**：`docs/design/222模型层部署真值.md`（端口/unit/配置/资源账/FS 模型）。本目录只负责「怎么装、怎么改、怎么回滚」；旧决策与实测记录在 `docs/design/history/`（只作历史参考）。
>
> **范围边界**：这里管 **Qwen3-1.7B（:20001）、Qwen3-0.6B（:20002）、Qwen3-VL-4B（:20005）三个 llama-server**。
> OCR 在 `rapidocr/`（自己的子项目，:20003）；CLIP 嵌入与待做的人脸在 fsembed（:20004，代码来自 231，尚未独立入库）。
> **20005 只在 231 落地**（CPU-only、默认停、默认不 enable）；222 侧不装 VLM —— 看图问答的主力仍是 58。**注意：222 的 20005 自 2026-12-14 起是 fsembed 人脸生产实例，与 231 的 VLM 20005 不是同一个服务**（见 `docs/design/222模型层部署真值.md`）。

## 开发纪律

- **参数只改 `conf/*.env`，不改 unit**。端口 / ctx / ngl / 线程 / KV 类型全是 systemd `EnvironmentFile=` 注入的，unit 里不写死任何数字；改完 `systemctl daemon-reload && systemctl restart <unit>`。
- **17b 的 `HIF_LLM17B_CACHE_TYPE` 必须为 `q8_0`**（2026-12-14 用户拍板，222/231 双边）。默认 f16 @6K 占 1894–1900 MiB，q8_0 逐进程实测 **1582 MiB**（省 ~313）。222 把余量让给 OCR 峰值，231 那张 2G 卡离了它只剩 100 出头的余量。0.6B 是 CPU-only、KV 在 RAM，**不需要**这项。
- **`LLAMA_ARG_REASONING=off` 不许删**。Qwen3 默认开 thinking，正文塞进 `reasoning_content`、`content` 返回**空串**，下游 xiaozhi 的 OpenAI provider 直接哑掉。关在服务端，不靠请求方传参。
- **0.6B 的 `HIF_LLM06B_NGL` 必须为 0**。上卡只快一倍，但要 +1156 MiB，`2470 + 1156 = 3626 > 3072` 必 OOM。它做后台记忆总结，33.5 t/s 生成 200 token ≈ 6 s，用户无感。
- **`CPUQuota=400%` 别降回 300%**：300% 会把它节流到 **25.6 t/s**，400% 实测 **34.2 t/s**（222 是 2C/4T，400% = 4 线程满载）。
- **权重与二进制一律不入库**：`.gitignore` 已挡 `*.gguf` / `qwen/**/*.tar.gz` / `qwen/**/.bin/`。GB 级文件进 git 等于把仓库废掉。
- **端口是服务身份**：20001 / 20002 在 222 与 231 上是同一个号（231 只在 `/run/HA_FAILOVER` 存在时临时拉起）。不要按机器改号。
- **落地只走 `scripts/deploy.sh`**，不要手搓 scp。脚本做了备份、`daemon-reload`、`enable`、真出字验收和审计；手搓一步漏了就出现「进程活着但 content 是空的」。
- **验收不能只看 `/health`**：`/health` 只证明进程起来了。`--verify` 会真发一条 chat completion 并断言 `content` 非空、`reasoning_content` 缺省。
- **地址配置化**：脚本用 `HIF_SSH` / `HIF_ROOT` 两个环境变量，默认值只是方便，不写死在逻辑里（规范 C10）。
- **改生产状态必须留审计**：`deploy.sh` 往 `$HIF_ROOT/logs/deploy-audit.log` 追加「时间 + 经手主机 + 动作 + 端口 + 结果」，失败也记。`--check` / `--verify` 属只读，不写。

## 一、这套东西在干什么

222 是 24×7 专用推理机，这台机器上「日常档」的全部推理都归它（除看图问答走 58）。本目录管其中两个**常驻**的 llama-server：

| 号 | unit | 模型 | 落位 | 常态占用 | 干什么 |
|---|---|---|---|---|---|
| **20001** | `hif-llm-17b` | Qwen3-1.7B Q4_K_M | GPU `-ngl 99 -c 6144`，KV `q8_0` | **1582 MiB VRAM**（逐进程实测） | 语音对话主链路 |
| **20002** | `hif-llm-06b` | Qwen3-0.6B Q4_K_M | CPU `-ngl 0 -t 4` | 79 MiB VRAM（仅 CUDA ctx）+ 1.3 G RAM | 记忆总结 / 意图识别（后台） |
| **20005** | `hif-llm-vl4b` | Qwen3-VL-4B Q4_K_M + mmproj-F16 | CPU `-ngl 0 -t 4 -c 16384 --parallel 1`，KV `q8_0` | **0 VRAM**（52 MiB = Xorg）+ **6.2 G RAM**（冷启动 RSS） | 视觉问答备用端点（**只在 231，默认停**） |

两者**常驻**是 D1 拍板的形态：`llama-server` 没有 `keep_alive`，加载即占显存。空出来的 1490 MiB 也没人用，而省下这 1582 只能换来 2.4 s 冷启动，不划算。（2026-12-13 基线是 f16 占 1900 / 余 602；12-14 起 17b 改 q8_0 后逐进程实测 1582 / 余 1490，省出的 313 MiB 归 OCR 峰值；222 总显存 2537 → 2224。）

## 二、装（从零到能跑）

前置资产一个都不在仓库里，要单独放到位。全部落到 `$HIF_ROOT`（默认 `/home/kali/runspace/hif_models`）：

| 资产 | 文件 | 落位 | 体积 | 校验 |
|---|---|---|---|---|
| llama.cpp 运行时 | `llama-b13171-bin-ubuntu-x64.tar.gz` | `.bin/llama-b13171/` | 282 M | `llama-server --version` → **b13171 / 1.1.1-dev / commit 88405c1af** |
| CUDA 运行库 | `cudart-llama-b13171-bin-ubuntu-cuda-12.8-x64.tar.gz` | `.bin/cudart-llama-b13171-bin-ubuntu-cuda-12.8-x64/` | 829 M | 目录存在即可（unit 的 `LD_LIBRARY_PATH` 指它） |
| 1.7B 权重 | `qwen3-1.7b-q4_k_m.gguf` | `llm-17b/models/` | **1056 MiB**（1107409472 B） | sha256 `b139949c5bd74937ad8ed8c8cf3d9ffb1e99c866c823204dc42c0d91fa181897` |
| 0.6B 权重 | `qwen3-0.6b-q4_k_m.gguf` | `llm-06b/models/` | **462 MiB**（484219808 B） | sha256 `cd47557a67d7e8f2891d98b5e1dbf2988544569fdf4f1bdb30e92b71aa61b548` |

两个 release 包的地址（b13171）：

```
https://github.com/ggml-org/llama.cpp/releases/download/b13171/llama-b13171-bin-ubuntu-x64.tar.gz
https://github.com/ggml-org/llama.cpp/releases/download/b13171/cudart-llama-b13171-bin-ubuntu-cuda-12.8-x64.tar.gz
```

权重来源以 **sha256 为准**（Qwen 官方 GGUF repo 的同名 `Q4_K_M` 量化件）。载入后可二次核对元数据，与下表一致就是同一个件：

| 项 | 1.7B 实测值 |
|---|---|
| `n_params` | 1720574976 |
| `n_vocab` | 151936 |
| `n_embd` | 2048 |
| `n_ctx_train` | 40960 |
| `ftype` | `Q4_K - Medium` |

全部到位后：

```bash
./scripts/deploy.sh --check     # 前置齐不齐、ssh 通不通、unit 什么状态（只读）
./scripts/deploy.sh             # 推 conf + unit → daemon-reload → enable → restart → 真出字验收
```

`deploy.sh` 做的事：备份远端每个文件为 `.bak-<时间戳>` → scp `conf/` 与 `systemd/` → `install -m 0644` 进 `/etc/systemd/system/` → `daemon-reload` → `enable` → `restart` → 两个端口各发一条 chat completion 断言 `content` 非空 → 写审计。

## 三、目录对照（仓库 ↔ 远端）

| 仓库 | 远端 222（`$HIF_ROOT` = `/home/kali/runspace/hif_models`） | 权限 |
|---|---|---|
| `qwen/conf/llm-17b.env` | `llm-17b/conf/server.env` | kali:kali |
| `qwen/conf/llm-06b.env` | `llm-06b/conf/server.env` | kali:kali |
| `qwen/conf/llm-vl-4b.env` | `vlm-4b/conf/server.env`（**仅 231**） | kali:kali |
| `qwen/systemd/hif-llm-17b.service` | `/etc/systemd/system/hif-llm-17b.service` | root:root 0644 |
| `qwen/systemd/hif-llm-06b.service` | `/etc/systemd/system/hif-llm-06b.service` | root:root 0644 |
| `qwen/systemd/hif-llm-vl4b.service` | `/etc/systemd/system/hif-llm-vl4b.service`（**仅 231**） | root:root 0644 |
| `qwen/scripts/deploy.sh` | 不落远端，在原机跑 | — |

> 仓库里叫 `llm-17b.env`，远端叫 `conf/server.env`——`EnvironmentFile=` 指的就是后者，改名会启动失败。

## 四、参数为什么这么配

| 参数 | 值 | 理由 |
|---|---|---|
| `HIF_LLM17B_PORT` | 20001 | 服务身份，主备同号（规划 §2.1） |
| `HIF_LLM17B_CTX` | 6144 | 训练是 40960，刻意只给 6K：显存 3072 里 1582 已被权重+q8_0 KV 吃掉，再大就挤 OCR 的惰性加载 |
| `HIF_LLM17B_NGL` | 99 | 全部上卡；降到 0 退化成 CPU（37.6 → 个位数 t/s） |
| `HIF_LLM17B_CACHE_TYPE` | **q8_0** | 2026-12-14 起双边启用。`-ctk/-ctv` 走 unit 的变量引用；f16→q8_0 省约 313 MiB（1894–1900 → 1582 逐进程实测），231 的 2G 卡尤其依赖这项 |
| `HIF_LLM06B_NGL` | 0 | 见纪律第 3 条，上卡必 OOM |
| `HIF_LLM06B_THREADS` | 4 | 2C/4T 满载 |
| `HIF_LLMVL4B_PORT` | 20005 | VLM 家族号（规划 §2.5）。58 的 Qwen3-VL-8B 现状号是 58382，20005 是它未来的目标号 |
| `HIF_LLMVL4B_CTX` | 16384 | Qwen3-VL-4B 的 `n_ctx_train` 是 32768，给一半 |
| `HIF_LLMVL4B_PARALLEL` | **1** | **不设就是 4** —— llama.cpp 的 `-c` 是「总」上下文，n_parallel>1 会均分成 n_parallel 份，16K 变 64K 总上下文，KV 白吃 3~4 G |
| `HIF_LLMVL4B_NGL` | **0** | 231 只有 2 G 显存，4B 权重本身 2331 MiB，放不下；CPU-only 是唯一可行形态 |
| `HIF_LLMVL4B_THREADS` | 4 | i7-4720HQ 4C8T，取物理核；与 06b 同口径 |
| `HIF_LLMVL4B_CACHE_TYPE` | q8_0 | 16K 上下文下 f16 的 KV 约 2.4 G，q8_0 约 1.2 G，纯 CPU 时这是实打实的内存 |
| `HIF_LLMVL4B_IMAGE_MIN_TOKENS` | 1024 | llama.cpp 默认给太少，Qwen3-VL 的 grounding 会不准（官方建议值，启动日志里有同样的警告） |
| `CUDA_VISIBLE_DEVICES` | **空** | unit 里显式清空 → 不初始化 CUDA backend，显存占用归零（否则即使 `-ngl 0` 也会建 CUDA context） |
| `CPUQuota` | 400% | 300% → 25.6 t/s，400% → 34.2 t/s |
| `Nice` | 10 | 后台任务不抢主对话 |
| `MemoryHigh` | 6G / 3G | 防异常请求把 KV cache 撑爆内存；正常跑不到 |
| `Restart` | always / 3s | 常驻形态，崩了要自己回来 |
| `LD_LIBRARY_PATH` | `.bin/llama-b13171` + cudart 目录 | CUDA 运行库随 release 分发，**不在系统里**，不写这条报 `libcudart` 找不到 |

## 五、排障

| 现象 | 原因 | 处理 |
|---|---|---|
| `/health` 是 ok，但回复 `content` 空、`reasoning_content` 有内容 | thinking 没关 | conf 里有 `LLAMA_ARG_REASONING=off` 吗；改完 `daemon-reload` + `restart` |
| 启动失败，日志报 `libcudart.so.*` 找不到 | `LD_LIBRARY_PATH` 缺 cudart 目录 | 核对 unit 里的 `Environment=`，目录名要带 `cuda-12.8-x64` 后缀 |
| 0.6B 把显存吃了、17B 起不来 | `HIF_LLM06B_NGL` 非 0 | 改回 `0`；确认 unit 里**没有** `CUDA_VISIBLE_DEVICES` |
| 17B 只有 25 t/s 左右 | `CPUQuota` 被降过 | 改回 400% |
| 重启后服务不在 | 没 `enable` | `deploy.sh` 会 enable；手工补 `sudo systemctl enable hif-llm-17b hif-llm-06b` |
| 端口被占 / 起不来 | 有别的东西抢号 | `ss -lntp \| grep -E ':2000[12]'` |
| 出字很慢但显存正常 | GPU 在跑但 ctx 被撑满 | 看 `logs/server.log` 的 `n_past`，缩短会话或降 ctx |

日志：`$HIF_ROOT/llm-17b/logs/server.log` / `llm-06b/logs/server.log`；systemd 侧 `journalctl -u hif-llm-17b -n 50`。

## 六、回滚

`deploy.sh` 每次部署前把远端文件备份成 `.bak-<时间戳>`（conf 与 unit 各一份，2026-12-13 22:35 那次留了 4 份）：

```bash
# 在 222 上，把 conf 与 unit 换回上一个快照
cp -a $HIF_ROOT/llm-17b/conf/server.env.bak-<TS> $HIF_ROOT/llm-17b/conf/server.env
sudo cp -a /etc/systemd/system/hif-llm-17b.service.bak-<TS> /etc/systemd/system/hif-llm-17b.service
sudo systemctl daemon-reload && sudo systemctl restart hif-llm-17b
```

只想临时停一台省电（`llama-server` 不会自己让出显存）：`sudo systemctl stop hif-llm-06b`。

## 七、决策记录在哪

| 要查什么 | 看哪 |
|---|---|
| 200xx 端口/模型/显存账/现状 | `docs/design/222模型层部署真值.md` |
| 历史规划与决策记录（只作参考） | `docs/design/history/222模型层端口与runspace规划-2026-12-13.md`、`docs/design/history/模型部署计划-2026-12-13.md` |
| 222 上四个 unit 的整体运维（含 OCR / fsembed） | 222 的 `$HIF_ROOT/README.md`（部署侧运维手册，不在仓库） |

## 八、231 预置态：装全了，一个都不启动（2026-12-14）

> 本节覆盖的是**整棵 `hif_models` 树**（4 个 unit：20001/20002 归本目录，20003 归 `rapidocr/`，20004 归 fsembed），
> 不只本目录管的那两个 llama-server——因为它们共用同一条落地路径，拆开写会看不出「231 上一共装了什么」。

**形态**：231（`kali-G751JL`）与 222 **完全同构**——同路径 `/home/kali/runspace/hif_models`、同端口 20001/20002/20003/20004、
同 unit 名、同 conf。差异只有一处：**四个 unit 全部 `disabled` + `inactive`**，`multi-user.target.wants/` 里没有任何 `hif-*` 条目，
所以**重启不会自启**，20001–20004 四个端口零监听。要用哪条，手工 `start` 哪条。

**为什么这么做**：规划 §2.1 要求「231 的 20001 只在 222 故障窗口内临时拉起」。预置资产 + 不 enable，
把故障切换的冷启动时间从「找盘、拷贝、装 unit」压缩到一条 `systemctl start`；而 disabled 保证平时它不会和 231 上的
`ollama:11434`（开发用）形成「同一台机器两个 LLM 端点」的歧义。

### 8.1 落地了什么

| 项 | 值 |
|---|---|
| 资产 | 12,789 个文件 / **12.1 GB**（`.bin` 1.1G、`llm-17b` 1.1G、`llm-06b` 462M、`rapidocr` 3.7G、`fsembed` 5.2G） |
| 传输 | 222 → 231 直连 rsync（`-a`，排除 `*.log` 与 `__pycache__`），**17m16s @ 11.7 MB/s** |
| 为什么这么慢 | **222 的 `enp3s0` 协商在 100 Mb/s**（`ethtool` 实测，不是千兆），12G 就被链路本身锁在 ~15 分钟。再迁大件先查这个，别怀疑磁盘 |
| 校验 | 12 个关键件 sha256 **逐一对上 222**：`llama-server`、两个 `.gguf`、四份 conf、`run_server.sh`、`server.py`、`fsembed_server.py`、`fsembed.env`、CLIP 双塔 onnx |
| unit | 4 个 sha256 与 222 **完全相同**；`hif-llm-17b` 在 12-14 改 q8_0 后为 `02bc2167…`（旧值 `ee851c72…`，备份留两台的 `.bak-20261214-093420/093357`），另三个不变；`systemd-analyze verify` 零告警；unit 引用的 9 条路径全部存在 |
| venv | 两套 venv 直接 rsync **可用**（两机同为 Ubuntu 24.04.5 / Python 3.12.3 / venv 路径一致，`pyvenv.cfg` 的 `home=/usr/bin` 无需改） |

> **2026-12-14 13:35 配置分叉（用户拍板，仅 231）**：231 的两个 LLM 上下文统一为 **4K**——`hif-llm-17b` 从 6144 改为 `HIF_LLM17B_CTX=4096`（conf 加注「勿反向同步到 222」），`hif-llm-06b` 本来就是 `HIF_LLM06B_CTX=4096`、未改。**222 仍是 6144，两台 conf 从此不再逐字节一致**（unit 仍一致，参数全走 `EnvironmentFile=`）。改前备份 `server.env.bak-20261214-133542`，只改 conf、未碰 unit，四个 unit 仍 disabled+inactive、20001 零监听，审计落 231 `deploy-audit.log`（`mode=config-ctx`）。

venv 可用性实测（不是只看文件在）：

```bash
rapidocr/.venv/bin/python -c "from rapidocr import EngineType, ModelType, OCRVersion, RapidOCR; import fastmcp"  # → fastmcp 4.2.3 / numpy 2.5.5
LD_LIBRARY_PATH="$(ls -d $PWD/rapidocr/.venv/lib/python3.12/site-packages/nvidia/*/lib | tr '\n' ':')" \
  rapidocr/.venv/bin/python -c "import onnxruntime as o; print(o.get_available_providers())"  # → TensorRT / CUDA / CPU 三档都在
fsembed/.venv/bin/python -c "import onnxruntime, faiss, tokenizers, PIL"  # → ORT 1.19.2 / faiss 1.16.0
.bin/llama-b13171/llama-server --version                                      # → b13171 / 1.1.1-dev / 88405c1af
```

### 8.2 231 的显存账：跟 222 不一样，别照抄参数就起

**当前状态（2026-12-14 09:35 后，q8_0 双边生效 + 231 旧服务已停）**：

| | 222 | 231 |
|---|---|---|
| GPU | GTX 960 **3072 MiB**（sm_52） | GTX 965M **2048 MiB**（sm_52，同架构，二进制通用） |
| 已占 | **2224 MiB**：17b 1582（q8_0 逐进程实测）+ OCR 558 + 06b 79（f16 基线时是 2537） | **52 MiB**：只剩 Xorg 33 + gnome-shell 5；ollama 1195 与旧 fsembed 已于 09:31 停掉 |
| 剩余 | 3072 − 2224 = **848** | 2048 − 52 = **1996** |

| unit | 需要 | 231 余 1996 MiB 下能否起 |
|---|---|---|
| `hif-llm-17b`（20001） | **1582 MiB**（q8_0 逐进程实测） | ✅ 现在可以起，余 **414**；若还是 f16（1900）则只剩 100 出头，KV 一涨就炸——这就是双边改 q8_0 的直接理由 |
| `hif-ocr`（20003） | 177 空转 / 210 跑图 / 峰值 570 | ⚠ 单独起可以；**与 17b 不能共存**——1582 + 570 = 2152 > 2048 |
| `hif-llm-06b`（20002） | 79 MiB（仅 CUDA ctx）+ 1.3G RAM | ✅ 可起（CPU 档，i7-4720HQ 4C8T 比 222 的 2C4T 更快） |
| `hif-fsembed`（20004） | **0 VRAM** + 1.5G RAM（CPU 推理） | ✅ 可起 |

一句话：**q8_0 之前 231 连 17b 都装不下；现在 ollama 让位 + KV 减到 1582，17b 终于可起（余 414），但「17b + OCR」这套 222 的常态组合在 2G 卡上仍然摆不下**，只能择一。CPU 侧倒是宽裕（31G RAM / 8 线程）。

> **13:35 起 ctx 从 6K 降为 4K（仅 231）**：上表 1582 是 **222 侧 @6K 的实测值**，231 从未起过服务、没有自己的实测数。4K 的 KV 只会比 6K 更小，所以「余 414」是**偏保守的下界**；「17b + OCR 不能共存」的结论仍成立（权重本身 1056 + OCR 峰值 570 已占 1626，KV 再小也剩不下多少）。要拿 231 的准确数字，得 `start hif-llm-17b` 后实测，本轮按用户要求保持不启动。

> **重启会回退到旧账**：`fsembed-server` 与 `ollama` 只是 `stop`，`enabled` 没改（本轮刻意最小动作）。231 重启后两服务自动恢复，显存回到 1250、余量掉回 798，那时 17b + q8_0 只剩 214 MiB。要永久让位需 `sudo systemctl disable --now fsembed-server ollama`。

### 8.3 起停

```bash
# 单起一条（不 enable 就不会开机自启）
sudo systemctl start hif-llm-06b          # CPU 档，随便起
sudo systemctl start hif-fsembed          # CPU 档，随便起
sudo systemctl start hif-llm-17b        # ollama 已于 09:31 停掉；q8_0 后 1582 MiB，余 414；重启后需重新 stop ollama
curl -s localhost:20002/health            # llama-server 只证明进程活着，真出字要发一条 chat completion（见 §2 验收口径）

# 真要开机常驻才 enable（当前刻意不 enable）
sudo systemctl enable hif-llm-17b

# 撤掉整套预置（只删 unit，资产留着）
sudo systemctl disable --now hif-llm-17b hif-llm-06b hif-ocr hif-fsembed
```

### 8.4 与 231 既有服务的关系

| 既有 | 端口 | 与新树的关系 |
|---|---|---|
| `fsembed-server.service`（FrameStory，`runspace/framestory/fsembed_server`） | 10055 | **2026-12-14 09:31 已 `stop`**（enabled 没改，重启恢复）。不同目录、不同索引；若 FrameStory 节点池仍指向 10055，以图搜图会断，要切就 `start hif-fsembed`（20004，独立 12 条测试索引） |
| `ollama.service` | 127.0.0.1:11434 | **2026-12-14 09:31 已 `stop`**（enabled 没改，重启恢复）。此前占 1195 MiB 显存，是 17b 起不来的直接原因；`airmonitor-voice-ctl` 只是 `After=ollama` 并非依赖，停后仍 active |
| `paddleocr.service` | 10201 | 已于 2026-12-13 停用，与新树无关 |

两次 `stop` 均已记入 231 的 `$HIF_ROOT/logs/deploy-audit.log`（`mode=ops-stop`，含时间 / 经手主机 / 动作 / 端口 / 结果）。

### 8.5 没做的事（刻意的）

- **没加 `ConditionPathExists=/run/HA_FAILOVER`**：规划 §2.1 给 231 提过这个写法（切换窗口内才拉起）。本次按「与 222 部署方式完全相同」执行，
  unit sha256 与 222 逐字节一致，事故排查时两台可以互相对照。`disabled` 已经等价于「平时不会起」。
  若要加那层双保险，只需在 231 的 unit `[Unit]` 段插一行 `ConditionPathExists=/run/HA_FAILOVER` 再 `daemon-reload` —— 代价是手工 `start` 也得先 `touch` 该文件。
- **没写 `/etc/ha-ports.registry`**：端口没被真正占用，登记时机是「enable 并真起」那天。台账真值在 230。
- **没带日志**：`*.log` 全部排除，231 侧各 `logs/` 目录都是空的（222 侧历史日志留在原地），第一条日志由服务自己写。

### 8.6 231 新增 20005：Qwen3-VL-4B 视觉端点（2026-12-14 14:40）

**来源**：231 原来有一个 LM Studio 端点 `http://192.168.5.231:23101/v1/chat/completions`（模型 `qwen3-vl-4b-instruct`，Q4_K_M + mmproj-F16，
本机编译版 llama-server 常驻）。它的问题：**端口 23101 是野生号**（不在 20000–20099 号段里，且 23101 已被 voiceserver 占用）、
**跑在 LM Studio 的私有目录**（`~/.lmstudio/`，LM Studio 一升级就可能换 binary）、**KV 类型/上下文/落位全靠 LM Studio 界面点**（不可审计、不可版本化）。

**现在**：同一份权重迁进 `hif_models` 树，改由本目录的 llama.cpp b13171 起，**端口 20005**、**KV q8_0**、**上下文 16K**、**CPU-only**、**默认不启动**。

| 项 | 值 |
|---|---|
| unit | `hif-llm-vl4b.service`（**新增第 5 个 hif unit**；四个老的仍 disabled+inactive） |
| 目录 | `/home/kali/runspace/hif_models/vlm-4b/`（`conf/` + `models/` + `logs/`） |
| 权重 | `qwen3-vl-4b-q4km.gguf` 2,497,282,336 B（sha256 `d4dcd426…`）+ `qwen3-vl-4b-mmproj-f16.gguf` 836,180,640 B（sha256 `1b9f4e92…`），从 `~/.lmstudio/models/unsloth/Qwen3-VL-4B-Instruct-GGUF/` 拷贝，**sha256 逐一核对一致** |
| GGUF 元数据 | `general.architecture = qwen3vl`、`size_label = 4B`、`n_ctx_train = 32768`；mmproj 是 `clip` 架构 415M |
| 端口 | **20005**（VLM 家族号，规划 §2.5；58 的 Qwen3-VL-8B 现状号 58382，20005 是它未来的目标号） |
| 关键参数 | `-ngl 0 -t 4 -c 16384 --parallel 1 --cache-type-k/-v q8_0 --image-min-tokens 1024 --mmproj-device none --no-mmproj-offload` |
| 落位 | **CPU-only**（`CUDA_VISIBLE_DEVICES=` 置空 + `-ngl 0` + mmproj 也不上卡） |
| 默认态 | **`disabled` + `inactive`** → 不自启、不占端口；`start` 才起 |

**为什么只能 CPU-only**：231 的 GTX 965M 只有 **2048 MiB**，而 4B-Q4_K_M 权重本身 **2331 MiB** —— 装不下，硬上会 OOM。
要看图且要速度，去 **58（RTX 2080 Ti 22 G）**；231 这份定位是「58 挂了时的兜底」，所以宁可慢（87 s/图）也要常驻形态干净。

**实测（231 真机，2026-12-14）**：

| 指标 | 实测值 |
|---|---|
| 冷启动 RSS | **6,461,256 KB ≈ 6.16 G**（权重 2.33 G + mmproj 0.78 G + KV q8_0@16K + 图像预处理缓冲） |
| 显存 | **52 MiB**（= Xorg + gnome-shell 的原值，**CUDA backend 未初始化**，零额外占用） |
| 文本验收 | `content = "正常"`，`reasoning_content = None`，prompt **17.4 t/s**，生成 5.9 t/s |
| 视觉验收 | 512×512 PNG（base64 data URL）→ `content = "蓝色"`（识别正确），`prompt_tokens = 1047`（1024 图 token + 文本），端到端 **87.1 s**（prompt 1044 tok @ **12.0 t/s**） |
| `/v1/models` | `capabilities: ["completion","multimodal"]` |

**四个坑（都踩过了）**：

1. **`--parallel 1` 不是可选项**：llama-server 默认 `n_slots = 4`，`-c 16384` 是**总**上下文，会被均分成 4 份 → 实际 64K，KV 白吃 3~4 G。
   日志里 `n_slots = 4, n_ctx_slot = 16384` 就是征兆；改成 1 后是 `n_slots = 1, n_ctx_slot = 16384`。
2. **`CUDA_VISIBLE_DEVICES=` 必须置空**：只写 `-ngl 0` 的话 llama.cpp 仍会初始化 CUDA backend 并建 context，占几百 MiB 显存。
   置空后日志第一行就是 `ggml_cuda_init: failed to initialize CUDA: no CUDA-capable device is detected` —— 这行是**预期结果**，不是故障。
3. **`--image-min-tokens 1024`**：llama.cpp 默认给太少，Qwen3-VL 的 grounding 会不准（启动日志有 `load_hparams` 警告，官方 issue #16842）。
   代价是 CPU 上 1024 图 token 的编码明显慢（87 s）；要提速可降到 512（历史 LM Studio 记录 512 图约 20 s），但精度会掉。
4. **`LLAMA_ARG_REASONING=off` 同样不许删**：Qwen3-VL 也默认开 thinking，`content` 会返回空串、`reasoning_content` 才有内容。实测确认关掉后 `reasoning_content = None`。

**起停**（默认停，用时才起）：

```bash
sudo systemctl start hif-llm-vl4b      # 起（不 enable → 重启不自启）
curl -s --noproxy '*' localhost:20005/v1/models
sudo systemctl stop hif-llm-vl4b       # 停
sudo systemctl enable hif-llm-vl4b     # 真要开机常驻才 enable（当前刻意不）
```

**没做的**：没写 `/etc/ha-ports.registry`（端口没被真正占用，登记时机是「enable 并真起」那天；台账真值在 230）；
没动 LM Studio 的原始模型目录（`~/.lmstudio/models/...` 保留，LM Studio 还能用）；没删 LM Studio 本身（它没在跑，也没占端口）。
