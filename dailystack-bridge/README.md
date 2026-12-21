# dailystack-bridge · DailyStack 日程/待买增量订阅器

> 角色：HIS 的「收集」旁路。把 DailyStack 的**日程（DB_PLAN）**与**待买（DB_SHOPPING）**变更沉淀成事件流。
> 上游代码零改动；凭据只走环境变量；只用 Python 标准库。
> **DB_PLAN 只订待办**（`kind=todo`，DS 指南 v1.4 的 `PLAN_TODO`），**不订记录类**（`PLAN_NOTE`）。

## 1. 为什么是「HIS 当订阅方」而不是「DS 推过来」

DailyStack 自己已经有订阅原语，两个：

- `GET|POST /api/sync/pull?since=<seq>&databaseId=<id>` —— 游标拉取。`changes` 表是全局自增 `seq`，
  写入/更新/删除都留行，删除行带 `deleted:true`；服务端无状态，位点只在消费方。
- `GET /api/sync/events?databaseId=<id>&since=<seq>` —— **SSE 订阅**（DS 1.9.2 起可用），
  帧与 `pull.changes[]` 同形，外加 `gap` / `bye` / `revoked` 三种控制帧。

| 方案 | 上游改动 | HIS 停机/重启 | 顺序与去重 | 结论 |
|---|---|---|---|---|
| DS 加订阅注册表 + webhook 推 | 要动单文件 server、注册/注销/HA 状态、失败重试队列 | 没做持久化 outbox 就丢事件 | 要自己保证顺序与幂等 | 不做 |
| DS 直推 HIS 接收服务 | 要动 DS，端点写死或配置化 | 同上 | 同上 | 不做 |
| **HIS 连 DS 已有的 SSE + pull** | **零改动**（DS 原生就有这两条通道，HIS 当客户端连即可） | 位点持久化，重启续拉，不漏 | `seq` 单调 + `recordId` 幂等 | **采用** |

**SSE 是主通道，pull 是兜底**（不是二选一）：

- 主通道每库一条 SSE 连接，各带各的位点；`change` 帧**只当闹钟**（标「这个库脏了」），
  落盘内容一律走 pull —— DS 的 `log_change` 异常路径会发**不带 `data` 的骨架帧**，
  直接落盘会写出 payload 全空的 upsert。
- 兜底三条：启动/重连前追平、`gap` 帧后补洞、周期 60s。**最后一条不能省** ——
  DS 的 SSE 总线是**进程内**的，HA 切备时另一台机器写的变更推不过来。

> 历史口径（已作废）：2026-12-14 14:37 曾拍「秒级留给将来，将来让 DS 发只带 seq 的唤醒 ping」。
> DS 1.9.2 把 SSE 的四个 bug 全修完后，**根本不需要新协议** —— SSE 本来就是订阅语义，
> 「只带 seq 的 ping」是自己没分清「SSE 原生通道」和「要改上游的 webhook」。同日 23:03 已改正。

## 2. 跑法

部署目录（不入库）：`config.json` 从 `config.example.json` 复制，改路径/地址即可；**不要把 token 写进去**。

```bash
# 1) 换 token：需要 DailyStack 入口密码，明文只下发一次（库存 SHA256，丢了只能重换）
#    注意：DS 1.9 起 /api/auth/token 只认会话 Cookie，脚本换发走向后兼容入口
curl -s -X POST http://192.168.5.100:10052/api/auth/token/legacy \
  -H 'Content-Type: application/json' \
  -d '{"password":"<入口密码>","deviceName":"homeinfoserver-ds-bridge"}'
# 把返回的 token 放进 unit Environment=HIS_DAILYSTACK_TOKEN=... 或 /etc/his-dailystack.env（600）
#    可选 scope：{"read":["<库ID>"],"write":[]} 换出最小权限令牌（见 §5 权限现状）

# 2) 先只读试跑：拉一轮、打印事件、不写任何文件
HIS_DAILYSTACK_TOKEN=... python3 subscriber.py --config /path/to/config.json --dry-run --once

# 3) 单轮（cron 可用）
python3 subscriber.py --config /path/to/config.json --once

# 4) 常驻
python3 subscriber.py --config /path/to/config.json --daemon

# 5) 只读体检
python3 subscriber.py --config /path/to/config.json --status
```

`systemd/his-dailystack-subscriber.service` 是 unit 样例：`EnvironmentFile=/etc/his-dailystack.env`。
`--status` 是只读，不写审计。

### 2.0 两种模式（`config.json` 的 `mode`）

| mode | 行为 | 用途 |
|---|---|---|
| `sse`（默认） | **SSE 订阅为主通道** + pull 兜底 | 常态运行，变更秒级到达 |
| `poll` | 纯轮询，每 `poll_interval_s` 拉一轮 | SSE 不可用时的降级；`--mode poll` 可临时切 |

`sse` 模式的结构：

- **每订阅一条 SSE 长连接**（各自位点，**不共用 `since`** —— 免掉多库共用连接的 max/min 位点推理，
  也避免一库 gap 拖垮另一库）。端点：`GET /api/sync/events?databaseId=<id>&since=<seq>[&kind=todo]`，
  Bearer 认证。
- **SSE 帧只当闹钟**：`change` 帧只把该库标记 dirty，落盘仍由 pull 完成。
  原因：DS 的 `log_change` 在读不到记录内容时会退化成**无 data 的骨架帧**（DS `server.py:988-990`
  的 `except: pass`），直接拿帧落盘会写出 payload 全空的 upsert —— 需求单 09 §一 S2 记录过这个坑。
  **「pull 是唯一真相源」这条口径在 SSE 模式下继续成立。**
- **pull 兜底有三条**：启动 / 重连前追平、`gap` 帧后补洞、周期性 `fallback_poll_s`（默认 60s）。
  周期兜底不能省：DS 的 SSE 总线是**进程内**的，HA 切备时别的进程写的变更不会实时推过来。
- **控制帧**：`gap` → 追平后重连；`bye`（DS 侧 10 分钟正常轮换）→ 带当前位点重连；
  `revoked`（令牌被吊销）→ **停止重连**，交人工处理。
- 异常断连按 `reconnect_min_s` → `reconnect_max_s` 退避重连。
- 落盘批处理窗口 `batch_delay_s`（默认 1s）：收到推送后攒一下再拉，避免一串变更打一串请求。

参数都在 `config.json`（部署目录，不入库），默认值见 `subscriber.py` 的 `SSE_DEFAULTS`。

### 2.0.1 手动拉取（B6，管理台触发）

- 管理台（HISC `subscription_admin`）**只写控制文件** `control_file`（默认 `run/pull-request.json`），
  内容 `{"ts": ..., "nonce": <一次性>}`；**不直接拉、不写回上游**（评审 P0-5）。
- 常驻订阅器主循环每 `batch_delay_s`（1s）读一次：出现**新 nonce** 就把全部订阅标记 dirty，
  在**现有 `_poll_lock` 串行路径**里触发一次落盘 pull（与 SSE 唤醒 / 周期兜底同路，不另起 `--once` 抢写）。
- 同一 nonce 不重复触发（幂等）；请求落审计 `manual_pull_requested`。
- 契约：至少一次 + 按订阅标识与 `seq` 去重（既有）；拉取结果与投影新鲜度分开呈现（视图 `latest_seq`）。

### 2.1 上线实况（2026-12-14 22:35 上线；2026-12-15 迁至 vip100 / home-a）

> **2026-12-15 迁移**：整条 HIS 采集→视图→控制台链从 231（home-b）迁到 vip100（home-a / 230，`192.168.5.100`）。
> 231 旧 unit 已 `disable --now`（文件保留可回退），游标与事件流随迁（`cursor.json` = schedule 219 / shopping 205，
> 旧「裸库 ID」key 207 保留）。部署件见 `deploy/vip100/`。

| 项 | 实值 |
|---|---|
| 部署机 | vip100（`home-a`，192.168.5.100 当前落在 230 `kali-XM`），与 HomeBrief / schedule-view 同机 |
| 部署目录 | `/home/kali/runspace/homeinfoserver/instances/his-dailystack/`（`config.json` + `run/`，不入库） |
| 代码来源 | 部署副本 `/home/kali/runspace/homeinfoserver/dailystack-bridge/{subscriber,sse}.py` |
| systemd unit | `his-dailystack-subscriber.service`（`/etc/systemd/system/`），`active` + `enabled` |
| 凭据 | `/etc/his-dailystack.env`，`600 root:root`，只含 `HIS_DAILYSTACK_TOKEN` |
| 模式 | `mode=sse`（SSE 主通道 + pull 兜底，兜底周期 60s） |
| 订阅 | `schedule` = `kfcOwpte1qIqLkJaUI4Tnf?kind=todo`（**只订待办**）、`shopping` = `qc474m7rUNsB79z4mtmK3l` |
| 生命周期实测 | 连接建立 → 推送落盘 0.13s（隔离实例）→ 60s 兜底 poll → DS 10 分钟 `bye` 轮换 → 1s 内重连且位点不变 |
| 落盘 | `run/events.jsonl`（迁移时 57 行）、`run/cursor.json`（schedule 219 / shopping 205，旧 key 207 保留）、`run/audit.log` |
| 上游 | DS VIP `http://192.168.5.100:10052`（**1.9.7**，支持 `kind` 参数 + `nextSeq` 扫描边界语义） |

```bash
# 运维三件（本机 231 → linux230）
ssh linux230 'sudo -n systemctl status his-dailystack-subscriber.service'
ssh linux230 'sudo -n systemctl restart his-dailystack-subscriber.service'
ssh linux230 'journalctl -u his-dailystack-subscriber.service -n 20 --no-pager'
```

### 2.2 权限现状（2026-12-15 实测，与设计意图有偏差）

现役令牌 `wbk_IfA…`（设备令牌，`GET /api/scope` 实测）：

| scope | 实际覆盖 |
|---|---|
| `read` | 4 个库：`17ASVTsXiY0hEmtmNlRCLE`、`kfcOwpte1qIqLkJaUI4Tnf`、`qc474m7rUNsB79z4mtmK3l`、`GorXQWlmsUatFm8uNnwt3h` |
| `write` | **空**（2026-12-15 起已是只读令牌） |
| `kindLimits` | `{"kfcOwpte1qIqLkJaUI4Tnf": {"read": ["todo"]}}` —— DB_PLAN **只给待办** |

即：令牌侧已经限死了「只看待办」。实测 `kind=note` → **403**，`kind=todo` → 200 且只回待办。

HIS 侧**仍显式传 `kind=todo`**，不依赖 scope 配置 —— scope 能在网页端随时改，
显式参数才是不受配置漂移影响的保证。

需要更小的权限面（只订两个库、彻底不碰记账 / 健康两库）时，用
`POST /api/auth/token/legacy` 传
`scope={"read":["kfcOwpte1qIqLkJaUI4Tnf","qc474m7rUNsB79z4mtmK3l"],"write":[],
"kindLimits":{"kfcOwpte1qIqLkJaUI4Tnf":{"read":["todo"]}}}`
重换一枚令牌，替换 `/etc/his-dailystack.env` 后重启 unit 即可（换发需要入口密码，不在 HIS 侧）。

### 2.3 kind 拆分：只订 `PLAN_TODO`（DS 指南 v1.4）

DB_PLAN 里「待办 / 记录」两类语义不同，DS 1.9.6 起可分开订阅（**1.9.7 起位点语义修正**）。本订阅器**只订待办**：

```jsonc
// config.json
"databases": {
  "schedule": "kfcOwpte1qIqLkJaUI4Tnf?kind=todo",   // PLAN_TODO；不订 PLAN_NOTE
  "shopping": "qc474m7rUNsB79z4mtmK3l"              // 单类库，不需要 kind
}
```

两种写法都收：`"库ID"`（旧写法 = 全取）与 `"库ID?kind=todo"`；也接受
`{"database_id": "...", "kind": "todo"}`。游标 key 用订阅标识（`库ID?kind=todo`），
同库不同 kind 互不干扰；旧配置留下的裸库 ID 位点会被**继承**（旧 key 保留，可回退）。

四条相关纪律：

1. **只发带 kind 的请求，绝不发不带 kind 的**。带 `kind=todo` 的订阅在服务端就被限制成
   只回待办（记录类连数据都不过网）。旧实现有一条「不带 kind 的探测 + 整批不带 kind 拉取」
   的兜底路径用来推水位 —— **那正是「取记录」，已删除**。宁可停在原地也不取记录。
2. **客户端再过滤一次**（`kind_matches()`）作为**第二道防线**。DS 1.9.6 之前服务端
   `effective_kind = forced_kind` 会**丢弃**显式传的 `kind`；1.9.7 起改成显式 kind 优先，
   但客户端这层留着 —— 保证「服务端行为退化也不把记录类写进事件流」。
3. **位点靠服务端的扫描边界推进**（DS 1.9.7 起）。`nextSeq` 改为按**扫到的最后一条变更**
   的 seq 算，不再按 kind 过滤后的列表末尾算。于是「这一批全是记录类」时服务端返回
   `changes=[]` 但 `nextSeq` 照常前进，客户端水位不会卡在原地 —— 也就不需要
   「不带 kind 的整批拉取」去推水位。**这是「只取待办」不卡死的前提**，部署前确认
   上游版本 ≥ 1.9.7。
4. **delete 帧不过滤**（与 DS 一致）：订待办的人也要看到待办被删。

> 口径边界（已知裂缝）：DS 服务端 `derive_kind()` 只认 `data["种类"]` 字段，
> 网页端 `mergePlan()` 还认 `状态=="已记录"`。一条「状态=已记录但没有种类字段」的旧记录，
> 服务端会当 todo 放行。当前生产库 12 条 DB_PLAN 记录全是「待完成/已完成」，无此类数据。

## 3. 产出

- `run/cursor.json`：`{"<订阅标识>": <seq>}`，订阅标识 = 库 ID 或 `库ID?kind=todo`；
  事件落盘成功后才原子提交（`tmp` + `replace` + `fsync`）。
- `run/events.jsonl`：每行一个事件，字段见下；追加写 + `fsync`，不会覆盖。
- `run/audit.log`：时间 / 来源 / 动作与参数 / 结果；失败也记。**禁止指向 `/tmp`**。
  SSE 模式额外记这些动作：`sse_connect`（连接建立，带 since）、`sse_gap`（服务端说积压超限 / 队列溢出）、
  `sse_bye`（服务端 10 分钟轮换）、`sse_revoked`（令牌被吊销，`result=fail`）、
  `sse_error`（连接异常，`result=fail`）、`sse_catchup_failed`（重连前追平失败）。

事件形状：

```jsonc
{"seq":123,"kind":"schedule","sub":"kfcOwpte1qIqLkJaUI4Tnf?kind=todo","op":"upsert",
 "record_id":"...","database_id":"...","rev":2,"device_id":"...","updated_at":"...",
 "received_at":"...","deleted":false,
 "payload":{"date":"2026-12-14","title":"交材料","list":"生活","status":"待完成",
            "item_kind":"todo","done":false}}
{"seq":124,"kind":"shopping","op":"upsert","payload":
   {"name":"燕麦","quantity":"2","price":18.0,"bought":false,"note":""}}
```

口径对齐网页端 `mergePlan()` / `mergeShopping()`：日程 `种类=="记录"` 或 `状态=="已记录"` → `item_kind="note"`，
其余为 `todo` 且 `done=(状态=="已完成")`；待买 `是否已买=="已买"` → `bought=true`。
删除事件 `deleted=true` 且无 `payload`，消费方按 `record_id`  tombstone 处理。

## 4. 待办写回服务（`write_server.py`）—— 已下线，代码保留作回退参考

> **⚠️ 2026-12-21 起本服务已下线**：写回已内化到 IH 10098 写闸门（`info-hub/todo_write.py`
> 直接写 DS），10101 独立服务停机、unit/registry 删除。代码与测试保留仅作回退参考，**不再部署**。
> 当前链路：HB kiosk「已办」→ HB panel:10060 → IH:10098（鉴权 + 审计 + 内化写 DS）→ DailyStack，
> 无新端口。写 DS 核心逻辑已从本文件搬到 `info-hub/todo_write.py`（行为一致：pull 拿 rev →
> 幂等 → baseRev 写 → 409 交人工 → 写 B6 控制文件触发订阅器 pull）。
> 当前契约见 `docs/design/需求单/15-homebrief-待办写回闭环.md` §〇之二（v3）。
>
> 以下为 v2 历史描述（本服务作为 IH 后端执行器时的形态），保留作回退参考：

> 跨项目闭环：HB kiosk「已办」→ **IH 写闸门**（`POST /api/write/todo/done`，双重授权 + 审计）
> → 本服务 → DailyStack。
> **不塞进 schedule-view**（只读、不持 DS 凭据）；写回只走持有 DS 令牌的 bridge 侧。

- **端点**：`POST /api/todo/done`，Bearer `HIS_TODO_WRITE_TOKEN`，body `{"id": "<DS recordId>"}`
  → `200 {ok,id,rev,seq,outcome}`；`401` 令牌错 / `503` 令牌未配置（fail-closed）/ `400` id 非法 /
  `404` 不存在或不是待办 / `409` 版本抢先 / `502` 上游异常。
- **两个令牌分开**：`HIS_TODO_WRITE_TOKEN` = **IH↔本服务的内部令牌**（同值放 IH 的
  `/etc/his-info-hub.env`；**v2 起不给 HB**，HB 持 IH 签发的写令牌调 IH 闸门）；
  `HIS_DAILYSTACK_WRITE_TOKEN` = 新换发的 DS 写令牌（scope 含 DB_PLAN 的 `write` + `read`）。
  **现役 `HIS_DAILYSTACK_TOKEN` 是只读的，不能用来写**。
- **安全写回**：先 `/api/sync/pull`（`kind=todo`）扫出该 recordId 当前 rev，带 `baseRev` 调
  `/api/db/updateRecord`；抢先被改 → 409 入 DS `conflicts` 表，**不覆盖手机修改**。
  独立 `deviceId`（默认 `his-todo-writeback`），不冒充 `legacy-web`。已 `已完成` → 幂等 200，不写。
- **写完触发本地 pull**：只写 B6 控制文件 `run/pull-request.json`（新 nonce），
  常驻订阅器在既有 `_poll_lock` 串行路径落盘，**不另起进程写 events.jsonl**。
- **审计**：`run/write-audit.log`（时间 / 来源 / id / 结果，失败也记，禁 `/tmp`）。
- **配置**：与订阅器**共用同一份 `config.json`**（同 `run/` 目录，控制文件才互通）；
  写回键见 `config.example.json`（`write_bind`/`write_port` 默认 `127.0.0.1:10101`、
  `write_token_env`/`ds_token_env`/`write_device_id`/`write_audit_log`）。令牌不进配置。
- **运行**：`python3 write_server.py --config /path/to/config.json --check-config` 校验；
  常驻用 `systemd/his-todo-write.service`（HA 双机 disabled，随 VIP 启停，部署件在 `deploy/vip100/`）。
- **单测**：`tests/test_write_server.py`（假 client，不联网、不碰令牌）；跑法见 §5。

## 5. 开发纪律

- **不改 DailyStack**：它是唯一数据源，订阅语义完全靠它的 `seq` 游标；要加字段先在契约页改。
- **零依赖**：标准库 + `python3`；不建 venv、不 `pip install`。
- **配置分离**：地址/库 ID/路径在 `config.json`（部署目录，不入库）；`*.json` 默认被忽略，样例靠 `.gitignore` 白名单入库。
- **凭据受管**：只在 `HIS_DAILYSTACK_TOKEN` 环境变量；不进配置、不进事件、不进审计、不入库。
- **先落盘再推游标**：任何异常都不提交位点；重跑同一轮只会跳过已处理的 `seq`，重复推同 id 不产生新事件。
- **SSE 帧不当真相源**：帧只用来标记「这个库脏了」，落盘内容一律来自 pull。
  骨架帧（无 `data`）直接落盘会写出空 payload —— 这是 DS 异常路径的真实行为，别改。
- **每订阅一条 SSE 连接 + 各自位点**：不共用 `since`（DS 指南示例用 `max`，那是多库共用一条连接的前提；
  我们一订阅一条，各用各的位点，不存在这个推理）。
- **只取待办**：DB_PLAN 订阅一律带 `kind=todo`，**任何情况下都不发不带 `kind` 的请求**
  —— 那会把记录类（PLAN_NOTE）拉回 HIS。位点停滞宁可写审计停在原地，也不取记录换水位。
- **kind 过滤双保险**：请求带 `kind=todo`（服务端过滤）+ 客户端 `kind_matches()` 再过滤一次
  （DS 1.9.6 之前会丢弃显式 `kind`，客户端这层保证服务端退化也不落记录类）。
- **位点靠扫描边界**：DS 1.9.7 起 `nextSeq` = 扫到的最后一条变更的 seq，与 kind 过滤无关。
  **这是「只取待办」不卡死的前提** —— 部署前确认上游版本 ≥ 1.9.7。
- **pull 兜底不能省**：SSE 总线是 DS 进程内的，HA 切备推不过来；`fallback_poll_s` 默认 60s。
- **写审计**：`poll` 成功/失败都记到持久路径；`--dry-run` / `--status` 不写。SSE 生命周期事件也记。
- **新增归一化逻辑必须配离线用例**：`tests/` 用假 client，不联网、不碰真实 token。
  跑法：`cd main/xiaozhi-server && .venv/bin/python -m pytest ../../dailystack-bridge/tests -q`。
  离线用例分四层：`test_subscriber.py`（归一化与位点）、`test_sse.py`（帧解析与 worker 状态机）、
  `test_e2e_sse.py`（起 DS **隔离实例**跑真实推送；找不到 DailyStack 源码时自动 skip）、
  `test_write_server.py`（写回鉴权/幂等/409/pull 触发，假 client）。
