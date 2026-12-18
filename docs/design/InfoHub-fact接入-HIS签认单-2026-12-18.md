# InfoHub fact 接入 · HIS 签认单（2026-12-18）

> 性质：HIS 侧对 network《[InfoHub fact 事件接入建议稿 v0.2](../../../network_tools_for_home/docs/netmon-his-infohub-fact-ingest-proposal-2026-12-18.md)》的**签认与修订**，即任务分解（`netmon-his-fact-ingest-tasks-2026-12-18.md`）G0 门槛 **C01/C02/C03 的 HIS 立场**。两仓以「建议稿 v0.2 + 本文」为同一版契约，**冲突处以本文为准**。
> 域名 `ih.669915.xyz` 由用户 2026-12-18 拍板。
> **回签（2026-12-18）**：network 已签认本文 §2/§3 全部条款并当日对齐发送端实现（`net-watchdog/netwatch-fact.sh`，通道仍关闭零出站），丢失窗口定稿「ACK 后保留 ≥14 天 + 对账补发」、恢复事件独立 `_recovered` type 已拍板，首批 9 类映射表随回签单交付——见 network 仓 `docs/netmon-his-fact-network-signoff-2026-12-18.md`。**G0 关闭**。
> 本文只签契约，不含实现；H01/H02/O01 等 HIS 侧实施任务另排。

## 0. 一句话

fact 接入按建议稿 v0.2 骨架执行（独立路由 / 独立令牌 / 独立账本、不碰 notice 闸门、默认不通知、HA 真发前置、首批仅 route50 `netwatch`）；本文**更正三处过时前提**（§1）并**冻结信封契约**（§2）。

## 1. C01 入口：签认 + 更正

1. **域名：`ih.669915.xyz`**（用户拍板）。定位是 **InfoHub 统一对外入口域名**——今后所有与 InfoHub 的新对接（fact、查询、任何新能力）一律走它，不为单个用途另开域名。
2. 链路：`ih.669915.xyz` → VIP `192.168.5.100` → 双机 nginx（泛证书 `wildcard-669915`，双机指纹一致）→ `proxy_pass http://127.0.0.1:10098`。**不采用**固定 230 转发、LAN 明文 HTTP、InfoHub 直接开 LAN 监听（评审 F1 已驳回；用户 2026-12-18 再次确认走域名方案）。
3. vhost 登记走 **registry 保存链**（`ha-business.registry` 的 his-info-hub 行补域名 + `tls=on`、`wan=off`），双机同构；不手工改 nginx。`wan=off` = 仅 LAN/tailnet 可解析（route50 在 LAN，够用）。
4. **授权只认令牌**；不把 `wan=off` / 仅内网解析当访问控制（评审 C01 要求）。`/api/info/query`、`/api/info/deliver` 不因新增 vhost 增加暴露面（路由鉴权不变）。
5. **更正建议稿 §2.1**：InfoHub 已于 2026-12-18 转正并 `mode=ha` 纳管（registry `mode=ha`、两机 unit disabled、212 种子齐），**不存在「仅 230 运行」的常态**。对端 nginx 被直接打到时，其本机 InfoHub 因 fencing 停机 → 502/503，发送方按临时失败**同 id 退避补发**即可。InfoHub 自身 **E1/E2 切换演练未做**（转正收尾明确由 HA 统一管理）——归入 G3，真发前置，纳管与已验切换分开写。

> **实施备注（2026-12-18 18:3x 已上线）**：本节链路已落地——registry `his-info-hub` 行 `domain=ih.669915.xyz`、`tls=on`、`upstream=127.0.0.1`（vhost `proxy_pass http://127.0.0.1:10098`，两机同构）；前置改动＝ha-toolkit 生成器允许 ha 行显式 loopback upstream（network 仓 `610334e`，两机已部署），否则 ha 模式固定代理 VIP 而后端只绑 loopback 会 502。备机拒收语义实测吻合本条（212 → 502）。部署记录见 `deploy/vip100/README.md` §11.3。

## 2. C02 信封：修订冻结版

### 2.1 请求

```
POST https://ih.669915.xyz/api/info/fact
Authorization: Bearer <HIS_INFO_FACT_NETWATCH>    # 令牌↔source 绑定：该令牌只允许 source=netwatch
Content-Type: application/json
```

```json
{
  "v": 1,
  "id": "nw-20261218-030501-a1b2",
  "source": "netwatch",
  "type": "wan_redial_failed",
  "key": "netwatch:wan:redial",
  "occurred_at": "2026-12-18T03:05:01+08:00",
  "payload": {
    "level": "P0",
    "kind": "wan",
    "title": "WAN 重拨后仍不通",
    "detail": "判据与现场值，自由文本",
    "node": "route50",
    "action": "sync; reboot",
    "result": "ok",
    "recovered": false,
    "incident_id": "inc-20261218-0305",
    "href": "/#tab-netmon"
  }
}
```

与建议稿 v0.2 的差异（均为对齐《角色定位与消息统一规范》§3.1）：

| 差异 | v0.2 | 冻结版 | 原因 |
|---|---|---|---|
| `source` | 仅 `payload.source` | **顶层必填**（令牌绑定值）；`payload.source` 可留作数据字段，授权只看顶层 | 规范 §3.1 顶层注册来源；凭据绑定 source，不信任负载自报 |
| 发生时间 | `ts` = 源侧发生时间 | **`occurred_at`** = 源侧发生时间（ISO8601 带时区） | 规范 §3.1：`ts` 是入库时刻 |
| `ts` | — | **请求中不得出现**，由 HIS 赋值（入库时刻）；出现即 400 | 同上，两者分开 |
| `key` | 折叠键 | 保持折叠键语义（**HIS 签认偏离 §3.1「源侧主键」**：本类事件源侧主键 = `id` 本身；登记进规范 §6 第 2 步契约登记） | 折叠键语义对 netwatch 更自然，改语义比改 network 贵 |
| `seq` / `freshness` | 无 | 不适用本类事件，**不填** | 规范 §3.1：仅可回放变更日志才有 `seq` |

其余校验沿建议稿：必填 `v/id/source/type/occurred_at/payload.level`；`level` 仅 P0/P1；`title≤60`、`detail≤500`、`href` 白名单前缀；payload 入库前 HTML 转义；`action` 字段任何下游不得执行。

`id` 格式：`nw-<YYYYMMDD>-<HHMMSS>-<4hex>` **签认可用**（规范 §3.1 `<source>:<source_key>` 仅为建议格式）；全局唯一由 network 保证（首批单机 route50 生产）。

### 2.2 响应矩阵

| 响应 | 含义 | 发送方处置 |
|---|---|---|
| `200 {"status":"accepted"}` | 已持久化（commit 后才返回） | 记确认时间，完成 |
| `200 {"status":"duplicate"}` | 同 id 且不可变字段一致 | 视为已确认 |
| `400` | 永久拒绝（JSON 非法 / 字段越界 / `ts` 出现 / 顶层 source 与令牌绑定不符等） | **不重试**，隔离落审计，人工介入 |
| `401 / 403` | 令牌无效 / 跨来源 | 同上（配置类失败，不得当临时失败重试） |
| `409` | 同 id 但不可变字段不一致 | 停止该 id 重试，隔离告警 |
| `429 / 503` + `Retry-After` | 背压 | 按 `Retry-After` 退避补发 |
| 超时 / 连接失败 / 5xx 无 `Retry-After` | 临时失败 | 指数退避补发，**复用同一 id** |

### 2.3 幂等比较范围（评审 C02 要求，冻结）

同 id 判 `duplicate`/`conflict` 的比较对象 = **发送方不可变字段全量**：`v`、`source`、`type`、`key`、`occurred_at`、`payload` 的规范 JSON 序列化（键排序后逐字节比较）；**排除服务端赋值字段**（`ts`、入库序号等）。只比 `payload` 不够。

## 3. C03 事件矩阵与保留：签认 + 一处待 network 确认

1. 首批 9 类（建议稿 §4 矩阵）**签认**；逐项发点/等级/关闭条件以 `netmon-design-2026-12-17.md` §14.2 为准，network 出映射表作附件；变更走双仓评审。
2. **恢复/关闭事件**（HIS 提案，network 确认后冻结）：**独立 type = 原 type + `_recovered` 后缀**（如 `wan_redial_failed_recovered`），同 `incident_id`、独立事件 `id`、`recovered:true`、`key = netwatch:inc:<incident_id>`；**只入历史、不投递**；允许先于开启到达（乱序入库不报错）。C03 要求「明确类型」，独立后缀利于查询过滤。
3. **丢失窗口**：HIS 两种都接受（ACK 后保留对账补发 / 显式接受丢失窗口），**建议 network 选「ACK 后保留 ≥14 天 + 对账补发（含缺失识别与重放流程）」**；定稿后写入 `ha-sync-spec.md` §5 备注。
4. HIS 侧保留期 **≥90 天**；查询 `limit≤50`。

## 4. HIS 侧实施承诺（与本文同批排期，不阻塞签认）

1. `POST /api/info/fact` + `fact_events` 表**进同一个 `info.db`**——现有 `SYNC_DB`（`instances/info-hub/run/info.db`）的 datasync 恢复点直接覆盖，满足设计文档 §3.6「DB/水位/账本同一恢复点」；**commit 后才返回 200**；独立令牌 `HIS_INFO_FACT_NETWATCH`（600 env，不进配置库）。
2. 查询一期 `GET /api/info/facts` **仅 console/管理令牌**；`since` 是筛选不是游标；`truncated` 不称回放（评审 H02）；不展示「当前故障」。
3. 审计：accepted / duplicate / rejected / conflict 全落审计（持久路径，禁 `/tmp`，失败也记）；限流独立于 notice 闸门。
4. 测试（`info-hub/tests`）：合法/非法载荷、跨来源拒绝、同 id 同内容 `duplicate`、同 id 异内容 `conflict`、令牌轮换、乱序/迟到/重复关闭事件、429/503、限流；契约测试 + 故障注入（规范 §6 第 6 步）。
5. 文档同批（C6）：InfoHub 能力说明对外版（新增 fact 契约 + 修评审 HIS-1/2/3 三处措辞：`pending_frozen` 语义、部署口径、查询/投递两套契约）、《角色定位与消息统一规范》§4 C 行（形态改为 `ih.669915.xyz` 统一域名入口）、`info-hub/README.md`、`PROJECT_STATUS.md`。
6. **不做**：fact 触发通知/HB 卡片、「当前故障」展示、扩生产者（netwatch-guard / disk-guard / devmon / gw52 另行注册）。

## 5. G0 → G4

- **G0 关闭条件**：network 签认本文（尤其 §2 信封与 §3 第 2 条恢复 type）→ 两仓引用同一版契约与样例。S01/S02 已按可改口实现（信封集中在 `netwatch-fact.sh` 的 `append_event`/`flush`），对齐只需改这两处。
- G1 隔离联调 → G2 影子运行（**建议 ≥1 周**）→ G3 HA 放行（含 InfoHub 自身 E1/E2 切换演练）→ G4 单生产者灰度。**G2 时长与 G3/G4 放行批准人：用户。**
- 真发前既有飞书链路、自愈、DNS/VIP 策略一律不动。

## 6. 依据

- network：建议稿 v0.2、任务分解 G0–G4、联合评审 §5.2（HIS-1/2/3）与 §6（F1–F4）、`netmon-design-2026-12-17.md` §14.2/§15.3、`ha-sync-spec.md` §5/§7.6。
- HIS：《角色定位与消息统一规范-2026-12-14》§3/§4/§6、《HIS信息中心统一接入与多消费方案-2026-12-17》§3.3/§3.5/§3.6、InfoHub 能力说明对外版（基线 `07f97cd6`）、InfoHub 入 HA 纳管交接单与转正收尾交接单、`PROJECT_STATUS.md`「当前线上状态」（2026-12-18 转正 + mode=ha）。
