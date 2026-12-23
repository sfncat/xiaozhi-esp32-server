# InfoHub 能力说明（对外版）

> 用途：给 HIS 体系内其它组件 / 消费方快速了解 InfoHub **能提供什么、怎么接、边界在哪**，可整份转发。
> 更新日期：2026-12-20（HomeBrief 接入 + 稳定性承诺）｜ 维护方：HIS 业务侧 ｜ 对接指南：`IH对接指南-消费方-只读查询-2026-12-19.md`（读）、`IH对接指南-生产者-推fact事件-2026-12-18.md`（写）
> 实现真值：`info-hub/README.md`、`docs/design/HIS信息中心统一接入与多消费方案-2026-12-17.md`、`docs/design/InfoHub-fact接入-HIS签认单-2026-12-18.md`

## 0. 一句话结论

InfoHub 是 HIS 的信息中心，提供**三类能力**：① 统一的**只读信息查询**；② 受控的**通知投递闸门**（单发送者 + 内容指纹幂等）；③ **fact 事件接入**（外部推入的事实写路径，2026-12-18 契约签认并**已上线真发**）。三类能力**凭据独立、互不越权**——只读查询、受控投递、fact 接入是三套独立契约，各有各的令牌与白名单。服务默认 `127.0.0.1:10098`，纯 Python 标准库 + SQLite，无第三方包 / Node / 前端构建依赖。

## 1. 能力总览

| 能力域 | 提供什么 | 典型消费方 | 现状 |
|---|---|---|---|
| 统一只读查询 | 一个接口查全部 kind，带权限白名单 / 新鲜度 / 上限保护 | HB 看板、语音、console | 已上线（只读） |
| 通知投递闸门 | 单发送者收口 + 内容指纹去重账本，走 HIS 唯一出口 | 四路推送网关 | 已全量接管（12-18） |
| fact 事件接入 | 外部生产者推入事实事件（幂等账本 + 全量审计），默认不通知 | network netwatch（首批，真发已激活） | **已上线**（2026-12-18，入口 `ih.669915.xyz`） |
| 数据源汇聚 | 7 路真实源（飞书 ×3 + 空气 + 待办 + 天气 + 摩天轮演出），统一写入路径、周期刷新 + 上游变更订阅 | （内部能力） | 已上线 |
| 消费方权限 | 按令牌 + source/kind/字段白名单过滤，默认拒绝 | 全部 | 已上线 |
| 自描述与健康 | kinds / sources / health 端点，供消费方自适应 | 全部 | 已上线 |

## 2. 能查什么（数据种类 kind）

| kind | 含义 | 真实来源 | 规模（12-17 实测） |
|---|---|---|---|
| `exhibition` | 展览 | 飞书多维表（全量分页 + 条数核对） | 158 条，其中 upcoming 131 |
| `show` | 活动速报 / 演出 | 飞书「活动速报」docx；摩天轮折扣演出 `shows_motianlun`（`1.2.0` 起） | 21 条，其中未过期 15；摩天轮 77 条 |
| `game` | 支持游戏列表 | 飞书「nx2android 支持游戏」docx（全表快照） | 173 条 |
| `air` | 房间空气读数 | AirMonitor 只读视图（10092） | 1 条真实读数 |
| `schedule` | 待办日程 | schedule-view 只读投影（10091，pending） | 当前 0 条 |
| `weather` | 今明两天天气预报（`1.2.0` 起） | AirMonitor 只读视图 `/api/weather`（10092） | 1 条 |

另有 `article`（文章 / 资讯）为样例与 rolling_window 保留 kind。对外提供 **7 个预设**：`upcoming_exhibitions`、`recent_articles`、`recent_collected`、`home_air`、`pending_schedule`、`recent_shows`、`recent_games`；`1.2.0` 起再加 `home_weather`（天气预报）与 `discount_shows`（摩天轮折扣演出），共 **9 个**。

## 3. 查询接口（GET，只读）

| 路径 | 鉴权 | 用途 |
|---|---|---|
| `GET /health` | 公开 | 存活、版本、模式 |
| `GET /api/info/query?kind=&source=&q=&window=&status=&sort=&order=&limit=` | 消费方令牌 | 统一有上限只读列表 + freshness + `truncated` |
| `GET /api/info/preset/{name}` | 消费方令牌 | 配置化预设查询 |
| `GET /api/info/kinds` | 消费方令牌 | 可见 kind 字段提示 / 别名 / 模板 |
| `GET /api/info/sources` | 消费方令牌 | 来源新鲜度（非管理方隐藏地址 / 原始错误） |
| `GET /api/info/voice/answer?preset=...` | 消费方令牌 | 语音固定只读入口（模板 ≤500 字） |
| `GET /api/info/events?since=<seq>[&source=…][&kind=…]` | 消费方令牌 | **变更门铃**（SSE，`1.2.0`）：帧只当闹钟（不带条目内容），收到就回拉快照；`/query` 返回带水位 `latest_seq` 用于开订阅；可按 `source` / `kind` 在自己白名单内收窄 |
| `GET /api/info/shadow-notices` | **仅管理令牌** | 影子通知意图（无副作用） |
| `GET /api/info/facts?source=&level=&since=&limit=` | **仅管理令牌** | fact 历史只读查询（`since` 是筛选不是游标，`truncated` 不称回放） |

`POST/PUT/DELETE` 一律 `405 READ_ONLY`（两个受控写路径除外，见 §4）。列表 `limit` 取 1..50 并带 `truncated` 标记；时间窗口口径 `overlap` / `point`（+08:00）；排序带 `source/kind/id` 次级键；多源各自返回 freshness：`ok` / `stale` / `never_synced` / `error`。

## 4. 受控写路径（POST）：通知投递闸门 + fact 事件接入

InfoHub 只有两个受控写路径，**凭据、账本、限流、审计完全独立**，互不越权：
只读查询与受控投递是**两套独立契约**——投递只对已授权的生产角色和 notice ID 开放，
查询令牌（含 console 之外的所有消费方）不因此获得任何写能力。

### 4.1 通知投递闸门（12-18 上线）

**解决什么**：原出口无成功去重账本，重复调用会重发。InfoHub 作为**唯一发送者**收口。

- 端点：`POST /api/info/deliver`，默认关闭，开启后只接受**独立投递令牌**（不复用 HB / console / 语音令牌）。
- 幂等键是**内容指纹 + 投递日**（`id+title+body+subtitle+expires_at` 再加服务器本地日期 的稳定 hash），不是 `notice.id`——避免同 id 隔天内容变化被误判重复；相对 TTL 卡同一天内重跑仍去重，跨天允许重发续期（HB 同 id 覆盖）。
- 账本落 InfoHub 自己的 **`delivery_intents` 表**（去重与投递意图归 InfoHub 所有；网关侧 outbox/审计是另一份，两者不是同一账本）；`notice.id` 支持精确或 `前缀*` 白名单（如 `expo-*`），字段按 HB NoticeRequest 白名单透传。
- 真正发送仍调用 HIS 唯一出口 `notifier.publish()`（HB HTTP 主路 → 重试 → MQTT 兜底 → 失败 outbox），闸门只做「该不该发 + 去重 + 审计」，不自带 HTTP / MQTT。
- **语义口径（不承诺恰好一次）**：按已持久化账本抑制同指纹的重复**尝试**。返回态：`sent`＝本次新发且发送出口报告成功（**不等于用户端已显示**）；`already_sent`＝命中账本且曾 sent，本次未外发；`pending_frozen`＝命中账本但此前未确认成功，**本次未外发也不算已送达**（需告警 + 人工处置，不静默丢弃）；`failed`＝本次发送失败；中断恢复产生的待决记录由运维显式重放，不自动补发；闸门 fail-closed。
- 当前接管四路：`expo-*`（展览）、`culture-*`（速报）、`games-update`（游戏）、`motianlun:digest`（摩天轮聚合）与 `motianlun:drop:*`（今日折扣加大单场红卡）。12-18 全量重推 28 条，零双发。推送等级走 HB 的 `level`（`red > yellow > info`）：今日活动、今天开票、今日折扣加大为 `red`。

### 4.2 fact 事件接入（2026-12-18 契约签认并上线）

**解决什么**：外部生产者（首批 network netwatch）把领域事实事件**推入 HIS 归档**——可查询、可审计；
**是否产生通知由 HIS 独立决策，默认不通知**（fact 入库不触发 `notifier.publish()`、不产生 HB 卡片）。

- 端点：`POST https://ih.669915.xyz/api/info/fact`（HTTPS 统一入口域名）；令牌↔`source` 绑定（如 `HIS_INFO_FACT_NETWATCH` → `netwatch`），**授权只看令牌，请求体自报来源不参与授权**。
- 信封（冻结版）：`{v, id, source, type, key, occurred_at, payload}`；`ts`（入库时刻）由服务端赋值，请求携带即 `400`；`key`=故障折叠键。
- 幂等三分：同 id 同内容 → `200 duplicate`；同 id 异内容 → `409 conflict`（隔离告警）；非法载荷/越界 → `400` 永久拒绝（隔离落审计，不重试）；超时/5xx/503 → 发送方退避补发（同 id）。
- 首批仅 route50 `netwatch` 的 9 类 P0/P1 事件 + 对应 `_recovered` 关闭记录（**只入历史、不投递**，允许乱序）；扩 type / 扩生产者走来源注册 + 双仓评审。
- 契约真值：`docs/design/InfoHub-fact接入-HIS签认单-2026-12-18.md`（与 network 仓回签单同版）。

## 5. 消费方怎么接

| 消费方 | 接入方式 | 凭据 |
|---|---|---|
| **HomeBrief**（家讯，客厅信息屏）——**已接入（2026-12-20）** | `/dashboard` 读预设 `home_air` / `home_weather` / `pending_schedule`；订阅变更门铃 `GET /api/info/events`；kiosk「信息流区」可配任意预设 | `HB_INFO_HUB_TOKEN`（即 IH 的 `hb` 消费方） |
| 语音 | 插件 `query_info(category?, keyword?)` → `/api/info/voice/answer`，`RESPONSE` 播报 | `HIS_INFO_VOICE_TOKEN` |
| his-console | 源健康 / 条目两张只读卡 | `HIS_INFO_CONSOLE_TOKEN` |
| 推送网关 | `config.delivery_gate` → `/api/info/deliver` | `HIS_INFO_DELIVERY_TOKEN` |

**预设名与消费方白名单是对外契约**：已上线的预设不改名、不下线，已登记消费方的白名单只增不减；要变走「变更预告 + 知会 + 过渡期」。已登记消费方名单与承诺全文见对接指南 §11。

四类令牌各自独立、按角色最小化；非管理方令牌无推送能力、看不到源地址与原始错误。令牌从受管环境变量申请，不进代码 / 文档 / 配置库。

## 6. 数据怎么来的（同步语义）

| 语义 | 行为 | 用在哪 |
|---|---|---|
| `snapshot` | 声明权威 scope，完整快照成功后才提交；同 scope 全量缺失判 tombstone | 展览多维表、游戏全表、活动 docx |
| `rolling_window` | RSS/Atom 按 `guid/id` 合并，滚出窗口不删除 | `article` |
| `delta` | 契约占位，**当前不可用**（配置校验直接拒绝） | — |

每个源按 `poll_every_s`（默认 900s）后台周期刷新；失败只标该源 stale，不影响其它源。配了上游变更订阅的源（如待办 `schedule_view`）另订上游 SSE，**帧只当闹钟**：一有变更立刻拉快照（实测约 1s），轮询只做兜底；空气 `air_view` 每 15s 拉一次。

## 7. 边界与限制（接入前必读）

- **查询侧只读**：无游标分页、无 `delta`；变更只走**门铃**（SSE 唤醒帧，不是可重放事件流——落后太多发 `gap`，客户端重取快照）；受控写路径仅 §4 两个（fact 已上线，真发运行中）。
- **通知侧**：不承诺恰好一次（§4.1 语义口径）；无「过期即自动撤回」（卡片按原 TTL 消退）。
- **语音**：`query_info` 直述「查一下…」可用，1.7B 省略式问句路由未达生产准入，按显式说法使用。
- **源覆盖**：摩天轮**通知**已接管；演出**数据源**自 `1.2.0` 起以 `shows_motianlun` 接入（折扣 / 低价演出）。跨源「谁便宜谁做主」的裁决仍在适配器里做，IH 只把结论当属性（`yield_to_feishu` / `feishu_price`）带上、不重算——两源各留各的事实。
- **网络与 HA 口径**：服务只绑 `127.0.0.1`、同机消费，不经域名不对外暴露；已纳管 `mode=ha` 双机（230/212 随 VIP 启停），**端到端切换/回切演练待验**——演练完成前不宣称跨机无重复/无遗漏。fact 经 `ih.669915.xyz`（InfoHub 统一对外入口域名）双机 nginx 泛证书终止 TLS，已上线（registry `upstream=127.0.0.1` loopback 代理，备机拒收 502 实测）。
- **凭据**：一律走 600 环境变量 / drop-in，不打印、不入库。

## 8. 接入须知

1. 新增 kind 需在 HIS 侧完成配置白名单 + 别名 / 语音模板 + 可见性策略，消费端不会自动理解新 kind。
2. 令牌向维护方申请，按消费方角色领取最小集；不要把 console / 管理令牌给客户端或非管理组件。
3. 需要即时刷新的展示方接变更门铃 `GET /api/info/events`（帧只当闹钟，内容回拉快照）；需要完整可重放历史 / 逐条事件流的场景当前不覆盖，先与维护方确认可行性。
4. 本文为对外能力说明，内部实现细节、部署分歧与凭据值不在本文出现，以对应真值文档为准。
