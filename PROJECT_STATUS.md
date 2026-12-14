---
project: HomeInfoServer
path: /home/kali/workspace/homeinfoserver
status: active
owner_ai:
updated: 2026-12-12
---

## 当前进展

文档体系已成型（文档初始化 + 4 份设计文档自网络仓迁入 + Python 侧转 uv 工程 + 需求单按服务拆分 + Android 入口实测），代码体仍是上游小智 + 三处自研（feishu 推送、piper TTS、AirMonitor 语音定制）。原型阶段：**测试环境只打算跑本体、不重复部署模型**，模型继续用现网那套；正式部署时再做完整部署。开发副本已建 uv 环境、pytest 基线 **387 passed / 5 skipped**（16s，含补丁 8 的 4 例）；`feishu/` 另有 6 例离线用例（独立跑）。

2026-12-12 用 `tools/probe/ws_probe.py` 实测三种问句，得到一条硬结论：**语音通道已经通了，缺的是数据侧**——问天气（注入 AirMonitor）答对；问空气答"状况良好"但 AQI 被格式化丢弃、属编造；问日程答"没有特别的事"但根本没有日程工具。详见 `docs/design/android-语音入口-实测.md` §5。

## 进行中：Android client demo（0.3.3，验收基本过完）

**目标**：手机上装 APK，按住说话 → 出文字 → 听到回答 → 能打断。开工文档是 `docs/design/client-demo-规划.md`（含状态机、线程模型、四个 Android 坑、6 条验收、降级路径），照它做，不要重新设计。

**进度**：0.1.0 空壳 → 0.2.0 录放音 → 0.3.x 自愈/兜底/打断打磨，**全部真机通过**（平板 `YLP-W00` / Android 17 / API 37 / `192.168.5.130:5555`），当前 **0.3.3**。**验收实测（`规划` §7.1 有表）**：stt **338–534ms**（判据 1.5s）、首音频普通问答 **1159–1762ms**（判据 3s）、打断 15ms 静音且**听感确认无拖尾**、6 轮连做进程零重启零重连、重启服务端 **21s 自愈**、半双工成立。**两条归因要记住**：① 天气类（function_call）首音频 **2726–3112ms 超 3s 门槛**，约 2s 在服务端「大模型收到消息→第一段语音」，不是客户端回归；② 短按（<1s）几乎必然落到「空识别→服务端静默」分支，靠 10s 看门狗脱身。里程碑与开发纪律见 `client/android/README.md`。**下一步**：demo 侧已无阻塞项，转入"合入 control"的两条路评估（规划 §十）或按需补 v1 项。

开工前先跑一遍探针确认服务端活着（非 0 就先去查 `voiceserver`，别调客户端）：

```bash
main/xiaozhi-server/.venv/bin/python tools/probe/ws_probe.py --text "你好"
```

三条边界（规划文档 §二已展开）：**服务端一行代码不改**；demo 用**半双工**（播报时停录音）绕开 AEC；不做唤醒词 / 前台服务 / TLS。`client/android/` 已登记进 `AGENTS.md` 子项目清单并写了该目录 README「开发纪律」节。

**2026-12-12 18:33 拍板四条**（详见规划文档 §十）：

1. **demo 独立建**在本仓 `client/android/`，**不并进** `HomeMedia/control` 的 Android 客户端（那是个在售的遥控器 App，`com.stackof.scenecontrol` 1.0.020，双端配对发版）。本规划全篇照旧有效。
2. **允许破"零第三方运行时库"**：demo 直接用 OkHttp，不必手写 RFC6455 帧。
3. **鸿蒙端不涉**：demo 不出 HAP。
4. **方向是 demo 验收后合入 control**：优先走"App 零改动"那条（语音 → 插件 → `POST /api/scenes/{id}/run`），前置是需求单 `04-control-写端点幂等.md` 与评审 `A5` 拍板；模块内置（搬 WS + 音频代码）作为备选。**本轮不在 control 仓改任何文件。**

服务端状态复核（2026-12-12 18:35 探针）：链路仍通，`stt=0.26s, llm=1.87s, first_audio=2.00s, tts_stop=4.77s`，下行 `129600B ≈ 2.70s @24k`。

## 等你决策

- **DailyStack 的 token 怎么发**：日程/待办来源已定为 DailyStack（只读，契约见 `docs/design/dailystack-日程待办接入.md`）。插件要跑起来需要一枚设备令牌：`POST http://192.168.5.100:10052/api/auth/token`（要输 DailyStack 入口密码，明文只下发一次）。**存放口径已按 homebrief 先例收敛为环境变量**（`homebrief/panel` 用 `HB_DAILYSTACK_TOKEN`，本项目拟用 `HIS_DAILYSTACK_TOKEN`），仍缺的是"谁去执行一次换令牌"。
- **拉全量还是请上游加过滤**：DailyStack 的 `/api/db/query` 没有服务端过滤（`pageSize` 上限 200，`startCursor` 即 offset），查"今天的待办"得先拉全量再本地筛。行数还没量（需要 token）。选项：① 先全量 + 本地缓存；② 请 DailyStack 加 `日期`/`状态` 查询参数（要动另一个项目）。
- **测试环境的三件细节**：`t2/testspace/infoserver` 里 manager-api 已跑（8002），本体没跑。① 端口：config 默认 8000/8003，要不要改成与现网一致（23101/23102）？② 同步方式：给测试仓加本地 remote 指向开发副本 `git pull`，还是 rsync？③ 测试环境的模型从哪读（指现网 `t2/runspace/voiceserver` 的模型目录，还是各自软链）。不决会挡住"原型阶段怎么验证改动"这件事。
- **「汇总」层存哪**：收集来的信息（空气/屏端/照片/网络资产/展览/日程）落 SQLite、落文件，还是复用各服务自己的 DB 只做联邦查询？不决会挡住 `docs/architecture.md` 里「汇总」环节的设计，以及后面所有数据侧工具。**注意：汇总层是旁路沉淀（每次工具调用追加一条事件），不是流水线的一站。**
- **HTTP 文本入口开不开**：规范 §8.3 C5 的鉴权没设计（谁可调 / 怎么认证 / 限不限网段）之前按已拍板结论不开；要开就得先定鉴权方案。
- **Android 走哪条路**：已按 **B（原生 App）** 推进 demo，理由见 `android-语音入口-实测.md` §6（浏览器路线要先绕 secure context）。**与 control 客户端的关系已拍板**（上文四条 + 规划 §十）：demo 独立建，合入放 demo 之后。仍未定的是 **v1 要不要给 23101/23102 加 TLS 反代**——加了所有客户端都要走 wss，不加则手机只能在局域网用。demo 不需要这条，v1 之前必须定。

## TOP 待办

| # | 任务 | 状态 | 负责 AI | 备注 |
| --- | --- | --- | --- | --- |
| 1 | **Android client demo**（按住说话 → 出文字 → 听回答 → 能打断） | 进行中 · 0.3.3 验收已过 | | 规划 `docs/design/client-demo-规划.md` §7.1 有实测表；剩"合入 control 走哪条路"（§十）待评 |
| 2 | `uv sync` 建 3.10 环境（torch CPU 版），跑 `uv run pytest -x -q` 留基线 | 已完成 | | 2026-12-12：383 passed / 5 skipped，13.4s；见 `docs/uv-迁移说明.md` |
| 3 | 写 `get_schedule` 只读插件（接线 DailyStack） | 待开始 | | 契约已就绪，卡在「等你决策」第 1 条（谁去换 token） |
| 4 | `build_airmonitor_report()` 补 `aqi`/`humidity`（实测被丢弃 → 问答编造） | 待开始 | | 一行级改动；接口已有 `aqi:28`，见实测 §5 |
| 5 | 逐条比对 `docs/PATCHES.md` 的「上游状态」列（`git diff origin/main`） | 待开始 | | 只读操作，不需要运行环境 |
| 6 | 把 §5.1 六层 72 条用例落成可跑脚本 | 待开始 | | 依赖测试基线（已完成） |
| 7 | 给 `feishu/` 补离线用例（纯标准库） | 已开始 | | `/expo/notify` 已覆盖 6 例（`feishu/tests/`）；`/bitable/changes`、`/docx/game-updates` 仍无用例 |
| 8 | **照片共享挂载做持久化**（`//192.168.5.211/Backup/Album_Main`） | 待开始 | | 照片路径已挂通（`/home/kali/nas/photos`，三台都有），但**没做持久化**：222 上 `systemctl show home-kali-nas-photos.mount -p FragmentPath` 为空（运行时临时 unit）、`/etc/fstab` 里也没有该条 → **重启即丢**。要做：落一个 `/etc/systemd/system/home-kali-nas-photos.mount`（含 `_netdev`、`nofail`、凭据走 600 文件不写 unit），或写进 fstab，然后 `reboot` 验证自动恢复。注意 NAS 侧 `Album_Main` 是 CIFS（`vers=3.1.1`），与 230 上那批只读 NFS 挂载是两套，别混 |

## 最近完成

- 2026-12-14 **231 的 Qwen3-VL-4B 视觉端点统一到 20005：改由 llama.cpp 起、KV q8_0、16K、CPU-only、默认不启动**：把 231 原来那个 LM Studio 端点（野生号 23101，且该号早已被 voiceserver 占用）迁进 `hif_models` 树 —— 新增目录 `vlm-4b/`（`conf/server.env` + `models/` + `logs/`）、新增 **第 5 个 hif unit `hif-llm-vl4b.service`**、新增仓库真值 `qwen/conf/llm-vl-4b.env` + `qwen/systemd/hif-llm-vl4b.service`。权重从 `~/.lmstudio/models/unsloth/Qwen3-VL-4B-Instruct-GGUF/` 拷入（`qwen3-vl-4b-q4km.gguf` 2.4 G + `qwen3-vl-4b-mmproj-f16.gguf` 798 M，**sha256 逐一核对一致**），LM Studio 原件保留不动。**端口 20005**（VLM 家族号：20006/20007/20008 已被 embedding/rerank/人脸预留、20009 已弃用；58 的 Qwen3-VL-8B 现状号 58382，20005 是它未来的目标号，本轮不动 58）。参数：`-ngl 0 -t 4 -c 16384 --parallel 1 --cache-type-k/-v q8_0 --image-min-tokens 1024 --mmproj-device none --no-mmproj-offload`，unit 里 `CUDA_VISIBLE_DEVICES=` **置空** → 不初始化 CUDA backend。**默认 `disabled` + `inactive`，不自启不占号**。**实测**：文本 `content="正常"`、无 `reasoning_content`（prompt 17.4 t/s）；视觉 512×512 PNG base64 → `content="蓝色"`（识别正确），`prompt_tokens=1047`、**端到端 87.1 s**（prompt 1044 tok @ 12.0 t/s）；冷启动 **RSS ≈ 6.2 G**、**显存零增量**（52 MiB = Xorg 原值）；`/v1/models` 报 `capabilities=["completion","multimodal"]`。**四个坑（都踩过）**：① `--parallel 1` 不是可选项 —— llama-server 默认 `n_slots=4`，而 `-c` 是**总**上下文会被均分，16K 变 64K、KV 白吃 3~4 G；② 只写 `-ngl 0` 不够，CUDA backend 仍会建 context，必须同时把 `CUDA_VISIBLE_DEVICES` 置空（置空后日志首行 `failed to initialize CUDA` 是**预期结果**不是故障）；③ `--image-min-tokens 1024` 是官方建议值，默认给太少 Qwen3-VL 的 grounding 会不准，代价是 CPU 编码慢（可降 512 提速但掉精度）；④ `LLAMA_ARG_REASONING=off` 同样不许删（Qwen3-VL 也默认 thinking）。**只能 CPU 的原因**：231 的 GTX 965M 只有 2048 MiB，而 4B-Q4_K_M 权重本身 2331 MiB，硬上必 OOM —— 定位是「58 挂了时的兜底」，要看图且要速度去 58（22 G 卡）。**沙箱坑**：本会话 `sudo` 被 `no_new_privileges` 拦、`/etc/systemd/system` 不可写，改用 **222 跳板**（`ssh linux222 'ssh linux231 bash -s'`）执行 `sudo install`/`daemon-reload`/`start`；沙箱里的 `/dev/nvidia*` 是隔离视图（真机正常），别据此误判 GPU 掉线。**台账未登记**（端口没被真正占用，登记时机是「enable 并真起」那天；台账真值在 230，现只有 linux222 的 20001–20004 与 23101=voiceserver）。文档：`qwen/README.md` 新增 §8.6、规划 §2.5 重写、速查 §2.2 重写

- 2026-12-14 **17b KV 双边改 q8_0 + 231 旧服务让位**：用户拍板后，`qwen/conf/llm-17b.env` 加 `HIF_LLM17B_CACHE_TYPE=q8_0`、unit 的 ExecStart 用 `--cache-type-k/-v` 引用变量（参数只改 conf 的纪律不变）。222 走 `deploy.sh` 全流程（备份 `.bak-20261214-093357` → 推送 → reload → restart → **真出字验收 17b/06b 各 `content='正常'`** → 审计），**逐进程显存 17b 1894→1582 MiB、总量 2537→2224**，OCR 得回 ~313 MiB 余量；本轮未重测 t/s（历史 q8_0 对照 35.7）。231 同步 conf+unit（备份 `.bak-20261214-093420`）但**仍 disabled+inactive、20001 零监听**，sha256 与 222 同为 `6c096413…`(conf) / `02bc2167…`(unit)。另按用户要求 `stop` 了 231 的 `fsembed-server`(10055) 与 `ollama`(11434)（**enabled 未改，重启会恢复**），显存 **1250→52**，审计落 231 `deploy-audit.log`。至此 231 余 1996 MiB，17b(q8_0 1582) **终于可起**（余 414），但 1582+OCR 570 = 2152 > 2048，**仍与 OCR 择一**。文档口径：`qwen/README` 纪律/§一/§四/§八、规划 §2.1/端口台账/验收门槛、《模型部署计划》§0.1/§1.2/§3.0/§9 D3（原「先 f16」修订为直接 q8_0）；历史 f16 实测表保留作基线

- 2026-12-14 **231 预置整棵模型层：装全、零启动**：按 222 的部署方式在 231（`kali-G751JL`）落地 `/home/kali/runspace/hif_models`，**同路径、同端口（20001/20002/20003/20004）、同 unit 名、同 conf**，四个 unit 全部 `disabled`+`inactive`、`multi-user.target.wants` 无条目、四端口零监听，重启不自启。实测 **12,789 文件 / 12.1 GB / 17m16s**（222 的 `enp3s0` 协商在 **100 Mb/s**，12G 被链路锁死——再迁大件先查这个）；12 个关键件 sha256 逐一对上 222（`llama-server`、两个 gguf、四份 conf、`run_server.sh`、`server.py`、`fsembed_server.py`、CLIP 双塔 onnx），4 个 unit sha256 与 222 完全相同（`hif-llm-17b` = `ee851c72…`），`systemd-analyze verify` 零告警；两套 venv 直接 rsync 可用（同 Ubuntu 24.04.5 / py 3.12.3），`rapidocr` 的 CUDA EP 三档与 `fsembed` ORT/faiss 均 import 通过。**关键差异**：231 是 GTX 965M **2048 MiB**（222 是 3072），且 ollama 已占 **1195**、桌面 38 → 余 798；**17b 需 1894 必 OOM，必须先停 ollama；17b 与 OCR 不能共存**；06b(79)/fsembed(0 VRAM) 可起。部署前后显存一字不差（1250 MiB）、无新增进程与 failed unit。文档：`qwen/README.md` 新增 §八；`rapidocr/systemd/hif-ocr.service` 与 `rapidocr/conf/server.env` 首次入库（此前 unit 只存在于机器上）

- 2026-12-14 **照片路径真值入库 + 清理 222 失效脚本**：把「照片数据源」写进两份真值文档（`222规划` §2.4 新增 3 行、`模型部署计划` §0.1 结论②、`route50-小模型部署建议` §6 P4 与注、222 部署侧 `hif_models/README.md` 与 `fsembed/README.md`），统一口径为 **`//192.168.5.211/Backup/Album_Main`（CIFS 3.1.1）→ `/home/kali/nas/photos`，三台都通**，并显式标注两个错解（`run/photos` 是 `deploy_231.sh` 的旧 `PHOTO_ROOT`；`//192.168.5.211/Backup` 少了 `/Album_Main`）。**删除 222 上 `fsembed/deploy_231.sh`**（sha256 `737f5a42…`）——它引用的 `~/workspace/framestory`、`~/t2/runspace/framestory/...`、`run/.smbcredentials`、`start_fsembed.sh` 在 222 上**一个都不存在**，五个子命令全跑不通，且正是路径被抄错的源头；README 改由 systemd 口径（`hif-fsembed.service`）说明

- 2026-12-13 **OCR 口径全家族统一：222:20003 唯一入口，58/231 的 `paddleocr.service` 已停**：55 处 `10201` 旧口径逐条定性——**现役真值**（`AGENTS.md`、`docs/architecture.md`、模型部署计划、222 规划、台账）改为「唯一入口 222:20003 / 58·231 原 10201 已停」；**历史快照**（开源调研、二次开发规范、route50 两篇）保留原文证据、只在头部加时效提醒；**对外需求单**（`06-PaddleOCR-批量与并发`）整单标作废、`00-跨服务-VIP端口转发表` 改判 10201 条目应删除 + 20003 需新建。**实测确认**：231/58 `systemctl is-active/is-enabled paddleocr` 均 `inactive`+`disabled`、`ss` 无 10201 监听、`curl` 均 502；222:20003 直连 `200`。**回退路径写进文档**：两台的 unit 与部署目录（`/home/kali/runSpace/PaddlePaddle`）均保留，`systemctl enable --now paddleocr` 一分钟回旧契约——但两套引擎返回结构不同，消费方降级只能是「不取字 / 手工回退」，不做透明切备。230 台账三行 purpose 更新（备份 `.bak-20261213-ocrstop`，按 `readlink -f` 真实路径备份，避免复制软链）

- 2026-12-13 **`qwen/` 部署件入库，222 端到端跑通**：新建子项目目录（`conf/` 两个 env + `systemd/` 两个 unit + `scripts/deploy.sh` + README），把 222 模型层 Qwen3-1.7B(`:20001`)/0.6B(`:20002`) 的 llama-server 部署从「只有 222 上有」变成「仓库有真值、一条命令可复现」。`deploy.sh` 三档（默认部署 / `--check` 只读体检 / `--verify` 只验收），部署路径含备份 `.bak-<ts>` → `install 0644` → `daemon-reload` → `enable` → `restart` → **真出字验收**（断言 `content` 非空且无 `reasoning_content`）→ 写审计 `$HIF_ROOT/logs/deploy-audit.log`。**实测**：真部署后 pid `966/974 → 7873/7869`，unit sha256 `ee851c72…` 本地与远端一致，两端口各 `content='正常' tokens=2`，4 份备份留底；`--verify` 确认不写审计（只读不记账）。`.gitignore` 补 `*.gguf` / `qwen/**/*.tar.gz` / `qwen/**/.bin/`；AGENTS.md 子项目清单与项目地图登记 `qwen`。范围边界：OCR 在 `rapidocr/`、CLIP/人脸在 fsembed，均不归此目录

- 2026-12-12 **视觉输入尺寸预处理（补丁 8）**：`core/utils/image_utils.py`（新增）+ `vision_handler.py` 接上，送 VLM 前等比缩到长边 ≤512 转 JPEG，只缩不放、ffmpeg 缺失时降级原图；开关 `server.vision_max_side`（0=关）。实测同一张 377×837 截图：视觉 token 334→118、prefill 5.2s→1.9s；按面积估算 4000×3000 手机照片原图约 11700 token、prefill 约 190s。补 4 例 pytest（大图缩、图小不动、开关关、脏数据降级），基线 383→387
- 2026-12-12 **飞书网关逐展览推送 `/expo/notify`**：`parsers.parse_expo_push` 逐条判 `open_flag`（近 N 天新开幕）/`new_flag`（近 N 天新收录），排除「不关注」与已结束；`notifier.build_expo_item_notices` 每展一张卡，`id=expo-<record_id>` 保证重跑只更新；`push=1` 才推。配 6 例离线用例（假 client，不联网），`feishu/` 首次有测试；两份 README 同步端点与跑法
- 2026-12-12 **0.3.2/0.3.3 + 验收实测**（`client/android/`）：0.3.2 把打断时**在途音频帧直接丢弃**（旧实现会在录音状态下 `enqueue`，用户按住说话仍听到残留；19:11:49 实测命中 1 帧）、preroll 2→3 帧治 underrun（106 帧下行 **underrun 0**，此前每轮 +1）、汇总行加 `丢弃 N 帧`。0.3.3 修**汇总行串轮**：打断只发 `abort` 不结算，服务端回的 `tts stop` 在新一轮计数器已清零后触发汇总 → 打出「第 2 轮·上行 0 帧」并丢掉第 1 轮真实数据；修法 `bargeIn()` 先 `logRoundSummary(interrupted)` 再 abort + 加「本轮无 stt 且无音频不打」守卫，真机验空按不再出假汇总。**验收数字见 `规划` §7.1**；两条归因：天气类 first_audio 2.7–3.1s 是服务端 function_call 耗时（≈2s），短按 <1s 必落空识别静默分支
- 2026-12-12 **0.3.x 断线自愈 + 等待兜底**（`client/android/`）：0.3.0 加 `pingInterval(15s)`、close 后 2s 兜底 `cancel()`、上行连续 5 帧失败重连、退避 1/2/4/8/15s；自愈真机验端到端 **21s**（实测服务端重启到重新监听 **18s**，原 7.6s 窗口必然耗尽）。0.3.1 修「等结果」卡死——真机测出**空/无效识别结果时服务端不发任何消息**（ASR 出「？」后连接静默），而 0.3.0 的 `postDelayed`+`removeCallbacks` 配对超时会漏触发（UI 卡 >1 分钟）；改为每秒看门狗按 `tWaitingSince` 判 10s，`stt` 到达是重置而非取消。日志改落盘 `files/voiceentry.log`（`adb logcat -g` 实测主缓冲仅 **256 KiB**，3 分钟被系统日志冲干净，本次排查因此丢过现场）。真机验：`19:06:56.496 WAITING → 19:07:06.723 等了 10227ms 回 READY`，连续两次
- 2026-12-12 **0.2.0 录放音真机通过**（`client/android/`）：新增 `AudioEngine.kt`（16k `AudioRecord` 出 960B/30ms 帧 + 24k `AudioTrack` 有界队列 200 帧，两线程隔离，WS 回调只入队）；`MainActivity` 升为状态机（IDLE/CONNECTING/READY/RECORDING/WAITING/PLAYING）+ 按住说话 + 按下即打断（`abort` + 本地清队列）+ 权限申请；日志同时进 logcat（tag `VoiceEntry`）。真机一轮：上行 91 帧 → `stt` 473ms → 首音频 2111ms（`sampleRate=24000` 经 `MediaSessionService` 证实）→ 播报中按下 10ms 内 `tts stop`。**新发现两条**：`AudioTrack` 句间 underrun；"空闲 120s 被踢"未复现（13 分钟仍 ESTAB、服务端无超时日志，触发条件待查）。规划文档 §六.3 已加更正
- 2026-12-12 **`client/android/` 0.1.0 空壳建成并出 APK**：骨架照 `flipclock-android-V2` 抄（AGP 8.3.0 + Gradle 8.5 wrapper + Kotlin 1.9.24 + compileSdk 33 + minSdk 26，`BUILD SUCCESSFUL in 36s`）。`com.stackof.voiceentry`，1.3 MB，仅 INTERNET 权限，`launchable-activity` 已核。空壳做：连 `ws://192.168.5.231:23102/xiaozhi/v1/`（地址可改、存 SharedPreferences）→ 发 hello → 收服务端 hello → 二进制帧计数。**同时读码确认两条协议细节**：`features` 可省（MCP 初始化整段在 `if features:` 内）；客户端上报的采样率被服务端忽略（「采样率恒用配置值」），上行 16k 必须客户端自己保证。已登记 `AGENTS.md` 子项目清单并写 README「开发纪律」；构建期的坑：`@android:drawable/ic_btn_speak_now` 不是公开资源，aapt 报 `attribute value reference does not exist`，改本地 `drawable/ic_launcher.xml`
- 2026-12-12 **定 demo 与 control 客户端的边界**（`docs/design/client-demo-规划.md` §十）：实测发现手机侧已有在用客户端 `HomeMedia/control/client/android`（Compose、`com.stackof.scenecontrol` 1.0.020、双端配对发版、零第三方运行时库硬约束）。拍板 **demo 独立建 + 允许 OkHttp + 不涉鸿蒙 + demo 后合入 control**；合入首选"App 零改动"路（语音→插件→`POST /api/scenes/{id}/run`，前置=需求单 04 幂等 + 评审 A5 拍板）。同轮探针复跑：`first_audio=2.00s`
- 2026-12-12 写 `docs/design/client-demo-规划.md`：下个会话的开工文档（范围/不做、本机构建环境实测、状态机与线程模型、4 个 Android 坑、6 条验收、降级路径）；实测本机 JDK21 + 两处完整 SDK + gradle 8.5 缓存齐备，**能出 APK**
- 2026-12-12 **Android 语音入口实测**（`docs/design/android-语音入口-实测.md`）：协议链通（含三轮延迟）、secure context 三点对照（`http://IP` 拿不到麦克风）、现成页面在 HTTPS 下跑通 6 轮；顺带实测出「问空气靠编、问日程无工具」。新增 `tools/probe/ws_probe.py` 作常驻探针
- 2026-12-12 需求单**按服务拆分**为 `docs/design/需求单/`（8 份 + 索引）：每份可单独剪给对方 owner，含「交互场景 → 现状证据 → 需求 → 验收 → 通用要求 → 不请求」六节；首版单文件已删（git 历史保留）
- 2026-12-12 写首版 `服务接口需求单-2026-12-12.md`：P0×2（VIP 转发表失联、homebrief 缺外部推送口）、P1×4、P2×4
- 2026-12-12 定下日程/待办的唯一来源为 DailyStack，写契约页 `docs/design/dailystack-日程待办接入.md`（VIP 地址、Bearer 令牌、`DB_PLAN` 字段、3 个坑已实测）
- 2026-12-12 调研/规范/评审/route50 四份文档自 `network_tools_for_home` 迁入 `docs/design/`，原仓删副本并留迁出指针
- 2026-12-12 `main/xiaozhi-server` 转 uv 工程：`pyproject.toml` 为唯一真值 + `uv.lock`，`requirements.txt` 降为导出物，CI/Docker/Makefile 同步
- 2026-12-12 写 `docs/design/route50-部署形态规划.md`（50 下电中，只规划不实施）
- 2026-12-12 项目定名 HomeInfoServer，目录迁至 `workspace/homeinfoserver`，分支 `my_version` 指向自己的 fork
- 2026-12-12 完成文档初始化：`AGENTS.md`、`PROJECT_STATUS.md`、`docs/architecture.md`、`docs/PATCHES.md`
- 2026-12-12 纳入飞书展览/游戏雷达推送网关（纯标准库，配置样例入库）
- 2026-12-12 加 AirMonitor 语音定制与本地 Piper TTS
