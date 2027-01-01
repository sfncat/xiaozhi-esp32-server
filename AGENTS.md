# AGENTS.md

HomeInfoServer：以 `main/xiaozhi-server`（小智后端）为入口底座，把家庭内多个自研服务的信息串成**收集 → 汇总 → 处理 → 展示**一条链。
改工具 / 路由 / 提示词前必读 `docs/design/小智二次开发规范.md`；改架构或接新服务前读 `docs/architecture.md`。

> **名词口径（2026-12-18 钉死）**：**HIS** = HomeInfoServer 整个系统；**IH（InfoHub）** = HIS 的信息中心组件（汇总 / 统一查询 / 通知投递闸门 / fact 接入）；**HIS 控制台**（his-console）= **HIS 业务管理台**（**已上线**；状态 / 审计只读可见，写动作按放行登记开放）。定位唯一真值见 `docs/design/HIS定位与名词口径-2026-12-18.md`。

## 怎么跑

Python 侧已转 uv 工程（`pyproject.toml` + `uv.lock` 为唯一真值，`requirements.txt` 是导出物）。开发环境已建好：`main/xiaozhi-server/.venv` = uv 自管的 CPython 3.10.22，**不碰系统 python 3.13**。

```bash
cd main/xiaozhi-server
uv sync --frozen      # 按锁建/更新 .venv（2026-12-12 实测通过）
uv run pytest -q      # 基线见 PROJECT_STATUS.md「测试基线」
uv run python app.py  # 起服务；data/.config.yaml 现在只有一个空 {}，只够跑测试
```

起真服务前：在 `main/xiaozhi-server/data/` 写 `.config.yaml`（**不入库**），AirMonitor 语音定制的样例见 `airmonitor.config.example.yaml`；起来后先看日志「当前支持的函数列表」，再文本直连一条，最后才测语音。依赖细节见 `docs/uv-迁移说明.md`。

客户端（`client/android/`，demo **0.3.3 已真机验**，验收见 `client/android/README.md` 里程碑）：本机能独立出 APK——JDK 21 + `/home/kali/workspace/Android`（platforms 33/36）+ `~/.gradle` 里已有 gradle 8.5 发行版，工程骨架照 `workspace/flipclock-android-V2` 抄。构建 `cd client/android && ./gradlew :app:assembleDebug`；装机 `adb install -r app/build/outputs/apk/debug/app-debug.apk`；范围与验收见 `docs/design/client-demo-规划.md`，**不要重设计**。

已知的坑：

- 改配置改 `data/.config.yaml`，不要改 `config.yaml`；`Intent.function_call.functions` 是**整体替换**不是追加（规范 §4.1 C1）
- `plugin_executor.get_tools()` 用 `list(set(...))`，工具顺序**跨进程启动会变**（同进程内稳定），评测必须记进程启动次数（规范 §1.1 / E10）
- 只装 `sherpa_onnx` 会在 import 时报 `libonnxruntime.so` 缺失——uv 从 sdist 解析不到它的 `sherpa-onnx-core` 依赖，必须在 `pyproject.toml` 显式钉住（已钉，勿删）
- 依赖不能用 `pip install` 改：`uv sync` 会按锁把 venv 复原，`requirements.txt` 会被 `uv export` 覆盖

### 三份代码副本（别改错地方）

| 路径 | 角色 | 规矩 |
|---|---|---|
| `workspace/homeinfoserver` | 开发主副本（git，分支 `my_version`） | ✅ 唯一允许改的地方，提交后仍**不 push**，先给人看 |
| `t2/testspace/infoserver/xiaozhi-esp32-server` | 测试环境（git clone） | ❌ 不在此改码；现状只起了 manager-api（8002，需 mysql+redis），本体未起 |
| `runspace/voiceserver/{xiaozhi-server,piper-tts}`（在 vip100/home-a=230；2026-12-15 自 231 迁入） | 现网部署副本（非 git，unit `voiceserver` / `voiceserver-piper` / `airmonitor-voice-ctl`，**10095/10096/10097**；OTA 10094 已关） | ❌ 只读；模型与实配 `data/.config.yaml` 在这里。LLM 已改走 **222:20001**（Qwen3-1.7B，OpenAI 兼容），本机不再跑 ollama |

## 项目地图

- `main/xiaozhi-server/`：ASR + LLM + TTS + function_call 本体，二次开发主战场。工具链从 `core/providers/tools/` 起读。
- `main/manager-api|web|mobile`：上游智控台，本项目未改；不要顺手动。
- `feishu/`：展览 / 游戏雷达 → HomeBrief 推送网关（纯标准库 + `mosquitto_pub`）。**也是 HIS 唯一通知出口的实现**（`feishu_gateway/notifier.py` 的 `publish()`：HTTP 主路 → 重试 → MQTT 兜底 → outbox + 审计），飞书 / 摩天轮 / 活动速报都从这里出去。
- `motianlun/`：摩天轮演出抓取 + **HIS 侧适配器**（标准接入模式 B：业务零改动，定时调其只读 H5 接口）。产出**一张**聚合卡走 HIS 统一出口；与飞书活动速报靠共享价目表做**跨源比价去重**（谁便宜谁做主）。**另给 IH 落只读快照**（真跑时写 `run/shows-snapshot.json`，抓取不完整不落；IH 用 `http_json` 读成 `shows_motianlun`，两源各留各的事实、裁决仍只此一份）。
- `piper-tts/`：本地 TTS，OpenAI 兼容薄包装，给 `core/providers/tts/openai.py` 用。
- [`docs/design/222模型层部署真值.md`](docs/design/222模型层部署真值.md)：**222 模型层（20001–20005）唯一真值**（Qwen3-1.7B/0.6B、RapidOCR、FS Chinese-CLIP、FS InsightFace 人脸 + FS 最新模型落位/资源账）；改 222 模型、端口、配置前先看它。旧规划/部署计划/启停速查/route50 文档已移入 `docs/design/history/`，只作历史参考。
- `rapidocr/`：本地 OCR（`/ocr` REST + `/mcp` 同端口）。**全家族唯一入口 = `192.168.5.222:20003`**；58/231 的原 PaddleOCR `:10201` 已于 2026-12-13 停止（unit 仍留着，可回退）。**仓库副本在此，部署副本（venv/模型/日志）在 222 `runspace/hif_models/rapidocr`**，改代码先改仓库再同步。
- `qwen/`：222 模型层的 Qwen3-1.7B（`:20001` GPU）/ 0.6B（`:20002` CPU）两个 llama-server 的部署件（conf + systemd unit + 落地脚本）。**权重与 llama.cpp 二进制不入库**，只在 222 `runspace/hif_models/`；装/改/回滚一律走 `qwen/scripts/deploy.sh`。
- `dailystack-bridge/`：DailyStack 日程（DB_PLAN）/ 待买（DB_SHOPPING）增量订阅器。**不改 DailyStack**：**SSE 订阅为主通道**（`/api/sync/events?since=<seq>`，每**订阅**一条连接，DS 原生就有、HIS 当客户端连即可）+ **pull 兜底**（`/api/sync/pull`，60s 一轮，HA 切备时推送推不过来靠它补洞）。HIS 侧持久化位点 + JSONL 事件 + 审计；凭据走 `HIS_DAILYSTACK_TOKEN`。零依赖、标准库。**2026-12-14 已上线**（unit `his-dailystack-subscriber.service`），**2026-12-15 迁到 vip100/home-a**（与视图、控制台、HB 同机；状态目录 `runspace/homeinfoserver/instances/his-dailystack/run`）。**帧只当闹钟**：落盘内容一律来自 pull，别改成直接落帧。**2026-12-15 按 DS 指南 v1.4 只订 `PLAN_TODO`**（`?kind=todo`，**不订记录类**）：请求带 `kind` + 客户端再过滤一次（DS 在 scope 没配 `kindLimits` 时会丢弃显式 `kind`）；游标改按**订阅标识**存（`库ID?kind=todo`），旧「裸库 ID」位点会被继承、旧 key 保留可回退。详见 `dailystack-bridge/README.md` §2.3。
- `schedule-view/`：HIS 日程/待买**只读视图服务**（**`http://192.168.5.100:10091`**，2026-12-15 自 231:10069 迁到 vip100/home-a），给展示层（HB）消费。读 `dailystack-bridge` 的事件流，**按 seq 折叠成当前状态**再出 HTTP；另有与 DS 同款的 **SSE 订阅端点 `GET /api/schedule/events?since=<seq>`**（change 帧当闹钟、客户端收到后拉 `/api/schedule` 快照并按 `latest_seq` 对齐，replay 上限 256 发 gap、10 分钟 bye、30s ping）。**不连 DS、不持 DS 凭据**（只读本地已落盘的文件）。**2026-12-15 已上线**（vip100，unit `his-schedule-view.service`，凭据 `/etc/his-view.env` 600，端口已登记台账）。**口径在服务端做完**：什么算待办/什么算完成只在这里判（照 DS 网页端 `mergePlan()`），展示层不复制 —— 否则同一件事两处分叉。
- `airmonitor-view/`：HIS 侧 AirMonitor 只读视图（**`http://192.168.5.100:10092`**，2026-12-15 自 231:10071 迁入），把 AM 三个免 token 端点归一成 HB 同构 shape；unit `his-airmonitor-view.service`，凭据 `/etc/his-am-view.env` 600。
- `info-hub/`：**HIS 信息中心（正式生产，HA 纳管）**——统一只读查询 + 受控投递/写闸门 + fact 接入 + 变更门铃 + 本机管理接口；生产 `127.0.0.1:10098` 随 VIP 启停，凭证走 env、`run/` 不入库。**现状与契约唯一真值见 `info-hub/README.md`**，对外对接看 `docs/design/IH对接指南-消费方-只读查询-2026-12-19.md` 与 `IH对接指南-生产者-推fact事件-2026-12-18.md`，版本演进见 `CHANGELOG.md`；两条硬纪律：**SSE 帧只当闹钟**（内容回拉快照，别改成直接落帧）、**预设名与消费方白名单是对外契约**（改名/下线/收窄先走对接指南 §11）。
- `xiaoyi/`：小蚁运动相机**独立能力服务**（拍照 / 录像 / 直播，REST + MCP 双接口，与 HB/HIS 解耦、双方按同一套接口消费）。**AP 模式 + Pi 桥接架构**：相机常驻 AP（192.168.42.1，RTSP 默认常开）→ pi30 台架 wlan1 join → MediaMTX 转发（:8554/:8888/:8889）+ FastAPI/fastmcp 封装（`pi30:/home/kali/camera-service/`，unit `mediamtx`/`camera-api`，:8100）；网页直播 `http://192.168.5.30:8100/live/view`。**STA 模式 / web CGI 控制 / App 扫码三条路已证死（固件驱动层缺陷），勿重试**——相机身份/配置卡用法/纪律见 `xiaoyi/README.md`。台架已通，**上线部署待办**（单机模式，HA 漂移不适用）。
- `deploy/vip100/`：**生产部署件**（unit 模板 + timer/drop-in + **同步清单 `sync/`** + 实例配置样例 + 回滚步骤，不含凭据）。HIS 全链当前跑在 vip100：**10090 控制台 / 10091 日程视图 / 10092 AM 视图 / 10093 飞书网关**（只绑 127.0.0.1）。**2026-12-15 整族（含语音 10095-10097、订阅器）纳管 mode=ha 双机**：unit 双机 disabled 随 VIP 漂移，同步清单在 `sync/*.env`，timer/drop-in 在 `systemd/`，见 README §10。
- `tools/probe/`：链路探针。`ws_probe.py` 用协议直接驱动服务端（裸 PCM，等价非 ESP32 客户端），改完 30 秒验一次；用法见该目录 `README.md`。
- `client/android/`：Android 语音入口 demo（`com.stackof.voiceentry`，Kotlin + OkHttp，单 Activity + XML）。按住说话 → 出文字 → 听回答 → 能打断；验收与状态机照 `docs/design/client-demo-规划.md`，协议照 `docs/design/android-语音入口-实测.md`。**demo 独立建，验收通过后再合入 `HomeMedia/control` 的客户端**（规划 §十），本目录不登 dl、不进 control 签名族。
- `docs/`：本项目现行文档（索引见 `docs/design/README.md`，设计唯一真值在 `docs/design/`）；`docs/uv-迁移说明.md` 记依赖管理，`docs/PATCHES.md` 记上游补丁；**上游原始文档与过时文档已归档到 `docs/history/`**（含 `upstream/` 与 `design/history/`），不作现状依据。
- `.tmp/`：草稿与调试日志（gitignore）。

### 子项目清单

进任一子项目前先读其纪律入口的「开发纪律」节；根约束与子项目纪律冲突时取更严者；新子项目入库前**必须**先登记此表并写纪律节。

| 简称 | 正式名称 | 目录 | 版本命名空间 | 纪律入口 |
|---|---|---|---|---|
| xiaozhi | 小智后端二次开发主体 | `main/xiaozhi-server/` | 跟上游 commit，不自建版本号 | `docs/design/小智二次开发规范.md` |
| manager | 上游智控台（api / web / mobile） | `main/manager-*` | 上游 | `main/README.md`（本项目不改） |
| feishu | 展览 / 游戏雷达推送 **+ HIS 唯一通知出口** | `feishu/` | 无 | `feishu/README.md`「开发纪律」 |
| motianlun | 摩天轮演出 → HIS 通知适配器 | `motianlun/` | 无 | `motianlun/README.md`「开发纪律」 |
| piper | 本地 TTS 包装 | `piper-tts/` | 无 | `piper-tts/README.md`「开发纪律」 |
| rapidocr | 本地 OCR 服务（REST + MCP 单端口） | `rapidocr/` | 无 | `rapidocr/README.md`「开发纪律」 |
| qwen | 222 模型层 Qwen3 LLM 部署（llama-server ×2） | `qwen/` | 无（跟 llama.cpp b13171） | `qwen/README.md`「开发纪律」 |
| dailystack-bridge | DailyStack 日程/待买增量订阅 | `dailystack-bridge/` | 无 | `dailystack-bridge/README.md`「开发纪律」 |
| schedule-view | 日程/待买只读视图（给展示层消费） | `schedule-view/` | 无 | `schedule-view/README.md`「开发纪律」 |
| airmonitor-view | AirMonitor 只读视图（给展示层消费） | `airmonitor-view/` | 无 | `airmonitor-view/README.md`「开发纪律」 |
| info-hub | HIS 信息中心（**正式生产/HA 纳管**；统一查询 + 受控投递/写闸门 + 管理接口/页面签发令牌） | `info-hub/` | 无 | `info-hub/README.md`「开发纪律」 |
| his-console | HIS 业务管理台（**已上线**；信息流七页 + 运维巡检；写动作按放行登记开放） | `his-console/` | 无 | `his-console/README.md`「开发纪律」 |
| xiaoyi | 小蚁相机独立能力服务（拍照/录像/直播，REST+MCP） | `xiaoyi/` | 无（跟部署） | `xiaoyi/README.md`「开发纪律」 |
| voice | Android 语音入口 demo | `client/android/` | 自建 `0.x`（demo 用，不进 dl） | `client/android/README.md`「开发纪律」 |

非代码目录：`docs/`（现行文档 + `history/` 归档）、`deploy/vip100/`（生产部署件，不含凭据）、`.tmp/`（过程产物）。

## 硬约束

- **文件落位硬纪律**（2026-12-27 拍板）：本项目文件一律放本项目工作区（`workspace/homeinfoserver/`）内，临时文件放项目内 `.tmp/`（已 gitignore）。**未经用户明确允许，不得在任何项目外目录新建或写入文件、目录**（含 `scp`/`rsync`/`ssh`/`mkdir`/`cat >`/heredoc/脚本/模型/日志/备份/临时产物），尤其是 230 / 212 / 231 / 222 等远程主机的 `/home/kali/` 顶层。任何项目外落盘需求（部署 / 同步 / 抓取 / 调试等）**必须先提出**（目标路径、内容、理由），获准后才执行；按既有部署规范（如 `deploy/vip100/`）执行时也只能写规范已定义的受管目标，不得顺手新增规范外文件。拿不准就问。
- **上游改动一律三段式**：最小侵入 + `config.get(...)` 开关 + 注释四要素（现象 / 实测数据 / 为什么这样改 / 开关名），并在同一次提交里补 `docs/PATCHES.md` 一行。未登记 = 未完成。
- **工具名跨源全局唯一**。MCP 与插件重名会**静默顶掉**（只留一行 warning）。现有名单不要手抄：`grep -rc "^@register_function(" main/xiaozhi-server/plugins_func/functions/*.py`。
- **新工具先定路径**（插件 / MCP，判据见规范 §3.0）；**写操作只能走插件**，且必须先过 A/B/C 分级 + 闸门；W8 故障注入用例没过之前不许上线。
- **所有 IP / 端口 / 域名一律配置化**（插件 `config.get`、MCP `.mcp_server_settings.json`、独立脚本环境变量），不限于插件/MCP，含 cron 与子项目；写死地址等于把一次配置变更升级成一次上线（规范 C10）。
- **凭据走受管位置**（unit `Environment=` 或 `/etc/<biz>.env` 600）；不得写进 `data/.config.yaml`、`.mcp_server_settings.json` 的 `headers`/`env`，也不得入库。**登记例外（2026-12-20 拍板）**：IH 页面签发的读令牌与送数据令牌存 IH 本地库哈希（`info-hub/tokens.py`，明文只在签发响应出现一次，库不入库）；管理令牌 / 推送令牌 / 飞书密钥 / 管理台口令仍只在环境文件。
- `main/xiaozhi-server/data/`、`.env`、`.tmp/` 不入库；改 `data/` 下文件**前后各备份一次**（含 `.mcp_server_settings.json`）。
- **会改变生产状态的动作必须留审计日志**：时间 + 来源/经手 + 动作与参数 + 结果，失败也记，落持久路径（禁 `/tmp`）；只读 `status`/`probe` 不写。
- 工具结果不许把长 JSON 塞给模型：能 `RESPONSE` 就不 `REQLLM`，`REQLLM` 的 result ≤500 字符（规范 §3.4 / §3.7）。
- 不新增依赖、不升级 `pyproject.toml` 里的锁死项；加依赖只能 `uv add`（同时提交 `uv.lock`），并说明现有工具为什么不够用。`requirements.txt` 是导出物，改它无效。

## 完成的定义

1. `cd main/xiaozhi-server && uv run pytest -x -q` 全绿（基线见 `PROJECT_STATUS.md`「测试基线」；`feishu/` 用例另跑，见该目录 README）。环境问题写清卡在哪个依赖，不要写"应该能过"。
2. 改了工具 / 提示词 / 路由 → 跑规范 §5.1 六层用例里受影响的层，记录进程启动次数与工具顺序；只改文档且不改行为时写一句"本轮未跑评测"。
3. 自查**完整 diff**（含未跟踪的新文件），**连续两轮无新增改动才停**；每改一次重新计数；五轮不收敛就在提交说明里明说卡在哪。
4. **提交前最后一次改动之后必须再跑一次测试** —— 哪怕改的只是测试文件本身。
   （2026-12-14 23:03 那次踩过：跑完 25 次 → 又改了一次 E2E 用例 → 直接提交，那次改动引入了
   `IndentationError`，直到下一轮 `pytest` 才暴露。）
5. 用户可见行为有变化 → 补一条 pytest 用例（规范 D8）。
6. 端点 / 端口 / 配置项有变 → **同一次提交**里改文档（规范 C6）。

## 不确定的时候

- 删或覆盖 `main/xiaozhi-server/data/` 下任何文件、删一条已有补丁、改上游公开接口（`register_function` 签名 / `ToolExecutor` 的三个方法）→ **先停下来问**。
- 新增依赖、改 Docker / 部署物、发版或推镜像 → 先说明理由，等确认。
- 要动 `main/manager-*`，或推翻 `docs/design/` 里已拍板的结论（A3/A5/A6/A7）→ 先问。
- 测试失败但看起来与本改动无关：先确认基线，不要为了让测试变绿而改测试。

## 工作产物位置

- 设计 / 调研 / 规范：`docs/design/`（入库；索引见该目录 `README.md`，过时文档进 `docs/design/history/`）。
- 上游原始文档与归档：`docs/history/`（整组保留相对链接，不作现状依据）。
- 一坑一文件：`docs/notes/YYYY-MM-DD-主题.md`（首条真实的坑出现时再建目录）。
- 草稿 / 原型 / 调试日志：`.tmp/`（gitignore）。
- **功能变更记录：根目录 `CHANGELOG.md`**（按 IH 版本 / HISC 期次 / 部署事件分块，最新在上）——功能变更、修复与上线只记这里；**`PROJECT_STATUS.md` 只记当前最新进展、待办与待决策，不记变更流水**；部署执行与回退细节见 `deploy/vip100/README.md` §11，实现细节见 `git log`。

## 维护本文件

新规则先判影响范围：影响几乎每个任务放这里，只影响某目录放最近的子目录 `AGENTS.md`（或该子项目 README 的「开发纪律」节）。
能由测试或检查拦住的规则，从这里删掉，只留一句指路。

<!-- design-system:begin -->
## 视觉规范（日常栈设计规范 v1.5 · 强制）

本项目 UI 遵循「暖纸面 + 编辑排版」规范，完整版见 `../design-system/DESIGN.md`（DESIGN.md / USAGE.md）。

**动手前先引三个文件**（按此顺序），并在 `<head>` 声明 favicon：
```html
<link rel="stylesheet" href="../design-system/tokens.css">
<link rel="stylesheet" href="../design-system/fonts.css">
<link rel="stylesheet" href="../design-system/base.css">
<link rel="icon" type="image/svg+xml" href="favicon.svg">
```
拷贝 `favicon.svg` 换成本站名首字（多站禁止复用同一个字，禁止 emoji）。

**铁律（不写死数值，一律 var(--*)）**
1. 底色 `var(--paper)`、卡片 `var(--card)`、正文 `var(--ink)`、次级 `var(--muted)`、边框 `var(--line)`。
2. 主色 `var(--plum)`，一屏只留一个 `.btn.primary`；`--terra` 是 focus/进行中，不作主按钮、不作正文。
3. 圆角只有 22 / 12 / 11 / 99px（走 `var(--radius*)`）；阴影只有一层 `var(--shadow)`。
4. 字号 15/13/11/10 阶梯（走 `var(--fs-*)`）；标题 `var(--font-display)`（宋体，≥24px），正文 `var(--font-body)`。
5. 骨架四件套：纸底 + 22px `.panel` + `.eyebrow` + 宋体 `h1`；控件用 `.btn` / `.field` / `.input` / `.alert`；图标统一 SVG `.icon`（20px / 1.8 描边）。
6. 每站配 `favicon.svg`；主题切换走 `data-theme` + `localStorage` + `meta[name=theme-color]` 三件套，主题清单与色值映射一一对应。

**禁止**：纯黑/纯白大面积底、科技蓝紫渐变、玻璃拟态（backdrop-filter）、霓虹、三层以上阴影、复制粘贴 token 色值、用 emoji 当图标。

**自检**：改完必须跑 `python3 tools/design_guard.py .`（ERROR 为 0 才算完成；`--strict` 会让 WARN 也阻断）。
<!-- design-system:end -->
