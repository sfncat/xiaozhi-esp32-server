# 架构（一页）

> 本页只固化**已有事实**与**已拍板结论**。标 ⚠ 的是未定项，不要当成设计输入。
> 详细依据：`docs/design/本地AI统一入口-开源调研.md`（选型与实读）、`docs/design/小智二次开发规范.md`（怎么改）。
> **§0 是 2026-12-31 的现网全链架构图（现行）**；§1–§5 是 2026-12-12 小智入口时期的整理，仅作背景，现状以 §0 与各子项目 README 为准。

## 0. 现网全链架构图（2026-12-31 · Mermaid）

> 口径：IH `1.6.3`，阶段 1（HISC 七页 + 10099 管理接口 + 页面签发令牌）已部署；阶段 2–5（送数据入口、视图主动送、发送出口搬进 IH、飞书三路改适配器）未做。
> 对外入口只有 `https://ih.669915.xyz`（nginx → `127.0.0.1:10098`）；`10099` 仅本机回环；双机 HA（VIP `192.168.5.100` → 230 主 / 212 备），unit 随 VIP 漂移。

```mermaid
flowchart LR
    %% ===== 业务事实源 =====
    subgraph BIZ["业务事实源（只产出领域事实，不改上游代码）"]
        DS["DailyStack 日程 / 待办<br/>:10052"]
        AM["AirMonitor 空气 / 预报<br/>:10057"]
        FS["飞书文档 / 多维表<br/>展览 · 活动速报 · 游戏"]
        MTL["摩天轮演出<br/>motianlun.cn"]
        NW["network · netwatch<br/>route50"]
    end

    %% ===== HIS 侧适配层 =====
    subgraph ADAPT["HIS 侧适配层（只读接入 · 不改业务）"]
        BR["dailystack-bridge<br/>SSE 主通道 + pull 兜底"]
        SV["schedule-view :10091<br/>折叠当前状态 · 口径在服务端"]
        AV["airmonitor-view :10092<br/>AM 归一 /api/view · /api/weather"]
        MTA["motianlun 适配器<br/>抓取 · 比价 · 拼卡 · 落快照"]
        PUSH["feishu 定时推送<br/>展览 / 速报 / 游戏"]
    end

    DS -->|"SSE ?kind=todo + pull"| BR
    BR -->|"events.jsonl"| SV
    AM --> AV
    MTL --> MTA
    FS --> PUSH

    %% ===== IH 信息中心 =====
    subgraph IH["IH · InfoHub 1.6.3（127.0.0.1:10098 · HA 230/212 · https://ih.669915.xyz）"]
        direction TB
        ING["写入<br/>① connector 拉取：飞书×3 · air_view 15s · weather_view · schedule_view + wake · shows_motianlun<br/>② fact 推入 POST /api/info/fact（netwatch）<br/>③ 写闸门 POST /api/write/&lt;route&gt;（write scope 令牌 + allow_write）"]
        PROC["归一 · 字段映射 · 新鲜度 · 变更序号 seq"]
        DB[("SQLite<br/>items · events · source 水位<br/>delivery_intents · facts · tokens（哈希）")]
        OUT["出口<br/>只读查询 /api/info/query · /preset/{name} · /voice/answer<br/>变更门铃 SSE /api/info/events（帧只当闹钟）<br/>投递闸门 POST /api/info/deliver（指纹 + 投递日去重）"]
        ADM["管理接口 127.0.0.1:10099<br/>summary / config / items / timeline / consumers / deliveries / facts / tokens"]
        ING --> PROC --> DB --> OUT
        DB --- ADM
    end

    FS -->|"拉：feishu_bitable / docx"| ING
    AV -->|"拉：air_view / weather_view"| ING
    SV -->|"拉：schedule_view + wake SSE"| ING
    MTA -->|"拉：shows_motianlun 快照"| ING
    NW -->|"推：fact 事件"| ING

    %% ===== 消费方 =====
    HB["HomeBrief 展示平台 :10060<br/>Pi · 网页 · Android"]
    VOICE["语音入口 · 小智 :10095<br/>query_info 插件"]
    HISC["HISC 业务管理台 :10090<br/>https://his.669915.xyz · 七页"]

    OUT -->|"只读查询 + 变更门铃"| HB
    OUT -->|"voice/answer"| VOICE
    ADM <-->|"服务端转调 /api/admin/*"| HISC
    HISC -.->|"运维：视图重启 · 配置发布 · 手动拉取"| ADAPT
    HB -->|"POST /api/write/todo/done（已办写回）"| ING
    ING -->|"todo_done 执行器 · baseRev 写回"| DS

    %% ===== 通知出口 =====
    subgraph OUTLET["唯一通知出口（现状：闸门在 IH，发送实现仍在网关 notifier）"]
        NP["notifier.deliver_or_publish()<br/>feishu_gateway/notifier.py"]
        PUB["notifier.publish()<br/>HTTP 主路 → 重试 → MQTT 兜底 → outbox + 审计"]
    end
    PUSH -->|"cron 生成通知卡"| NP
    MTA -->|"cron 生成通知卡"| NP
    NP -->|"闸门开启：POST /api/info/deliver（投递令牌）"| OUT
    OUT -->|"去重后调用 publish"| PUB
    PUB -->|"POST /panel/notice"| HB
    PUB -.->|"MQTT 兜底 :10066"| HB
    PUB -->|"双失败"| OBOX[("outbox + 审计")]
```

**读图要点**

- **信息只走一条主链**：业务事实 → HIS 适配/视图（只读）→ IH（汇总/归一/查询/闸门）→ 展示层（HB）/ 语音 / 管理台；业务不直推展示层。
- **IH 四件事**：收（拉 + fact 推 + 写闸门）→ 存（SQLite：条目 / 变更序号 / 源水位 / 投递账本 / fact / 令牌哈希）→ 处理（归一、新鲜度）→ 出（只读查询、变更门铃、投递闸门）；管理接口只绑 `127.0.0.1:10099`，由 HISC 服务端转调。
- **变更门铃与上游订阅**：SSE 帧只当闹钟，内容一律回拉快照（`schedule_view` 订 schedule-view、HB 订 IH）；帧不带业务内容。
- **通知出口现状**：四路推送（展览 / 速报 / 游戏 / 摩天轮）先经 IH 投递闸门做「该不该发 + 内容指纹按日去重 + 审计」，实际发送仍调网关 `notifier.publish()`（HTTP 主路 → 重试 → MQTT 兜底 → outbox + 审计）；阶段 4 才把发送实现搬进 IH。
- **写控制收在 IH**：写回只走 `POST /api/write/<route>`（`scope=write` 令牌 ∧ 消费方 `allow_write`），当前路由 `todo/done`（HB 待办已办写回 DailyStack，带 `baseRev` 防盲覆盖）；env 令牌永远只读。
- **凭据**：管理 / 推送 / 飞书密钥在 `/etc/*.env`（600）；页面签发令牌只存哈希在 IH 库（明文仅签发响应出现一次）。
- **相邻系统**：HA 管双机 VIP 与 unit 启停、222 模型层（20001–20005）供语音 LLM / OCR / 向量 / 人脸，均不在信息主链上。

## 1. 定位

HomeInfoServer = 家庭信息中枢。四个环节对应四种动作，**入口只有一个**（小智），不为每个环节另造网关。

> **名词口径（2026-12-18 钉死）**：**HIS** 指整个 HomeInfoServer 系统；其信息中心组件是 **IH（InfoHub）**；**HIS 控制台**（his-console）是 **HIS 业务管理台**（已上线，写动作按放行登记开放）。定位唯一真值见 `docs/design/HIS定位与名词口径-2026-12-18.md`。

| 环节 | 做什么 | 承载者 | 现状 |
|---|---|---|---|
| 收集 | 从各服务 / 外部源取数 | 小智工具层（插件优先）、`feishu/` 定时拉取 | 仅 AirMonitor 预报 1 个工具已接；**日程/待办来源已定为 DailyStack（只读）**，**订阅侧已接**（SSE 主通道 + pull 兜底，`dailystack-bridge/` 已上线），**消费端插件未写** |
| 汇总 | 落到可查询的一处 | ⚠ 未定（SQLite / 文件 / 联邦查询） | 无 |
| 处理 | 语义路由、小模型选工具、OCR / VLM 理解 | 小智 L0–L3 + 58 的推理端点 | 只有 L2 直连模型，L0/L1 未做 |
| 展示 | 屏端卡片、语音播报、推送 | HomeBrief 10060、piper TTS、飞书群 | piper 已接，屏端未接 |

## 2. 分层（已拍板的方向，不是已实现）

```
语音入口 (WS) / 文本入口 (⚠ 未开)          ← 小智已有 WS，HTTP 文本端点需新写
        │
   L0 工具分组 + 写操作闸门（代码，0 延迟）   ⚠ 未实现
        │ 未命中
   L1 语义路由（fsembed 当 encoder）         ⚠ 未实现，且 encoder 区分度未验证
        │ 未命中 / 需选工具
   L2 小模型 function calling（已有）        ✅ 现网在用（只有 1 个工具）
        │ 复杂 / 兜底
   L3 大模型（58:58381 Strata 125B）         ✅ tool_calls 实测通过，多轮编排未验证
        │
        ▼ 两条路径并存：进程内插件（SERVER_PLUGIN） / 服务端 MCP（SERVER_MCP）
   AirMonitor · homebrief · framestory · control · HomeMedia · netinv · ha-toolkit …
```

判据（规范 §3.0）：高频 + 只读 + 要 `RESPONSE` 省一轮 LLM + 需 pytest → **插件**；要被别的客户端复用、或对端只暴露 MCP → **MCP**。**写操作只能走插件**（MCP 丢 `speaker`、`max_retries=3` 会放大重复执行）。

## 3. 服务矩阵（端口来自调研 §1.1，未逐端口复测）

| 服务 | 端口 | 本项目用途 | 读 / 写 |
|---|---|---|---|
| AirMonitor | 10057 | 空气、预报（`/api/forecast/latest` 已接成 `get_weather` 分支） | 读多；写 = 空调新风档位 |
| **HIS airmonitor-view** | **10092**（vip100 / home-a，原 10071@231） | **HIS 侧 AM 只读视图**：读 AM 三端点归一成 HB 同构 shape，供展示层消费；`AirMonitorClient` 的替代前置 | 只读 |
| **HIS schedule-view** | **10091**（vip100 / home-a，原 10069@231） | **HIS 侧日程/待买只读视图**：折叠 `dailystack-bridge` 事件流，口径在服务端做完 | 只读 |
| **DailyStack（日程/待办）** | 10052（VIP `192.168.5.100`，勿写 230） | 日程与待办的**唯一来源**，只读；契约见 `docs/design/dailystack-日程待办接入.md` | **只读**（写回会撞它的同步层，另议） |
| homebrief panel | 10060 | 屏端展示、通知卡片 | 读多；写 = 屏端行为 |
| framestory sync / fsembed | 10054 / **222:20004（CLIP）/ 222:20005（人脸）** | 照片元数据、文本/图像向量检索、人脸检测聚类；231 旧 `10055` 已停；见 `docs/design/222模型层部署真值.md` | 检索只读（代码/索引真值归 FS） |
| HomeMediaServer | 10051 | 媒体库检索 | 读多；`/api/scan` 重 IO |
| control | 10065 | 场景与设备（真实开关电视/功放） | **物理世界写入最重** |
| netinv / ha-toolkit | 10059 / 10050 | 网络资产、全网开关 | 写改 yaml / 全网级开关（C 级） |
| OCR（RapidOCR） | **222:20003**（REST `/ocr` + MCP `/mcp` 同端口） | 图片取字，走 REST 不走 MCP；**全家族唯一入口**，58/231 原 `:10201` 已于 2026-12-13 停 | 纯计算 |
| 推理端点 | 58381 / 58382 | L3 兜底 / VLM 看图 | 纯推理 |
| ollama（231） | 11434 | **已停用**（2026-12-15 09:31 起 inactive；语音 LLM 已改走 222:20001） | — |
| **222 模型层（现役）** | 20001–20005 | 20001 LLM-1.7B / 20002 LLM-0.6B / 20003 OCR / 20004 fsembed CLIP / 20005 fsembed 人脸；见 `docs/design/222模型层部署真值.md` | 纯推理（只读） |
| xiaozhi | **10095 WS**（vip100 / home-a=230，2026-12-15 迁入；OTA 10094 已关） | 本仓主体；当前只有 Pi（显示端，连 HB 10060，不走语音端口）；P4/C5 回用时再开 10094，LLM = 222:20001 | — |
| piper TTS | 10096（vip100 / home-a） | 本地 TTS，voiceserver 的 `TTS.PiperTTS.api_url` 指 `127.0.0.1:10096` | — |
| HIS voice-ctl | 10097（vip100 / home-a） | S3 语音开关：起停本机 voiceserver/piper（`X-Voice-Token`）；LLM 在 222，不管理 ollama | 写 = 启停本机 unit |
| his-console | 10090（vip100 / home-a，已登记台账；原候选 10070） | **HIS 业务管理台**：管理 IH 及 HIS 其他组件的配置 / 运行 / 动作 / 审计；已上线，不在语音链路上 | 写动作按放行登记开放（视图重启 / 受限同步 / 手动拉取 / 受管配置发布）；业务全量写按评审分期 |
| HIS feishu gateway | 10093（127.0.0.1，vip100 / home-a，原 8787@231） | HIS 唯一通知出口的网关进程（展览 / 游戏 / 活动 / 摩天轮 cron 调它） | 推送出口；cron 触发 |
| MQTT broker | 192.168.5.100:10066 | 各服务的控制面（网关不直连，走 HTTP 镜像） | — |

**已知不一致**：`config.yaml` 默认写 8000/8003，现网运行值是 **10095（WS；OTA 10094 当前关闭）**（调研 §7）。照文档连端口会连错。

**相邻系统（不是本项目）**：家庭设备监控平台（设计稿在 `network_tools_for_home/docs/device-monitor-design-2026-12-11.md`，未开发）若落地，会成为一个"收集"数据源；本项目不实现它，也不复制它的端口表。

## 4. 已拍板的四条（推翻前先问）

| # | 结论 | 落点 |
|---|---|---|
| A3 | 插件与 MCP **并存**，按三轴判据选路径，不是二选一 | 规范 §3.0 |
| A5 | `control` 的写端点**可以**做成工具，但走 A/B/C 三级准入 + 人工确认 | 规范 §3.6 |
| A6 | OCR 走 **REST 插件**，不走 MCP（描述 509 字符不可覆盖、错误被 mask） | 规范 §3.0 |
| A7 | 58381 / 58382 **常驻**，但无 systemd unit、崩溃不重启 → 只能当兜底，不能当 SLA | 规范 §7.1 D11 |

## 5. 还没定的（会直接改架构的）

1. **汇总层存哪**：SQLite / 文件 / 联邦查询，三选一未定（`PROJECT_STATUS.md` 等你决策）。
2. **L0 的判定信号**：靠什么判"命中工具组"？关键词、设备身份还是会话状态——没写。
3. **设备端工具归哪个组**：`DEVICE_MCP` / `DEVICE_IOT` 每连接动态出现，`self.audio_speaker.set_volume` 是写操作，闸门怎么拦没定。
4. **L1 的 encoder 能不能用**：fsembed 的文本向量是为图文对齐训的，同义意图是否可分——需拿六层用例算类内/类间相似度，半天可出结论，**先于把 L1 画进实现**。
5. **文本入口的鉴权**：未设计前不开（规范 §8.3 C5）。

## 6. 角色定位与信息面边界（2026-12-14 19:51 用户拍板）

> 本页只记结论锚点；完整纪律见 `docs/design/角色定位与消息统一规范-2026-12-14.md`。**不推翻 §4 的 A3–A7**，也不改变上表端口事实。

- **IH（InfoHub）= HIS 的信息中心**：收集、归一、去重、优先级、推送决策、沉淀、分发，唯一信息出口。
- **HA = 服务管理中心**（`ha-toolkit` 管理面 / 端口台账 / VIP 启停 / 健康页）；**network = 设备及网络管理中心**（资产、presence、watchdog、broker）。两者只向 IH 提供**只读状态**。
- **DS / AM / FS / HM 等 = 具体业务**：只产出领域事实，按「A 拉订阅 / B HIS 侧适配器」两种标准方式接入；**不得直推展示层、不得自建通知模式**。
- **HB = 展示平台**（Pi / 网页 / Android）：只消费 IH 分发，负责显示处理（level 淘汰 / 配额 / 划掉 / 渲染）；**不直连业务**。
- **HIS 客户端**（`client/android/`，未来或与 control / HB 终端合并）= 展示 + 语音入口：只连 IH，不绕过 IH 直读业务。
- **HIS 控制台（his-console）= HIS 业务管理台**：管理 IH 及 HIS 其他组件的配置 / 运行 / 动作 / 审计；已上线，写动作按放行登记开放（视图重启 / 受限同步 / 手动拉取 / 受管配置发布），方案见 `docs/design/HISC业务管理台-方案-2026-12-18.md`。
- 控制面（写端点、设备开关）仍按 `规范 §3.6` A/B/C 闸门，不混入信息流；统一 ingest（模式 C）为预留，启用需单独拍板。
