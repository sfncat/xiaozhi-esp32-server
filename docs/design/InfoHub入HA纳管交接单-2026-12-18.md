# InfoHub 纳入双机 HA（mode=ha）交接单

> 性质：**对外交接单**，可整份剪给 HA 运维侧执行。发布日 2026-12-18，提交基线 `07f97cd6`（通知全量接管为 `bab9e86d`）。
> 发起方：HIS 业务侧（HomeInfoServer 仓）。接收方：HA 运维侧（`network_tools_for_home` 双机体系维护方）。
> 本文只列**需要 HA 侧动手的事**；业务侧自理部分见 §6，避免两处漏做或重复做。

---

## 0. 一句话结论

InfoHub 已从旁路试点转为正式生产组件（查询侧 + 通知闸门侧），但**部署形态仍是单机 230、unit 单独 enabled、212 无副本**，需按双机体系统一纳管。要做的核心动作只有一件：**registry 加一行 `mode=ha`**；其余是配套的备机种子、同步清单和 unit 纪律修正。**不需要新增端口，不需要给 4 个推送 timer 加 registry 行。**

---

## 1. 现状真值（业务侧已实测，HA 侧可自行复核）

| 项 | 现状 | 复核命令（230） |
|---|---|---|
| 服务 | `his-info-hub.service` **active / enabled**，绑 `127.0.0.1:10098` | `systemctl show his-info-hub.service -p ActiveState -p UnitFileState` |
| 探活 | `GET /health` 公开 2xx，返回 `version=0.1.0-pilot`、`mode=pilot-readonly`（转正字串由业务侧改，见 §6） | `curl -s http://127.0.0.1:10098/health` |
| 端口台账 | 已登记 `10098\|tcp\|his-info-hub\|127.0.0.1\|home-a`，备注仍是「旁路试点…非生产真值/不推送」 | `grep 10098 /home/kali/runspace/haServer/etc/ha-ports.registry` |
| registry | **无 `his-info-hub` 行**；HIS 其余四件（10090–10093）已 `mode=ha` | `grep '|ha|' .../ha-business.registry` |
| 代码/配置 | 230 `/home/kali/runspace/homeinfoserver/{info-hub,instances/info-hub/}`；DB 配置键 `db_path="run/info.db"`（**相对 config 所在目录** `instances/info-hub/`），即实际库在 `instances/info-hub/run/info.db` | `grep db_path instances/info-hub/config.json` |
| 凭据 | `/etc/his-info-hub.env`（600 root），含消费方令牌、`HIS_AM_TOKEN`/`HIS_VIEW_TOKEN`、`FEISHU_APP_ID`/`FEISHU_APP_SECRET`、`HIS_INFO_DELIVERY_TOKEN` | `sudo ls -l /etc/his-info-hub.env` |
| 212 备机 | **缺** `/etc/systemd/system/his-info-hub.service`、`/etc/his-info-hub.env`、`instances/info-hub/`、HB 的 `40-info-hub.conf`、voice 的 `40-info-hub-token.conf` | 见 §3.4 |
| 4 个推送 timer | 212 上四个 `.timer` 均在且 `UnitFileState=static`、`PartOf=his-feishu-gateway.service`；网关 drop-in `30-his-timers.conf` 两机都有 | `systemctl show his-*-notify.timer -p UnitFileState -p PartOf` |
| 消费方 | HB `/panel/feed`、语音 `query_info`、his-console 两卡、四路推送闸门均读同一 10098 实例；全在 vip100 同机 | — |

---

## 2. 边界：明确**不需要** HA 处理的事

这几项容易被当成漏纳管，先写清楚，避免多做：

1. **不新增端口 / 不绑 VIP / 不分域名**。10098 已登记、只绑 `127.0.0.1`；所有消费方（HB、voice、gateway、console）都在同一节点且同样随 VIP 漂移，VIP 落到哪台，`127.0.0.1:10098` 都可达。这是 `his-feishu-gateway:10093`、`his-schedule-view:10091`、`his-airmonitor-view:10092` 的既有先例。探活脚本本来就打 `http://127.0.0.1:$port$health_path`，填 `10098|/health` 即可被状态页识别。
2. **4 个推送 timer 不加 registry 行、不建同步清单、不改端口**。它们是 `systemd timer`，不监听端口；生命周期挂网关（各 unit `PartOf=网关` + 网关 drop-in `Wants=` 四 timer），`static`、双机不独立启停。与 `his-dailystack-subscriber.service`「无端口不进 registry」同一先例。
3. **timer 触发的代码/配置随网关 filesync 走**，已由 `sync/his-feishu-gateway.env` 覆盖（`feishu/`、`motianlun/`、`instances/feishu-gateway/`），不必为 timer 另建清单。
4. **unit / drop-in 文件不走 filesync**。`ha-filesync.sh` 只 rsync `SYNC_SRC` 子树，不含 `/etc/systemd/system`。所以只要改 unit 或 drop-in，就必须在两机各装一次 + `daemon-reload`（见 §3.3 / §3.5）。

---

## 3. HA 侧操作清单（按顺序执行）

> 总纪律：registry **必须走 ha_web 保存链**（`GET /api/registry` 取 sha → `POST /api/registry-save`，sha 用刚取的，错则 409），不手工改文件；凭据不回显、不入库；生产动作留审计。

### 3.1 registry 加行（保存链）

追加到 `ha-business.registry`（13 字段，无域名、upstream 空、tls off、wan off）：

```text
his-info-hub|his-info-hub.service|10098|/health|/home/kali/runspace/homeinfoserver/instances/info-hub/run/info.db|/home/kali/runspace/homeinfoserver/info-hub|||ha|off|HIS 信息中心（统一查询/通知闸门；仅绑 127.0.0.1，同机消费；2026-12-18 转正纳管）|HIS信息中心|off
```

- `db_path` 填**绝对路径**（与 `dailystack-ha` 行同口径）；注意 config 内 `db_path="run/info.db"` 是相对路径，两者不是一回事，不要互相替换。
- 保存链应全绿（本地写入 / nginx -t / nginx reload / dnsmasq-ha / 对端同步 / route50 DNS / 控面 extra_records）。本行**无域名**，DNS 段不应有新记录；有红步按返回 errors 处理。

### 3.2 端口台账改备注

`ha-ports.registry` 第 39 行**只改尾部说明**，bind/machine 不动：

```text
10098|tcp|his-info-hub|127.0.0.1|home-a|HIS 信息中心（统一查询/通知投递闸门；仅绑 127.0.0.1，同机消费；2026-12-18 转正）
```

### 3.3 修正 unit 纪律 + 装 unit

- 230：`systemctl disable his-info-hub.service`（当前 `enabled` 是试点遗留；不 disables 的话 VIP 漂走后 230 仍会跑，双写风险）。
- 212：安装与 230 **同一份** `/etc/systemd/system/his-info-hub.service`（业务侧部署件在 `deploy/vip100/systemd/his-info-hub.service`），保持 disabled。
- 两机 `systemctl daemon-reload`。
- 判据：两机 `systemctl show his-info-hub.service -p UnitFileState` 均为 `disabled`；四个 timer 仍为 `static`。

### 3.4 212 备机种子（当前全缺，逐项补）

| 对象 | 要求 |
|---|---|
| `/etc/his-info-hub.env` | 600 root，**与 230 逐字段同值**（令牌跨机必须一致，否则 VIP 漂移后 HB/语音/console/闸门全断）。变量名：`HIS_INFO_HB_TOKEN`、`HIS_INFO_VOICE_TOKEN`、`HIS_INFO_CONSOLE_TOKEN`、`HIS_INFO_DELIVERY_TOKEN`、`HIS_AM_TOKEN`、`HIS_VIEW_TOKEN`、`FEISHU_APP_ID`、`FEISHU_APP_SECRET`。值从受管渠道取，不在本文出现 |
| `instances/info-hub/config.json` | 与 230 同版（可用同步清单 filesync 带过去，见 §3.5；也可种子时先放一份） |
| `/etc/systemd/system/homebrief-panel.service.d/40-info-hub.conf` | 600 root，含 `HB_INFO_HUB_URL=http://127.0.0.1:10098` + `HB_INFO_HUB_TOKEN`（与上面 HB 令牌同值） |
| `/etc/systemd/system/voiceserver.service.d/40-info-hub-token.conf` | 600 root，含 `HIS_INFO_VOICE_TOKEN`（与上面语音令牌同值） |
| `daemon-reload` | 装完 drop-in 后执行 |

> `/etc/his-console.env` 212 已存在，但需确认 `HIS_INFO_CONSOLE_TOKEN` 已写入且与 230 同值；`secrets/feishu.env` 212 已有，内含投递令牌，需确认 `HIS_INFO_DELIVERY_TOKEN` 与 `/etc/his-info-hub.env` 同值（独立脚本进程从该文件取令牌）。

### 3.5 装同步清单（两机）

写入 `$HA_BASE/etc/sync/his-info-hub.env`（清单由 filesync 成功后心跳复制到对机，首次建议两机都放）：

```sh
# InfoHub 同步清单 —— ha-filesync.sh / ha-datasync.sh 读取
# code/config  info-hub/、instances/info-hub/config.json        → filesync
# data         instances/info-hub/run/info.db（含投递账本/源水位）→ datasync（SYNC_DB，sqlite3 .backup）
# state        审计日志可重建，不过机；同步新鲜度由通道 state 自身维护
# 凭据         /etc/his-info-hub.env 在受管目录，双机运维双写，不随通道
BIZ=his-info-hub
SYNC_SRC=/home/kali/runspace/homeinfoserver
SYNC_SVC=his-info-hub.service
SYNC_INCLUDES="info-hub/ instances/info-hub/"
SYNC_EXCLUDES="/instances/* /instances/info-hub/run/ /main/ /his-console/ /airmonitor-view/ /schedule-view/ /dailystack-bridge/ /secrets/ /logs/ /audit/"
SYNC_DB=instances/info-hub/run/info.db
SYNC_PERIOD=300
STRICT=off
```

**注意**：

- **不要设 `SYNC_NO_DATA=on`**。InfoHub 有库，DB 必须走 `SYNC_DB`；脚本通用排除已覆盖 `*.db` / `*.db-wal` / `*.db-shm` / `*.bak*` / `*.log`，清单不必重复写。
- `SYNC_DB` 相对 `SYNC_SRC`；库内有 `delivery_intents`（投递去重账本）、item/event 与源水位，**必须与 DB 处在同一恢复点**，不得单独 rsync 活库/WAL（设计文档 §3.6 硬约束）。
- `STRICT=off` 与其余 HIS 业务一致（告警不阻断）；若后续要阻断，需用户拍板。

### 3.6 可选加固：网关 drop-in 加依赖（由 HA 判断是否需要）

registry 行已让 promote 显式 `start his-info-hub.service`（promote 遍历所有 `mode=ha` 行启服务），**启停本身不依赖这一步**。但 promote 对各服务是分开 `systemctl start` 的，Type=simple 立即返回，存在「网关先就绪、InfoHub 还没起来」的短窗口；此时 timer 到点触发推送会走闸门失败（闸门 fail-closed，不回退本地、不落 outbox），需人工重放。

若认为需要消除该窗口，在网关 drop-in `30-his-timers.conf` 追加：

```ini
[Unit]
Wants=his-info-hub.service
After=his-info-hub.service
Wants=...（原有四个 timer，保留）
```

> 同一个 `[Unit]` 里两个 `Wants=` 会被 systemd 合并，但为可读性建议写成一行 `Wants=his-info-hub.service his-expo-notify.timer his-culture-push.timer his-game-updates.timer his-motianlun-notify.timer`。
> **改 drop-in 必须 230/212 双机手工装**（不在 filesync 范围），装完 `daemon-reload`。四个 timer 的 `PartOf`/`OnCalendar` 不动。

### 3.7 审计

所有生产动作（registry 保存、unit 改动、种子、清单安装）追加到业务侧审计 `/home/kali/runspace/homeinfoserver/audit/deploy-audit.log`（HA 侧自身审计按双机体系惯例）；切换/故障注入另留记录。凭据不得出现在任何日志与 configuration 输出中。

---

## 4. 验收清单

| # | 判据 | 命令 / 观察点 |
|---|---|---|
| 1 | registry 双机同构 | 两机 `sha256sum .../ha-business.registry` 一致；保存链无红步 |
| 2 | 主备角色正确 | 状态页 `his-info-hub`：持 VIP 机 `MASTER·running`、备机 `BACKUP·standby`；探活打 `http://127.0.0.1:10098/health` 得 2xx |
| 3 | 同步通道健康 | `state/sync/his-info-hub.json` 与 `his-info-hub-db.json` 两机新鲜、页面徽章 `ok`；`lag_sec` 在 3×300s 内 |
| 4 | 同步数据正确 | 备机 `instances/info-hub/run/info.db` 可被 sqlite 打开；条目数/投递账本行数与主机一致（或 RPO 内） |
| 5 | 凭据跨机一致 | 漂移后 HB `/panel/feed`、语音 `query_info`、his-console 两卡、网关投递均可用，无 401/403 |
| 6 | 故障注入 | C6 对端 WAL 残留清理、C7 库截断检出、D2 坏 peer 均按预期报错不静默 |
| 7 | VIP 切换演练（E1/E2） | **需先取得用户批准再做**；切换后 10098 随 VIP 漂移，四路 timer 不双发、不漏发 |
| 8 | timer 未受影响 | 四 timer 仍 `active(waiting)` / `static`，`PartOf=网关` 不变 |

---

## 5. 回退

按「先停依赖再回退」：

```bash
# 1) registry 删 his-info-hub 行，走保存链（禁止直接改文件）
# 2) 两机取消 unit 纳管并停服务
ssh linux230 'sudo systemctl stop his-info-hub.service'
ssh linux212 'sudo systemctl stop his-info-hub.service 2>/dev/null || true'
# 3) 若加了网关 drop-in 依赖，还原 30-his-timers.conf 后 daemon-reload（两机）
# 4) 移除 his-info-hub 同步清单（两机），端口台账备注可保留
# 5) 230 上如要恢复试点态：systemctl enable his-info-hub.service
```

回退后业务侧恢复为「单机 230 + 试点部署」，HB/语音/console/闸门仍可工作（它们只认 `127.0.0.1:10098`），但无 HA 容灾。

---

## 6. 业务侧自理（**不需要 HA 处理**）

为避免两处重复做，以下由 HIS 业务侧负责：

- 代码内 `mode=pilot-readonly` → 正式值、`version=0.1.0-pilot` → 正式版本号；不改接口契约与端口。
- `deploy/vip100/systemd/his-info-hub.service`、`deploy/vip100/sync/` 模板、`deploy/vip100/README.md`、`info-hub/README.md`、`PROJECT_STATUS.md` 的同步更新。
- `info-hub/tests`、`his-console/tests`、根仓基线测试；全量推送不双发复核。
- 四路推送代码的 filesync（已随网关清单走，不在本文范围）。

---

## 7. 依据与证据锚点

- 双机体系规范：`network_tools_for_home/skill/ha-business-onboarding/SKILL.md`（registry 保存链、registry 字段格式、mode=ha 纪律）；`docs/ha-sync-spec.md` §4.3 同步门禁、§6 A–F 验收。
- 同步脚本真值：`ha-filesync.sh` 头部注释（只同步 `SYNC_SRC` 子树、code/config/state，DB 归 `ha-datasync.sh`）；`ha-promote.sh`（遍历 registry `mode=ha` 行 `systemctl start <svc>`、STRICT 门禁）。
- HIS 侧真值：`deploy/vip100/README.md` §10（双机纳管）与 §11（InfoHub 试点）；`docs/design/history/HIS信息中心统一接入与多消费方案-2026-12-17.md` §3.6（SQLite 恢复边界）；`PROJECT_STATUS.md`「已定边界」（四路推送全量接管、single/未纳管现状）。
- 本单所有「现状」字段均由 230/212 只读命令实测，执行前请按 §1 复核命令再确认一次。
