# InfoHub 能力说明（对外版）

> 用途：给 HIS 体系内其它组件 / 消费方快速了解 InfoHub **能提供什么、怎么接、边界在哪**，可整份转发。
> 更新日期：2026-12-18 ｜ 基线提交：`07f97cd6` ｜ 维护方：HIS 业务侧
> 实现真值：`info-hub/README.md`、`docs/design/HIS信息中心统一接入与多消费方案-2026-12-17.md`

## 0. 一句话结论

InfoHub 是 HIS 的信息中心，**一次接入即同时提供两类能力**：① 统一的**只读信息查询**；② 受控的**通知投递闸门**（单发送者 + 内容指纹幂等）。查询侧只读生产运行，通知侧已全量接管四路真实推送。服务默认 `127.0.0.1:10098`，纯 Python 标准库 + SQLite，无第三方包 / Node / 前端构建依赖。

## 1. 能力总览

| 能力域 | 提供什么 | 典型消费方 | 现状 |
|---|---|---|---|
| 统一只读查询 | 一个接口查全部 kind，带权限白名单 / 新鲜度 / 上限保护 | HB 看板、语音、console | 已上线（只读） |
| 通知投递闸门 | 单发送者收口 + 内容指纹去重账本，走 HIS 唯一出口 | 四路推送网关 | 已全量接管（12-18） |
| 数据源汇聚 | 5 个真实只读 connector，统一写入路径、周期刷新 | （内部能力） | 已上线 |
| 消费方权限 | 按令牌 + source/kind/字段白名单过滤，默认拒绝 | 全部 | 已上线 |
| 自描述与健康 | kinds / sources / health 端点，供消费方自适应 | 全部 | 已上线 |

## 2. 能查什么（数据种类 kind）

| kind | 含义 | 真实来源 | 规模（12-17 实测） |
|---|---|---|---|
| `exhibition` | 展览 | 飞书多维表（全量分页 + 条数核对） | 158 条，其中 upcoming 131 |
| `show` | 活动速报 / 演出 | 飞书「活动速报」docx | 21 条，其中未过期 15 |
| `game` | 支持游戏列表 | 飞书「nx2android 支持游戏」docx（全表快照） | 173 条 |
| `air` | 房间空气读数 | AirMonitor 只读视图（10092） | 1 条真实读数 |
| `schedule` | 待办日程 | schedule-view 只读投影（10091，pending） | 当前 0 条 |

另有 `article`（文章 / 资讯）为样例与 rolling_window 保留 kind。对外提供 **7 个预设**：`upcoming_exhibitions`、`recent_articles`、`recent_collected`、`home_air`、`pending_schedule`、`recent_shows`、`recent_games`。

## 3. 查询接口（GET，只读）

| 路径 | 鉴权 | 用途 |
|---|---|---|
| `GET /health` | 公开 | 存活、版本、模式 |
| `GET /api/info/query?kind=&source=&q=&window=&status=&sort=&order=&limit=` | 消费方令牌 | 统一有上限只读列表 + freshness + `truncated` |
| `GET /api/info/preset/{name}` | 消费方令牌 | 配置化预设查询 |
| `GET /api/info/kinds` | 消费方令牌 | 可见 kind 字段提示 / 别名 / 模板 |
| `GET /api/info/sources` | 消费方令牌 | 来源新鲜度（非管理方隐藏地址 / 原始错误） |
| `GET /api/info/voice/answer?preset=...` | 消费方令牌 | 语音固定只读入口（模板 ≤500 字） |
| `GET /api/info/shadow-notices` | **仅管理令牌** | 影子通知意图（无副作用） |

`POST/PUT/DELETE` 一律 `405 READ_ONLY`（唯一例外见 §4）。列表 `limit` 取 1..50 并带 `truncated` 标记；时间窗口口径 `overlap` / `point`（+08:00）；排序带 `source/kind/id` 次级键；多源各自返回 freshness：`ok` / `stale` / `never_synced` / `error`。

## 4. 通知投递闸门（POST，12-18 上线）

**解决什么**：原出口 `notifier.publish()` 无成功去重账本，重复调用会重发。InfoHub 作为**唯一发送者**收口，保证同一内容只投一次。

- 端点：`POST /api/info/deliver`，默认关闭，开启后只接受**独立投递令牌**（不复用 HB / console / 语音令牌）。
- 幂等键是**内容指纹**（`id+title+body+subtitle+expires_at` 的稳定 hash），不是 `notice.id`——避免同 id 隔天内容变化被误判重复。
- 账本落 `delivery_intents` 表（`pending/sent/failed/unknown`）；`notice.id` 支持精确或 `前缀*` 白名单（如 `expo-*`），字段按 HB NoticeRequest 白名单透传。
- 真正发送仍调用 HIS 唯一出口 `notifier.publish()`，闸门只做「该不该发 + 去重 + 审计」，不自带 HTTP / MQTT。
- **不宣称 exactly-once**：DB 提交与发送之间断电可能留 `pending`，由运维显式重放，不自动补发；闸门 fail-closed。
- 当前接管四路：`expo-*`（展览）、`culture-*`（速报）、`games-update`（游戏）、`motianlun:digest`（摩天轮）。12-18 全量重推 28 条，零双发。

## 5. 消费方怎么接

| 消费方 | 接入方式 | 凭据 |
|---|---|---|
| HB 看板 | 一次接入 `/api/info/query` / `preset` / `kinds`，按字段提示通用渲染 `GET /panel/feed` | `HB_INFO_HUB_TOKEN` |
| 语音 | 插件 `query_info(category?, keyword?)` → `/api/info/voice/answer`，`RESPONSE` 播报 | `HIS_INFO_VOICE_TOKEN` |
| his-console | 源健康 / 条目两张只读卡 | `HIS_INFO_CONSOLE_TOKEN` |
| 推送网关 | `config.delivery_gate` → `/api/info/deliver` | `HIS_INFO_DELIVERY_TOKEN` |

四类令牌各自独立、按角色最小化；非管理方令牌无推送能力、看不到源地址与原始错误。令牌从受管环境变量申请，不进代码 / 文档 / 配置库。

## 6. 数据怎么来的（同步语义）

| 语义 | 行为 | 用在哪 |
|---|---|---|
| `snapshot` | 声明权威 scope，完整快照成功后才提交；同 scope 全量缺失判 tombstone | 展览多维表、游戏全表、活动 docx |
| `rolling_window` | RSS/Atom 按 `guid/id` 合并，滚出窗口不删除 | `article` |
| `delta` | 契约占位，**当前不可用**（配置校验直接拒绝） | — |

每个源按 `poll_every_s`（默认 900s）后台周期刷新；失败只标该源 stale，不影响其它源。

## 7. 边界与限制（接入前必读）

- **查询侧只读**：无事件流、无游标分页、无模式 C、无 `delta`、无写入接口。
- **通知侧**：不宣称 exactly-once；无「过期即自动撤回」（卡片按原 TTL 消退）。
- **语音**：`query_info` 直述「查一下…」可用，1.7B 省略式问句路由未达生产准入，按显式说法使用。
- **源覆盖**：摩天轮**通知**已接管，但演出**数据源**尚未接入 InfoHub（演出内容仍来自飞书活动速报 docx）。
- **网络**：服务只绑 `127.0.0.1`，同机消费，不对外暴露；当前单机运行于 230，HA 双机纳管按交接单另行推进。
- **凭据**：一律走 600 环境变量 / drop-in，不打印、不入库。

## 8. 接入须知

1. 新增 kind 需在 HIS 侧完成配置白名单 + 别名 / 语音模板 + 可见性策略，消费端不会自动理解新 kind。
2. 令牌向维护方申请，按消费方角色领取最小集；不要把 console / 管理令牌给客户端或非管理组件。
3. 需要完整历史 / 实时事件流的场景当前不覆盖，先与维护方确认可行性。
4. 本文为对外能力说明，内部实现细节、部署分歧与凭据值不在本文出现，以对应真值文档为准。
