# 日程 / 待办：数据源 = DailyStack（契约页）

> 状态：**来源已定，接口已实测，插件未写**
> 实测时间：2026-12-12 15:35（VIP 与备机各打了一轮）
> 上游项目：`/home/kali/workspace/DailyStack`（服务端 `server/server.py`，1.8.1）

## 1. 一条结论

日程与待办**唯一来自 DailyStack**，HomeInfoServer **只读、不写回**。

理由不是"省事"，是写回会坏数据。DailyStack 的 `records` 表带同步层
（`rev` / `device_id` / `natural_key` / `content_hash` + `changes` / `tombstones` / `conflicts` 三表）。
外部进程写入必须自带正确的 `deviceId` 与 `rev`，否则：
- 要么被 App 侧判成冲突，进 `conflicts` 表等人工解决；
- 要么覆盖掉手机上刚打的勾。

它自己的网页端写库走 `/api/db/addRecord`，`deviceId` 缺省填 `LEGACY_DEVICE = "legacy-web"`
——也就是说，"外部客户端"这条路径它只留给了自己的网页。**我们不是它的客户端，是它的读者。**

要写回（语音说"把买菜那条打勾"）另开一条设计，不混在这个只读契约里。

## 2. 地址（别照旧习惯写 230）

| 项 | 值 | 依据 |
|---|---|---|
| 生产入口 | `http://192.168.5.100:10052`（VIP） | `DailyStack/server/部署说明.md`：主用节点持 VIP `192.168.5.100`，是**唯一部署与写入点**；明确写「230 现为备机，别部署到它」 |
| 对外域名 | `http://ds.669915.xyz` | 同上 |
| 端口台账 | `10052/tcp dailystack-ha 0.0.0.0 home-a+home-b` | `/etc/ha-ports.registry`，**已登记，不需要新占端口** |
| 备机 | `192.168.5.230:10052` 当前也答 200，`pageHash` 与 VIP 一致 | 实测；但读也只读 VIP，避免哪天主备分叉时读到旧数据 |

服务时间 `serverTime` 是 **UTC**（`+00:00`），不是本地时间。见 §4 第 2 条。

## 3. 鉴权（实测：不带凭证 = 401）

```
POST /api/auth/token        {"password":"<入口密码>","deviceName":"homeinfoserver"}
  → 200 {"ok":true,"token":"<明文，只下发这一次>","deviceId":"<id>"}
  → 401 {"error":"密码不正确"}（错密码有 FAIL_DELAY_SEC 防爆破）
```

拿到 token 后所有请求带 `Authorization: Bearer <token>`；库存的是 SHA256，**丢了只能重新换**。
设备令牌可在 `/api/auth/devices` 查、`/api/auth/devices/revoke` 吊销 —— 撤销粒度到设备，这点比共用密码好。

实测：
- `POST /api/db/query` 无凭证 → `401 {"error":"unauthorized"}`
- `GET /api/health` 公开 → `200 {"ok":true,"name":"日常栈","version":"1.8.1","initialized":true,...}`

## 4. 读接口与数据形状

```
POST /api/db/query   Authorization: Bearer <token>
{"databaseId":"kfcOwpte1qIqLkJaUI4Tnf","pageSize":200,"startCursor":"0"}
→ {"results":[{"record_id":"<hex>","日期":"2026-12-12","内容":"...","类型":"生活",
               "状态":"待完成","种类":"待办"}, ...],
   "hasMore":true,"nextCursor":"200"}
```

- **库 ID**：`kfcOwpte1qIqLkJaUI4Tnf` = 日程/待办（网页端常量 `DB_PLAN`）。
  同族还有 `DB_HABIT`（打卡 `nR1zpOCLlBzkx8eKQhPyKq`）、`DB_SHOPPING`（待买 `qc474m7rUNsB79z4mtmK3l`）、
  `DB_MEDIA`（书影音 `GorXQWlmsUatFm8uNnwt3h`）等 7 个，将来要接别的类别时不用再翻代码。
- **字段**（都在 `data` 里，中文键，`coerce` 后存）：

| 键 | 类型 | 取值 |
|---|---|---|
| `日期` | date | `YYYY-MM-DD`，客户端**本地**日期 |
| `内容` | text | 待办或记录的正文 |
| `类型` | text | 清单：生活 / 工作 / 家庭 / 个人 |
| `状态` | text | 待完成 / 已完成 / 已记录 |
| `种类` | text | 待办 / 记录 |

### 三个必须知道的坑

1. **服务端没有过滤，只能整库分页拉**（`pageSize` 上限 `MAX_PAGE = 200`，`startCursor` 就是 offset）。
   要"今天的待办"必须先拉全量再本地过滤。**行数未量**（需要 token 才能数），
   接之前先确认规模；上千条时要么本地缓存，要么请 DailyStack 加 `日期` 过滤参数。
2. **`serverTime` 是 UTC**，而 `日期` 是客户端本地日期。判断"今天"必须用 `Asia/Shanghai`，
   不能拿 `serverTime` 的 date 部分推 —— 北京时间 00:00–08:00 之间会差一天。
3. **"待办"的判定不是看 `种类` 单独一位**。网页端 `mergePlan()` 的逻辑是：
   `种类 == "记录" 或 状态 == "已记录"` → 记录（note，不可打勾）；
   否则 → 待办（todo），`done = (状态 == "已完成")`。
   只按 `种类 != "记录"` 过滤会把"状态=已记录"的漏判成待办。

## 5. 工具形态（建议，未实现）

**插件，不是 MCP**（判据：高频 + 只读 + 要 `RESPONSE` 省一轮 LLM + 需 pytest 可测）。

```
get_schedule(scope: today|week|overdue, list?: 生活|工作|家庭|个人)
  → 文本摘要 ≤ 8 条：「今天 3 件：10:00 交水电费（生活）、… ，1 件已逾期」
```

- 只读，`ToolType.NOTIFY`/`QUERY` 一类，不碰写操作闸门。
- 超时给死（1.5s）+ 失败降级成一句"日程服务暂时没响应"，不要向上抛异常打断语音。
- 返回条目数设上限，把"全部待办"这种问题挡在插件里，不要指望小模型自己截断。

## 6. 要拍板的四件

1. **token 怎么发**：谁去跑一次 `/api/auth/token`（要输入 DailyStack 入口密码）。
   放哪**已有先例可循**：`homebrief/panel` 的 `DailyStackClient` 用环境变量
   `HB_DAILYSTACK_URL` / `HB_DAILYSTACK_TOKEN` / `HB_DAILYSTACK_DB`（`timeout=3s`、`TTL=15s`、
   失败沿用最后一次成功快照）。本项目建议同款口径（`HIS_DAILYSTACK_TOKEN`），
   好处是 token 不落库、不进备份、不进 git；坏处是 unit 里要写 env。
2. **拉全量还是等上游加过滤**：先拉全量（改零成本），还是让 DailyStack 加 `日期`/`状态` 查询参数（干净但要动另一个项目）。
3. **要不要每日快照进汇总层**：不落快照的话，"上周完成了哪些"每次都要重拉全量；落了就有两份真相，得定谁是准的（建议 DailyStack 为准，汇总层只存"某天问过什么"）。
4. **写回做不做**：语音打勾 / 加一条待办。做的话要单独设计 deviceId 与 rev，别顺手写。

## 7. 与其它文档的关系

- 服务矩阵里的 `DailyStack` 一行：`docs/architecture.md` §3
- 汇总层形态（还没定）：`docs/architecture.md` §5 第 1 条
- 插件 vs MCP 的判据：`docs/design/小智二次开发规范.md` §3.0
