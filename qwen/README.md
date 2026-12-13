# Qwen 模型层部署（222）— `qwen/`

> **真值位置**：部署件（参数 + unit + 落地脚本）的仓库真值是本目录。
> 实际运行在 **222（`linux222`）的 `/home/kali/runspace/hif_models/`**——权重、二进制、日志只在那侧，不入库。
> **决策记录**在 `docs/design/222模型层端口与runspace规划-2026-12-13.md`（端口/目录/验收）与 `docs/design/模型部署计划-2026-12-13.md`（四机分工/资源账）。本目录只负责「怎么装、怎么改、怎么回滚」。
>
> **范围边界**：这里只管 **Qwen3-1.7B（:20001）与 Qwen3-0.6B（:20002）两个 llama-server**。
> OCR 在 `rapidocr/`（自己的子项目，:20003）；CLIP 嵌入与待做的人脸在 fsembed（:20004，代码来自 231，尚未独立入库）。

## 开发纪律

- **参数只改 `conf/*.env`，不改 unit**。端口 / ctx / ngl / 线程全是 systemd `EnvironmentFile=` 注入的，unit 里不写死任何数字；改完 `systemctl daemon-reload && systemctl restart <unit>`。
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
| **20001** | `hif-llm-17b` | Qwen3-1.7B Q4_K_M | GPU `-ngl 99 -c 6144` | **1900 MiB VRAM** | 语音对话主链路 |
| **20002** | `hif-llm-06b` | Qwen3-0.6B Q4_K_M | CPU `-ngl 0 -t 4` | 79 MiB VRAM（仅 CUDA ctx）+ 1.3 G RAM | 记忆总结 / 意图识别（后台） |

两者**常驻**是 D1 拍板的形态：`llama-server` 没有 `keep_alive`，加载即占显存。空出来的 602 MiB 也没人用，而省下这 1900 只能换来 2.4 s 冷启动，不划算。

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
| `qwen/systemd/hif-llm-17b.service` | `/etc/systemd/system/hif-llm-17b.service` | root:root 0644 |
| `qwen/systemd/hif-llm-06b.service` | `/etc/systemd/system/hif-llm-06b.service` | root:root 0644 |
| `qwen/scripts/deploy.sh` | 不落远端，在原机跑 | — |

> 仓库里叫 `llm-17b.env`，远端叫 `conf/server.env`——`EnvironmentFile=` 指的就是后者，改名会启动失败。

## 四、参数为什么这么配

| 参数 | 值 | 理由 |
|---|---|---|
| `HIF_LLM17B_PORT` | 20001 | 服务身份，主备同号（规划 §2.1） |
| `HIF_LLM17B_CTX` | 6144 | 训练是 40960，刻意只给 6K：显存 3072 里 1900 已被权重+KV 吃掉，再大就把 OCR 的惰性加载挤爆 |
| `HIF_LLM17B_NGL` | 99 | 全部上卡；降到 0 退化成 CPU（37.6 → 个位数 t/s） |
| `HIF_LLM06B_NGL` | 0 | 见纪律第 3 条，上卡必 OOM |
| `HIF_LLM06B_THREADS` | 4 | 2C/4T 满载 |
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
| 200xx 端口为什么这么分、runspace 树、四条 migration、§6 七条硬规矩、§11 验收 | `docs/design/222模型层端口与runspace规划-2026-12-13.md` |
| 四机分工、为什么 222 包日常档、显存/内存账、CLIP 落位 | `docs/design/模型部署计划-2026-12-13.md` |
| 222 上四个 unit 的整体运维（含 OCR / fsembed） | 222 的 `$HIF_ROOT/README.md`（部署侧运维手册，不在仓库） |
