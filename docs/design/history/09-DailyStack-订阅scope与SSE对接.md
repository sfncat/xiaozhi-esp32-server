# DailyStack scope 令牌 + SSE 订阅对接需求单（D-4 ~ D-10）

> ⚠️ **历史参考（已归档）**：D-4~D-14 已全部收口、订阅器已上线；现行契约与实况见 [`../dailystack-日程待办接入.md`](../dailystack-日程待办接入.md) §8/§9 与 [`../../dailystack-bridge/README.md`](../../../dailystack-bridge/README.md)，**不再作为现状依据**。
>
> 提出方：HomeInfoServer（`workspace/homeinfoserver`，分支 `my_version`）
> 对接方：DailyStack（`server/server.py` 1.9，已在 VIP `192.168.5.100:10052` 部署）
> 日期：2026-12-14　状态：**DS 1.9.2 已交付 D-4~D-14；17:42 三次复核完毕，全部收口，HIS 待接入**　优先级：D-4 / D-5 / D-6 = P0，其余 P1 / P2
> 范围：只谈**订阅侧**（令牌换发 + SSE + pull 兜底）。不改 DS 写入语义，不新增 HIS 接收端点。
> 前置阅读：DS `docs/HIS订阅接入指南.md` v1.0；HIS `docs/design/dailystack-日程待办接入.md` §8。

## 一、我们怎么用它

HIS 的「收集」旁路只做一件事：把 DailyStack 的**日程（DB_PLAN）**与**待买（DB_SHOPPING）**变更沉淀成
`events.jsonl`，再供语音插件只读消费。全程**只读、不写回**。

| 场景 | 用户侧表现 | 我们的请求链 | 今天坏在哪 |
|---|---|---|---|
| S1 分钟级追平（现状） | 问「今天有什么待办」答得出来 | `POST /api/sync/pull?since=<seq>&databaseId=<id>`，30s 一轮 | 可用；但换令牌的旧入口已被 1.9 改掉，HIS 文档照抄会 401 |
| S2 秒级唤醒（将来） | 手机上打完勾，语音侧立刻可见 | SSE 收到 seq → **回拉 pull** 取 data → 归一化落盘 | SSE 帧**没有 data**，指南示例直接 `handle_change(evt)` 会写出 payload 全空的 upsert |
| S3 无人值守最小权限 | HIS 只订两库，拿不到记账/健康/备份数据 | 密码换**带 scope** 的受限令牌，存 600 权限 env 文件 | `/api/auth/token` 只认会话 Cookie；`/api/auth/token/legacy` 强制 `scope=None`。脚本拿不到受限令牌 |
| S4 断连 / 停机重连 | 停机一小时再起，事件不漏 | 先 pull 追平，再按库连 SSE；收帧只当闹钟 | replay 上限 256 且**截断无信号**；scope 有限时一库一条连接；到期静默 EOF；吊销不踢长连接 |

**关键口径（先对齐再谈改）**：`pull` 是唯一真相源，SSE 目前只是「seq 闹钟」。
D-4 若被接受（SSE 带完整 data），SSE 才能升级为真相源；在此之前 HIS 永远回拉，不会把 SSE 帧直接落事件。

## 二、现状与证据

实测环境：`http://192.168.5.100:10052`，`GET /api/health` → `{"ok":true,"version":"1.9",...}`。
8787 裸奔实例已于 2026-12-14 停用（DS `PROJECT_STATUS.md`），下面所有请求都打 10052。

| 探针 | 结果 |
|---|---|
| `POST /api/auth/token` + `{"password":"dummy-dummy","deviceName":"probe"}` | **401**（旧密码换令牌入口已失效） |
| `POST /api/auth/token/legacy` + 错密码 | 401（入口存在，符合预期） |
| `GET /api/sync/events?databaseId=<DB_PLAN>&since=0` 无凭证 | 401（鉴权正常） |
| `POST /api/sync/pull` + Bearer + `databaseId` | 契约未变，HIS 现有 `subscriber.py` 可继续用 |

源码证据（DS `server/server.py`，行号对应今天的工作副本）：

| 位置 | 事实 | 对 HIS 的影响 |
|---|---|---|
| `:2553-2556` | `/api/auth/token` 先过 `_check_scope(..., path)`，`issue-token` 只允许 `kind=="session"` | 密码换受限令牌脚本化不了（S3） |
| `:2603` | `/api/auth/token/legacy` 硬编码 `create_device_token(..., scope=None)` | 只能拿全权限令牌，违反最小权限 |
| `:964-968` | `log_change()` 广播的字段只有 `seq/databaseId/recordId/op/rev/deviceId` | 实时帧无 `data`（S2） |
| `:2156-2180` | SSE replay 从 `changes` 表裸查，也不 join `records` | 重连帧同样无 `data`，且无 `updatedAt` |
| `:1629-1643` | 只有 `api_sync_pull()` 会 join `records` 补 `data` / `naturalKey` | 内容只能从 pull 拿 |
| `:2106` / `:2169-2170` | `SSE_MAX_EVENTS=256`，超了静默截断 | 重连可能静默漏历史，客户端**无法靠 seq 断号识别**（按库过滤后 seq 本来就有洞） |
| `:2446-2460` | SSE 入口只取单个 `databaseId`；scope 有限且没传 → 403 | HIS 两库要开两条长连接 |
| `:2206-2208` | 10 分钟 deadline 到直接 `self.wfile.close()` | 客户端分不清正常轮换 / 断网 / 令牌失效 |
| `:988` / `:1017-1021` | `BUS_QUEUE_MAX=256`，`queue.Full` 直接 `pass` | 消费慢时静默丢帧，无 gap 通知 |
| DS 指南 `:55` | 「HIS 进程挂了 = 令牌丢了，需要重新换」 | 措辞不准：令牌在 DS 库里持久化，只要 HIS 存进 600 env 文件即可重启复用 |

## 三、需求

### D-4（P0）SSE 帧与 `pull.changes[]` 同形

实时广播与 replay 都要带完整 change 字段，**至少补齐 `data` 与 `updatedAt`**（`naturalKey` 有则带）。
形状与 `pull` 的 `changes[]` 保持一致，HIS 才能用同一套归一化函数：

```jsonc
{"seq":462,"op":"upsert","recordId":"eea0edce...","databaseId":"kfcOwpte...",
 "rev":2,"updatedAt":"2026-12-14T06:46:06+00:00","deviceId":"legacy-web",
 "data":{"日期":"2026-12-14","内容":"交材料","状态":"待完成"}}
```

不接受「只发 seq」作为最终形态：HIS 收到帧仍需回拉，实时性收益被 30s 轮询抵消。
**若 DS 选择不改**，请同步改指南 §2 示例为「收到帧 → pull → 处理」，并在 §2 表格明确标注「SSE 不含 data，不是数据源」。

### D-5（P0）密码换令牌支持 scope（脚本化最小权限）

保留 `/api/auth/token/legacy` 的密码鉴权，但让它接受可选 `scope`；`scope` 缺省时仍为 `None`（完全向后兼容）。

```
POST /api/auth/token/legacy
{"password":"<入口密码>","deviceName":"homeinfoserver-ds-bridge",
 "scope":{"read":["kfcOwpte1qIqLkJaUI4Tnf","qc474m7rUNsB79z4mtmK3l"],
          "write":[],"backup":false,"devices":false}}
→ 200 {"ok":true,"token":"wbk_...","deviceId":"...","scope":{...}}   # scope 必须回显，不能是 null
```

HIS 的 `write` 永远是 `[]`。这样无需浏览器会话即可无人值守换发受限令牌，泄露时也只影响两个只读库。

### D-6（P0）replay 截断必须显式通知

当 `since` 之后的变更超过 256 条时，不能只发前 256 条后悄悄转长连接。二选一：

1. replay 前先发 `event: gap` 帧：`{"since":<请求值>,"lastSent":<实际最后 seq>,"truncated":true}`；
2. 或返回 `4xx`（如 `409 replay window exceeded`），让客户端先 `pull` 追平再重连。

HIS 的承诺：启动与每次重连都先 `pull` 追平，但**必须有显式信号**才能兜住「刚好多出 256 条」的边界。

### D-7（P1）scope 有限时支持一次订多库

接受重复参数或逗号分隔，并在 `scope.read` 内做交集校验：

```
GET /api/sync/events?databaseId=<DB_PLAN>&databaseId=<DB_SHOPPING>&since=<seq>
GET /api/sync/events?databaseId=<DB_PLAN>,<DB_SHOPPING>&since=<seq>
```

两种写法任选其一实现即可（最好都支持）。另：`databaseId=*` 时请按 `scope.read` 过滤，而不是直接 403。
HIS 不想为两库维护两条长连接 + 两个重连状态机。

### D-8（P1）令牌吊销要能实时感知

30s 心跳循环里重验一次 device token；发现已吊销时发 `event: revoked` 并关闭连接。
今天的实现只在新请求/写事件时校验（指南 §4 坑 4 已自认），HIS 最长 10 分钟无感知，期间仍以为订阅正常。

### D-9（P1）连接生命周期帧

- 10 分钟到期前发 `event: bye`（或 `: close` 注释帧），客户端可立即平滑重连；
- `BUS_QUEUE_MAX` 满时发 `event: gap`（而不是 `pass` 静默丢），或主动断连让客户端按 `since` 重拉；
- 接受 SSE 标准的 `Last-Event-ID` 请求头作为 `since` 的回退值（客户端规范行为，现在被忽略）。

### D-10（P2）文档口径修正

DS `docs/HIS订阅接入指南.md`：

- 示例端口 `8787` → `10052`（8787 已停）；Nginx 示例同步改；
- 明确区分 **replay 帧**与 **live 帧**的字段集合，别给一个假的合并样例；
- 删/改 §1「进程挂了令牌就丢」——令牌存在 DS 库，HIS 持久化到 600 env 文件即可重启复用；
- 安全边界补一句：吊销不踢已建立连接（D-8 落地后改成「会踢」）。

## 四、验收

> 所有写操作请在**测试实例 / 一次性库**上做，不要往 VIP 生产库写验收记录。读操作可直接打 VIP。
> 变量：`DS_BASE=http://192.168.5.100:10052`，`DS_TOKEN` / `DS_FULL_TOKEN` 从 600 env 文件读，不进命令行历史。

**V-4（D-4）** 终端 A 订阅，终端 B 写一条测试记录：

```bash
curl -N -H "Authorization: Bearer $DS_TOKEN" \
  "$DS_BASE/api/sync/events?databaseId=$DB_TEST&since=0"
# 另一终端：
curl -s -X POST "$DS_BASE/api/db/addRecord" -H "Authorization: Bearer $DS_FULL_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"databaseId":"<DB_TEST>","properties":{"内容":"SSE验收","日期":"2026-12-14"}}'
```

期望：终端 A 收到的 `event: change` 帧，`data` 里**能直接读到 `内容` 字段**，且带有时区偏移的 `updatedAt`。

**V-5（D-5）**

```bash
curl -s -X POST "$DS_BASE/api/auth/token/legacy" -H 'Content-Type: application/json' \
  -d '{"password":"<入口密码>","deviceName":"his-acceptance","scope":{"read":["<DB_TEST>"],"write":[],"backup":false,"devices":false}}'
```

期望：`scope` 回显为上述对象而非 `null`；用该 token 打 `GET /api/sync/pull?databaseId=<scope 外库>` → 403。

**V-6（D-6）** 测试库造 >256 条变更，`since=0` 连 SSE。
期望：收到 `event: gap` 帧，或连接被 4xx 拒绝；**不是**静默只发 256 条后转长连接。

**V-7（D-7）** 用 scope.read 含两库的令牌，按 §三 D-7 的两种写法各连一次。
期望：两库的变更都能收到；`databaseId=*` 时只收到 scope.read 内的库。

**V-8（D-8）** 发一枚令牌 → 用它开 SSE → 用会话令牌 `POST /api/auth/devices/revoke` 吊销该 deviceId。
期望：30s 内连接收到 `event: revoked` 并关闭，而不是等到 10 分钟 EOF。

**V-9（D-9）** ① 空连接等到 10 分钟；② 连续写 >256 条制造队列积压；③ 只带 `Last-Event-ID` 不带 `since` 重连。
期望：分别看到 `event: bye`、`event: gap`、服务端按 header 值 replay。

**V-10（D-10）** 静态检查指南文档：`grep -n '8787\|进程挂了' docs/HIS订阅接入指南.md` 只剩历史说明，生产示例全是 10052。

## 五、通用要求

| # | 要求 | DailyStack 现状 | 本单诉求 |
|---|---|---|---|
| G-1 | `GET /health` 带 `{ok,name,version,serverTime}` | 已符合（`version: 1.9`） | 无 |
| G-2 | 时间带时区偏移，区分本地日 / UTC 日 | pull 的 `updatedAt` 带 `+00:00`；SSE live 帧没有 | D-4 补齐，格式与 pull 一致 |
| G-3 | 错误返回可机读 code | 403 是 `{"error":"forbidden","reason":"..."}` | 建议加 `code`（如 `SCOPE_FORBIDDEN`）；**不阻塞** |
| G-4 | 端口登记 `/etc/ha-ports.registry` | `10052 dailystack-ha` 已登记 | 无 |

## 六、不请求

1. **不要 webhook / 订阅注册表 / 注销接口**：HIS 不需要 DS 感知消费者存在，停机靠游标续拉。
2. **不要新增 HIS 接收端点**：安全边界不反向打开；所有内容由 HIS 主动读。
3. **不改 `/api/sync/pull` 现有字段与分页语义**：HIS 已按它实现（`changes/nextSeq/hasMore`），改了等于上线变更。
4. **不给 HIS `write` scope**：HIS 永远只读，写回另开设计。
5. **不改 `seq` 全局自增语义**：HIS 的位点与幂等都建立在它上面。
6. **不做 HA 自动切备**：VIP 主备分叉时宁可停下人工确认，也不要静默换真相源。

## 七、HIS 侧承诺 / 回退路径

> **2026-12-14 23:03 现状标注**：第 2 条**已兑现**（V-4 通过，SSE 已接成主通道）；
> 第 3 条**未兑现** —— 令牌由用户直接下发（设备令牌），**未走 `/api/auth/token/legacy` 换发**，
> 故仍是全权限令牌，也未吊销。收紧需 DailyStack 入口密码（入口密码不在 HIS 侧），HIS 侧无法自行完成。
> 其余各条按原承诺执行。

- 在 D-4 / D-5 落地前，HIS 保持 **30s `pull` 轮询 + legacy 全权限令牌**（仅本地 README 修换令牌路径），不接 SSE、不部署。
- D-4 落地且 V-4 通过后，HIS 才把 SSE 接成主通道；pull 保留为启动追平与断连补洞的兜底。
- D-5 落地后，HIS 把令牌换成 scope 锁死两库只读的受限令牌，全权限令牌停用并吊销。
- 若任一条被拒：按本单「二、现状」写的绕行方案继续，不二次催；DS 在自己的 `PROJECT_STATUS.md` 回执
  **接受 / 拒绝（理由）/ 换方案（改成什么）** 即可。

## 八、DS 回执与复核（2026-12-14 16:37）

DS 在 `47714a1` 提交里**七条全接受并落地**；`GET /api/health` 实测 VIP `192.168.5.100:10052` 返回
`"version":"1.9.1"`。指南同步升级 v1.1。复核按**源码 + 线上探针**，未做带令牌的 SSE 实连
（入口密码不在 HIS 侧，凭据不跨项目借用）。

| 条目 | 复核结果 | 代码证据（`DailyStack/server/server.py`） |
|---|---|---|
| D-4 | ✅ 已实现 | `log_change()` 广播补 `data/updatedAt/naturalKey`（:963-989）；replay join `records` 补同样字段（:2222-2249） |
| D-5 | ✅ 已实现 | `/api/auth/token/legacy` 接受可选 `scope` 并回显规范化值（:2707-2738），`create_device_token()` 落库 |
| D-6 | ✅ 已实现 | replay 先 `COUNT(*)`，`>256` 发 `event: gap{truncated:true,pending}` 后断开（:2212-2221） |
| D-7 | ✅ 已实现 | 重复参数 / 逗号 / `*` 三种写法（:2559-2582），scope 有限时 `*` 展开为 `scope.read`；`subscribe(ids)` 一 queue 订多库（:1020-1038） |
| D-8 | ✅ 已实现 | `_sse_auth_still_valid()` 查 devices.revoked（:2146-2157），心跳周期发 `event: revoked`（:2274-2280） |
| D-9 | ✅ 已实现 | `retry: 3000`（:2196）、溢出 `gap`（:2263-2269）、到期 `bye`（:2291-2292）、`Last-Event-ID` 回退（:2565-2568） |
| D-10 | ✅ 已实现 | 指南 v1.1：端口全改 10052、区分 live/replay 字段、令牌持久化措辞改正、吊销窗口写明 ≤30s |
| 附带 | ✅ 加分 | DS 自查发现 `/api/sync/conflicts/resolve` 漏了 write scope 规则并修复（只读令牌原可强写） |

### 复核中新发现（不阻断，但建议 DS 再修）

| # | 级别 | 问题与证据 | 建议 |
|---|---|---|---|
| D-11 | **P1** | **SSE 提前返回路径没有退订 / 没关连接。** `q = sync_bus.subscribe(...)`（:2165）后，真正的清理只在长连接循环的 `finally`（:2295-2300）；但 `:2196-2197` 首帧写失败、`:2215-2221` gap 截断、`:2250-2252` replay 中客户端断连这三条 `return` 都**绕过了该 finally**。每断一次就在 `sync_bus.subs` 留一个死 queue，publish 持续往里塞到满；且未置 `close_connection=True`，客户端断开后旧 socket 可能挂着 | 把整个 `_serve_sse` 包进一个 `try/finally`，所有路径统一 `unsubscribe(q)`；响应头后设 `self.close_connection = True`。验收：连开/断 10 次后 `sync_bus.subs` 应为空 |
| D-12 | P2 | **指南 §5 整合示例的位点模型有跳事件风险。** `catch_up()` 用一个全局 `SEQ_FILE`，在每个库拉完一批后就 `save_seq(since)`（指南 :215-227）；若 DB_A 落位成功后 DB_B 拉取失败，重启从 DB_A 高位续拉，DB_B 的低位未处理变更被永久跳过 | 示例改为**每库一个 seq**，或两个库都成功后才原子提交；至少加一行警示「不可照抄单文件位点」 |
| D-13 | P2 | **仓库内没有 SSE 回归用例。** `server/tests/` 只有 sync / backup / update 三组；DS `PROJECT_STATUS.md` 写的「隔离环境 15/15」不在仓库里，后续改动无回归网 | 把 V-4~V-10 落成一个可重复跑的脚本入库（可用假 DB + 本地端口，不碰生产） |

### HIS 侧结论与下一步

- **可以开始接 SSE 主通道**，但先按本单 §七的门槛走一次带令牌实连（V-4 / V-5 / V-6）：用 `legacy + scope` 换受限令牌 → `pull` 追平 → `GET /api/sync/events?databaseId=<两库>&since=<seq>` 看首帧是否含 `data`。
- **HIS 保持自己的 per-databaseId 游标文件**（`dailystack-bridge/run/cursor.json`），**不采用**指南 §5 的单全局 seq 示例（D-12）。
- `pull` 继续做启动追平与 `gap` 补洞的兜底；SSE 总线是进程内的，HA 切备时别的进程写的变更不会实时推过来（指南 §2 边界行为已写明）。
- 本轮 HIS 仍未改代码、未换令牌、未部署；上述三条新发现不改变「D-4~D-10 已交付」的回执。

### 二次复核（2026-12-14 17:10）：D-11~D-13 已收口

DS 提交 `a0ffb64`，线上 `/api/health` 实测 `version=1.9.2`，指南升 v1.2。

| 条目 | 状态 | 证据 |
|---|---|---|
| D-11 | ✅ 已修复 | `_serve_sse` 从 :2190 起整体包进 `try`，`:2298-2304` 是唯一 `finally`（`unsubscribe(q)` + 关 socket）；`:2199` 设 `close_connection=True`；首帧失败 / gap / replay 断连三条 `return` 都在作用域内 |
| D-12 | ✅ 已修复 | 指南 §5 改为 `ds_cursors.json` 每库一位点（:203-217），`catch_up()` 用 `pending` 副本、所有库拉完才 `save_cursors()`（:225-237），并写明为什么不能共用全局 seq |
| D-13 | ✅ 已修复 | 新增 `server/tests/test_sse_api.py`（322 行，临时目录起隔离实例，不碰生产库）；**本侧实跑 `python3 tests/test_sse_api.py` → 15 passed / 0 failed**，覆盖 V-4~V-9 + 反复断连健康度 + 首帧失败退订 |

**二次复核新发现 D-14（P1，文档示例）**：指南 §5 第 259-261 行用 `since = min(cursors.values())` 作为多库共用 SSE 的起点。
若两库位点差距较大（如 A=500、B=100，B 长时间无变更），`since=100` 会把 A 已处理的 400 条一起计入 replay
`COUNT(*)`；超过 256 → 服务端发 `gap`。客户端回 `catch_up()` 时两库都没有新变更、位点不变，再连仍用 `since=100`
→ **再次 gap，形成死循环**。建议：多库共用一条连接时 `since` 取 `max(cursors.values())`（追平后所有 ≤max 的变更都已处理，
不会漏；高于 max 的新变更 seq 必然更大），或干脆每库一条连接各用自己的位点。
**HIS 实现按后者或 max 口径，不照抄示例的 `min`。**

### 三次复核（2026-12-14 17:42）：D-14 已收口

DS 提交 `ddfc718`（指南 v1.3），`server.py` 无改动，线上 `/api/health` 仍为 `version=1.9.2`。

| 条目 | 状态 | 证据 |
|---|---|---|
| D-14 | ✅ 已修复 | 指南 §5 :267 由 `min(cursors.values())` 改为 `max(...)`（:262-266 附死循环成因与「取 max 不漏」说明）；`gap` 分支补连续 gap 降级提示（:287-291）；变更历史登记 v1.3（:316） |

**修法正确性复核**：服务端 replay 的 `COUNT(*)` **按订阅库过滤**（`server.py:2209-2217`，`database_id IN (...)`），因此其他库的高频写入不会制造假 `gap`；`catch_up()` 已把两库拉到 `hasMore=false`，位点为每库最大已处理 seq，取 `max` 后所有 ≤max 的变更均已处理，漏处理的变更 seq 必 > max，**不漏事件**，死循环条件（回拉无新数据、位点不变）不成立。

**残留 P2（不阻断）**：v1.3 的「连续 gap 降级为每库一条 SSE + 各自位点」只写在注释里，示例代码未实现 gap 计数器或分连接逻辑；照抄示例者不应误以为已有自动降级。实际按库过滤 + max 口径下，连续 gap 只在「追平期间新写入 >256」出现，而 `catch_up()` 会推进位点，故该兜底当前不必要。

HIS 侧结论不变：可开始接，但先做带令牌实连 V-4/V-5/V-6；`pull` 继续做启动追平与 `gap` 补洞兜底；仍未改代码、未换令牌、未部署。

### 四次回执（2026-12-14 22:35）：HIS 侧令牌已到位，订阅器已上线

令牌由用户直接下发（设备令牌，前缀 `wbk_` 与 `server.py:454` 的 `TOKEN_PREFIX` 一致）。HIS 侧随即上线 `dailystack-bridge` 订阅器，走 **pull 游标方案**（30s 轮询）。

**带令牌实连结果**：

| 探针 | 结果 |
|---|---|
| `GET /api/health`（VIP `:10052`） | `{"ok":true,"version":"1.9.2"}` |
| `GET /api/scope` + Bearer | `{"kind":"device","scope":{"read":[4 库],"write":[4 库]}}` |
| `POST /api/sync/pull` + Bearer（schedule 库） | 200，`changes` / `nextSeq` / `hasMore` 形状与契约一致 |
| 首轮全量拉取（`since=0`） | **96 条**：schedule 62 upsert + 33 delete、shopping 1 upsert |
| 游标落点 | schedule `→204`、shopping `→205`（每库独立位点，符合 D-12 口径） |
| 幂等 | 连续 3 轮空轮询，事件数恒 96、游标不动 |
| 重启续拉 | `systemctl restart` 后事件数 / 游标均不变，不重放 |

**HIS 侧现状**：231 上 `his-dailystack-subscriber.service` active + enabled，事件流落 `run/events.jsonl`，
位点 `run/cursor.json`，审计 `run/audit.log`。每库一个 `seq` 位点，**不采用**指南 §5 的单全局 seq（D-12）。

**SSE 主通道本轮未接**：30s 轮询已满足日程 / 待买的分钟级需求；按 §8.1 的约定，将来要秒级再加
「ping + 回拉」，届时再按 D-14 的 `max` 口径实现。因此需求单 §八 的 V-4 / V-6（SSE 实连）**尚未执行**，
`pull` 已按预期兼作启动追平与 gap 兜底。

**一条事实反馈（不构成需求）**：现役令牌是**全权限**设备令牌（read + write 均覆盖 4 库），
不是 §一 S3 期望的「只读两库、`write=[]`」最小权限令牌 —— 因为本次令牌是直接下发，未经
`/api/auth/token/legacy` 换发。HIS 侧通过 `config.json` 只订阅两库，实际访问面不扩；
但若要拿到最小权限令牌，仍需用 legacy 入口传 `scope` 换发（D-5 已交付该能力），前提是拿到入口密码。

### 五次回执（2026-12-14 23:03）：SSE 主通道已接，HIS 侧不再只有轮询

HIS 侧把订阅器从「纯 pull 轮询」切成「**SSE 主通道 + pull 兜底**」。

**为什么现在接**：§八 二次 / 三次复核已确认 D-11~D-14 全部收口，SSE 的四个真 bug（死 queue 泄漏、
位点跳事件、`min` 死循环、提前返回不退订）都修了；SSE 是 **DS 原生已有的通道，HIS 当客户端连即可，
DS 一行代码都不用改**，此前把它归入「要 DS 改代码」那一类是个判断失误。

**HIS 侧结构**：

| 环节 | 做法 |
|---|---|
| 连接 | **每库一条** `GET /api/sync/events?databaseId=<id>&since=<seq>`，各自位点（**不共用 `since`**，不用指南示例的 `max`） |
| 帧的用法 | **只当闹钟** —— `change` 帧把该库标 dirty，落盘由 pull 完成 |
| 为什么不当真相源 | `log_change` 在读不到记录内容时会发**无 `data` 的骨架帧**（`server.py:988-990` 的 `except: pass`），直接落盘会写出 payload 全空的 upsert —— 即 §一 S2 记录的那个坑，**D-4 修的是正常路径，异常路径仍是骨架** |
| 兜底 | 启动 / 重连前追平；`gap` 帧后补洞；周期性 pull（60s，因 SSE 总线是进程内的、HA 切备推不过来） |
| 控制帧 | `gap` → 补洞重连；`bye` → 带位点重连；`revoked` → 停止重连 |

**实连结果**：

| 探针 | 结果 |
|---|---|
| `GET /api/sync/events`（真令牌，VIP `:10052`） | 200，帧形如 `id:` / `event: change` / `data:`，与 `pull.changes[]` 同形 |
| upsert 帧 | 带完整 `data`（`日期`/`内容`/`类型`/`状态`/`种类`） |
| delete 帧 | 带 `deleted:true`，无 `data` |
| scope 外库 / 无凭证 | 403 / 401 |
| 端到端推送（对 DS 隔离实例） | 写入一条变更 → **0.13s 落盘**；兜底轮询设 1 小时，落盘只可能来自推送 |
| 生产 | 两条 SSE 连接稳定，无重连；60s 兜底 poll 正常；事件数与游标幂等 |

**HIS 侧结论**：需求单 §八 的 V-4 / V-5 / V-6 **已执行并通过**。HIS 保持自己的
per-databaseId 游标文件，不采用指南 §5 的单全局 seq（D-12）；多库共用连接的 `max` 口径（D-14）
因「一库一条连接」而不适用。`pull` 仍是唯一落盘来源，兼作启动追平与 gap 补洞兜底。

**一条文档事实反馈**：指南 §1 的换发示例把令牌写成 `ds_xxx`，但 `server.py:454` 的
`TOKEN_PREFIX = "wbk_"`，实际签发与现役令牌都是 `wbk_` 前缀。示例文字与实现不符，建议顺手改掉。

### 六次回执（2026-12-15 12:32）：DS 指南升 v1.4，HIS 侧已按 `kind=todo` 切换

DS **订阅接入指南升到 v1.4**（`server.py 1.9.6`，生产 `GET /api/health` 实测 `version=1.9.6`），
新增 DB_PLAN 的 **kind 拆分**：`/api/sync/pull` 与 `/api/sync/events` 支持可选 `kind` 参数
（`todo` / `note` / `*`），令牌 scope 支持 `kindLimits`。

**HIS 侧已切换**：日程订阅改为 `kfcOwpte1qIqLkJaUI4Tnf?kind=todo`（`PLAN_TODO`），
**不订 `PLAN_NOTE`**；待买库单类，无需 kind。现役令牌的 scope 也已是
`kindLimits {DB_PLAN: {read: ["todo"]}}`，实测 `kind=note` → 403、`kind=todo` → 200 且只回待办。

**两条实现侧的反馈（不影响 DS 交付，但建议 DS 再看一眼）**：

1. **位点停滞（会死循环）**：`api_sync_pull` 里 `next_seq = out[-1]["seq"] if out else since`
   用的是 **kind 过滤后**的列表 —— 若某一批变更整批都是被 kind 过滤掉的记录类，
   服务端返回 `changes=[]` 且 `nextSeq` **不前进**，客户端就此收工就再也拉不到之后的待办。
   建议改成用扫描到的行算：`next_seq = rows[-1]["seq"] if rows else since`。
   （HIS 侧已用「空批次探一次不带 kind 的请求」兜住，不阻断使用。）
2. **显式 `kind` 会被丢弃**：`api_sync_pull` 与 `/api/sync/events` 里都是
   `effective_kind = forced_kind`，而 `forced_kind` 只在 **scope 配了 `kindLimits`** 时才被赋值 ——
   scope 没配 `kindLimits` 时，客户端显式传的 `kind` 不生效（等效于 `*`）。
   建议改成 `effective_kind = forced_kind or kind_filter`（scope 强制优先，否则用客户端显式值；
   `kind="*"` 且 scope 强制时 `forced_kind` 已被赋成 scope 允许的那一类，语义不变）。

**HIS 侧现状**：D-4~D-14 全部收口并保持；`pull` 仍是唯一落盘来源；每订阅一条 SSE + 各自位点。

### 七次回执（2026-12-15 13:15）：DS 已修两个上游问题，HIS 侧兜底路径已删除

DS 提交 `c6c5101`，**服务端 `1.9.6` → `1.9.7`**（生产 `GET /api/health` 实测 `version=1.9.7`，
部署到 VIP `192.168.5.100:10052`，`dailystack-ha.service` 已重启；指南同步升 **v1.5**）。

**六次回执的两条反馈，DS 侧均已实修**：

| # | 反馈 | DS 修法 | 证据 |
|---|---|---|---|
| 1 | 位点停滞（整批非匹配时 `nextSeq` 不前进） | `api_sync_pull` 的 `next_seq` 改按**扫描边界**算：`rows[-1]["seq"] if rows else since`，与 kind 过滤无关 | `server.py:1847-1853`；指南 v1.5 §3「`nextSeq` 的语义」+ §4 坑 8 |
| 2 | 显式 `kind` 被丢弃 | `effective_kind` 改为**显式请求的 kind 优先**，scope 的 `kindLimits` 只在客户端没显式指定（或传 `*`）时兜底（pull 与 SSE 路由各一处） | `server.py:1786-1789`、`server.py:2789` 附近；指南 v1.5 §2.1 |

**HIS 侧同步删掉了那条「取记录」的兜底路径**（这是本轮 HIS 侧的实质变化）：

- 原先 `poll_once()` 在「带 kind 的拉取返回空、位点不动」时会**探一次不带 kind 的请求**、
  再用**不带 kind 的整批拉取**去推水位 —— 那条路正是把**记录类拉回 HIS**，「只订待办」名存实亡。
- 现在：**带 kind 的订阅只发带 kind 的请求**，任何情况下都不发不带 kind 的请求。
  位点停滞时写审计（`poll_stalled`）停在原地，**宁可卡住也不取记录**。
- 位点能继续推进，改由 DS 1.9.7 的扫描边界语义保证（不再依赖客户端兜底）。

**A/B 证据（生产库只读副本 + 生产真实 scope，`kindLimits {DB_PLAN:{read:["todo"]}}`，limit=2）**：

| 被测版本 | 轮 1 | 轮 2 | 结果 |
|---|---|---|---|
| 旧版 `1.9.6` | `changes=0`、**`nextSeq=207`（未推进）**、`hasMore=true` | — | **永远拿不到待办**；旧版唯一出路就是发「不带 kind」的请求（= 取记录） |
| 新版 `1.9.7` | `changes=0`、**`nextSeq=209`（扫描边界推进）** | `changes=1 ['验证待办Z']` | **待办到手，不卡死** |

同场另测（全权限令牌 + 生产库副本的 97 条历史变更，其中 **52 条记录类**）：
`kind=todo` 返回 45 条、**记录类 0 条**；不带 `kind` 返回 97 条、含 52 条记录类 ——
证明过滤真的在干活，不是「数据里没有记录类」。旧版在同样条件下 `kind=todo` 返回 **97 条**（52 条记录类全部混进来）。

**HIS 侧生产现状（已落地）**：

| 项 | 值 |
|---|---|
| DS | `192.168.5.100:10052`，`version=1.9.7`；旧版备份留在 `server.py.bak-20261215-130734` |
| 订阅器 | `his-dailystack-subscriber.service` 已重启；`schedule` = `kfcOwpte1qIqLkJaUI4Tnf?kind=todo`，游标 207 |
| 事件流 | `run/events.jsonl` 由 98 行清到 **46 行**（清掉切换 `kind=todo` 之前历史全量拉取带进来的 **52 条记录类**）；备份 `events.jsonl.bak-20261215-131311`，审计动作 `event_log_purge_records` |
| 视图 | `his-schedule-view.service` 已重启；`/api/schedule` 返回 **10 条全是 todo**，`item_kind` 分布 `{'todo': 10}`；已移除 `include_notes` 参数（传了也被忽略） |
| 回归 | DS 侧 `test_kind_api` 12/12、`test_sse_api` 15/15、`test_sync_api` 33/33；HIS 侧 bridge 35/35、schedule-view 28/28 |

