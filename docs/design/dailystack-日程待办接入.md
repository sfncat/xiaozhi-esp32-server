# 日程 / 待办：数据源 = DailyStack（契约页）

> 状态：**来源已定，接口已实测；增量订阅器已实现（待 token），语音插件未写**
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

> **2026-12-14 更新**：第 1 条（token 怎么发）**已拍板并落地** —— 令牌由用户直接下发
> （设备令牌 `wbk_…`），HIS 侧走 `HIS_DAILYSTACK_TOKEN` 环境变量 + `/etc/his-dailystack.env`（600），
> 已上线（见 §8.3）。第 2 条按「先拉全量」执行。第 3、4 条仍未拍板。

1. ~~**token 怎么发**：谁去跑一次 `/api/auth/token`（要输入 DailyStack 入口密码）。~~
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

## 8. 增量订阅（2026-12-14 拍板：HIS 当订阅方，DS 零改动；23:03 切 SSE 主通道）

### 8.1 结论

日程 / 待买的增量获取**不做 DS 订阅注册表 + webhook，也不做 DS 直推 + HIS 接收端点**：
直接复用 DailyStack **已有的**两条订阅原语 —— `GET|POST /api/sync/pull?since=<seq>&databaseId=<id>`
（游标拉取）与 `GET /api/sync/events?databaseId=<id>&since=<seq>`（**SSE 订阅**，1.9.2 起可用）。
HIS 侧保存 `seq` 位点，两类库各拉一条游标，把变更沉淀为事件。理由是上游已经把「订阅原语」做完了：

- `changes` 表全局自增 `seq`，`upsert` / `delete` 都留行；删除行带 `deleted:true`，不会漏事实。
- 服务端**无状态**，位点只在消费方；HIS 停机期间的事件不会丢，重启从磁盘位点续拉。
- `seq` 单调 + `recordId` 稳定，天然顺序、幂等；同 id 重推不产生新事件。
- 认证沿用设备令牌 `Authorization: Bearer`，不需要新凭证体系。

webhook 方案要另外做注册/注销、HA 主备状态、失败 outbox 与重试、顺序与幂等，全部是 DS 侧新代码；
对分钟级的日程/待买收益不足。

> **2026-12-14 23:03 修正**：本节原结论是「若将来要秒级，让 DS 发一个只带 `seq` 的唤醒 ping」。
> 那是**没分清「SSE 原生通道」与「要改上游的 webhook」** —— SSE 本来就是订阅语义（首次按 `since` 全量返回，
> 后续有变化就推），DS 1.9.2 修完四个 bug 后**根本不需要新协议**。现已改为
> **SSE 主通道 + pull 兜底**，秒级已达成（见 §8.4）。

### 8.2 落地

代码：`dailystack-bridge/subscriber.py`（编排 + 归一化 + 落盘）与 `dailystack-bridge/sse.py`（SSE 帧解析 + 连接器）；
标准库，零依赖；配置样例 `dailystack-bridge/config.example.json`；
纪律入口 `dailystack-bridge/README.md`「开发纪律」。两类库固定映射到：

| 类型 | kind | databaseId | 关键字段映射 |
|---|---|---|---|
| 日程 | `schedule` | `kfcOwpte1qIqLkJaUI4Tnf` | `日期/内容/类型/状态/种类` → `date/title/list/status/item_kind/done`；`item_kind` 与 `done` 严格照 `mergePlan()`（§4 坑 3） |
| 待买 | `shopping` | `qc474m7rUNsB79z4mtmK3l` | `物品名称/数量/预估价格/是否已买/备注` → `name/quantity/price/bought/note`；`是否已买=="已买"` → `bought=true`（照 `mergeShopping()`） |

运行态三件（相对路径以**部署目录 config.json** 为基准，禁止指 `/tmp`）：

- `run/cursor.json`：每库一个 `seq`，**事件落盘成功后才原子提交**（`tmp` + `replace` + `fsync`）。
- `run/events.jsonl`：归一化事件追加写 + `fsync`；删除事件 `deleted=true` 且无 `payload`。
- `run/audit.log`：`poll` 成功/失败都记时间、来源、参数与结果；SSE 生命周期（连接/断开/`gap`/`bye`/`revoked`）也记；`--dry-run` / `--status` 不写。

命令（`HIS_DAILYSTACK_TOKEN` 已于 2026-12-14 22:35 换发并上线，见 §8.3）：

```bash
python3 subscriber.py --config /path/to/config.json --dry-run --once   # 只读试跑
python3 subscriber.py --config /path/to/config.json --once             # cron 单轮
python3 subscriber.py --config /path/to/config.json --daemon            # 常驻（默认 SSE 主通道，兜底 poll 60s）
python3 subscriber.py --config /path/to/config.json --status            # 只读体检
```

离线用例 22 例（`test_subscriber.py` 8 + `test_sse.py` 13 + `test_e2e_sse.py` 1）：
`cd main/xiaozhi-server && .venv/bin/python -m pytest ../../dailystack-bridge/tests -q`
（假 client，不联网、不碰真实 token；端到端用例起 DS **隔离实例**跑真实推送，
找不到 DailyStack 源码时自动 skip；2026-12-14 实测 22 passed）。

### 8.3 上线实况（2026-12-14 22:35）

令牌由用户直接下发，订阅器随即部署上线（**未走** `/api/auth/token/legacy` 换发，故令牌是**全权限**，
详见 `dailystack-bridge/README.md` §2.2）。

| 项 | 实值 |
|---|---|
| 部署机 / 目录 | 231；`/home/kali/t2/testspace/his-dailystack/`（`config.json` + `run/`） |
| unit | `his-dailystack-subscriber.service`，`active` + `enabled`，`NRestarts=0` |
| 凭据 | `/etc/his-dailystack.env`（600 root:root），只含 `HIS_DAILYSTACK_TOKEN` |
| 上游 | DS VIP `http://192.168.5.100:10052`，`version=1.9.2` |

实拉结果（`--dry-run` 与正式 `--once` 两轮一致）：**96 条事件**，归一化后
schedule 62 upsert + 33 delete、shopping 1 upsert；游标 schedule `→204`、shopping `→205`。
`recordId` / `日期` / `内容` / `状态` 等字段形状与 §4 一致，`mergePlan()` 口径生效
（`种类=="记录"` 或 `状态=="已记录"` → `item_kind="note"`，其余 `done=(状态=="已完成")`）。

已验证的四个口径：

| 验证项 | 结果 |
|---|---|
| 幂等 | 连续 3 轮空轮询（30s 间隔）事件数恒 96，游标不动，审计每轮一条 `ok` |
| 位点持久化 | `systemctl restart` 后 PID 变、事件数仍 96、游标仍 204/205 → 重启续拉不重放 |
| 失败不推进 | `poll_once` 异常分支只写审计不提交游标（离线用例覆盖） |
| 审计 | `run/audit.log` 记录时间 / 来源 / 游标 / 事件数；失败也记；`--dry-run` `--status` 不写 |

**增量落盘路径**：本轮已在 **DS 隔离实例**上端到端实测（写入一条变更 → 0.13s 落盘），
详见 §8.4。**生产库上的真实增量未实测** —— 避免污染真实日程库，由用户自行验：

```bash
# 用户侧自验增量（在 DS 网页加一条日程后，SSE 推送应为秒级；最迟 60s 兜底 poll 兜住）
wc -l /home/kali/t2/testspace/his-dailystack/run/events.jsonl
tail -3 /home/kali/t2/testspace/his-dailystack/run/events.jsonl
```

### 8.4 SSE 主通道（2026-12-14 23:03 切换）

**为什么补**：§8.1 当初拍「秒级留给将来」是因为当时 DS 1.9.0 的 SSE 还没修（D-11~D-14 四个真 bug）。
DS 1.9.2 把这些全修了之后，需求单 09 §八 的结论已经是「**可以开始接 SSE 主通道**」——
而 SSE 是 **DS 原生就有的订阅通道，HIS 当客户端连即可，DS 一行代码都不用改**，
当初把它和「要 DS 改代码的 webhook」归到一类是个判断失误。现已改正。

**结构**：**SSE 主通道 + pull 兜底**，不是「二选一」。

| 环节 | 做法 |
|---|---|
| 连接 | 每库一条 `GET /api/sync/events?databaseId=<id>&since=<seq>`（各自位点，**不共用 `since`**） |
| 帧的用法 | **只当闹钟**：`change` 帧把该库标 dirty，落盘仍由 pull 完成 |
| 为什么不当真相源 | DS 的 `log_change` 在读不到记录内容时会退化成**无 `data` 的骨架帧**（`server.py:988-990`），直接落盘会写出 payload 全空的 upsert |
| 兜底一 | 启动 / 重连前先 pull 追平 |
| 兜底二 | 收到 `gap` 帧（积压 > 256 / 队列溢出）→ 立刻 pull 补洞再重连 |
| 兜底三 | 周期性 pull（`fallback_poll_s=60`）—— DS 的 SSE 总线是**进程内**的，HA 切备时别的进程写的变更不会实时推过来 |
| 控制帧 | `bye`（10 分钟轮换）→ 带位点重连；`revoked`（令牌吊销）→ **停止重连**，交人工 |
| 落盘批处理 | `batch_delay_s=1`，收到推送后攒一下再拉，避免一串变更打一串请求 |

**实测**（2026-12-14）：

| 验证项 | 结果 |
|---|---|
| SSE 端点 | `GET /api/sync/events` 200；帧形如 `id:` / `event: change` / `data:`，与 `pull.changes[]` 同形 |
| upsert 帧 | **带完整 `data`**（`日期`/`内容`/`类型`/`状态`/`种类` 都在） |
| delete 帧 | 带 `deleted:true`，无 `data` |
| 负面 | scope 外库 → 403；不带凭证 → 401 |
| **端到端推送** | 对 DS **隔离实例**写入一条变更 → **0.13s 落盘**；兜底轮询设成 1 小时，落盘只可能来自推送 |
| 生产连接 | 两条 SSE 连接建立后持续稳定，无重连；60s 兜底 poll 正常 |
| **bye 轮换** | 23:13:03 DS 侧 10 分钟轮换到期发 `bye` → **23:13:04 重连成功**（1s），位点保持 204/205，事件数不变 |
| 幂等 | 事件数恒 96、游标恒 204/205 |

**代码**：`dailystack-bridge/sse.py`（帧解析 + 连接器）+ `subscriber.py` 的 `SseCoordinator`（线程编排）。
离线用例三层共 22 例（`test_subscriber.py` 8 + `test_sse.py` 13 + `test_e2e_sse.py` 1）。

**踩到的坑**：`urlopen` 返回的行是 **bytes**，按 str 解析会报
`TypeError: a bytes-like object is required, not 'str'`（离线用例没暴露，因为假流喂的是 str；
端到端用例和生产实连各撞了一次）。现已统一解码，并补了 bytes 用例。

## 9. kind 拆分：DB_PLAN 只订 `PLAN_TODO`（2026-12-15）

### 9.1 上游变了

DS **订阅接入指南升到 v1.4**（`/home/kali/workspace/DailyStack/docs/HIS订阅接入指南.md`），
配套 `server.py 1.9.6`（生产 `GET /api/health` 实测 `version=1.9.6`）。DB_PLAN
（日程统筹）里「待办 / 记录」两类**可以分开订阅**了：

| 变化 | 内容 |
|---|---|
| `GET/POST /api/sync/pull` | 新增可选 `kind` 查询/字段参数：`todo` / `note` / `*` |
| `GET /api/sync/events` | 新增可选 `kind` 查询参数，同上 |
| 令牌 scope | 新增 `kindLimits` 字段，服务端可强制限制某令牌只看 DB_PLAN 的待办（或只看记录） |
| 叠加规则 | 客户端显式请求越权 kind → **403**；客户端不传 kind → 服务端按 scope 默认过滤 |
| 过滤粒度 | **只过滤 upsert 帧**；delete 帧一律保留（订待办的人也要看到待办被删） |

### 9.2 决策：只订 `PLAN_TODO`，不订 `PLAN_NOTE`

HIS 只消费**待办**；「记录」（`种类="记录"`，日常流水留痕）不进事件流。

| 项 | 取值 |
|---|---|
| 订阅标识 | `PLAN_TODO = "kfcOwpte1qIqLkJaUI4Tnf?kind=todo"` |
| 待买库 | 不变（`qc474m7rUNsB79z4mtmK3l`，单类，无需 kind） |
| 配置写法 | `config.json` 的 `databases.schedule = "kfcOwpte1qIqLkJaUI4Tnf?kind=todo"` |
| 游标 key | 按**订阅**存：`"kfcOwpte1qIqLkJaUI4Tnf?kind=todo"`（同库不同 kind 互不干扰） |

游标 key 从「裸库 ID」变成「库 ID + kind」后做了**继承迁移**：读不到新 key 时回退读裸库 ID 的旧位点，
commit 时把新 key 写回、**旧 key 保留**（可随时回退旧配置）。继承是安全的 —— 旧位点表示
「已处理到 seq N」，N 之前的变更（含记录类）都已处理过，从 N 之后只取待办不会漏。

### 9.3 两条防线（都要有）

| 防线 | 作用 |
|---|---|
| 服务端过滤 | 请求带 `kind=todo`，DS 只回待办的 upsert；令牌 scope 再带 `kindLimits` 就是第二重 |
| 客户端二次过滤 | `kind_matches()` 与 DS 服务端规则**逐条对齐**（判不出 kind 放行 / delete 放行），兜住服务端没过滤的情况 |

为什么必须有客户端这层：**DS 1.9.6 及更早**的服务端 `api_sync_pull` 里 `effective_kind = forced_kind`，
**显式传的 `kind` 在 scope 没配 `kindLimits` 时会被丢弃**（`forced_kind` 只在 scope 有
`kindLimits` 时才被赋值）——全权限令牌下 `kind=todo` 根本不生效。
**DS 1.9.7 起已修**（显式 kind 优先，见 §9.4），但客户端这层**仍然留着**：
它防的是「服务端行为退化」与「scope 被改」两种情况，代价只有一次本地判断。

现役令牌的 scope **已经**带 `kindLimits`（2026-12-15 实测 `GET /api/scope`）：

```json
{"read": ["17ASVT…", "kfcOwpte1qIqLkJaUI4Tnf", "qc474m7rUNsB79z4mtmK3l", "GorXQWlms…"],
 "write": [],
 "kindLimits": {"kfcOwpte1qIqLkJaUI4Tnf": {"read": ["todo"]}}}
```

即「不传 kind 也会被服务端按 todo 过滤」。实测 `kind=note` → **403**，
`kind=todo` → 200 且只回待办。客户端仍显式传 `kind=todo`：不依赖 scope 配置，
scope 一旦被改（网页端可随时改）也不会静默变成全量。

### 9.4 上游两个真 bug（**DS 侧已于 1.9.7 修复**，HIS 侧的兜底路径已删除）

**bug 1（位点停滞，会造成死循环）**：DS 的 `nextSeq` 是用**过滤后**的列表算的 ——
`server.py`：`next_seq = out[-1]["seq"] if out else since`。若某一批变更**整批**都是被 kind
过滤掉的记录类，服务端返回 `changes=[]` 且 `nextSeq` **不前进**；客户端就此收工的话，
就再也不会拉到之后的待办。

**bug 2（显式 kind 被丢弃）**：见 §9.3，服务端 `effective_kind = forced_kind`，
scope 无 `kindLimits` 时显式 `kind` 不生效。SSE 端点同一处逻辑。

**DS 已修（提交 `c6c5101`，`server.py 1.9.6 → 1.9.7`，2026-12-15 13:07 部署生产）**：

| bug | 修法 | 位置 |
|---|---|---|
| bug 1 | `next_seq` 改按**扫描边界**算：`rows[-1]["seq"] if rows else since`，与 kind 过滤无关 | `server.py:1847-1853` |
| bug 2 | `effective_kind` 改「**显式请求的 kind 优先**」，scope 的 `kindLimits` 只在客户端没显式指定（或传 `*`）时兜底 | `server.py:1786-1789`（pull）+ SSE 路由同一处 |

> 修法与原先建议的 `effective_kind = forced_kind or kind_filter` 有一处**故意不同**：
> `forced_kind` 在 scope 配了 `kindLimits` 时**恒等于**客户端显式传的那个 kind
> （越权早就 403 了），所以 `forced_kind or kind_filter` 会在客户端**没传** kind 时
> 退回 `forced_kind`（= scope 允许的那一类）—— 两者在 1.9.6 的语义下等价。
> 新写法写成 `kind_filter if kind_filter in ("todo","note") else forced_kind`，
> 语义更直白，且 `kind="*"` 时明确落到 scope 兜底。

**HIS 侧那条兜底路径已删除**（2026-12-15 13:15）：原先的兜底是「带 kind 的拉取返回空时，
**探一次不带 kind 的请求**（`limit=1`），探到变更就退回一次**不带 kind 的整批拉取**把位点推过去」——
**那条路正是把记录类拉回 HIS**，「只取待办」名存实亡。现在：

- **带 kind 的订阅只发带 kind 的请求**，任何情况下都不发不带 kind 的请求；
- 位点停滞 → 写审计 `poll_stalled` **停在原地**，宁可卡住也不取记录；
- 位点能继续推进，改由 DS 1.9.7 的**扫描边界**语义保证，不再依赖客户端兜底。

**A/B 证据**（生产库**只读副本** + 生产真实 scope `kindLimits{DB_PLAN:{read:["todo"]}}`，limit=2）：

| 被测版本 | 轮 1 | 轮 2 | 结果 |
|---|---|---|---|
| 旧版 `1.9.6` | `changes=0`、`nextSeq=207`（**未推进**）、`hasMore=true` | — | **永远拿不到待办** |
| 新版 `1.9.7` | `changes=0`、`nextSeq=209`（**推进**） | `changes=1 ['验证待办Z']` | **待办到手，不卡死** |

### 9.5 上线实况（2026-12-15 12:32 → 13:15 收口）

| 项 | 实值 |
|---|---|
| 变更 | 231 部署目录 `config.json` 的 `databases.schedule` 改为 `kfcOwpte1qIqLkJaUI4Tnf?kind=todo`；备份 `config.json.bak-20261215-123219` / `run/cursor.json.bak-20261215-123219` |
| unit | 重启后 `active`，`sse_connect` 审计带 `sub` 与 `record_kind=todo`（说明 kind 一路带到了 SSE URL） |
| 位点 | 旧位点 207 **继承**到新 key；`cursor.json` 现为 `{"kfcO…": 207, "kfcO…?kind=todo": 207, "qc47…": 205}`（旧 key 保留） |
| 试跑 | `--dry-run --once` 两条订阅均 `from == to`，无 403、无重放 |
| **DS 升级（13:07）** | 生产 `version=1.9.7`（旧版备份 `server.py.bak-20261215-130734`，VERSION 戳 `2026-12-15T13:07:39+08:00 c6c5101`）；`dailystack-ha.service` 已重启 |
| **订阅器（13:13）** | `his-dailystack-subscriber.service` 已重启；审计 `poll` 显示 `from==to`（正常空转，**无停滞噪音**）；`sse_connect` 带 `record_kind=todo` |
| **视图（13:13）** | `his-schedule-view.service` 已重启（**移除 `include_notes` 参数与 note 分支**）；`/api/schedule` 实测 `count=10`、`item_kind` 分布 `{'todo': 10}`；传 `include_notes=1` 被静默忽略 |
| **事件流清理（13:13）** | `run/events.jsonl` 由 **98 行 → 46 行**：清掉切换 `kind=todo` 之前那次历史全量拉取带进来的 **52 条记录类**。备份 `events.jsonl.bak-20261215-131311`；审计动作 `event_log_purge_records`；**游标不动 → 不重拉** |
| 用例 | DS 侧 `test_kind_api` **12/12** + `test_sse_api` **15/15** + `test_sync_api` **33/33**；HIS 侧 bridge **35/35** + schedule-view **28/28**；主工程 **387 passed / 5 skipped** |

**「记录类不落盘」已在生产数据上实测**（2026-12-15 13:15，隔离实例 + 生产库只读副本）：
生产库 DB_PLAN 现有 **97 条历史变更，其中 52 条是记录类**（6 条待办 + 39 条无「种类」字段的旧记录 + 33 条 delete）。
`kind=todo` 返回 45 条、**记录类 0 条**；不带 kind 返回 97 条（含 52 条记录类）——
证明过滤真在干活。**旧版在同样条件下 `kind=todo` 返回 97 条**（52 条记录类全部混进来）。

**一条已知边界（未收口）**：DS 的 `derive_kind()` 只认 `data["种类"]`，网页端 `mergePlan()` 还认
`状态=="已记录"` —— 一条「状态=已记录但没有种类字段」的旧记录，DS 会当 todo 放行。
当前生产库 12 条 DB_PLAN 记录全是「待完成/已完成」，**无此类数据**；视图层的 `item_kind` 过滤已挡住它。

**仍未做**：SSE 帧直接落盘（不做，理由见上）、多库共用一条连接（不做，见 §8.4「各自位点」）。
