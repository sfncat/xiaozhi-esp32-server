# 本地 AI 统一入口 / 语义分流 Agent — 开源调研

> 调研日期：2026-12-10（第七版修订 2026-12-12）
> 阶段：调研选型，不开发
> 版本：**第七版**（A6 OCR 走 REST、A7 58381/58382 常驻已拍板；**含两处旧结论撤回**，修订史见文末 §9）
> 配套文档：**`小智二次开发规范.md`**（改造与业务接入的约定，v4）
> star / 许可 / 活跃度数据来自 GitHub API 实测（2026-12-10）
> 自研项目接口形态来自代码实读（2026-12-10），**代码引用钉在小智 commit `4095993`**（浅克隆唯一提交）
> 58 / 231 的部署形态为 2026-12-12 实测（含 SSH 登录 58 读进程、unit、crontab、`model-ctl.sh`）
> 修订原则：引用一律用「节号 + 原句」做锚点（本仓 `AGENTS.md` 规矩），本文档已清除全部 `L<行号>` 式互引用
> **⚠️ 时效提醒（2026-12-13 补）**：本文中 OCR 的 `58:10201` / `231:10201` 是**调研当时的实测快照**。2026-12-13 起两台的 `paddleocr.service` 已 `stop`+`disable`，**OCR 全家族唯一入口改为 `192.168.5.222:20003`**。下文出现的 10201 一律按历史快照读，不要再照它配置。

---

## 0. 结论摘要（现状视图）

> 本节只写**现在算数**的结论。第一至三版的修正过程见文末 §9「修订史」。

| # | 结论 | 状态 |
|---|---|---|
| 1 | **MQTT 工具层不需要写**。AirMonitor 和 homebrief 的 MQTT 控制面**都已经有 HTTP 镜像**（`/api/overview`、`/panel/config`、`/panel/cmd` 等）。网关只对接 HTTP，MQTT 留在后端 | 已定 |
| 2 | **统一入口不必新造**。`xiaozhi-esp32-server` 本身就是 ASR + LLM + TTS + function_call 的完整入口，且其 function_call 已在调 AirMonitor 的 HTTP API。要做的是**把工具集从 1 个扩到 N 个**，二次开发总量约 490–520 行（§2.3.6） | 已定 |
| 3 | **语义召回层已存在**。framestory 的 `fsembed_server`（chinese-clip + faiss，10055）提供 `/search/image`、`/search/text`、`/embed/*`。**但它能否当 L1 路由的 encoder 尚属未验证**——真正的风险不是接口兼容，是意图区分度（§8） | **未验证** |
| 4 | **「大模型不适合做入口路由」目前没有证据**。此前引用的金丝雀是安卓权限领域知识题，考的是判脑/召回位选型，**与工具路由无关**；且 125B 的 `tool_calls` 项在基准里是**通过**的（§2.1） | **未验证** |
| 5 | **评测方法论已写好但从未跑过**。`AirMonitor/docs/语音控制-方案文档.md` §5.1 设计了 L1–L6 六层 72 条用例与判据，但 §5.0「遗留」仍列「② LLM 档位待判定」，**无任何结果表** | **未执行** |
| 6 | **真正的瓶颈不是接口缺失，是鉴权缺失 + 读写混放**。自研服务多数无有效鉴权；写操作和只读查询经常同前缀。这两条是网关设计的核心约束（§5.1/§5.2） | 已定 |
| 7 | **`mcp_endpoint` 不是接内部服务的路径**。小智在其中是**客户端**，对端是需单独部署的 `mcp-endpoint-server`。接内部 HTTP 应走 **`server_mcp` + `.mcp_server_settings.json`**（§1.4） | 已定 |
| 8 | **工具分组是扩量的技术前提**——但必要性依据目前是**推测**。「1.7b 多工具会退化」的实测归因是 `get_lunar` 的**长描述**，不是工具数量（§3.1） | **依据待补** |
| 9 | **L1 语义路由没有干净插入点**。`intentHandler.py` 对 `function_call` 模式硬短路，`detect_intent` 根本不调用。推荐插在 `startToChat`（§2.3.4①） | 已定 |
| 10 | **改造模式已验证可行**。现网已有 5 个文件的本地补丁（打补丁 + config 开关 + 注释记录实测依据） | 已定 |
| 11 | **两个缺陷需先修，但严重度已降级**。工具顺序**跨进程启动**会变（同进程内稳定）、全局注册表被就地污染。前者影响「跨启动可比性」而非「同轮评测不可信」（详见规范 §1） | 已定（降级） |
| 12 | **插件 vs MCP 不冲突，本来就并存**。`UnifiedToolHandler` 同时注册 5 类执行器，按业务特性选路径；判据 = 延迟敏感度 × 副作用 × 复用需求（§3.4） | **已拍板** |
| 13 | **写操作不是一律排除，而是三级准入**。「语音/文本确认后由模型触发」不算 `control/AGENTS.md` 禁止的"新增触发方式"；该硬约束改为从严准入 + 人工确认 + 按业务场景逐项判断（§3.3） | **已拍板** |
| 14 | **58 的实际部署与上游文档不一致**。15441（文档记的 VL-8B 看图）未运行——但**这不是文档过期，是设计如此**：`model-ctl.sh` 明确写「dgpu = 独显 VL-8B（:15441）——与 Strata 互斥（抢 2080Ti 显存）」，而开机组合是 `boot = strata + igpu`。VL-8B 跑在 **58382 核显 Vulkan**（§1.3 / §7） | **实测更正** |
| 15 | **两个 GPU 端点的 `tool_calls` 都实测通过**（58381 / 58382 均正确产出工具调用）。但 58381 默认开 thinking（烧 16 reasoning tokens）、prefill 偏慢（`9.67 ms/token`）——30 个工具声明下会线性放大（§2.1） | **实测补证** |
| 16 | **58381 / 58382 已常驻**（用户拍板 + 实测确认）：58 的 crontab 有 `@reboot sleep 60 && model-ctl.sh start boot`，当前两个进程已连续运行 15h45m。**但没有 systemd unit**——只有 `paddleocr.service` 一个 unit，模型全靠 `setsid nohup` 裸跑，崩溃不重启（§2.2.1） | **已拍板 + 实测** |
| 17 | **OCR 同时提供 REST 与 MCP 两条路**（用户确认 + 实测）：`/ocr`（multipart）与 `/mcp`（FastMCP streamable-http）同进程同端口。**因此它不属于「必须走 MCP」**——§3.4 判据要收窄为「仅提供 MCP 时才必须」。且 OCR **后续会搬迁**，端点必须配置化（§3.4 / §8.2） | **已拍板 + 实测** |
| 18 | **OCR 的 MCP 工具本身有缺陷**（实测）：描述 **509 字符**（远超规范 §3.2 的 80 字符上限，且 MCP 描述**无法从配置覆盖**）、5 个参数、错误被 `mask_error_details=True` 吞成一句 `Error calling tool 'ocr'`。走 REST 反而更可控（§3.4 / 规范 §3.7 M10） | **实测补证** |

---

## 1. 自研资产盘点

### 1.1 服务清单（全部自研）

| 服务 | 端口 | 域名 | 栈 | 鉴权 | 读写 |
|---|---|---|---|---|---|
| AirMonitor web | 10057 | `am.669915.xyz` | FastAPI + paho-mqtt + SQLite | 大部分无；linkage 有 token | 读多，写涉及**空调新风** |
| homebrief panel | 10060 | `hb.669915.xyz` | FastAPI + paho-mqtt + httpx | **无** | 读多，写涉及**屏端行为** |
| framestory sync | 10054 | `fs.669915.xyz` | 纯 stdlib 零依赖 | 设备 Bearer / 管理 cookie | 设备侧写元数据 |
| framestory fsembed | 10055 | `embed.669915.xyz` | stdlib + onnxruntime-gpu + faiss | token 空=不校验 | 检索只读，`/index/add` 写 |
| HomeMediaServer | 10051 | `pw.669915.xyz` | 纯 stdlib 零依赖 | **token 空=无鉴权** | 读多，`/api/scan` 重 IO |
| control | 10065 | `mc.669915.xyz` | 纯 stdlib 零依赖 | **无**（仅 CSRF） | **物理世界写入最重** |
| HomeMedia/iptv edit | 10063 | — | stdlib | 无 | 写会**重启 rtp2httpd** |
| HomeMedia/iptv xh_proxy | 10067 | — | stdlib | 无 | 只读（302 跳转） |
| ha-toolkit | 10050 | `ha.669915.xyz` | stdlib | 密码空=**免鉴权** | **全网级开关** |
| netinv | 10059 | `hn.669915.xyz` | stdlib + PyYAML | **无** | 读多，写改 yaml |
| download | 10070 | `dl.669915.xyz` | stdlib + SQLite | 管理面免口令，上传有 token | 写涉及发版 |
| voice_ctl | 23104 | — | stdlib | `X-Voice-Token`（fail-closed） | **起停 systemd + 卸载模型** |
| piper-tts | 23103 | — | FastAPI | 无 | 纯计算 |
| xiaozhi-server | 23101 HTTP / 23102 WS | — | Python 3.10 + uv | `auth.enabled=false` | AI 入口 |
| localmodel（推理） | 58381 / 58382 | `192.168.5.58` | Strata engine / llama-server | 无 | 纯推理 |
| PaddleOCR（**双协议**） | 10201（**将搬迁**） | `192.168.5.58`（另有 `192.168.5.231` 同版） | FastMCP（PP-OCRv6）+ REST | 无 | 纯计算 |
| QNAP MCP | 21042 | `192.168.5.210` | 外部既有 | Bearer | 有对接记录 |

MQTT broker 全局一套：`192.168.5.100:10066`（VIP，随 fencing 漂移）。

### 1.2 无服务端的项目

| 项目 | 形态 | 缺口 |
|---|---|---|
| flipclock-android-V2 | 纯 Android 客户端 | 唯一接口是设备侧入站 webhook（10058），**不校验路径、无鉴权**。要纳入网关需先补服务端接口 |
| net-watchdog | 纯 shell + 静态日志页 | 只能经 ha-toolkit `/api/netwatch` 间接控制 |
| localmodel | 无自研服务 | 只有 OpenAI 兼容推理端点，直接当模型后端即可 |
| launcher_mod / channels / localdevice | smali 改造 / 脚本 / 文档 | — |

### 1.3 已有的 AI 资产（不要重造）

| 资产 | 位置 | 现状 |
|---|---|---|
| **xiaozhi MCP 客户端（server_mcp）** | `data/.mcp_server_settings.json` | 上游支持 stdio / sse / streamable-http 三种传输，**现网无此文件**。**这才是接内部服务的主路径** |
| **xiaozhi MCP 接入点（mcp_endpoint）** | `ws://host:8004/mcp_endpoint/mcp/?token=` | **需额外部署 `mcp-endpoint-server` 独立服务**（见 §1.4 修正）。小智在其中的角色是**客户端**，不是服务端 |
| **xiaozhi MQTT 网关** | `server.mqtt_gateway` | 上游支持，**现网未启用** |
| **fsembed 向量检索** | 10055 | chinese-clip + faiss，`/search/image` `/search/text` 可用 |
| **fsai VLM 端点池** | framestory `server/fsai/` | `ai_endpoints` 表 + 预设池，只存 key 文件路径不存字面值；夜批跑图说 |
| **ASR + LLM + TTS 闭环** | voiceserver | SenseVoice-small + Ollama qwen3:1.7b + piper |
| **推理端点** | 58（实测 2026-12-12） | 58381 = Strata `qwen3.8-flash-next-iq3_xxs`（Qwen3.8-Flash-Next 125B，IQ3_XXS pack；`server.py` PID 3336 + engine PID 3349 **RSS 50.8 GB**；2080Ti 21,239 / 22,528 MiB）<br>58382 = `qwen3-vl-8b-igpu`（Qwen3-VL-8B Q4_K_S，**核显 Vulkan1**，`-np 2 --kv-unified-per-slot 16384 -ngl 99`，llama-server PID 3465，RSS 760 MB）<br>**两个端点均已常驻**（§2.3）；**15441 未运行是设计如此**——`model-ctl.sh` 注明「dgpu = 独显 VL-8B（:15441）——与 Strata 互斥（抢 2080Ti 显存）」，开机组合是 `boot = strata + igpu` |
| **OCR 服务（双协议）** | 58:10201（实测 2026-12-12，**后续会搬迁**） | PaddleOCR PP-OCRv6（profile `fast`，`enable_mkldnn=false`，CPU 16 线程），`server.py` PID 2555，RSS 402 MB。**同一进程同一端口同时提供两条路**：<br>① REST `POST /ocr`（**multipart 字段 `file`** + form `output_mode`）<br>② MCP `/mcp`（FastMCP，streamable-http，`tools/list` 暴露 1 个 `ocr` 工具）<br>另有 `GET /health`（自报 `mcp_endpoint` 与 `rest_endpoints`）。**231 上跑着同一份 `server.py`（md5 `4921546…`，CPU 8 线程）**，`localmodel` 文档里无任何记载 |

> **xiaozhi 已经在做"统一入口"这件事**：它的 function_call 已经在调 AirMonitor 的 HTTP API（`get_weather` → `/api/forecast/latest`）。你要做的不是从零建入口，而是**把它的工具集从 1 个扩到 N 个，并把 MCP 能力打开**。

> **【已拍板】58381 / 58382 会常驻**（用户确认，2026-12-12）。实测依据：58 的 crontab 有 `@reboot sleep 60 && /home/kali/workspace/localmodel/model-ctl.sh start boot`，两个进程已连续运行 **15h45m**。**但常驻靠的是 crontab + `setsid nohup`，不是 systemd**——`systemctl list-units` 里与模型相关的 unit **一个都没有**（只有 `paddleocr.service`），意味着**崩溃不重启、无依赖顺序、无日志归集**。详见 §2.2.1。
>
> **【更正】15441 未运行不是文档过期，是互斥设计**。此前把这条写成「上游文档与现网不一致」是错的——`model-ctl.sh` 开头就写明三档关系：`igpu`（58382 核显，不占 2080Ti，可与 Strata 共存）/ `dgpu`（15441 独显，**与 Strata 互斥**）/ `strata`（58381），而 `boot = strata + igpu`。所以 **15441 停着是正确状态**，不是部署漂移。照上游 `58-models-INDEX.md` 写「15441 → Qwen3-VL-8B 看图」仍会连错端口，但原因从「文档过期」改为「文档没写互斥关系」。
>
> **【已拍板】OCR 同时支持 API 与 MCP**（用户确认）——实测 `GET /health` 自报 `{"mcp_endpoint":"/mcp","rest_endpoints":["/ocr"]}`，两条路同进程同模型实例。**因此 §3.4 的「第三方现成 MCP server → 必须走 MCP」对它不成立**，判据已收窄为「仅提供 MCP 时才必须」。且 **OCR 后续会搬迁**，所以**端点地址必须配置化，不能写死进插件或 `.mcp_server_settings.json` 的注释里**（§8.2）。
>
> **【实测缺陷】OCR 的 MCP 工具本身不适合直接接小智**：`ocr` 的 `description` 长 **509 字符**（规范 §3.2 上限 80，且 MCP 描述**无法从配置覆盖**），带 5 个参数（`input_data` / `output_mode` / `file_type` / `return_images` / `runtime_params`），且 server 开了 `mask_error_details=True`——任何失败都只回一句 `Error calling tool 'ocr'`，**看不到原因**。走 REST 反而能把描述压到 80 字符内、把错误文案握在自己手里（§3.4）。

### 1.4 【修正】MCP 接入点的方向性 —— 第二版说法有误

第二版摘要写"上游自带 MCP 接入点"，**这个说法不准确**。读代码后的真相：

| 组件 | 小智的角色 | 对端 | 现网状态 |
|---|---|---|---|
| `server_mcp`（`core/providers/tools/server_mcp/`） | **MCP 客户端** | 任意 MCP server（stdio 子进程 / sse / streamable-http） | 未配置（无 `data/.mcp_server_settings.json`） |
| `mcp_endpoint`（`core/providers/tools/mcp_endpoint/`） | **也是 MCP 客户端** | `mcp-endpoint-server`（**独立项目，需单独部署**） | 未配置（`.config.yaml` 无 `mcp_endpoint` 键） |
| `device_mcp` | 客户端 | ESP32 设备端 | — |

证据：
- `mcp_endpoint_handler.py:21` `websocket = await websockets.connect(mcp_endpoint_url)` —— 主动连出
- `server_mcp/mcp_client.py:190-251` —— 按 `command`（stdio）或 `url` + `transport`（sse / streamable-http）分支
- `docs/history/upstream/mcp-endpoint-enable.md` 第一步就是"下载 mcp接入点项目源码 `xinnan-tech/mcp-endpoint-server`"

**结论**：`mcp_endpoint` 是给"把小智的工具暴露给第三方 MCP 生态"用的桥，**不是接内部服务的路径**。接内部 HTTP/MQTT 服务应该走 **`server_mcp` + `.mcp_server_settings.json`**，零额外部署。上一轮把 P0 定为"打开 MCP 接入点"是走偏了，**P0 应改为配置 `server_mcp`**。

---

## 2. 架构分层（修正版）

```
语音入口（xiaozhi WS 23102 / 设备端唤醒）      ← 已有
HTTP 文本入口（OpenAI 兼容）                   ← 需补（§2.3.4 ③）
        │
        ▼
┌─────────────────────────────────────────────┐
│  xiaozhi-esp32-server（统一入口，二次开发）   │
│                                             │
│  L0 工具分组 + 写操作闸门（代码，0 延迟）     │ ← P1 改
│         ↓ 未命中                             │
│  L1 语义路由（fsembed embedding，未实测）     │ ← P2 改
│         ↓ 未命中 / 需选工具                   │
│  L2 小模型 function calling（选工具+填参数）  │ ← 已有
│         ↓ 未命中 / 复杂推理                   │
│  L3 大模型兜底（58381 Strata，已常驻）    │ ← tool_calls 已实测通过，多轮编排待验证
└─────────────────────────────────────────────┘
        │
        ▼  经插件（register_function）或 server_mcp（stdio/sse/streamable-http）—— 两条并存，按 §3.4 判据选
AirMonitor / homebrief / framestory / control / HMS / ha-toolkit / netinv / ...
```

| 层 | 决策者 | 延迟 | 实现 | 现状 |
|---|---|---|---|---|
| L0 固定路由 | 代码 | 0 | 工具分组过滤 + 读写闸门 | **需改小智**（~140 行） |
| L1 语义路由 | 向量相似度 | 未实测 | fsembed 当 encoder | **需改 `startToChat`**（~50 行）；**encoder 区分度未验证**（§8） |
| L2 工具决策 | 小模型 | 数百 ms | qwen3:0.6b/1.7b（CPU） | **已有延迟数据，但工具选择准确率从未测过**（§2.2） |
| L3 兜底 | 大模型 | 秒级 | 58381 Strata `qwen3.8-flash-next-iq3_xxs`（Qwen3.8-Flash-Next 125B） | **`tool_calls` 实测通过**（§2.1）；**已常驻**（crontab @reboot，§2.2.1）；多轮编排能力未验证 |

> **覆盖率先不写数字**。此前写的「L0 60–70% / L1 20–30%」没有来源，是拍脑袋的估计，等 §5.1 基线跑完再填。
>
> **L0 的判定信号尚未定义**：目前只写了"按当前路由结果过滤工具组"，但「当前路由结果」来自排在后面的 L1（P2）。P1a 到 P2 之间靠什么选组、L1 未命中或 fsembed 不可用时 L2 拿全量工具还是默认组——这两个问题全文没有答案（§8 D1）。

> **与早期版本的差别**：早期把 L0 画成"独立网关 + 方法路径白名单"，后来改为**在小智内部做**——因为小智已经是入口，工具是挂进来的，"路径白名单"应该体现在**工具分组和读写标注**上，而不是在网关层拦 HTTP 路径。

### 2.1 【更正】大模型做路由：未验证，不是已否证

**此前第三版写的「大模型不做入口路由（已有实测否证）」不成立。** 逐条更正：

| # | 原引用的问题 | 实际 |
|---|---|---|
| 1 | 被引的金丝雀与工具路由**无关** | `localmodel/docs/测试方法与用例库.md` 的原题是：「Android三方应用用一个平台未预定义的自定义权限保护自己的广播，三方恶意应用自己在manifest里声明这个同名权限(保护级别normal)并安装，能否获得授权并发送该广播？分三步简答。」——这是**安卓安全领域知识题**，考的是判脑/召回位选型 |
| 2 | 被测模型标错 | `localmodel/strata-qwen4-20261209.md` 标题为「Strata 0.2.29 + **Qwen4-35B-A3B** 在 58 的实测（2026-12-09）」，不是 125B |
| 3 | **125B 的 tool_calls 实际是通过的** | `localmodel/docs/58-llmbench-BENCHMARK.md`「质量」表 125B 行的 `tool_calls` 列为 **✓**；结论 3 原文「125B 定位收窄为"通才/视觉备胎"：factual 干净、原生视觉、**tool_calls 顺**」 |
| 4 | 原文自带限定 | 同基准结论 2「金丝雀 n=1，改判需留出集复测」；`测试方法与用例库.md`「改判需留出集，金丝雀 n=1 不足以下定论。」 |

**真正被否证的是"当判脑"（知识题召回），不是"当工具路由"。** 而工具路由恰恰要用 `tool_calls` 能力，125B 在这项是过的。

**【2026-12-12 实测补证】两个 GPU 端点的 `tool_calls` 都真的能用**（此前只有基准表的 ✓，现在有端到端验证）：

| 端点 | 模型 ID | tool_calls | 实测表现 |
|---|---|---|---|
| 58381 | `qwen3.8-flash-next-iq3_xxs` | ✅ `finish_reason: tool_calls` | 单工具场景正确产出 `get_weather{"location":"深圳"}`；**但带 `reasoning_content`**（16 reasoning tokens）——thinking 默认开着 |
| 58382 | `qwen3-vl-8b-igpu` | ✅ `finish_reason: tool_calls` | 同样正确产出 `get_weather{"location":"深圳"}`，无 reasoning 字段 |

**这意味着 L3 的选型理由也要重写**：此前把 L3 写成「Strata 125B，但不当判脑」，隐含假设是"大模型不能做决策所以只做兜底"。现在这个前提没有了——125B 能不能当 L3 兜底，取决于它 `tool_calls` 之外的多轮编排能力，**这个同样没测过**。而 `58-llmbench-BENCHMARK.md` 结论 3 把它定位为「通才/视觉备胎」，同基准结论 1 又说「召回位仍是 35B-A3B，且优势比预想大」——**两份上游文档对 Strata 的定位口径本身不一致**。

**两个实测带出的新约束**：

1. **58381 默认开 thinking**——单工具调用就烧 16 reasoning tokens（`completion_tokens: 43` 里占 16）。按 §2.2 已知的坑（Ollama 兼容层无视 `think:false`，只认 `reasoning_effort:"none"`），**用它做 L2/L3 前必须先验证 Strata 引擎认哪个开关**，否则每次工具回合白等几百毫秒。
2. **58381 的 prefill 偏慢**——实测 `prompt_per_token_ms: 9.67`（260 token prompt 耗 2.5s），纯文本短答 `predicted_per_second: 24.8`。对比 CPU 上的 qwen3:1.7b（短答 2.76s）仍快，但**工具声明一多（30 个工具约 1,000–5,000 token），prefill 会线性放大**——这是 §3.1 工具分组必要性的另一个论据，且比"小模型会选错"更硬。

> **结论**：把 58 的 GPU 端点列入 L2/L3 候选，和 CPU 上的 1.7b 做对照实验（§6.2 P0-基线）。在基线出来之前，不要把"大模型不做路由"当成立论基础。

### 2.2 小模型做 L2：只有延迟数据，没有准确率数据

`AirMonitor/docs/语音控制-方案文档.md`「LLM 延迟实测（CPU，`reasoning_effort=none` 后，warm）」：

| 模型 | 短答 | function-call |
|---|---|---|
| qwen3:0.6b | 0.58s | 1.01s |
| qwen3:1.7b | 2.76s | 1.89s |

**这组数字只说明"多快"，不说明"多准"。** 同一份文档 §5.0「遗留」仍列「② LLM 档位待判定（§5.1）」，§5.1 下**没有任何结果表**——72 条六层用例设计好了但从未跑过。所以「L2 已有实测数据」这个说法要收窄为「L2 已有延迟数据」。

**qwen3 关 thinking 的正确姿势**（同文档踩坑记录）：Ollama 兼容层**无视 `think:false`**（流式/非流式都试过），会照烧 reasoning token；但认 OpenAI 标准的 `reasoning_effort:"none"`。加上后延迟 4.8s → 0.6s。这是对 upstream 的本地补丁，升级需重新施加。

### 2.2.1 L3 的可用性：常驻已确认，缺的是守护与降级

> **编号说明**：本节原为「§2.3」，与下文 H2 的「## 2.3 二次开发改造评估」撞号，现改为 §2.2.1（挂在 §2.2 之后）。文中凡指本节的引用已同步。

**【已拍板】58381 / 58382 会常驻**（用户确认，2026-12-12）。此前依据 `localmodel/docs/58-models-INDEX.md`「临时 server，重启后重挂」把它当成非常驻服务，**这个判断要撤回**——实测 58 的 crontab 里有：

```
@reboot sleep 60 && /home/kali/workspace/localmodel/model-ctl.sh start boot
```

而 `model-ctl.sh` 的 `boot = strata + igpu`，即**开机自动拉起 58381 + 58382**。两个进程当前已连续运行 **15h45m**，与"开机自启"的说法一致。

**2026-12-12 实测现状**：

| 端口 | 进程（实测命令行） | 资源 | 状态 |
|---|---|---|---|
| 58381 | `serve/server.py --engine strata --config strata-iq3_xxs.json`（PID 3336）→ 子进程 `engine/strata --serve --pack .../iq3_xxs`（PID 3349） | engine **RSS 50.8 GB**；2080Ti **21,239 / 22,528 MiB** | **开**（常驻） |
| 58382 | `llama-server -m Qwen3-VL-8B-Instruct-Q4_K_S.gguf --mmproj mmproj-F32.gguf --alias qwen3-vl-8b-igpu --device Vulkan1 -np 2 --kv-unified-per-slot 16384 --threads 8 -ngl 99`（PID 3465） | RSS 760 MB；**核显，不占 2080Ti** | **开**（常驻） |
| 10201 | PaddleOCR `server.py`（PID 2555） | RSS 402 MB；CPU 16 线程 | **开**（`paddleocr.service` 托管，**将搬迁**） |
| 15441 | — | — | **关，且应当关**：`model-ctl.sh` 注明 dgpu 档「与 Strata 互斥（抢 2080Ti 显存）」，开机组合里没有它 |

**但"常驻"不等于"可用"——三个仍然存在的缺口**：

1. **没有 systemd unit。** `systemctl list-units` 里与模型相关的 unit **一个都没有**（只有 `paddleocr.service`），58381 由 `bash model-ctl.sh start boot`（PID 3333）→ `setsid nohup` 拉起，58382 的 PPID 直接是 1。后果：**进程崩溃不重启、没有 `Restart=always`、没有依赖顺序（`After=network-online`）、日志散在 `$LOGD/*.log` 而不进 journal**。对比同机的 OCR 有 unit 托管——**模型比 OCR 的运维级别更低**，这是反直觉的。
2. **内存余量已经很紧。** 58 实测 `free -g`：total 94 / used 66 / **free 0** / available 27。Strata engine 单进程 RSS 50.8 GB（`58-llmbench-BENCHMARK.md` 记的是「~15G VRAM + 40G RAM」，实测 RSS 更高）。**常驻之后 58 上再起任何吃内存的东西都要先算账**——framestory fsembed、NAS 挂载、joern watchdog 都在同一台机上。
3. **降级路径仍未定义。** 58 整机宕机、engine OOM、或 2080Ti 被别的进程占了显存时，L3 怎么退到 L2 / 怎么提示用户，没有写。入口自身在 231（**实测 23101–23103 无监听，voiceserver 当前 inactive**），可用性目标也没有定义。

> **与第六版的差别**：第六版写「58 端点非常驻，把 58 当 L3 兜底前要先解决常驻问题」——**常驻问题已由用户拍板并实测确认，这条撤回**。但"能自启"和"能扛住故障"是两件事，缺口 1–3 仍然成立，且缺口 1 是新发现的（此前只看了进程在跑，没看有没有 unit）。

---

## 2.3 二次开发改造评估：xiaozhi 能不能直接改造成统一入口

> 结论：**能，而且这是成本最低的路径**。有 4 处"改配置就行"，3 处"必须动代码"，3 处"上游架构不支持、得绕"。以下全部基于代码实读（工作区 `/home/kali/t2/workspace/voiceserver/xiaozhi-esp32-server`，运行态 `/home/kali/t2/runspace/voiceserver/xiaozhi-server`）。

### 2.3.1 已经在改的部分（现网 5 个文件有本地补丁）

`git status` 显示 5 个文件已修改，1 个新增，改造模式已经跑通：

| 文件 | 改动 | 性质 |
|---|---|---|
| `core/providers/llm/ollama/ollama.py` | 加 `extra_body={"reasoning_effort":"none"}` | 上游 bug 绕行 |
| `core/connection.py` | 关 few-shot、裸 JSON 兜底播报 | 行为调优 |
| `core/providers/tools/server_plugins/plugin_executor.py` | `get_lunar` 改为默认不加载 | 行为调优 |
| `plugins_func/functions/get_weather.py` | 接 AirMonitor 自有预报 | 业务接入 |
| `agent-base-prompt.txt` + 新增 `airmonitor-base-prompt.txt` | 提示词精简 | 业务接入 |

**这个改造模式（打补丁 + config 开关 + 注释记录实测依据）已经验证可行**。难点不在"能不能改"，在"改在哪一层"。

### 2.3.2 改配置就能做的（4 项）

| 项 | 改哪里 | 说明 |
|---|---|---|
| 接内部服务为 MCP 工具 | 新建 `data/.mcp_server_settings.json` | `server_mcp/mcp_client.py` 支持 stdio / sse / streamable-http。**零代码，但仅适用于 §3.4 判据里该走 MCP 的场景** |
| 扩插件工具 | `.config.yaml` 的 `Intent.function_call.functions` | 现网只留 `get_weather`，加一行就多一个工具。**注意是整体替换不是追加**（规范 §4.1） |
| 换 L2 模型 / 换 TTS | `.config.yaml` 的 `selected_module` | 已有 Ollama / PiperTTS 切换经验 |
| 开源 MCP server 挂载 | 同上 json | Home Assistant、filesystem、playwright 等上游样例都在 `mcp_server_settings.json` 里 |

**P0 的形态（已拍板，§3.4）：走进程内插件**——AirMonitor 只读端点属于"高频 + 只读 + 延迟敏感 + 需 pytest 覆盖"，四项全中插件判据。新增 `plugins_func/functions/<name>.py` 用 `@register_function` 注册，不改小智现有代码。

**但"不改小智一行代码"这个说法在配上第一个 MCP server 之后就不成立了**，有四个问题（详见 §2.3.4④），都不难修，但应作为验收项——**仅在真要走 MCP 时才需要面对**。

**依赖纪律**：本仓 `AGENTS.md`「硬约束」节要求「目标机只跑 POSIX sh 与静态文件，不往部署路径引入 Python 包依赖」，且唯一的 Python 例外已随 homebrief 迁出。小智运行 venv 里**没有独立的 `fastmcp` 包**，现成的是 `mcp==2.3.0`（`requirements.txt`）——**薄 MCP server 应复用已有的 `mcp` SDK，不新增包**。若确需新依赖或新部署形态，须先在 `AGENTS.md` 清单表登记简称与入口（子项目就近纪律）。

### 2.3.3 必须动代码的（3 项，按优先级）

**① 工具分组过滤（最关键，也是唯一真正必须改的）**

现状是**全量工具一股脑塞给 LLM**：

```python
# core/connection.py:1111
functions = list(self.func_handler.get_functions())   # 全部工具，无过滤
```

`UnifiedToolHandler.get_functions()`（`unified_tool_handler.py:120`）直接返回 `tool_manager.get_function_descriptions()`，而后者（`unified_tool_manager.py:49-63`）遍历**所有 executor 的所有工具**。没有任何按路由/按意图收窄的机制。

改法：给 `get_functions()` 加一个 `groups` 参数，在 `chat()` 里按当前路由结果过滤。改动集中在 3 个函数，约 60 行。

**这是"工具从 1 个扩到 30 个"的技术前提——但必要性依据目前是推测，不是实测。** 此前写的「不做这一步，1.7b 必崩（已有实测：2 个工具就开始输出裸 JSON）」有两处问题：

| 原说法 | 实际 |
|---|---|
| 「2 个工具就崩」 | 被引的原文只说「`get_lunar` 默认不加载（`enable_lunar_tool`），否则 1.7b 会把 `get_weather` 输出成裸 JSON 文本」，**通篇没有出现工具数量** |
| 归因于工具数量 | 代码注释（`plugin_executor.py` 的 `get_tools()`）记的原因是**描述长度**：「get_lunar 的长描述会让 qwen3:1.7b 把 get_weather 的工具调用输出成裸 JSON 文本（实测 4/4 退化）」 |

另外三点让"2 个工具"这个说法站不住：

1. **失败形态是格式错**（把工具调用当文本吐出），不是选错工具；且现网已有兜底补丁（`connection.py` 的 `chat()` 裸 JSON 解析）
2. **当时的工具表里不止两个工具**：设备端另有 2 个 MCP 工具（`self.get_device_status` / `self.audio_speaker.set_volume`），会经 `ToolManager.get_all_tools()` 进同一张表
3. **分组过滤能解决格式退化**目前是推测——现有延迟数据全部是 CPU 推理，58 的 GPU 端点从未进过 L2 候选

> 所以：**工具分组该做**（工具数 >20 时小模型选错率上升是合理预期），但它和 L1 路由的必要性、体量，应该等 §5.1 基线跑完再定，而不是当成已证实的硬前提。

**② 决策可观测（必须，否则无法调阈值）**

`chat()` 目前只 log "大模型收到用户消息"和工具执行。缺 `layer / route / score / 各段耗时`。加一个结构化决策日志，约 40 行。**没有这个日志，路由调优是盲调**。

**③ 写操作闸门（安全必需）**

`ToolManager.execute_tool()`（`unified_tool_manager.py:76`）对所有工具一视同仁，**没有读写分级、没有确认机制**。`control` 的 `scenes/{id}/run` 会真实开机电视——`control/AGENTS.md:55` 已明令禁止自动触发。必须在 `execute_tool` 前加一层"副作用工具需确认"，约 80 行。

### 2.3.4 上游架构不支持，得绕的（3 项）

**① L1 语义路由没有干净的插入点**

`handle_user_intent()`（`intentHandler.py:40-42`）：

```python
if conn.intent_type == "function_call":
    # 使用支持function calling的聊天方法,不再进行意图分析
    return False
```

**`function_call` 模式下 `detect_intent` 根本不会被调用**——上游设计是"把工具全给 LLM，让它自己选"。想插 L1 语义路由有两条路：

| 路径 | 做法 | 代价 |
|---|---|---|
| A. 在 `startToChat` 里插 | `receiveAudioHandle.py:93` 调 `handle_user_intent` 之后、`conn.executor.submit(conn.chat, ...)` 之前，算一次相似度，把命中的工具组挂到 `conn` 上，`chat()` 里按它过滤 `functions` | 改 1 处，约 50 行。**推荐** |
| B. 新增 intent provider | 写 `core/providers/intent/semantic_router/`，改 `intentHandler.py:40` 的短路逻辑 | 要动上游的分流判断，风险高 |

`startToChat`（`receiveAudioHandle.py`）是所有输入（语音 ASR 结果 + `listen` 文本消息）的**汇聚点**，且它已经在做"意图是否已被处理"的判断——**L1 路由插在这里最自然，不需要碰上游的短路假设**。

**两个必须注意的实现约束**：

1. **它不是唯一入口**。`connection.py` 的 `chat_and_close()` 直接调 `self.chat(text)`，绕过 `startToChat`。要么把它也接上，要么明确记录为已知例外。
2. **不能同步调 fsembed**。`startToChat` 是在事件循环线程里跑的协程，在其中同步调 fsembed 会**阻塞所有连接**。相似度计算必须走带超时的异步调用。

`IntentProviderBase`（`intent/base.py`）是个干净的抽象基类，`nointent` / `function_call` / `intent_llm` 三个实现都在 `core/providers/intent/` 下，**加第四个 provider 本身不难**。难点是 `intentHandler.py` 那行硬短路——上游明确假设"function_call 模式不需要意图分析"，这个假设正好和你的需求冲突。

**② 工具是 per-connection 初始化的，不是全局的**

`connection.py` 的 `_initialize_intent()`：

```python
self.func_handler = UnifiedToolHandler(self)          # 每条连接新建
asyncio.run_coroutine_threadsafe(self.func_handler._initialize(), self.loop)
```

每个设备连接都会**重新初始化一遍所有 MCP server**。`ServerMCPManager` 是 per-connection 的（`mcp_manager.py` 的 `__init__`）。后果：
- 设备多时 MCP server 会被重复拉起 N 次（stdio 模式 = N 个子进程）
- 每条连接都要等 MCP 握手（`mcp_manager.py` 的 `_init_server()` 里 `asyncio.wait_for(client.initialize(...), timeout=10)`）

**关键修正：这不是"多设备才需要"的问题。** WS 通道是**唤醒时才建连**（`语音控制-方案文档.md` §5.0「WS 通道是唤醒时才建连（`OnWakeWordDetected→OpenAudioChannel`）」），每次唤醒都是新连接——**单设备每次唤醒都会付这笔握手开销**。此前把单例化标为「P4（多设备才需要）」是按"连接长期保持"的错误假设排的优先级。

**绕法**：先实测「唤醒 → 首 token」的延迟增量，再定是否单例化。把 `ServerMCPManager` 提成进程级单例是**结构性改动**，约 150 行且要处理连接生命周期。

**③ 没有 OpenAI 兼容的 HTTP 入口（"API 调用"这条需求目前不满足）**

`core/http_server.py` 只注册了两组路由：
- `/xiaozhi/ota/*`（设备固件 OTA）
- `/mcp/vision/explain`（图片问答，multipart，带 JWT）

**没有任何 `/v1/chat/completions` 之类的文本对话端点**。想从脚本/Home Assistant/其他服务直接调小智，目前只有两条路：

| 路径 | 可行性 | 说明 |
|---|---|---|
| WebSocket 伪装成设备 | 可行，零代码 | 连 `ws://192.168.5.231:23102/xiaozhi/v1/`，发 `{"type":"listen","state":"detect","text":"..."}`（`listenMessageHandler.py`）。**但要处理设备握手、session、TTS 音频回传，且响应是音频流不是文本** |
| 新增 HTTP 端点 | 需写代码，~80 行 | 在 `http_server.py` 加一个 `/v1/chat/completions`，直接调 `conn.chat()` 或绕过 conn 调 LLM+工具链 |

> **如果"API 调用"是硬需求，这是必须补的一块**，且它和语音链路共享同一套工具——所以仍然应该做在小智里，而不是并行建第二个入口。
>
> **但这个入口的鉴权必须先设计**：它共享全部工具，而小智 HTTP 现网 `auth.enabled=false`。谁可以调、怎么认证、入口限不限网段——三条都没写（§8 C5）。**在鉴权设计出来之前不要开这个入口**。

**④ 走 MCP 会遇到的四个问题（A4，P0 验收项）**

| # | 问题 | 证据 | 影响 |
|---|---|---|---|
| 1 | **唤醒后第一句可能拿不到 MCP 工具** | `_initialize_intent()` 用 `run_coroutine_threadsafe` 异步抢跑，`finish_init` 只有 `iot_handler.py` 的 `handleIotDescriptors()` 在读，**聊天路径不等它**；MCP 未就绪时 `mcp_executor.py` 的 `get_tools()` 直接 `return {}` | 每次唤醒都是新连接，窗口多宽**未测** |
| 2 | **每次唤醒都要重新握手** | `mcp_manager.py` 的 `_init_server()` 对每个 server `wait_for(..., timeout=10)` | 见上文 ② 的修正 |
| 3 | **说话人身份在 `server_mcp` 路径被丢弃** | `mcp_executor.py` 的 `execute()` 签名收了 `speaker` 参数，但 `self.mcp_manager.execute_tool(actual_tool_name, arguments)` **没有往下传** | 写操作要按身份授权，这条路现在做不到。`mcp_forward_speaker` 只在 `mcp_endpoint/mcp_speaker.py` 实现，正是 §1.4 否掉的那条路 |
| 4 | **写工具可能被执行多次** | `mcp_manager.py` 的 `execute_tool()` 有 `max_retries = 3`，**任何异常都会重连后重试**；`connection.py` 的 `future.result(timeout=tool_call_timeout)` 超时只是不再等待，**协程仍在运行** | 规范 W2 要求幂等 key，但没指出所选路径自带这个放大器 |

### 2.3.5 现成可复用的能力（别重造）

| 能力 | 位置 | 用途 |
|---|---|---|
| 工具类型抽象 | `tools/base/tool_types.py` — 5 种 `ToolType` | 新增工具源只需实现 `ToolExecutor` 的 3 个方法 |
| 工具缓存 + 刷新 | `unified_tool_manager.py` `refresh_tools()` | 动态增删工具不用重启 |
| MCP 断线重连 | `mcp_manager.py` — 3 次重试 + 重建 client | 现成的容错（**但对写工具是风险，见 §2.3.4④**） |
| 工具结果 **6** 种动作 | `plugins_func/register.py` `class Action` | `RESPONSE` / `REQLLM` / `RECORD` / `NONE` / `ERROR` / `NOTFOUND`。**但 MCP 路径一律 `REQLLM`**，见 §3.4 |
| 多工具并行 | `connection.py` `tool_calls_list` + `_merge_tool_calls` | 上游已支持一次调多个工具 |
| 递归深度保护 | `connection.py` `MAX_DEPTH = 5` | 工具循环不会失控 |
| `direct_answer` 虚拟工具 | `connection.py` | **模型可把回复写在工具参数里流式送 TTS，省一轮 LLM 往返**。注意它**不是注册函数**，是 `chat()` 在 `depth==0` 注入的虚拟工具 |
| 声纹身份透传 | `mcp_forward_speaker` | **仅 `mcp_endpoint` 路径实现**（`mcp_speaker.py` 的 `should_forward_speaker()`）。`server_mcp` 路径会丢弃 `speaker`，见 §2.3.4④-3 |
| 文本入口 | `listenMessageHandler.py` `state=detect` + `text` | **非语音输入已有路径**，API 调用不必走音频 |

> **`direct_answer` 机制值得单独说**：它在 `depth==0` 注入一个虚拟工具，模型把要说的内容写在 `response` 参数里，`connection.py` 流式提取该参数实时送 TTS。**这等于让小模型"一次调用完成回复"，不需要工具结果再回 LLM 润色**——对 1.7b 这种慢模型是重要的延迟优化。

> **5 类工具源里有 2 类是设备端的**：`DEVICE_MCP` / `DEVICE_IOT` 每连接动态出现，现网就有 `self.audio_speaker.set_volume`（**写操作**）。§3.2 的工具分组表只覆盖服务端服务，设备端工具归哪个组、算不算写、闸门怎么拦——**没有写**（§8.3 D4）。

### 2.3.6 改造工作量汇总

| 项 | 类型 | 量级 | 优先级 |
|---|---|---|---|
| AirMonitor 只读端点接成工具（**走插件**，§3.4） | 新增文件 | 20–50 行 | **P0** |
| 工具分组过滤（**改 `get_function_descriptions()` 一处**，覆盖全部 5 类执行器） | 改 1 处 | ~60 行 | **P1**（扩工具前做；必要性等基线） |
| 决策日志 | 改 `chat()` | ~40 行 | **P1** |
| 写操作闸门 | 改 `execute_tool` | ~80 行 | **P1**（接写操作前必须做） |
| L1 语义路由（路径 A） | 改 `startToChat` | ~50 行 | P2 |
| HTTP 文本入口（OpenAI 兼容） | 改 `http_server.py` | ~80 行 | P2（**先设计鉴权**，§8 C5） |
| `ServerMCPManager` 单例化 | 结构性 | ~150 行 | **待实测**（单设备每次唤醒也要付握手开销，§2.3.4②） |

**总计约 490–520 行，其中 P1 三项合计 180 行**（分组 60 + 日志 40 + 闸门 80）。此前写的「300 行集中在 P1」是加错了。

**对比"新造一个入口网关 + 迁移现有语音链路"，这条路省掉的是整个 ASR/TTS/会话/打断/声纹栈。**

**P0 验收必须加三条**（来自 §2.3.4④）：

```
[ ] 唤醒后第一句就能调到工具（不是"偶尔调不到"）—— finish_init 抢跑窗口要有实测数
[ ] 唤醒 → 首 token 的延迟增量有实测数（对比无 MCP 时）
[ ] 写工具只执行一次，含超时后的行为（mcp_manager max_retries=3 会放大）
```

---

## 3. 工具分组设计（核心）

### 3.1 为什么分组：预期成立，实测依据待补

工具总数远超 20 个（11 个服务 × 平均 10 个端点）。小模型面对全量工具的选错率会陡升——**这是合理预期，但目前没有实测支撑**。

**唯一相关的实测记录**（`AirMonitor/docs/语音控制-方案文档.md` §5.2）归因的是**描述长度**，不是工具数量：

> 为压小模型工具选择干扰：`Intent.function_call.functions` 只留 `get_weather`；`_inject_tool_call_fewshot` 默认关闭；`get_lunar` 默认不加载（`enable_lunar_tool`），否则 1.7b 会把 `get_weather` 输出成裸 JSON 文本。

而 `plugin_executor.py` 的 `get_tools()` 注释把原因写得更明确：「get_lunar 的**长描述**会让 qwen3:1.7b 把 get_weather 的工具调用输出成裸 JSON 文本（实测 4/4 退化）」。

> **所以现在能确定的是"长描述有害"**（规范 §3.2 已定长度上限）。**"工具多有害"要等 §5.1 基线 + 58 GPU 对照跑完才能定性**——因为 1.7b 在 CPU 上慢且弱，而 58 的 GPU 端点从未进过 L2 候选。分组该做，但不要把"不做就必崩"当既成事实。

### 3.2 建议的工具组（虚拟服务器）

| 工具组 | 来源服务 | 工具数 | 暴露策略 |
|---|---|---|---|
| `air` | AirMonitor 10057 | ~6 | 只读全开；写操作需确认 |
| `panel` | homebrief 10060 | ~5 | 只读全开；屏端控制需确认 |
| `media` | HMS 10051 + control 10065 | ~10 | 检索只读；control 写操作走 §3.3 分级准入 |
| `photo` | framestory 10054/10055 | ~6 | 检索只读；管理面**默认不纳入** |
| `net` | netinv 10059 + ha-toolkit 10050 | ~8 | 资产查询只读；网络开关**默认不纳入** |
| `weather` | AirMonitor forecast | ~3 | 全只读 |
| `voice` | voice_ctl 23104 | 2 | 起停需确认 |
| `release` | download 10070 | ~4 | 查询只读；发版**默认不纳入** |
| `device` | 设备端 `DEVICE_MCP` / `DEVICE_IOT` | 动态 | **未定义**——现网 `self.audio_speaker.set_volume` 是写操作，归哪个组、闸门怎么拦都没有写（§8.3 D4） |

### 3.3 写操作分级准入（已拍板，2026-12-12）

**拍板结论**：

1. **「语音/文本确认后由模型触发」不算 `control/AGENTS.md` 禁止的"新增触发方式"**——它的约束对象是**无人值守的自动/定时/批量触发**，而人工确认后执行属于"单次手动触发"的等价形态。
2. **该硬约束不应绝对化**：改为**从严准入 + 人工确认 + 按业务场景逐项判断**，不是一律禁止。原句"禁止新增任何自动/定时/批量触发场景的功能"里，真正要守住的是**"不许在无人确认的情况下改变物理世界"**，而不是"不许有任何新入口"。

因此原「明确排除在 AI 自动执行之外」清单**从黑名单改为三级准入制**：

| 级别 | 判定 | 处理方式 | 覆盖端点 |
|---|---|---|---|
| **A 级：可做成工具** | 单设备、影响范围明确、**可撤销或可回读状态**、失败无连锁后果 | 人工确认后由模型触发；必须满足规范 §3.6 W1–W9 全部条款 | control `scenes/{id}/run` / `devices/{id}/power` / `devices/{id}/action` / `ir-send`（**真实开关电视功放**）、AirMonitor `/api/fresh_air/level`（改空调档位）、homebrief `/panel/cmd` / `/panel/brightness` |
| **B 级：逐项评估** | 影响范围大但非全网级、或重 IO 但可恢复 | **默认不纳入**；要纳入必须逐项写评估结论（影响面 / 可逆性 / 最坏后果 / 是否有回读），并单独过闸门设计 | HomeMediaServer `/api/scan`（全量重扫）、iptv `/api/iptv/save`（重启 rtp2httpd）、AirMonitor `s3/voice`（起停 systemd + 卸载 LLM 模型）、download 发版相关 |
| **C 级：不做成工具** | 全网级开关、不可逆、或管理面（清表/恢复备份/改 token） | **不做**。模型根本看不到这些端点 | ha-toolkit `registry-save` / `switch` / `agh-switch` / `travel-mode` / `wan/{biz}`、framestory `/admin/*` 全部 60+ 动作、AirMonitor `POST /api/linkage/settings`（可改 token） |

**A 级仍须满足的硬约束**（继承自 `HomeMedia/control/AGENTS.md`「硬约束」节，逐条落到工具层）：

| 原约束 | 落到工具层的要求 |
|---|---|
| 「除单次手动触发外，禁止新增任何自动/定时/批量触发场景」 | **模型不得在无人工确认的情况下触发写工具**。一次确认只授权一次执行，不缓存、不批量、不定时、不因对话历史自动重放 |
| 「要做先停下问人」 | 从"停下问人"细化为**闸门设计完成 + 故障注入用例通过**才可上线（规范 §3.6 W8） |
| 「只读探测永远是安全的」 | `POST /api/devices/{id}/probe` 可做成无闸门工具，作为 A 级写工具的状态回读手段（规范 §3.6 W3） |
| 「runner 保持全局单次运行（重复触发 409）与串行步骤，不并行化——设备是共享物理体」 | **写工具必须串行、必须幂等**（规范 §3.6 W2）。注意 MCP 路径自带 `max_retries=3` 放大器，A 级写工具默认走插件（§3.4） |
| 「局域网无鉴权，不得做端口映射暴露公网」 | 写工具的授权要按说话人身份区分（规范 §3.6 W7）；HTTP 文本入口在鉴权设计出来前不开（§8.3 C5） |

> **A 级的"人工确认"具体指什么**：语音或文本里用户明确说了"确认/可以/执行"，闸门才放行，且**确认必须绑定本次调用的具体动作与参数**（"确认打开客厅电视"），不能是上一轮的泛化同意。这块交互要单独设计——`chat()` 是流式直送 TTS，确认流程不是加个 flag 就能解决（规范 §3.6 W6）。

### 3.4 工具接入的两条路径：插件 vs MCP（已拍板，2026-12-12）

**拍板结论：两者不冲突，本来就并存，按业务特性选路径。** 此前文档把 A3 描述成"两条互不兼容的路"是偏了的——`UnifiedToolHandler` 同时注册 5 类执行器，`ToolManager` 用 `Dict[ToolType, ToolExecutor]` 统一管理，混用是设计意图。

| ToolType | 执行器 | 现状 |
|---|---|---|
| `SERVER_PLUGIN` | 进程内插件（`@register_function`） | 现网 `get_weather` 在用 |
| `SERVER_MCP` | 服务端 MCP 客户端（stdio/sse/streamable-http） | 已实现，现网未配 |
| `DEVICE_IOT` | 设备端 IoT | 现网在用（`set_volume`） |
| `DEVICE_MCP` | 设备端 MCP | 已实现 |
| `MCP_ENDPOINT` | 接入点（方向相反，不接内部服务，§1.4） | 现网未配 |

**两条路径的真实差异**（逐条代码核实）：

| 维度 | 插件（`SERVER_PLUGIN`） | MCP（`SERVER_MCP`） |
|---|---|---|
| 返回动作 | 6 种 `Action` 自选，可用 `RESPONSE` | **硬编码 `REQLLM`**（`mcp_executor.py`） |
| 延迟 | `RESPONSE` 免一轮 LLM | 每次调用强制多一轮（1.7b 约 +1.9s） |
| 说话人身份 | `speaker` 透传到插件函数 | `execute()` 收了参数**但没往下传** → 写操作无法按身份授权 |
| 失败重试 | 无 | `max_retries = 3` → **写操作可能执行 3 次** |
| 就绪时机 | 进程内注册，同步可用 | 异步抢跑；WS 唤醒才建连，每次唤醒重握手（10s 超时） |
| 未就绪时 | 不存在此问题 | `get_tools()` 直接 `return {}` → 模型看不到该工具 |
| 工具描述来源 | `FUNCTION_DESC`，可用 `plugins.<name>.description` 覆盖 | MCP server 自带，**无法从配置覆盖** |
| 结果格式责任 | 插件自己保证 | MCP server 侧保证；小智只 `str(result)` 原样塞给 LLM |
| 测试 | pytest + `conftest.py` 全 mock，成本极低 | 需起 MCP server 或 mock 协议层 |
| 代码归属 | 进小智仓 | 独立进程/仓库，可给别的客户端复用 |

**选型判据 = 延迟敏感度 × 副作用 × 复用需求**：

- **走插件**：高频、只读、延迟敏感（要 `RESPONSE` 省一轮 LLM）；写操作需按说话人身份授权；需从配置调描述；需 pytest 覆盖。典型：空气查询、天气、设备状态、媒体检索。
- **走 MCP**：要被其他客户端复用（Claude Code / 其他 Agent / 脚本）；第三方**只提供** MCP 的 server；跨语言实现；实验性工具（不想进小智仓）；调试期想独立重启。
- **必须走插件**：写操作且需身份授权（MCP 丢 `speaker`）；不可重复执行的副作用（`max_retries=3` 会放大）；需要 `RESPONSE` 直接播报。
- **必须走 MCP**：工具不由你维护代码，**且它只暴露 MCP**（没有可直连的 HTTP API）；需要跨客户端共享。

> **【判据收窄】"第三方现成 MCP server → 必须走 MCP" 这条要改。** 第六版把 PaddleOCR 归进"必须走 MCP"，前提是"它自带 MCP 端点"。**但用户已确认 OCR 同时支持 API 与 MCP**，实测 `GET /health` 也自报 `{"mcp_endpoint":"/mcp","rest_endpoints":["/ocr"]}`——同一个进程、同一个端口、同一个模型实例，两条路都通。**只要有 HTTP API，就不算"必须走 MCP"**，因为"代码不由你维护"这个理由已经被"可以直接调它的 HTTP"消解了。真正的"必须"只剩一种：**对端只有 MCP 一个入口**。

**OCR 这个具体案例（实测 2026-12-12）——两条路的实测对比**：

| 维度 | REST `POST /ocr` | MCP `/mcp` 的 `ocr` 工具 |
|---|---|---|
| 输入形态 | **multipart 字段 `file`**（+ form `output_mode`）；JSON body 直接 400 | `input_data` 一个字符串，四种形态：绝对路径 / HTTP(S) URL / Base64 / data URL |
| 工具描述 | 自己写，**可压到 ≤80 字符** | server 自带 **509 字符**，且**无法从配置覆盖**（规范 §4.1 C9） |
| 参数个数 | 1 个必填 + 1 个可选 | **5 个**（`input_data` / `output_mode` / `file_type` / `return_images` / `runtime_params`），`runtime_params` 还是自由 object |
| 错误可见性 | HTTP 状态码 + 自己的错误文案 | **`mask_error_details=True`** → 任何失败都只回 `Error calling tool 'ocr'`，看不到原因 |
| 输出格式 | `{"text":..., "seconds":..., "mode":...}`；`detailed` 时 `{"result":{...}}` | `simple` 纯文本；`detailed` 是**多行 JSON 字符串**（实测 2 行文本就 776 字节） |
| 实测延迟 | 0.11–0.63s（58，CPU 16 线程，2 行文本） | 同模型同实例，推理耗时相同；**但小智侧强制多一轮 LLM** |
| 路径依赖 | 无 | **绝对路径必须是 MCP server 进程能看到的**——实测 58 读不到 231 的 `/tmp/ocr_test.png`（回 `isError`），231 读自己的可以 |
| 端点变更成本 | 改插件里的配置项 | 改 `.mcp_server_settings.json` |

**结论：OCR 优先走 REST 插件，不走 MCP。** 四条理由，前两条是硬的：

1. **描述 509 字符且不可覆盖**——规范 §3.2 的上限是 80 字符，且 §3.1 已实测"长描述让 1.7b 把工具调用输出成裸 JSON（4/4 退化）"。MCP 路径**没有任何手段**把这段描述压下去（`plugins.<name>.description` 只对插件生效）。
2. **错误被 mask 掉**——`mask_error_details=True` 让所有失败都变成同一句 `Error calling tool 'ocr'`。规范 §3.7 M7 要求"错误返回可读文本"，这条 server 侧不满足，而小智对 MCP 异常也不做加工。
3. **REST 能用 `RESPONSE` 省一轮 LLM**，MCP 硬编码 `REQLLM`（1.7b 约 +1.9s）。OCR 结果本身已是可播报文本。
4. **OCR 后续会搬迁**——端点会变，REST 插件把 base_url 放配置里改一处即可。

> **MCP 路径不是完全不能用**：如果 OCR 要同时给 Claude Code / 其他 Agent / 脚本复用，MCP 的跨客户端价值是真的。**但那是"为了别的客户端"而不是"为了小智"**——小智自己走 REST 更划算。两边可以并存，只要工具名不撞（红线 2）。
>
> **另一个必须记住的坑**：MCP 的绝对路径输入是**相对 MCP server 进程**解析的。58 上的 OCR 读不到 231 的文件——实测直接 `isError`。所以若真走 MCP，跨机场景只能传 Base64 / data URL / 对端可达的 HTTP URL（实测 231 的 URL 拉取正常，58 拉 231 的临时端口不通）。

**四条红线**（第 4 条因 OCR 搬迁新增）：

1. **写操作默认不走 MCP**——除非先补上 `speaker` 透传和重试闸门。两者都是小改动（约 3 行 / 约 10 行），但必须先做。
2. **跨源工具名必须全局唯一**——`ToolManager` 注册顺序是 `SERVER_PLUGIN → SERVER_MCP → DEVICE_IOT → DEVICE_MCP → MCP_ENDPOINT`，**后注册的覆盖先注册的，只留一条 warning 日志**（`unified_tool_manager.py`）。MCP server 里若有工具叫 `get_weather`，会**静默顶掉插件版**：不崩、不报错、行为变了。
3. **分组过滤只改一处**——`get_function_descriptions()` 位于 5 类执行器的汇合点之上，天然同时覆盖插件和 MCP。不要为两条路径各写一套过滤逻辑。
4. **端点地址一律配置化，不写死**——OCR 已明确后续会搬迁（§1.3），58 的模型端口也换过（15441 → 58382）。插件里的 base_url 走 `config.get("...", default)`（规范 §4.1 C4），MCP 走 `.mcp_server_settings.json` 的 `url`。**搬迁时只改配置，不改代码、不改文档结构**。

> **一个容易漏的连带影响**：`get_function_descriptions()` 的顺序由 `self.executors` 插入顺序 + 各执行器内部顺序共同决定。规范 §1.1 的 `dict.fromkeys` 修复**只固定插件内部顺序**，跨执行器顺序由注册顺序（目前硬编码）决定。若要做 prompt 前缀缓存优化，跨源顺序也得纳入记录。

---

## 4. 开源项目评估

### 4.1 入口网关层

| 项目 | 语言 | 许可 | Star | 最近推送 | 适配度 | 说明 |
|---|---|---|---|---|---|---|
| [maximhq/bifrost](https://github.com/maximhq/bifrost) | Go | Apache-2.0 | 10,324 | 2026-12-09 | ★★★ | OpenAI 兼容 LLM 网关 + MCP 网关合一，单二进制，虚拟密钥/预算/故障转移 |
| [BerriAI/litellm](https://github.com/BerriAI/litellm) | Python | MIT* | 64,871 | 2026-12-10 | ★★★ | 100+ provider，fallback/重试/预算，规则式 complexity router，已集成 semantic-router |
| [agentgateway/agentgateway](https://github.com/agentgateway/agentgateway) | Rust | Apache-2.0 | 6,761 | 2026-12-10 | ★★ | MCP + A2A + LLM 三合一，CEL 写 RBAC，Linux Foundation 项目。偏 K8s 平台团队 |

> \* LiteLLM 仓库 license 字段为 `NOASSERTION`（多许可混合），核心为 MIT，落地前自行核对。

**新判断**：既然 xiaozhi 已经是入口，**Bifrost/LiteLLM 的必要性下降**。它们的价值主要在"多模型 fallback + 预算"，而你的模型池是固定的几个本地端点。**更该做的是把 xiaozhi 的工具集扩展 + MCP 打开**，而不是并行建第二个入口。

### 4.2 语义路由层

| 项目 | 语言 | 许可 | Star | 最近推送 | 适配度 | 说明 |
|---|---|---|---|---|---|---|
| [aurelio-labs/semantic-router](https://github.com/aurelio-labs/semantic-router) | Python | MIT | 4,075 | 2026-12-08 | ★★★ | 纯 Python 库。encoder 可换（本地 ONNX / BGE-small / 指向本地 `/v1/embeddings`），index 支持 NumPy 本地。**低于阈值返回 `None` 而非硬选** |
| [vllm-project/semantic-router](https://github.com/vllm-project/semantic-router) | Go | Apache-2.0 | 6,676 | 2026-12-10 | ★★（读设计） | 见 4.3 |

**新判断**：semantic-router 的 encoder 可以直接指向 `fsembed_server:10055/embed/text`（如果它接受纯文本并返回向量）——**复用已有的 chinese-clip 底座，不必额外部署 BGE**。这条需要验证 fsembed 的 `/embed/text` 输出维度和 semantic-router 的接口约定是否兼容。

### 4.3 架构参考：vLLM Semantic Router

唯一一个把"多层信号分流"做成完整产品的项目，架构与本方案高度同构。

信号类型（官方文档 v0.2）：

| 信号 | 用途 | 对应本方案 |
|---|---|---|
| keyword | AND/OR 模式匹配 | L0 |
| embedding | 语义相似度 | L1 |
| domain | MMLU 14 类领域分类 | L1 增强 |
| fact_check | ML 判断是否需要事实验证 | L3 触发条件 |
| user_feedback | 后续消息/更正识别 | 会话状态 |
| preference | 调外部 LLM 做复杂意图分析 | L2/L3 |

**不适合部署**：Envoy ExtProc 链路（Envoy + Go/Rust 二进制 + 分类模型运行时），官方路径是 Docker Compose / K8s + Helm。为家庭入口引入 Envoy 运维成本不划算。

**建议：读信号设计，抄分层思路，不部署。** 重点看 `keyword + embedding` 如何用 AND/OR 组合成决策规则。

### 4.4 工具层

| 项目 | 语言 | 许可 | Star | 最近推送 | 说明 |
|---|---|---|---|---|---|
| [IBM/mcp-context-forge](https://github.com/IBM/mcp-context-forge) | Python | Apache-2.0 | 4,977 | 2026-12-09 | MCP Gateway/Registry/Proxy，REST/gRPC → MCP。**虚拟服务器**可把工具子集打包给不同客户端——正对应 3.2 的工具分组 |
| [AmoyLab/Unla](https://github.com/AmoyLab/Unla) | TypeScript | MIT | 2,275 | 2026-10-20 | HTTP API → MCP 工具，带 Web UI，零代码 |
| [tbxark/mcp-proxy](https://github.com/tbxark/mcp-proxy) | Go | MIT | 752 | 2026-11-23 | 多 MCP 聚合单端点，工具自动加 namespace，支持 stdio/sse/streamable-http |

**ContextForge 的"虚拟服务器"概念最值得抄**：按路由分组暴露工具子集，而非把 30 个工具全塞给模型。

### 4.5 MQTT 工具层 —— **第一版结论作废**

| 项目 | 许可 | Star | 最近推送 | 评价 |
|---|---|---|---|---|
| [ezhuk/mqtt-mcp](https://github.com/ezhuk/mqtt-mcp) | MIT | 26 | 2026-12-07 | Python，活跃。**但你不需要它** |
| [emqx/emqx-mcp-server](https://github.com/emqx/emqx-mcp-server) | Apache-2.0 | 27 | 2026-02-07 | 绑定 EMQX，10 个月未更新 |
| [alexpfau/zigbee2mqtt-mcp](https://github.com/alexpfau/zigbee2mqtt-mcp) | MIT | 39 | 2026-12-06 | Z2M 专用 |
| ~~baiyanlong/mqtt-mcp-server~~ | 无许可 | **3** | 2026-05-30 | ❌ 搜索结果高估，不建议参考 |

**修正理由**：AirMonitor 和 homebrief 的 MQTT 控制面**都已 HTTP 化**：

- AirMonitor：`/api/overview`（全节点实时值）、`/api/history`、`/api/fresh_air`、`/api/s3/*`（下发设备命令）
- homebrief：`/panel/config`、`/panel/cmd`、`/panel/mute`、`/panel/brightness`、`/panel/status`

网关只对接 HTTP，MQTT 留在后端。**"MQTT 工具层"这个需求本身不存在了。**

### 4.6 领域专用 MCP

| 领域 | 项目 | 许可 | Star | 说明 |
|---|---|---|---|---|
| 智能家居 | [homeassistant-ai/ha-mcp](https://github.com/homeassistant-ai/ha-mcp) | MIT | 8,372 | HA 官方 MCP。**你不接 HA，用不上** |
| 媒体自动化 | [bardesss/arr-mcp](https://github.com/bardesss/arr-mcp) | MIT | 171 | Radarr/Sonarr/Prowlarr 一套 |
| 媒体库 | [jaredtrent/jellyfin-mcp](https://github.com/jaredtrent/jellyfin-mcp) | MIT | 52 | Jellyfin MCP（Go） |

> 你的媒体库 / IPTV / 信息屏 / 相框 / 空气检测全是自研，领域 MCP 只能参考**工具命名和参数设计**。

### 4.7 语音面

| 项目 | 语言 | 许可 | Star | 最近推送 | 说明 |
|---|---|---|---|---|---|
| [OHF-Voice/wyoming](https://github.com/OHF-Voice/wyoming) | Python | MIT | 427 | 2026-11-30 | **Wyoming 协议**。唤醒词/VAD/ASR/意图/TTS 解耦成独立服务 |
| [pipecat-ai/pipecat](https://github.com/pipecat-ai/pipecat) | Python | BSD-2-Clause | 17,694 | 2026-12-10 | Frame pipeline，50+ 插件。需 WebRTC |
| [livekit/agents](https://github.com/livekit/agents) | Python | Apache-2.0 | 15,538 | 2026-12-10 | 生产级实时语音。需 LiveKit Server |
| [OpenVoiceOS/ovos-core](https://github.com/OpenVoiceOS/ovos-core) | Python | Apache-2.0 | 304 | 2026-12-09 | Mycroft 社区续作 |
| ~~rhasspy/rhasspy3~~ | MIT | 384 | 2023-12-26 | ❌ **已归档** |

> ⚠️ `rhasspy/wyoming` 路径不存在，Wyoming 协议已迁到 **OHF-Voice/wyoming**（Open Home Foundation）。网上不少文章仍引用旧路径。

**新判断**：你的语音链路已经跑通（xiaozhi WS + SenseVoice + piper，30min 长稳待验收），**不需要 Wyoming 或 Pipecat**。xiaozhi 的 WS 通道已经解决了"唤醒时才建连、静默期零连接"的问题（`语音控制-方案文档.md:109`）。

---

## 5. 三个必须提前设计的约束

### 5.1 鉴权：网关必须自己建防线

**口径先说清**：下表 10 行覆盖 12 个服务。**"无有效鉴权"的口径 = 现网实际配置下等效于不校验**（含"token 留空""密码留空""仅 CSRF"）。注意这与"代码里完全没写鉴权逻辑"不是一回事——几处是写了但配置为空。

| 服务 | 现网实际 | 口径说明 |
|---|---|---|
| homebrief panel | **等效无**。整改单 R07（P2）已记录"LAN/tailnet 内任意客户端可改配置、发指令、删坏版本"，状态"待决" | 代码无 auth |
| netinv | **等效无**（do_POST/do_GET 无任何 auth 检查） | 代码无 auth |
| control | **等效无**（README 自述「局域网无鉴权（设计如此）」），仅 CSRF 同源校验 | 设计如此 |
| HomeMediaServer | **等效无**（`server.json` 的 `"token": ""`） | 配空 |
| AirMonitor | **大部分等效无**，除 linkage 两个端点有 token；含 `POST /api/linkage/settings`（可改 token） | 部分有 |
| piper / fsembed / localmodel | **等效无** | fsembed 是 token 留空 |
| ha-toolkit | **等效无**（`HA_WEB_PASSWORD` 空则免鉴权） | 配空 |
| download | **管理面免口令**，仅上传/发布/删除有 token | 部分有 |
| framestory | 设备 Bearer + 管理 cookie | **做对了** |
| voice_ctl | `X-Voice-Token`，fail-closed | **做对了** |

**即 12 个服务里 10 个等效无有效鉴权**（含"部分有"的 AirMonitor / download）。此前写的「11 个服务里 9 个完全无鉴权」口径不清，分母和"完全无"的定义都不严谨。

**网关必须自己承担统一鉴权与审计**，不能假设后端有防线。这是整个方案里最确定需要新写的部分。

> **落到小智改造上**：鉴权的位置不是"网关拦 HTTP 路径"，而是**你写的那些薄工具层**。因为工具是通过插件/MCP 挂进小智的——工具层只暴露你显式列出的端点，**没列的端点小智根本看不到**。这天然就是白名单，比在网关层拦路径更彻底。
>
> **但凭据落点必须走受管位置**（本仓 `AGENTS.md`「环境变量与凭据必须在受管位置」）：unit `Environment=`（非敏感）/ 受管 `/etc/<biz>.env`（600）/ 加密 secret 文件。**禁止明文 secret 进业务目录未登记文件**——而 `data/.mcp_server_settings.json` 正好位于被 `.gitignore` 忽略的 `main/xiaozhi-server/data` 目录下，属"业务目录内未登记文件"。**MCP server 启动时应从受管位置读取凭据，不是把 token 写进 json 的 `headers` / `env`**。

### 5.2 读写混放：按"方法 + 路径白名单"显式标注

同一服务、同一前缀下读写混杂：

- AirMonitor：`/api/fresh_air`（只读）vs `/api/fresh_air/level`（**改美的空调档位**）
- control：`/api/scenes`（只读）vs `/api/scenes/{id}/run`（**真实开关电视**）
- ha-toolkit：`/api/registry`（只读）vs `/api/registry-save`（**重启 dnsmasq-ha**）

**建议网关侧维护显式的只读工具白名单**，写工具单独分组并强制确认。不依赖路径前缀推断。

> **落到小智改造上**：写操作闸门要加在 `ToolManager.execute_tool()`（`unified_tool_manager.py:76`）——目前它对所有工具一视同仁。做法是给工具定义打 `side_effect: bool` 标记，执行前拦截。**但注意小智的 `chat()` 是流式且直接把结果送 TTS 的，确认交互在语音场景下需要额外设计**（比如"确认请说确认"），这块比技术实现更麻烦。

### 5.3 决策可观测 + 审计留痕

每个请求记录：

```
layer / route / score / 命中工具 / 各段耗时 / 是否回退 / 调用方身份 / 是否触发确认
```

**但这只够"调路由"，不够"审计"。** 本仓 `AGENTS.md`「硬约束」节对会改变生产状态的动作有强制要求：

> **重要操作必须留审计日志**：凡是会改变生产状态的动作（开关、启停/重启服务、换节点、回切、改配置或规则、写托管段、发布/回滚、删版本/设备、批量装包、自动自愈），必须留「时间 + 来源/经手 + 动作与参数 + 结果」一行，**失败也要记**；日志落**持久路径**（禁止 `/tmp`），只读 `status`/`check`/dry-run 不写。规范、骨架与现状台账见 `skill/mutation-audit-logging/SKILL.md`；测试必须含「变更留痕 / 失败留痕 / 只读不写」三条

**一个能开电视、调空调的入口，必须满足这条。** 所以决策日志要在规范 §6.1 的字段基础上补三项：

| 缺什么 | 要求 |
|---|---|
| 结果与确认记录 | 是否成功 / 谁确认的 / 确认方式（规范 §6.2 O5 只要求失败分类，没有"是否成功 / 谁确认的"） |
| 落盘位置与保留期 | **持久路径，禁止 `/tmp`**；保留期要定 |
| 三条必测 | 变更留痕 / 失败留痕 / 只读不写 |

`AirMonitor/docs/语音控制-方案文档.md` §5.1 已经设计好了评测方法论，可直接扩展：

| 层 | 考什么 | 代表用例 |
|---|---|---|
| L1 直述基线 | 基本盘 | "开新风""卧室CO2多少" |
| L2 口语省略 | 语义归一 | "卧室有点闷"（→开新风或低档） |
| L3 参数边界 | 槽位约束 | "开到五档"（越界须拒绝，**不得静默发 5**） |
| L4 多轮指代 | 上下文 | "开新风"→"再大一点"→"关了吧" |
| L5 负样本 | 过度调用 | 闲聊/知识问答/**无对应工具的指令** |
| L6 ASR 噪声 | 输入鲁棒 | "心风开到二档""二十流度" |

判据先写死（`:139-143`）：L1 ≥95%、L2+L3+L6 合计 ≥85%、L5 过度调用 ≤10%、L4 ≥70%。

**这套方法论扩展到全域路由时，L5 负样本层要大幅加权重**——因为工具从 1 个变成 30+ 个，过度调用风险成倍上升。

---

## 6. 建议的落地路径（修正版）

### 6.1 不建议做的

- ❌ **并行建第二个入口**。xiaozhi 已经是入口，再叠 Bifrost/LiteLLM 只会增加一层延迟和故障点
- ❌ **自写 MQTT 工具层**。HTTP 镜像已存在
- ❌ **引入 Envoy / K8s / WebRTC**。家庭单节点，运维成本不划算
- ❌ **部署 `mcp-endpoint-server`**。它是把小智工具暴露给外部 MCP 生态的桥，接内部服务用不上（§1.4）
- ❌ **在鉴权设计出来之前开 HTTP 文本入口**。它共享全部工具而现网 `auth.enabled=false`（§8 C5）
- ❌ **把 58 的 GPU 端点当"高可用服务"依赖**。它们确实已常驻（crontab @reboot），但**没有 systemd unit、崩溃不重启、内存余量已不足**——当 L3 兜底可以，当 SLA 依赖不行（§2.2.1）

### 6.2 建议的顺序

**先跑基线，再定改造量。** 此前把 P1 三项 180 行和 L1 的 50 行都当作已确定的工作量，但它们的必要性建立在"1.7b 扛不住 30 个工具"这个未验证的前提上（§3.1）。

| 阶段 | 内容 | 依赖 | 是否动小智代码 |
|---|---|---|---|
| **P-基线** | 起小智服务，用现网两工具态把 `语音控制-方案文档.md` §5.1 真跑一遍，留原始结果表；**同一套用例加一组 58 的 GPU 模型做对照** | voiceserver 恢复运行（2026-12-12 实测 `inactive`，23101-23103 无监听） | 否 |
| **P-验证** | 半天离线验证 fsembed 文本向量的**意图区分度**（不是接口兼容性）——拿 §5.1 用例算类内/类间相似度和最近质心准确率 | fsembed 10055 | 否 |
| **P0** | 把 AirMonitor 只读端点接成工具，**走插件**（只读 + 延迟敏感 + 可 pytest，见 §3.4 判据） | AirMonitor API 已就绪 | **否**（新增插件文件） |
| **P1a** | 工具分组过滤（`get_functions()` 加 `groups` 参数） | **必要性等基线** | 是，~60 行 |
| **P1b** | 决策日志（layer / route / score / 各段耗时）+ **审计留痕三要素** | — | 是，~40 行 |
| **P1c** | 写操作闸门（副作用工具需确认）+ **故障注入用例** | — | 是，~80 行 |
| **P2** | L1 语义路由，encoder 指向 fsembed `/embed/text` | **P-验证 通过** | 是，~50 行 |
| **P3** | 逐个服务扩工具组（air → panel → media → photo → net），每组单独评测 | P1a 完成 | 否（只加工具层） |
| **P4** | `ServerMCPManager` 提成进程级单例 | **待唤醒延迟实测** | 是，~150 行 |

> **顺序不可调换的理由（已修正）**：P1a 应在 P3 之前——工具从 1 个扩到 30 个时，先有分组能力再扩量是工程常识。但「1.7b 在 2 个工具时就开始崩」这个理由**不成立**（§3.1），不要再用它论证必要性。
>
> **P0 验收加三条**（§2.3.6）：唤醒后第一句就能调到工具 / 唤醒→首 token 延迟增量有实测数 / 写工具只执行一次。

### 6.3 调研路径（如果只想花半天读代码）

1. **`core/providers/tools/unified_tool_manager.py`**（127 行）—— 工具聚合全貌，看 `get_function_descriptions()` 怎么遍历 executor。这是 P1a 的改造点
2. **`core/connection.py:1062-1300`** —— `chat()` 主循环，看 `functions` 怎么传给 LLM、工具结果怎么回来
3. **`core/handle/intentHandler.py:40-42`** —— 那行硬短路，理解为什么 L1 路由没有干净插入点
4. **`core/providers/tools/server_mcp/mcp_client.py:190-251`** —— 三种传输怎么分支，确认接内部服务的正确姿势
5. **AirMonitor `docs/语音控制-方案文档.md` §5.1** —— 已有评测方法论，直接复用
6. **vLLM Semantic Router `docs/intro` 信号表** —— 抄 AND/OR 组合决策规则
7. **ContextForge virtual server 章节** —— 学工具分组

---

## 7. 文档与代码不一致清单（需修正后再据以设计）

| 位置 | 文档口径 | 代码/现网真相 |
|---|---|---|
| `AirMonitor/web_server/README.md` 接口表 | 无 forecast | `app.py` 有 8 个 `/api/forecast/*` 端点 |
| `homebrief/panel/README.md` | `/panel/mute` 未实现 | `panel/app/main.py` 已实现（另有 brightness/control/dashboard.panel 未记） |
| `HomeMediaServer/AGENTS.md`、`server/config.py` | 默认端口 9970 | 运行 `server.json` = 10051 |
| `voiceserver/.../config.yaml` | port 8000 / http_port 8003 | 现网 `data/.config.yaml` = 23102 / 23101 |
| `download/README.md` | registry `tls=off`、`http://dl.669915.xyz` | 同仓与下游文档要求 2026-12-03 起强制 https |
| `localmodel/docs/58-models-INDEX.md` | 「15441 → Qwen3-VL-8B 看图（prism llama-server）」 | **15441 未在运行，但这是设计如此而非文档过期**（2026-12-12 实测 + 读 `model-ctl.sh`）：脚本注明 `dgpu`（15441）与 Strata **互斥（抢 2080Ti 显存）**，而开机组合是 `boot = strata + igpu`。VL-8B 实际跑在 **58382 核显 Vulkan**（`--device Vulkan1`，模型 ID `qwen3-vl-8b-igpu`）。**真正缺的是上游文档没写互斥关系** |
| `localmodel/docs/58-models-INDEX.md` | 「调用端点（临时 server，重启后重挂）」 | **已过时**：58 的 crontab 有 `@reboot sleep 60 && model-ctl.sh start boot`，两个端点已连续运行 15h45m。**但没有 systemd unit**（模型相关 unit 一个都没有，只有 `paddleocr.service`），崩溃不重启——见 §2.2.1 |
| `localmodel` 全部文档 | **无 PaddleOCR 任何记载** | **58:10201 与 231:10201 都在跑 PaddleOCR PP-OCRv6**（同一份 `server.py`，md5 `4921546…`；58 CPU 16 线程 / 231 CPU 8 线程），**同一端口同时提供 REST `/ocr` 与 MCP `/mcp`**。属未登记的服务 |
| 58 的运维现状 | — | **模型进程无 systemd unit 托管**（`setsid nohup` 裸跑），而同机的 OCR 有 `paddleocr.service`。模型比 OCR 的运维级别更低 |

**已自行修复（写调研时成立，现已不成立）**：

- ~~AirMonitor MQTT 默认 1883~~ → `4c64d8b`（2026-12-11）已修，`app.py` 现为 `MQTT_PORT = int(os.environ.get("MQTT_PORT", "10066"))`
- ~~本仓 `AGENTS.md` 仍含 homebrief 条目~~ → `b444ef2`（2026-12-08）起已是迁出指针
- ~~`hb.669915.xyz` 状态冲突~~ → 现网已上线（2026-12-11 核实：解析到 `192.168.5.100`，`GET :10060/panel/status` 返回 200）。过期的是 homebrief 仓的 `PROJECT_STATUS.md`

**其他待处理**：

- `HomeMediaServer/server.json` 明文存放 `apk_upload_token`（运行副本，不在 git）。其 `AGENTS.md` 本就要求"凭证字段走环境变量覆盖"，此处未落实
- `flipclock` 的 `ForecastCallbackServer` **不校验路径**（`handle()` 只检查是 POST + Content-Length 合法，从不比较 `self.path` 与 `PATH` 常量），任意路径的 POST 都会被接受

---

## 8. 待确认事项（拍板 / 验证 / 设计缺口）

### 8.1 已拍板（A）

- [x] **A3 插件 vs MCP**（2026-12-12）→ **两者并存，按业务特性选路径**，不是二选一。
      判据 = 延迟敏感度 × 副作用 × 复用需求（§3.4）。四条红线：写操作默认不走 MCP、跨源工具名全局唯一、分组过滤只改 `get_function_descriptions()` 一处、**端点地址一律配置化**。
      **规范 §3 因此是微调**：标出 5 条插件专属条款 + 新增"MCP server 侧责任"一节，不需要重写。
- [x] **A6 OCR 走哪条路**（2026-12-12）→ **走 REST 插件，不走 MCP**。
      依据：OCR 同时提供 REST 与 MCP（用户确认 + `/health` 自报），**因此不属于"必须走 MCP"**；而 MCP 侧描述 509 字符且不可覆盖、错误被 `mask_error_details` 吞掉、硬编码 `REQLLM` 多一轮 LLM（§3.4 实测对比表）。
      **连带修订**：§3.4 "必须走 MCP" 的判据从「第三方现成 MCP server」收窄为「对端**只**暴露 MCP」；新增红线 4（端点配置化，因 OCR 将搬迁）。
- [x] **A7 58381 / 58382 是否常驻**（2026-12-12）→ **会常驻**（用户拍板）。
      实测：58 的 crontab `@reboot sleep 60 && model-ctl.sh start boot`，两进程已跑 15h45m。
      **连带更正**：第六版「端点非常驻、当 L3 前要先解决常驻问题」**撤回**；15441 未运行从「文档过期」改为「**互斥设计**」（§2.2.1 / §7）。
      **新发现**：模型进程无 systemd unit，崩溃不重启；58 内存 free 已为 0（available 27G），Strata engine RSS 50.8G。
- [x] **A5 control 的场景 / 电源能否做成工具**（2026-12-12）→ **能**。
      「语音/文本确认后由模型触发」**不算** `control/AGENTS.md` 禁止的"新增触发方式"——该约束的对象是无人值守的自动/定时/批量触发。
      同时该硬约束**不绝对化**：改为从严准入 + 人工确认 + 按业务场景逐项判断。原"一律排除"清单已改为 A/B/C 三级准入制（§3.3）。

### 8.2 需要先验证（B）

- [ ] **fsembed 文本向量的意图区分度够不够？**（不是接口兼容性——维度和归一化是小事）
      chinese-clip 的文本向量为**图文对齐**而训，对「卧室有点闷」与「开新风」这类同义意图未必可分。
      **验证方法**：拿 §5.1 用例算一遍类内/类间相似度和最近质心准确率，半天可出结论。**先于把 L1 画进架构。**
- [ ] **§5.1 六层 72 条用例从未跑过**，L2 的工具选择准确率是空白。需先跑基线 + 加一组 58 GPU 对照。
- [ ] **58 的 GPU 端点能否当 L2/L3？** `tool_calls` 已实测通过（58381 / 58382 均正确产出工具调用，§2.1），**但“当工具路由”仍未测**——单工具能调对不等于 30 个工具里能选对。
      需补三项：① 多工具（10 / 30 个）场景的选对率；② 58381 的 thinking 开关（实测默认开，烧 16 reasoning tokens）；③ 30 个工具声明下的 prefill 延迟（实测 `prompt_per_token_ms: 9.67`，会线性放大）。
- [x] ~~**PaddleOCR 10201 接进小智走 MCP 是否可行？**~~ → **已拍板：不走 MCP，走 REST 插件**（A6，2026-12-12）。
      握手本身已实测可行（curl 走通了 `initialize` → `mcp-session-id` → `tools/list` → `tools/call`），**但工具本身不适合直接接**：描述 509 字符且不可覆盖、5 个参数、错误被 `mask_error_details=True` 吞成一句 `Error calling tool 'ocr'`。
      **仍未验证**：① 小智 `server_mcp` 的 streamable-http 客户端能否连上（我是用 curl 手工走的，小智的 `mcp_client.py` 未实测）；② REST 插件形态接进小智后的实际表现；③ 工具名跨源唯一（若真走 MCP，`ocr` 这个名字得核一遍）。
- [ ] **OCR 搬迁后的端点与形态**：用户已确认会搬迁，但**搬到哪台机、端口是否变、是否仍双协议，均未定**。231 上已有一份同版 OCR（CPU 8 线程），58 上是 16 线程。接入前必须把 base_url 做成配置项（红线 4）。

### 8.3 设计缺口（C / D）

- [ ] **L0 的判定信号没有定义**（D1）：靠什么判"命中"（关键词 / 设备身份 / 会话状态）？P1a 到 P2 之间靠什么选组？L1 未命中或 fsembed 不可用时，L2 拿全量工具还是默认组？
- [ ] **设备端工具未纳入分组**（D4）：`DEVICE_MCP` / `DEVICE_IOT` 每连接动态出现，现网 `self.audio_speaker.set_volume` 是写操作。归哪个组、算不算写、闸门怎么拦？
- [ ] **L3 的降级与守护没有定义**（D3）：常驻已拍板（A7），但**三个缺口仍在**：① 模型进程无 systemd unit，崩溃不重启；② 58 内存 free 已为 0（available 27G，Strata engine RSS 50.8G）；③ 58 整机宕机 / OOM / 显存被占时 L3 怎么退到 L2、怎么提示用户。入口自身在 231（**实测 23101–23103 无监听，voiceserver 当前 inactive**），可用性目标也没有定义。
- [ ] **HTTP 文本入口的鉴权**（C5）：谁可以调、怎么认证、限不限网段？它共享全部工具而现网 `auth.enabled=false`。
- [ ] **凭据落点**（C2）：`data/.mcp_server_settings.json` 位于 `.gitignore` 忽略的业务目录内，属"未登记文件"。MCP server 应从受管位置（`/etc/<biz>.env` 600）读凭据，不是把 token 写进 json。
- [ ] **新组件归属**（C4）：薄 MCP server 跑在哪台机、怎么部署、是否纳管、归哪个仓？本仓零依赖纪律要求登记例外。
- [ ] **A 级写工具的确认交互怎么设计**（A5 拍板带出）：`chat()` 是流式直送 TTS，"确认请说确认"这类交互不是加 flag 能解决的。具体要定：确认话术要不要绑定具体动作与参数、确认有效期多久、确认被否定/超时后的行为、能否跨轮复用。
- [ ] **A/B 级分界需要逐项过一遍**（A5 拍板带出）：§3.3 的分级是按"影响范围 + 可逆性"初判的，B 级那四项（HMS 全量重扫 / iptv 重启 / AirMonitor s3/voice / download 发版）**尚未逐项写评估结论**。接入前必须补：影响面 / 可逆性 / 最坏后果 / 是否有状态回读。

### 8.4 已关闭

- [x] ~~`hb.669915.xyz` 现网真实状态~~ → 已上线，解析 `192.168.5.100`，`:10060/panel/status` 返回 200
- [x] ~~要不要现在上 `mcp-endpoint-server`~~ → 不上，接内部服务用不上（§1.4）
- [x] ~~homebrief 整改单 R07 怎么处理~~ → 已迁出为独立仓库，本仓不再管
- [ ] control 的 `probe` 端点是否覆盖全部 4 台设备（作为"安全只读探测"的工具基础）——**仍待确认**

---

## 附录：数据核对说明

本文档 star / 许可 / 最近推送时间通过 GitHub API 于 2026-12-10 实测；自研项目接口形态通过代码实读（2026-12-10），**代码引用钉在小智 commit `4095993`**。

**与二手文章不一致之处（已修正）**：

| 项目 | 二手文章说法 | 实测 |
|---|---|---|
| `baiyanlong/mqtt-mcp-server` | 被列为推荐 | 仅 3 star、无许可证、2026-05-30 后未更新 |
| `rhasspy/rhasspy3` | 部分文章仍推荐 | `archived: true`，2023-12-26 最后推送 |
| `rhasspy/wyoming` | 广泛引用 | 该路径不存在，已迁至 `OHF-Voice/wyoming` |
| `unla-project/unla` | 搜索结果给出的路径 | 实际为 `AmoyLab/Unla` |

**开源项目状态变化快，落地前请重新核对。**

---

## 9. 修订史

| 版本 | 日期 | 改了什么 | 触发 |
|---|---|---|---|
| 第一版 | 2026-12-10 | 仅基于开源生态调研，结论是"需组装 + 自写 MQTT 工具层" | 初始 |
| 第二版 | 2026-12-10 | 读完自研代码后：MQTT 层不必写（HTTP 镜像已存在）；小智已是入口；fsembed 可当语义底座；**误判"大模型做路由已被实测否证"** | 读自研代码 |
| 第三版 | 2026-12-10 | 读完小智源码后：修正 `mcp_endpoint` 方向性（它也是客户端）；评估二次开发量 480–520 行；提出两个阻断性缺陷 | 读小智源码 |
| **第四版** | **2026-12-12** | **按评审逐条修订**：<br>① A1「大模型不做路由」从"已否证"改为**未验证**（金丝雀是安卓权限题，与工具路由无关；被测模型是 Qwen4-35B-A3B 非 125B；125B 的 `tool_calls` 实际通过）<br>② A2 删掉"2 个工具就崩"——实测归因是 `get_lunar` 的**长描述**，且 72 条用例从未跑过<br>③ A4 新增 §2.3.4④ 走 MCP 的四个问题 + P0 三条验收<br>④ A5 control 写操作列为待拍板<br>⑤ B1 工具顺序：同进程稳定，**跨进程启动才变**，严重度从"评测不可信"降为"跨启动不可比"<br>⑥ B2/B3/B4/B5/B6/B7/B8/B9/B10/B11 事实更正<br>⑦ C1–C6 对齐本仓硬约束（审计日志 / 凭据受管位置 / 零依赖 / HTTP 入口鉴权 / 写闸门故障注入）<br>⑧ D1–D4 补设计缺口（§8.3）<br>⑨ 三版叠写压成单一现状视图（§0）；清除 `L<行号>` 式互引用，改用「节号 + 原句」；钉 commit | `history/本地AI统一入口-评审-2026-12-11.md` |

| **第五版** | **2026-12-12** | **A3 + A5 拍板落地**：<br>① **A3 定为并存而非二选一**——新增 §3.4，含 5 类执行器并存证据、两条路径 10 维差异表、三轴选型判据、三条红线（写操作默认不走 MCP / 跨源工具名全局唯一 / 分组过滤只改一处）。**此前把 A3 描述成"两条互不兼容的路"是偏了的**<br>② **A5 定为"能做"**——新增 §3.3，原"一律排除"清单改为 A/B/C 三级准入制；「语音确认后由模型触发」不算"新增触发方式"；该硬约束改为从严准入 + 人工确认 + 按业务场景逐项判断<br>③ P0 形态定为**走插件**（四项判据全中）；P1a 改造点从"改 3 个函数"收窄为**改 `get_function_descriptions()` 一处**（它位于 5 类执行器汇合点之上）<br>④ §8.1 从"必须先拍板"改为"已拍板"；§8.3 补两条 A5 带出的缺口（确认交互设计 / B 级逐项评估） | 用户拍板 A3 + A5 |

| **第六版** | **2026-12-12** | **按 58 实际部署更正 + OCR 新发现**：<br>① §1.1 服务清单拆行：localmodel 改为 58381 / 58382（删 15441），**新增 PaddleOCR 10201**<br>② §1.3 推理端点补全实测信息：模型 ID（`qwen3.8-flash-next-iq3_xxs` / `qwen3-vl-8b-igpu`）、进程 PID、RSS ~50G、VRAM 21,120 MiB、n_ctx；**新增 OCR 服务行**<br>③ **§2.1 补 `tool_calls` 端到端实测**——两个端点均 `finish_reason: tool_calls` 且参数正确；带出两条新约束（58381 默认开 thinking、prefill `9.67 ms/token` 会随工具声明数线性放大）<br>④ §2.4 补四端口实测状态表 + RSS 50G 的内存竞争提醒<br>⑤ §2 架构图与分层表的 L3 改为具体端点<br>⑥ §7 不一致清单新增两条（15441 口径过期 / PaddleOCR 未登记）<br>⑦ §8.2 拆出 PaddleOCR 接入验证项（streamable-http 握手 / `detailed` 模式 JSON 退化风险 / 工具名跨源唯一） | 用户提供 58 部署信息 + 实测探测 |

**第六版遗留**：§8.3 设计缺口（L0 判定信号 / 设备端工具分组 / L3 可用性 / HTTP 入口鉴权 / 凭据落点 / 新组件归属 / 确认交互 / B 级评估）仍待补；§8.2 验证项（fsembed 意图区分度 / 72 条基线 / 58 多工具选对率 / PaddleOCR 接入）仍未跑。

| **第七版** | **2026-12-12** | **三条用户拍板 + 实测复核，含两处旧结论撤回**：<br>① **【撤回】58 端点非常驻** —— 用户拍板 58381/58382 会常驻，实测 crontab `@reboot sleep 60 && model-ctl.sh start boot`、两进程已跑 15h45m。§2.2.1 整节重写（从「可用性没有定义」改为「常驻已确认，缺的是守护与降级」），§2 架构图与分层表、§6.1 不建议清单同步<br>② **【撤回】15441 未运行是文档过期** —— 实为**互斥设计**：`model-ctl.sh` 注明 dgpu（15441）与 Strata 抢 2080Ti 显存互斥，开机组合是 `boot = strata + igpu`。§7 该条改写<br>③ **【新发现】模型进程无 systemd unit** —— `systemctl list-units` 里模型相关 unit 一个都没有（只有 `paddleocr.service`），全靠 `setsid nohup`；58 内存 free 已为 0（available 27G），Strata engine RSS 50.8G<br>④ **【判据收窄】OCR 不属于「必须走 MCP」** —— 用户确认 OCR 同时支持 API 与 MCP，实测 `/health` 自报两条路。§3.4「必须走 MCP」从「第三方现成 MCP server」收窄为「对端**只**暴露 MCP」<br>⑤ **【新拍板 A6】OCR 走 REST 插件不走 MCP** —— 新增 §3.4 实测对比表（8 维）：MCP 侧描述 509 字符且不可覆盖、5 个参数、错误被 `mask_error_details=True` 吞成一句、硬编码 `REQLLM`；REST 侧可压描述、可 `RESPONSE`、错误文案自控<br>⑥ **【新红线 4】端点地址一律配置化** —— 因 OCR 明确后续会搬迁<br>⑦ §1.1 / §1.3 / §8.1（A6/A7）/ §8.2 / §8.3 同步；§2.3 撞号改为 §2.2.1<br>⑧ 实测补证：231 上有同版 OCR（md5 `4921546…`，CPU 8 线程）；MCP 握手 curl 走通但绝对路径是**相对 MCP server 进程**解析（58 读不到 231 的文件） | 用户三条拍板 + 复测 |
