# 需求单 · notice 支持等级（level）与优先级淘汰

> 收件方：HomeBrief owner（`t2/workspace/HomeBrief`，panel 10060 / 生产 `https://hb.669915.xyz`）
> 提出：HomeInfoServer 飞书推送方（秘书马），2026-12-13
> 优先级：**P0**（当前已造成真实信息丢失，见「一、实测证据」）

## 一、实测证据（2026-12-13 12:0x）

飞书推送方按「每场一张」推了 21 张活动卡 + 6 张展览卡（合计 27 条），通知区上限 20 条、超限按「最早到期」淘汰，结果：

| 应保留 | 实际 |
|---|---|
| 🎭 今天/周末 6 场（`expires_at`=今日 23:59，当天不看就作废） | **0/6 全被淘汰** |
| 🎫 预售 3 场（24h） | 2/3 |
| 🎭 两周内 5 场 + 中高价 3 + 免费 4（72h） | 12/12 全在 |

即：**时效最强、等级最高的一类消息，恰好因为最早到期而第一个被淘汰**。通知区被「低时效长 TTL」的内容占满。

## 二、请求（按优先级）

### R1 接收 `level` 字段（必须）

```
notice.level ∈ {"red"|"yellow"|"info"}   // 缺省 info，向后兼容
```
现状：`level` 被静默忽略（`/dashboard.notices` 回读为 `null`）。请透传到 `/dashboard.notices`，供屏端渲染与过滤。

### R2 淘汰规则改为「等级优先，同等级看到期」（必须）

- 满 20 条时先淘汰 **最低等级** 中 `expires_at` 最早的；
- `red` 不应被 `info` 挤掉；同等条件下再按到期淘汰。
- 也可考虑：`red` 不占用 info 配额（分档配额，如 red≤6 / yellow≤6 / info≤8）。

### R3 可选过滤规则（建议）

- 屏端或服务端配置：`min_level`（如 `info` 全部只留最新 N 条；`yellow` 折叠进「详情」）；
- 按 `source` 聚合：同一 source 只展示最新 N 条；
- `GET /dashboard?level_min=red` 之类的读侧过滤（kiosk 可直接用）。

### R4 撤回/清理（建议，非必须）

推送方没有 `HB_NOTICE_TOKEN`（走 MQTT），无法 `DELETE /panel/notices/{id}`。建议：
- MQTT 支持 `homebrief/notice/revoke`（载荷 `{id}`），或
- 满额淘汰时按 R2 执行即可（配合后一般不缺症状）。

## 三、飞书推送方已做（无需接收端配合即可生效）

- 每条 notice 增加 `level`：今天/周末 = `red`，预售/开票 = `yellow`，其余 = `info`；
- 按板块分层 TTL：今天 = **当日 23:59:59 绝对到期**；预售 = 24h；其余 = 72h；
- 发送侧暂按等级缩量（red 全推 / yellow 3 / info 3），待 R1+R2 落地后恢复全推，由接收端按规则过滤。

## 四、验收

1. 推 1 条 `level=red`、1 条 `level=info`，`GET /dashboard.notices` 能看到 level 字段；
2. 灌满 20 条（低等级 72h TTL）后，再推 1 条 `red`：`red` 保留，被淘汰的是最早到期的 `info`；
3. 现有老载荷（不带 level）行为不变。
