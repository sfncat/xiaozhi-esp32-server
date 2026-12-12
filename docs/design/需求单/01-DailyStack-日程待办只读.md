# 需求单 · DailyStack（10052）

> 收件方：DailyStack owner（`workspace/DailyStack`，服务端 `server/server.py`，当前 1.8.1）
> 提出：HomeInfoServer　日期：2026-12-12　优先级：**P1**
> 我们的角色：**只读的第三方客户端**，不是它的 App。契约见 `../dailystack-日程待办接入.md`

## 一、我们怎么用它

入口是语音，链路上限很紧：**插件整体超时 1.5s**（`小智二次开发规范` §3），超了就直接降级成一句话。
所以"要发几次请求"是硬指标，不是优化项。

### S1 早上问"今天有什么要做的"

```
用户    小智，今天有什么要做的？
调用    get_schedule(scope="today")
今天    POST /api/db/query {pageSize:200,startCursor:"0"} → hasMore 就再拉一页 → 每次 200 条
        → 本地按 日期 == 今天(Asia/Shanghai) 且 种类!=记录 且 状态!=已记录 过滤
代价    条数 N 未知；N=600 就是 3 次往返。每一次都是一次 HTTP + 一次 JSON 反序列化（记录含中文键）
期望    1 次请求，filter 里带日期区间，服务端只回命中项 → 单次往返，稳定在 100ms 量级
回答    「今天 3 件：交水电费、取快递、晚上倒垃圾」
```

### S2 问"这周还有什么事"

```
用户    这周还有什么事？
调用    get_schedule(scope="week")
今天    同上，全量拉回后在本地算 [本周一, 本周日] 区间
问题    "这周"是**周界**问题，客户端算周界要靠时区；服务端若支持 gte/lte，周界仍由我们算（更可控），
        但**过滤必须下沉**，否则每次都全量
期望    1 次请求，filter {"日期":{"gte":"2026-12-07","lte":"2026-12-13"}}
回答    「这周还剩 5 件，周三和周五各两件，周日一件」
```

### S3 问"有什么拖着的"

```
用户    有什么拖着的吗？/ 有逾期的吗？
调用    get_schedule(scope="overdue")
今天    全量拉回，本地筛 日期 < 今天 且 状态 == 待完成
问题    这是**全库扫描里最贵的一类**：它天然要看所有历史行（含已完成的），因为要排除它们
期望    filter {"日期":{"lt":"2026-12-12"},"状态":["待完成"],"种类":["待办"]}
回答    「有 2 件拖着：上周三的报修单，还有 11 月 30 号的体检预约」
```

### S4 屏端首页要显示待办（已经在用，只是很贵）

`homebrief/panel/app/upstreams.py` 的 `DailyStackClient` 现在就是这么读的：
`pageSize=100` → 本地筛 → 截前 50 → `TTL=15s` 缓存。屏端每 15 秒可能触发一次，
条目变多以后这套会变成"每 15 秒拉几百条只为了显示 3 条"。

```
屏端    每 TTL 过期 → 拉 100 条 → 本地筛出今天/近期待办 → 显示前 5 条
期望    同上 filter，只拉需要的那几十条；`total` 直接给"还有 7 件"
受益方  不只是本项目，homebrief 一并受益（同一份改动省两处流量）
```

### S5 问"今天有几件"——现在答不出来

```
用户    今天有几件事？
今天    /api/db/query 不返回 total，只有 results + hasMore + nextCursor
        → 想知道"共几件"必须把全部页拉完才敢报数
期望    响应带 total（过滤后命中总数）；或退一步加一个 count 接口
回答    「今天 3 件，其中 1 件已经做完了」
```

## 二、现状与证据

```jsonc
// POST /api/db/query   Authorization: Bearer <token>
{"databaseId":"kfcOwpte1qIqLkJaUI4Tnf","pageSize":200,"startCursor":"0"}
→ {"results":[{"record_id":"<hex>","日期":"2026-12-12","内容":"...",
               "类型":"生活","状态":"待完成","种类":"待办"}],
   "hasMore":true,"nextCursor":"200"}
```

- `pageSize` 上限 `MAX_PAGE = 200`；`startCursor` 即 offset。
- **无日期 / 状态 / 种类过滤，无 total**（读 `server.py` 的 query 分发与前端 `mergePlan()` 得到）。
- 未带凭证 → `401 {"error":"unauthorized"}`（已实测）。
- `GET /api/health` 公开 → `200 {"ok":true,"name":"日常栈","version":"1.8.1","initialized":true,...}`。

字段（`data` 内，中文键）：`日期`(本地日 `YYYY-MM-DD`) / `内容` / `类型`(生活·工作·家庭·个人) /
`状态`(待完成·已完成·已记录) / `种类`(待办·记录)。

**"待办"的判定不是单一字段**：网页端 `mergePlan()` 是
`种类=="记录" 或 状态=="已记录"` → 笔记（不可打勾），其余 → 待办，`done = (状态=="已完成")`。
我们如果各自实现，两处口径迟早分叉，所以下面 D-1 的 filter 语义按这套来。

## 三、需求

**D-1（主）**：`/api/db/query` 接受可选 `filter`，语义与网页端 `mergePlan()` 一致，并返回 `total`。

```jsonc
{"databaseId":"kfcOwpte1qIqLkJaUI4Tnf","pageSize":100,"startCursor":"0",
 "filter":{"日期":{"gte":"2026-12-01","lte":"2026-12-31"},   // 闭区间，本地日
           "状态":["待完成"],                                  // 数组 = IN
           "种类":["待办"]}}
→ {"results":[...],"total":3,"hasMore":false,"nextCursor":null}
```

约定：`filter` 缺省 = 现有行为（向后兼容，老调用方不动）；`total` 恒存在（无 filter 时为全库数）。

**D-2（备选，若 D-1 太重）**：退一步只加 `POST /api/db/count {databaseId, filter}` → `{"total":n}`。
我们至少要能用它答"几件"。

**D-3（文档）**：README 补一段"第三方只读接入"：`POST /api/auth/token` 换令牌、
`deviceName` 命名约定、令牌吊销（`/api/auth/devices`、`/api/auth/devices/revoke`）。
现在这些只有读 `server.py` 才知道，每个新接入方都要重新挖一遍。

## 四、验收

```bash
T=<你的设备令牌>
# D-1：过滤 + total
curl -s -X POST http://192.168.5.100:10052/api/db/query \
  -H "Authorization: Bearer $T" -H 'Content-Type: application/json' \
  -d '{"databaseId":"kfcOwpte1qIqLkJaUI4Tnf","pageSize":5,
       "filter":{"日期":{"gte":"2026-12-12","lte":"2026-12-12"},"种类":["待办"]}}' \
  | python3 -m json.tool | head -20
# 期望：results 只含 日期=2026-12-12 的待办；total 存在且 >= len(results)

# 向后兼容：不带 filter 的老请求
curl -s -X POST http://192.168.5.100:10052/api/db/query \
  -H "Authorization: Bearer $T" -H 'Content-Type: application/json' \
  -d '{"databaseId":"kfcOwpte1qIqLkJaUI4Tnf","pageSize":2}'
# 期望：与改动前同样的形状（多一个 total 可以，少字段不行）
```

## 五、通用要求

| # | 本服务缺口 |
|---|---|
| G-1 | 已符合（`ok/name/version/serverTime`）；建议补 `tz` 字段 |
| G-2 | `serverTime` 是 UTC（`+00:00`），而 `日期` 是客户端本地日。请在校验层或文档里**显式标注前者是 UTC、后者是本地日**——我们已经在契约页记了这个坑，但它值得在源头写清楚 |
| G-3 | `401 {"error":"unauthorized"}` 只有 message，缺 `code`（如 `UNAUTHORIZED` / `BAD_PASSWORD`） |

## 六、不请求

- **不请求写接口**（打勾、新增、改期）。`records` 带 `rev` / `device_id` / `natural_key` 与
  `changes` / `tombstones` / `conflicts` 三张同步表，外部写入要么进冲突表、要么覆盖手机上刚打的勾。
  语音打勾真要做，我们另开设计，不在这次的需求里。
- 不请求改页面、改同步协议、改 `MAX_PAGE`。
