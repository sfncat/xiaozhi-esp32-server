# schedule-view · HIS 日程/待买只读视图

> 定位：**HIS 侧只读适配器**（模式 B，`docs/design/角色定位与消息统一规范-2026-12-14.md` §4 / §8）。
> 展示层（HomeBrief）只认这一个端点，**不再直连 DailyStack**。
> **本服务不连 DailyStack、不持任何 DS 凭据** —— 只读 `dailystack-bridge` 已落盘的事件流。

## 1. 为什么需要它

`dailystack-bridge` 解决的是「HIS 怎么拿到 DS 的变更」（模式 A：SSE 订阅 + pull 兜底）。
但它落的是**事件流**（append-only 的 JSONL），不是**当前状态**。展示层要的是「现在有哪些待办」。

中间这一步以前没人做，于是 HomeBrief 自己直连 DS（`DailyStackClient`）。实测那条路**从没通过** ——
`HB_DAILYSTACK_TOKEN` 从未配置，线上 `/health` 的 `dailystack.configured` 是 `false`，
`/dashboard.todo` 长期是 `null`。屏上「待办」区一直显示「暂无数据」。

本服务把这条链补上：

```
DailyStack ──SSE/pull──→ dailystack-bridge ──事件流 events.jsonl──→ schedule-view ──HTTP/SSE──→ HB
              （模式 A）        （HIS 内部）                        （本服务）        （快照 + 订阅）
```

## 2. 端点

| 端点 | 鉴权 | 用途 |
|---|---|---|
| `GET /health` | 公开 | `{ok, name, version, serverTime, tz}`（G-1） |
| `GET /api/view` | Bearer | 统一视图：日程 + 待买 + 游标 + 统计（含 `latest_seq`） |
| `GET /api/schedule` | Bearer | 只要日程（`?scope=` / `?limit=` / `?include_done=`；响应带 `latest_seq`） |
| `GET /api/schedule/events` | Bearer | **SSE 日程变更订阅**（`?since=<seq>` 或 `Last-Event-ID`；形态同 DS `/api/sync/events`） |
| `GET /api/shopping` | Bearer | 只要待买 |

**查询参数**

| 参数 | 默认 | 取值 |
|---|---|---|
| `scope` | `all` | `all` / `today` / `week` / `pending` |
| `limit` | `50` | 1..200 |
| `include_done` | `1` | `0` = 只要未完成 |

> **没有 `include_notes`**：记录类不是待办，视图**不提供出口**。
> 上游 `dailystack-bridge` 只订 `kind=todo`（记录类连数据都不过网），
> 视图这层再挡一次是为了兜住「`状态=已记录` 但没有 `种类` 字段」的旧数据 ——
> DS 的 `derive_kind()` 判不出 kind 会放行，而网页端 `mergePlan()` 认它是记录。

**SSE 订阅端点 `GET /api/schedule/events`**（同 DS 指南 v1.4 §2 的形态与语义）：

- 鉴权同其它读端点（Bearer；未配令牌 503 fail-closed）。
- 请求带 `?since=<seq>`，缺省时读 `Last-Event-ID` 头（再缺省按 `0`）；非法/负数返回
  `400 {"error":{"code":"BAD_SINCE",...}}`。
- 连接先 replay 文件里 `seq > since` 的 **schedule** 变更（shopping 事件不发），
  再每 0.25s tail 事件流新增行实时推送。
- 变更帧：`id: <seq>` + `event: change` + `data: <事件 JSON>`（与 `events.jsonl` 同形）。
- 控制帧：`gap`（replay/尾部积压超过 **256** 条，带 `latest_seq`；客户端取一次
  `/api/schedule` 快照后带 `latest_seq` 重连）、`bye`（连接满 **600s** 正常轮换）。
- 空闲每 **30s** 发 `: ping` 注释帧；客户端断线按 `retry: 3000` / 自己退避重连。
- 消费方口径（HB）：**帧只当闹钟**，不直接落帧；收到 `change` 后按快照端点 `/api/schedule`
  重拉一次并用响应里的 `latest_seq` 对齐位点（与 DS→HIS 的「帧当闹钟、pull 为唯一真相源」一致）。
- 快照响应增加的 `latest_seq` 是事件流全文件最大 `seq`（无事件为 0），供订阅位点对齐。

**错误体**（G-3）：`{"error":{"code","message"}}`，code 大写蛇形 ——
`UNAUTHORIZED` / `TOKEN_NOT_CONFIGURED` / `BAD_SCOPE` / `BAD_LIMIT` / `BAD_SINCE` / `NOT_FOUND` / `INTERNAL`。

## 3. 折叠口径（唯一真值在服务端）

事件流是 append-only 的，同一个 `record_id` 会出现多条。折叠规则：

1. **同 `record_id` 取 `seq` 最大的一条**；
2. `op=delete` / `deleted=true` → 该记录**不出现**；
3. `item_kind="note"`（记录类）→ **永不进待办视图**（没有开关能放出来）。

第 3 条的口径来自 DailyStack 网页端 `mergePlan()`：
`种类=="记录" || 状态=="已记录"` → 记录（不是待办，不可打勾），其余是待办，`done = (状态=="已完成")`。

> **2026-12-15 起上游只喂待办**：`dailystack-bridge` 已按 DS 指南 v1.4 改成只订
> `kfcOwpte1qIqLkJaUI4Tnf?kind=todo`（`PLAN_TODO`），**不订记录类**（`PLAN_NOTE`）——
> 新事件流里不会再有记录类。视图的 `item_kind` 过滤因此是**兜底**，不是主过滤。

**为什么在服务端做**：HomeBrief 原来的 `map_todo()` 也判了一遍同样的规则（其注释里还记着一次 v1.17 的口径订正）。
两处各判一次，迟早分叉 —— 同一件事在网页上是「未完成」、在屏上是「已完成」，用户会怀疑数据错了。
这与 HomeBrief 对 AirMonitor 的既有纪律同源：「等级/阈值口径全在 `levels.py`，本面板不复制任何阈值」。

## 4. 部署

> **2026-12-15 迁到 vip100（`home-a`）**：端口 `10069 → 10091`，与 `dailystack-bridge`、HomeBrief 同机；
> 231 上的旧 unit 已 `disable --now`（文件保留可回退）。部署件见 `deploy/vip100/`。

| 项 | 值 |
|---|---|
| 部署机 | vip100（`home-a`，192.168.5.100 当前落在 230 `kali-XM`） |
| 部署目录 | `/home/kali/runspace/homeinfoserver/instances/his-schedule-view/`（`config.json`，不入库） |
| 代码来源 | 部署副本 `/home/kali/runspace/homeinfoserver/schedule-view/view_server.py`（由仓库 `git archive` 发布） |
| systemd unit | `his-schedule-view.service`（`/etc/systemd/system/`），`active` + `enabled` |
| 凭据 | `/etc/his-view.env`，`600 root:root`，只含 `HIS_VIEW_TOKEN` |
| 监听 | `0.0.0.0:10091`（**必须 0.0.0.0**；HB 同机，用 `127.0.0.1:10091`） |
| 端口台账 | `10091|tcp|his-schedule-view|0.0.0.0|home-a`（已登记 230 的 registry 真值） |
| 数据源 | `/home/kali/runspace/homeinfoserver/instances/his-dailystack/run/{events.jsonl,cursor.json}` |
| 消费方 | HomeBrief（10060）已改 `HB_HIS_SCHEDULE_URL=http://127.0.0.1:10091`（SSE + 快照） |

经 VIP 实测：`curl -H "Authorization: Bearer $HIS_VIEW_TOKEN" 'http://192.168.5.100:10091/api/schedule?scope=all'` → 200。

**fail-closed**：进程没拿到 `HIS_VIEW_TOKEN` 就**拒绝启动**（退出码 2），不做无鉴权兜底。
与 HomeBrief 的 `POST /panel/notice` 同一纪律。

## 5. 开发纪律

1. **只读**：本服务永远不写 DS、不写事件流、不推进游标。要改数据走 `dailystack-bridge`。
2. **不持 DS 凭据**：凭据只在 `dailystack-bridge` 那一侧。本服务的令牌是**独立的只读令牌**。
3. **口径不外移**：任何「什么算待办 / 什么算完成」的判定只在这里做，展示层不复制。改动前先看 `mergePlan()`。
4. **先落盘再推进**：`dailystack-bridge` 的顺序是「先写事件 → 再提交游标」，所以游标已提交就意味着事件流里必有最新态。本服务不依赖这个顺序的细节，只依赖「按 seq 取最大」。
5. **时间带时区**：一律 `+08:00`（G-2）。**别用 `time.localtime(offset)` 格式化 epoch** —— 那会得到 1970（已踩过一次，有回归用例）。
6. **新增归一化逻辑必须配离线用例**：`tests/` 不联网、不碰真实令牌。

```bash
# 跑用例
cd main/xiaozhi-server && .venv/bin/python -m pytest ../../schedule-view/tests -q

# 只读体检（打印一次视图，不启服务）
HIS_VIEW_TOKEN=x python3 view_server.py --config <config.json> --print-view
```

## 6. 对接单

- `docs/design/需求单/11-homebrief-日程改从HIS取.md` —— HB 改从本服务取数（端点契约 + 改造要求）
- `docs/design/需求单/12-homebrief-撤除DailyStack直连.md` —— 撤除 HB 的 DS 直连与凭据残留
