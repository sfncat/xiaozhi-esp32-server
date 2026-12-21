# 需求单 · HomeBrief 待办「已办」写回闭环（HIS → DailyStack）

> 收件方：HomeBrief owner（`workspace/HomeBrief`，panel 侧**已按本契约实现**）
> 提出：HomeInfoServer　日期：2026-12-20　优先级：**P1**
> 编号：15（接 14 号单；先 grep 过 `docs/design/需求单/`，无重号）
> 性质：本单给**接口契约 + HIS 侧实现 + 部署前置**。当前契约见 §〇之二（v3：写回内化到 IH 写闸门，
> 10101 已下线）；v1/v2 正文保留作历史与透传形态参考。IH 侧实现已落地并通过离线单测（IH 全套
> **189 passed** / bridge **60 passed**）。
> **本服务由 HomeBrief panel 消费**；panel 侧的「已办」按钮与代理调用已按本契约实现，本单不再要求 HB 改代码。

---

## 〇之二、修订 v3（2026-12-21）：写回内化到 IH 写闸门，10101 下线（用户拍板「HB 就是客户端，通知 IH 即可，不该自己起服务写」）

v2 把写控制收进 IH 是对的，但**仍留了一个独立执行器服务（10101 `write_server.py`）**，IH 只做
HTTP 透传——这是设计错误：HB 对 HIS 就是个客户端，鉴权（scope=write 令牌 ∧ 消费方 allow_write）、
路由白名单、审计**本就全在 IH 写闸门里**，写 DS 没有理由再绕一个独立端口 + unit + HA 登记。
v3 把写 DS 核心内化进 IH 进程，**10101 下线、无新端口**，链路收敛为：

```
kiosk → HB panel:10060  POST /panel/todo/done
      → IH:10098         POST /api/write/todo/done（闸门鉴权 + 内化执行器写 DS）
      → DailyStack:10052 /api/db/updateRecord
```

**对 HB 零改动**：HB 仍只调 10098 的 `/api/write/todo/done`（v2 已就位），body/响应/鉴权全部不变。
本节与 v1/v2 冲突处以本节为准（v1/v2 正文保留作历史与透传形态参考）：

1. **IH 进程内直接写 DS**：新 `info-hub/todo_write.py`（从 10101 的 WriteService 搬来、逻辑不变：
   pull 拿当前 rev → 幂等 → 带 baseRev 写 → 409 交人工 → 写 B6 控制文件触发订阅器 pull）。
   `write.routes.todo/done` 改内化形态：`executor=todo_done` + `ds_base_url` + `ds_token_env` +
   `control_file` + `database_id` + `device_id`。无 `executor` 则仍走旧 HTTP 透传（兼容其它路由）。
2. **DS 写令牌换位置**：`HIS_DAILYSTACK_WRITE_TOKEN` 从 `/etc/his-todo-write.env` 移到
   `/etc/his-info-hub.env`（IH 进程 env）；每次请求现读 env，换发即时生效。
3. **`HIS_TODO_WRITE_TOKEN` 作废**：它是 v1/v2 里 IH→10101 的内部令牌，内化后无透传对象，
   IH env 与 HB env 均可删（HB 侧本来就没配这个，只配了 IH 签发的 `iht_…` 写令牌）。
4. **10101 全部下线**：两机 `systemctl stop/disable his-todo-write.service`、删 unit、
   registry 删 `10101|tcp|his-todo-write|...` 行（v2 §五.3 的登记**作废**）。
5. **审计合一**：只剩 IH `run/write-audit.log`（actor/route/status/outcome）。执行器那份
   `instances/his-dailystack/run/write-audit.log` 随 10101 停用不再写。
6. **测试**：`info-hub/tests/test_todo_write.py` 11 例（内化执行器：fail-closed/幂等/404/409/
   baseRev/pull 触发）+ `test_write_gate.py` 扩到含内化配置校验；IH 全套 189 passed、bridge 60 passed。
   IH 版本 `HUB_VERSION=1.6.0`。

---

## 〇、修订 v2（2026-12-20 同日）：写控制收进 IH（用户拍板「读写控制都在信息中心」）

v1 把 HB 入站令牌散在 bridge 侧 env（`HIS_TODO_WRITE_TOKEN` 手工共享给 HB）。同日拍板**写控制收进
InfoHub**，与读（消费方白名单）、送（fact 契约）、推送（notice 闸门）同一套纪律。本节为**当前契约**，
与 v1 正文冲突处以本节为准（v1 正文保留作执行器侧真值）：

1. **HB 调 IH，不直连执行器**：`POST https://ih.669915.xyz/api/write/todo/done`（同机内网亦可
   `http://127.0.0.1:10098/api/write/todo/done`），body 与响应**完全不变**（§二 的 body/状态码/语义
   原样透传）。HB 侧改动 = 两个 env 值 + panel 代理**一行路径**（`panel/app/main.py` 的
   `/api/todo/done` → `/api/write/todo/done`，因 panel 把路径硬编码在基址后拼接；见 §五.5）。
2. **鉴权 = IH 写令牌**：IH 管理接口签发（`POST :10099/api/admin/tokens`，`subject_type=consumer`、
   `subject_id=hb`、`scope=write`，库存哈希、明文只出现一次）。**双重授权**：令牌 scope=write ∧
   消费方配置 `allow_write` 含 `todo/done`；缺一即 401/403。IH 侧新增错误码：
   401 `UNAUTHORIZED`（无/无效令牌）、403 `FORBIDDEN`（令牌无写权）、403 `ROUTE_NOT_ALLOWED`
   （消费方未开放该路由）、503 `WRITE_DISABLED` / `WRITE_BACKEND_UNCONFIGURED`（闸门/执行器未配好，
   fail-closed）、502 `WRITE_BACKEND_UNREACHABLE`（执行器不可达）。
3. **`HIS_TODO_WRITE_TOKEN` 降级为 IH↔执行器内部令牌**：只出现在执行器 env 与 IH env
   （`/etc/his-info-hub.env`），**不再给 HB**；IH 透传时用它调执行器。
4. **审计两份**：IH `run/write-audit.log`（消费方/路由/后端状态码）+ 执行器
   `instances/his-dailystack/run/write-audit.log`（id 级明细），各记各的门。
5. **撤销即时生效**：IH 吊销写令牌（管理接口 DELETE）→ HB 立即 401，无需改两机 env；
   执行器仍只认内部令牌，不经手消费者鉴权。
6. 执行器（write_server.py）代码与 §三 安全写回设计**不变**；它从「HB 直连服务」变为「IH 后端执行器」。
   测试：IH 侧 `info-hub/tests/test_write_gate.py` 23 例 + 执行器 20 例。

---

## 一、为什么有这单

日程/待办的唯一数据源是 DailyStack（`docs/design/dailystack-日程待办接入.md` §1）。HIS 此前**只读不写**：
读链是 `DS → dailystack-bridge（SSE 主通道 + pull 兜底）→ schedule-view → HB`。
HB kiosk 现在要加「已办」按钮，需要一条**受控的写回闭环**。

两条硬规矩决定了写回不能乱塞：

1. **不塞进 schedule-view**：它是只读视图、不持 DS 凭据（bridge README §5 纪律 1/2）。
   写回必须走**持有 DS 令牌的 `dailystack-bridge` 侧**——本服务 `write_server.py` 就在这里。
2. **不盲写 DailyStack**：`records` 表带同步层（`rev`/`device_id`/`natural_key`/`content_hash`
   + `changes`/`tombstones`/`conflicts`）。`api_update` 不带 `baseRev` 就是网页端式盲覆盖，
   会盖掉手机上刚打的勾；带 `baseRev` 且版本抢先则 409 入 `conflicts` 表等人工裁决。
   本服务**只带正确 `baseRev` 写**，抢先就 409 交人工，绝不覆盖手机修改。

---

## 二、接口契约（panel 侧已按此实现）

### 端点

```
POST http://<HIS 写回基址>/api/todo/done
Authorization: Bearer <HIS_TODO_WRITE_TOKEN>
Content-Type: application/json

{"id": "<HIS schedule 视图返回的 record_id，即 DS recordId>"}

→ 200 {"ok": true, "id": "...", "rev": <新rev>, "seq": <新seq>, "outcome": "written"|"already_done"}
→ 401 {"error": "unauthorized"}                   未带令牌 / 令牌错
→ 503 {"error": "write token not configured"}     令牌未配置（fail-closed，不静默放行）
→ 404 {"error": "record not found or not a todo"} 该 recordId 不存在 / 不是待办 / 已删除
→ 409 {"error": "conflict", "id": "...", "serverRev": <服务端当前rev>}  版本抢先被改
→ 400 {"error": "invalid id"}                     id 非法
→ 502 {"error": "upstream ..."}                   DS 网络/上游异常（本实现补充，不覆盖手机）
```

- 写回基址（部署后）：`http://127.0.0.1:10101`（只绑回环，panel 同机代理；端口见 §五）。
- `id` 即 `/api/schedule` 视图里每条待办的 `record_id`，**原样透传**，不要另造 key。
- 响应体里 `rev`/`seq` 是 DS `updateRecord` 的返回值（幂等命中时是该条记录当前值）。

### 安全约束（实现已满足）

| 约束 | 实现 |
|---|---|
| id 白名单 | 只接受 `^[0-9a-fA-F]{32}$`（DS `uuid4().hex`），长度上限 32，防注入 |
| 鉴权 | 固定时间比较（`hmac.compare_digest`）；令牌只从 `HIS_TODO_WRITE_TOKEN` 读 |
| 令牌未配置 | 503 fail-closed，优先于一切；不降级到空令牌 |
| 幂等 | 已是 `状态=已完成` → 直接 200 `outcome=already_done`，**不写、不产生第二条变更** |
| 并发同 id | 进程内按 id 串行锁，第二个请求看到已完成走幂等 200 |
| 审计必写 | `run/write-audit.log`：时间 + 来源 + id + 结果（成功/失败/冲突/401/503/400 全记），禁 `/tmp` |
| 令牌不外泄 | 不进配置、不进事件、不进审计、不进日志 |

### 写完必须触发本地 pull

写 DS 成功后，服务只写 B6 控制文件 `run/pull-request.json`（`{"ts", "nonce"}`）——
常驻订阅器在**既有 `_poll_lock` 串行路径**里落盘，**不另起第二个写 events.jsonl 的进程**。
约 1s 内（订阅器 `batch_delay_s`）事件流前进、schedule-view `latest_seq` 对齐、`done=true`。
**冲突（409）不触发 pull**（DS 没产生新 change）。

---

## 三、安全写回设计（关键实现依据）

`write_server.py` 的写回路径：

1. **取当前 rev（不盲写）**：`POST /api/sync/pull {databaseId: DB_PLAN, kind:"todo", since:0…}` 分页扫变更流。
   DS 在 `api_sync_pull` 里把每条 change 的 `rev` 刷成 `records` 表当前值（`server.py:1837-1838`），
   按 seq 顺序最后一条命中即当前事实。超出 `max_pull_pages`（默认 100）**fail-closed 拒绝写**。
   - 没有命中 / 已删除 → 404。
   - `种类=记录` 或 `状态=已记录`（照网页端 `mergePlan()`）→ 404（不是待办）。
2. **幂等**：`状态=已完成` → 200 `already_done`，不调用 `updateRecord`。
3. **带 baseRev 写**：`POST /api/db/updateRecord {databaseId, recordId, properties:{"状态":"已完成"},
   deviceId:"his-todo-writeback", baseRev:<当前rev>}`。
   - `api_update`（`server.py:1471`）在 `base_rev != row["rev"]` 时返回 **409** 并写 `conflicts` 表，不覆盖；
   - 用独立 `deviceId`，**不冒充**网页端 `legacy-web` 或手机设备；App 再推旧版本会正常判冲突。
4. **触发 pull + 审计**：见 §二。

---

## 四、HIS 侧改动清单（本次提交）

| 文件 | 作用 |
|---|---|
| `dailystack-bridge/write_server.py` | 写回服务（标准库、零新增依赖），含鉴权/白名单/幂等/审计/pull 触发 |
| `dailystack-bridge/tests/test_write_server.py` | 离线单测（假 client，不联网、不碰真实令牌）20 例 |
| `dailystack-bridge/config.example.json` | 增写回配置项（**不含令牌**） |
| `dailystack-bridge/systemd/his-todo-write.service` | 仓库 unit 样例 |
| `deploy/vip100/systemd/his-todo-write.service` | 部署 unit 样例（HA 双机 disabled） |
| `dailystack-bridge/README.md` | 增写回服务段 |
| `deploy/vip100/README.md` | 端口表 + 部署前置 |
| 本文件 | 对接契约 |

---

## 五、部署前置（需用户介入）

### 1. DS 写令牌（必须换发，不要动现役只读令牌）

现役订阅令牌 `HIS_DAILYSTACK_TOKEN` 的 scope 是 `{"read":[…4 库…],"write":[]}`（bridge README §2.2），
**无写权限**。需换发一枚**独立写令牌**（需要 DailyStack 入口密码，明文只下发一次）：

```bash
curl -s -X POST http://192.168.5.100:10052/api/auth/token/legacy \
  -H 'Content-Type: application/json' \
  -d '{"password":"<入口密码>","deviceName":"homeinfoserver-todo-write"}'
# scope 建议（最小权限，只写 DB_PLAN，pull 也要读）：
# {"read":["kfcOwpte1qIqLkJaUI4Tnf"],"write":["kfcOwpte1qIqLkJaUI4Tnf"],
#  "kindLimits":{"kfcOwpte1qIqLkJaUI4Tnf":{"read":["todo"]}}}
```

- 写令牌只放 `/etc/his-todo-write.env`（600 root:root），env 名 `HIS_DAILYSTACK_WRITE_TOKEN`。
- **不要**改 `/etc/his-dailystack.env`（订阅器只读令牌），两者互不干扰。

### 2. 两个令牌的环境变量名（分开命名）

> **v2 修订**：`HIS_TODO_WRITE_TOKEN` 不再给 HB，改为 **IH↔执行器内部令牌**（IH env 与执行器 env
> 同值；HB 改持 IH 签发的写令牌，见 §〇.2 与 §五.5）。

| env 名 | 用途 | 放置位置 | 谁需要 |
|---|---|---|---|
| `HIS_TODO_WRITE_TOKEN` | **IH→执行器内部鉴权**（IH 透传时携带；v2 起不对 HB） | `/etc/his-todo-write.env` + `/etc/his-info-hub.env` | 仅 HIS 内部两处，同值 |
| `HIS_DAILYSTACK_WRITE_TOKEN` | **出站**写 DailyStack 的设备令牌 | `/etc/his-todo-write.env` | 仅 HIS，不给任何消费方 |
| `HIS_DAILYSTACK_TOKEN` | 订阅器只读令牌（现状） | `/etc/his-dailystack.env` | 不变 |
| IH 写令牌（`iht_…`） | **HB→IH 写闸门鉴权** | IH 本地库（哈希） | 经管理接口签发给 HB |

入站令牌用 `openssl rand -hex 24` 之类随机生成即可（库存 SHA256 的场景不适用，本服务只看是否等于配置值）。

### 3. 端口登记（必须）

- 端口选 **10101**（grep 过仓库：10090–10098 已登记，10099 曾被 HB 本地测试占用，10101 未出现）。
- 绑定 `127.0.0.1`，只给同机 panel 代理用。
- 两机 `/etc/ha-ports.registry`（`/home/kali/runspace/haServer/etc/ha-ports.registry`）同构追加：
  `10101|tcp|his-todo-write|127.0.0.1|home-a`（改前备份 `.bak-20261220-preTodoWrite`）。

### 4. HA 同步（mode=ha）

- 两机放 `deploy/vip100/systemd/his-todo-write.service`，`daemon-reload`，
  **`is-enabled` 必须 disabled**（与 HIS 全链纪律一致），启停由 HA 按 registry 调度；
  unit 内 `PartOf=his-dailystack-subscriber.service` 让订阅器重启时连带重启。
- **不需要新 filesync 清单**：代码 `dailystack-bridge/` 与配置 `instances/his-dailystack/`
  已被 `sync/his-dailystack.env` 覆盖；只需两机各放一份 unit 与受管 env 文件（env 不随同步通道）。
- 生产 `instances/his-dailystack/config.json` **追加**写回键（照 `config.example.json`），
  不手改令牌；建议用脚本幂等追加，不覆盖既有订阅配置。

### 5. HomeBrief 侧（panel 已按契约实现，这里只列 env 对齐名）

> **v2 修订**：HB 改调 IH 写闸门，body/响应不变。panel 把路径硬编码在基址后
> （`TODO_DONE_URL.rstrip("/") + "/api/todo/done"`），所以除两个 env 值外还要改**一行路径**；
> HIS 侧不代改 HB 仓（对接纪律），此单即改码依据。

| HB env 名（建议/需对齐） | 值 |
|---|---|
| `HB_HIS_TODO_DONE_URL` | IH 基址（生产 `http://127.0.0.1:10098`，同机；或 `https://ih.669915.xyz`） |
| `HB_HIS_TODO_WRITE_TOKEN` | **IH 签发的 hb 写令牌**（`iht_…`，管理接口签发，非内部令牌） |
| panel 路径（main.py 一行） | `/api/todo/done` → `/api/write/todo/done` |

---

## 六、部署步骤

1. 换发 DS 写令牌 + 生成内部令牌 → 两机 `/etc/his-todo-write.env`（600 root:root），**同值进 `/etc/his-info-hub.env`**（v2：该值不再给 HB）。
2. 两机放 unit 文件 → `systemctl daemon-reload` → 保持 disabled。
3. 两机 registry 加 10101 行（备份后改）→ HA promote 拉起 `his-todo-write.service`。
4. 生产 config.json 追加写回键 → 重启订阅器与写回服务（让控制文件路径一致）；
   **IH 生产配置追加 `write` 节 + `hb.allow_write`（v2）→ 重启 `his-info-hub`**。
5. 冒烟验证（v2：从 IH 闸门走，令牌 = IH 签发的 hb 写令牌）：

```bash
IH=http://127.0.0.1:10098
WTK=<IH 管理接口签发的 hb 写令牌>
RID=<从 /api/schedule 拿一条待办 record_id>
curl -s -o /dev/null -w "%{http_code}\n" -X POST $IH/api/write/todo/done -H 'Content-Type: application/json' -d "{\"id\":\"$RID\"}"                                     # 401（无令牌）
curl -s -o /dev/null -w "%{http_code}\n" -X POST $IH/api/write/todo/done -H "Authorization: Bearer $HIS_INFO_HB_TOKEN" -H 'Content-Type: application/json' -d "{\"id\":\"$RID\"}"  # 403（读令牌无写权）
curl -s -X POST $IH/api/write/todo/done -H "Authorization: Bearer $WTK" -H 'Content-Type: application/json' -d "{\"id\":\"$RID\"}"                                     # 200
curl -s -X POST $IH/api/write/todo/done -H "Authorization: Bearer $WTK" -H 'Content-Type: application/json' -d "{\"id\":\"$RID\"}"                                     # 200 already_done（幂等）
```

6. 看两份审计：IH `run/write-audit.log`（闸门侧）+ 执行器 `instances/his-dailystack/run/write-audit.log`（id 级）；约 1s 内 `/api/schedule` 该条 `done=true`、`latest_seq` 前进。

> **409 不建议在真实库上造**（会写 `conflicts` 表）；离线用例已覆盖。

---

## 七、回滚步骤

1. 两机 `systemctl stop his-todo-write.service`（registry 删 10101 行前先停，避免 fencing 拉起）。
2. registry 删 10101 行（保留 `.bak-20261220-preTodoWrite`），HA 同步状态重算。
3. HB panel 关掉「已办」按钮/写调用（保留读链，不受影响）。
4. 如需撤权：`POST /api/auth/devices/revoke {deviceId}` 吊销写令牌（**不影响**订阅器只读令牌）。
5. 已写入的 `已完成` 状态**不自动回退**；确需撤销由 DS 网页端手动改回，另开设计。
6. unit 文件与受管 env 文件保留可回退（disabled），审计日志保留。

---

## 八、离线测试（真实结果）

```bash
cd /home/kali/workspace/homeinfoserver/main/xiaozhi-server
.venv/bin/python -m pytest ../../dailystack-bridge/tests -q
# 60 passed in 3.74s（含本次新增 20 例；无网络、无真实令牌）
```

覆盖：鉴权三态（503/401/200）、幂等、id 非法（9 组参数化）、404（缺失/记录/删除）、409、审计写入、
成功触发 pull（控制文件 nonce）、上游异常 fail-closed、HTTP 端点契约。
