# 需求单（整改单）· homebrief 通知配额与档位分配

> 收件方：HomeBrief owner（`workspace/HomeBrief`，panel `10060` / 生产 `https://hb.669915.xyz`）
> 提出：HomeInfoServer 飞书推送方（秘书马）　日期：2026-12-14　优先级：**P0**
> 编号：承接 `08-homebrief-notice-level与优先级淘汰.md` 的 H-4~H-6（**已落地**），本单为 **H-8 / H-9 / H-10**
> 口径变更：08 号单第六节「不要给我们分发 `HB_NOTICE_TOKEN`（我们继续走 MQTT）」**作废** —— 推送链路已改为「HIS 统一出口 → HTTP 主路 → MQTT 兜底」，见 H-9。
> 性质：本单按**整改单**处理，请在你们的整改流程里排期；H-8 需要改代码，H-9 需要给凭据与口径，H-10 是契约语义修正。

## 一、我们怎么用它

我们（HomeInfoServer，简称 HIS）现在接管了家里三个信息源的推送：**飞书展览雷达 / 活动速报 / 游戏雷达**，外加新接入的**摩天轮折扣演出**。推送统一从 HIS 出口发出，HB 是唯一展示端。

随着卡片种类变多，08 号单定下的「等级优先淘汰」已经不够用了 —— 下面三个场景是这一轮实际跑出来的。

### S9 每天更新的卡，把 72 小时的长命卡顶掉了

```
现状    屏上同时有：
        · 展览雷达的卡 —— 72h TTL，推一次管三天（长命）
        · 活动速报的卡 —— 24h TTL，每天换一批（短命）
        · 摩天轮折扣 —— 每天早上推 1 张聚合卡，24h TTL（短命）
今天    活动速报和摩天轮都是「每天重推一次」，但展览雷达的卡到期时间最晚
        → 同档满员时，淘汰规则挑「最早到期」的那个
        → 结果是：每天更新的短命卡把 72h 的长命卡顶掉
期望    淘汰要看「谁更该走」，不只看「谁先到期」。
        同一档里，每日重推的卡不该反复吃掉别人的位置。
```

2026-12-14 21:2x 实测线上配额占用（`GET /panel/notices`，共 13 张）：

| 等级 | 占用 / 配额 | 明细 |
|---|---|---|
| `red` | 0 / 6 | 空着（时效独占档，我们不会拿它发每日卡） |
| `yellow` | 5 / 6 | 活动速报·预售 ×3（剩 10.6h）、展览雷达 ×2（剩 68.6h） |
| `info` | **8 / 8（满）** | 游戏雷达 ×1（剩 58.4h）、活动速报·两周内 ×3（剩 58.6h）、展览雷达 ×4（剩 68.6h） |

`info` 档再进一张新卡，按现行规则会挤掉该档**剩余时间最短**的那张 —— 也就是 `games-update`（游戏工具更新卡，58.4h）。游戏雷达卡会被每天顶掉一次，长期在屏上几乎看不到。

### S10 推送链路从 MQTT 改成了 HTTP 主路

```
现状    之前推送方直连 MQTT（局域网免鉴权）。这条路我们已经放弃。
今天    统一改成 HIS 单出口：HTTP POST /panel/notice 为主，MQTT 降为失败兜底。
        这意味着我们需要 Bearer token。
期望    ① 给我们一个推送 token；② 说清 token 怎么轮换；③ 说清 MQTT 通道还在不在
        （我们拿它当 HTTP 失败时的兜底路径，不能被下线）
```

### S11 一张卡里混进一场昨天结束的演出，整张卡在屏上消失

```
现状    你们在 active() 里做了活动过期兜底：如果一条通知里某条明细的活动日期早于今天，
        整条通知就不下发（不是只过滤那一条明细）。
今天    我们的聚合卡一次带 6 场演出。源数据里只要混进一场昨天结束的，
        这张卡会整张消失 —— 用户看到的是「今天有演出」这件事凭空不见了，
        而不是「那一场过期了」。
期望    过期的那一条明细不显示，卡本身留着。
```

## 二、现状与证据

### 2.1 等级配额是写死的常量（H-8 的依据）

`panel/app/notices.py`：

```python
NOTICE_LEVEL_QUOTA = {"red": 6, "yellow": 6, "info": 8}
```

模块级常量，无任何配置入口。淘汰逻辑：

```python
if notice.expires_at is not None:
    same = sorted(
        (n for n in self._notices
         if n.level == notice.level and n.expires_at is not None
         and n is not notice),
        key=lambda n: n.expires_at)
    while len(same) >= NOTICE_LEVEL_QUOTA[notice.level]:
        victim = same.pop(0)          # 同档最早到期者被挤掉
        self._notices = [n for n in self._notices if n is not victim]
```

即：**配额判断只看 `level`，不看 `source`**。同一档内，任何来源的卡互相挤。

### 2.2 token 的分发方式（H-9 的依据）

| 事实 | 位置 |
|---|---|
| token 从环境变量读，未配置 → **503 fail-closed** | `app/main.py`：`NOTICE_TOKEN = os.environ.get("HB_NOTICE_TOKEN", "")` |
| token 由 root 权限的 EnvironmentFile 提供 | `/etc/systemd/system/homebrief-panel.service.d/10-notice-token.conf` |
| **改 token 必须重启 panel 才生效** | 同上（环境变量在进程启动时读一次） |
| MQTT 通道与 HTTP 通道共用同一套入卡逻辑 | `app/notices.py` `NoticeStore.add()`，两个入口都调它 |
| **【2026-12-15 实测】已实现多枚可发放令牌** | `app/tokens.py`：`TOKEN_PREFIX="hbn_"`、`TOKEN_SCOPES=("notice:push","notice:delete")`、`MAX_ACTIVE_TOKENS=50`；落盘 `tokens.json`（只存 SHA-256 哈希 + 前缀，明文仅发放时返回一次）；设置页 `GET/POST /panel/tokens`、`DELETE /panel/tokens/{id}` |
| `HB_NOTICE_TOKEN` 保留为**全权限运维主令牌**（向后兼容），与令牌库并存 | `app/main.py:101-103`；鉴权 `_require_notice_token()` 主令牌命中或令牌库命中均可 |

`panel.json`（`rev` 单调递增、filesync 双机同步）目前只管**屏端配置**（modules / audio / layout），不涉及通知配额。`app/config.py` 是它的加载器。
**`tokens.json` 是否也随 HA 双机 filesync 同步，本单待确认**（见 H-9 需求 2）。

### 2.3 活动过期兜底是整条丢弃（H-10 的依据）

`panel/app/notices.py`：

```python
def _activity_passed(notice: Notice, today: date) -> bool:
    """活动已结束（数据驱动兜底）：标签型明细 meta 里出现过的
    最晚活动日期早于今天 → True。"""
    ...
    return date(today.year, best[0], best[1]) < today

# active() 里：
alive = [n for n in self._notices
         if (n.expires_at is None or n.expires_at > now)
         and not _activity_passed(n, today)]
```

判定粒度是**整条通知**：只要有一条明细的日期过期，整条通知从下发列表里消失。

### 2.4 已经核实没问题、不需要改的部分

先说清楚，免得重复劳动：

| 项 | 结论 |
|---|---|
| `level` 透传与非法值降级 | 已实现（非法 → `info` + WARN，不 422），**不用改** |
| 等级优先淘汰（H-5） | 已实现（`NOTICE_LEVEL_RANK`），**不用改** |
| 同 id 覆盖 | 已实现，且覆盖后配额计数正确（被替换的旧卡不在淘汰池里），**不用改** |
| `ttl_s` 语义 | `0` = 常驻，其余 clamp 到 [60s, 30 天]，**不用改** |
| `accent` 色板 | `("blue","purple","green","teal")`，我们已按色板名发，**不用改** |
| `items` 上限 | `NOTICE_MAX_ITEMS = 8`，我们控制在 6，**不用改** |
| `GET /panel/notices` | 已含 `level` / `expires_at` / `items`，**不用改** |
| MQTT 通道 | 我们会继续用它兜底，但**载荷自己带绝对 `expires_at` 与 `title`**，不依赖你们改 |

## 三、需求

### H-8 等级配额可配置，并支持按 source 分池（必须，P0）

**需求 1 —— 配额从配置读**（建议落在 `panel.json` 新增 `notice` 段，或用环境变量 `HB_NOTICE_QUOTA`）：

```jsonc
// panel.json（示意）
{
  "rev": 28,
  "notice": {
    "level_quota": {"red": 6, "yellow": 6, "info": 8}
  }
}
```

**默认值必须保持 `red:6 / yellow:6 / info:8` 不变**；未配置该项时行为与现在完全一致（向后兼容，不影响现有部署）。

**需求 2 —— 支持按 `source` 的次级配额**（这条是 S9 的正解）：

```jsonc
{
  "notice": {
    "level_quota": {"red": 6, "yellow": 6, "info": 8},
    "source_quota": {
      "活动速报": 4,
      "展览雷达": 6,
      "摩天轮折扣": 1
    }
  }
}
```

语义建议：

1. `source_quota` 未配置某 source → 该 source 不受次级限制（只受等级配额约束）；
2. 某 source 达到自己的配额后，新来的同 source 条目**挤掉同 source 内最早到期者**，而不是全局同档的卡；
3. 次级配额与等级配额**同时生效**，取更严格的那个 —— 即：一个 `info` 条目若同时触发等级配额和 source 配额，按等级配额处理（等级优先，red 永不被挤的纪律不能破）。

**为什么是 `source` 而不是 `id` 或 `ttl`**：`source` 是稳定的业务分类（活动速报 / 展览雷达 / 摩天轮折扣 / 游戏雷达），由推送方声明，不随单条卡片变化。`id` 太细（每场演出一个 id），`ttl` 太间接。

**验收可复制**：

```bash
# 1) 配了 source_quota 后，同 source 满员只挤自己
#    先看当前 info 档占用
curl -s http://<VIP>:10060/panel/notices -H "Authorization: Bearer <token>" \
  | jq '[.notices[] | select(.level=="info") | {id, source, expires_at}]'
# 期望：能看到 8 张 info，且 source 分布符合配置

# 2) 推送一条新的 info 卡（新的 source），验证：
#    - info 总数仍 ≤ 8
#    - 被挤掉的不是「配置了 source_quota 的那个 source」的卡
curl -s -X POST http://<VIP>:10060/panel/notice -H "Authorization: Bearer <token>" \
  -H 'Content-Type: application/json' \
  -d '{"id":"h8-probe-1","title":"H-8 配额探测","source":"配额探测源","level":"info","ttl_s":3600}'
```

### H-9 `HB_NOTICE_TOKEN` 的分发、轮换与 MQTT 通道去留（必须，P0）

本条**不需要改代码**，但需要你们给凭据和明确口径。

> **✅ 需求 1 已闭环（2026-12-15 10:25）。** 你们已于 2026-12-15 发放了一枚**独立令牌**
> （`tokens.json` 里 `name=HIS`，前缀 `hbn_`，`scopes=[notice:push, notice:delete]`，`expires_at=null` 永久有效，
> `created_ip=192.168.5.231`）。**我方已切换到这枚令牌**并实测通过：
> `POST /panel/notice` → 200、`notice-audit.log` 记 `channel: http` / `result: ok`、outbox 仍零生成。
> 凭据落在 231 的 600 受管文件 `secrets/hb-notice.env`（不入库），**不在本仓库任何文件里**。
>
> → **需求 1（分发令牌）不再阻塞本单。**
> → **需求 4（多 token）你们已实现**（`app/tokens.py` + 设置页 `/panel/tokens`），我方这枚带
> `notice:delete` scope，够用；**不需要**我们再改 `source` 前缀做 id 隔离（但我们本来就这么做了，属冗余但无害）。
> → **需求 2（轮换流程）与需求 3（MQTT 保留）仍待你们书面回复**，见下。

**需求 1 —— 分发一个推送 token。** ~~我们是唯一推送方，单 token 即可。~~ **已由你们发放独立令牌兑现（见上方状态框）。** 08 号单说「不要分发 token」是因为当时我们走 MQTT；现在口径变了，按本单执行。

**需求 2 —— 说清轮换流程。** 已知「改环境变量 → 需重启 panel 才生效」。请明确：

- 重启命令（`systemctl restart homebrief-panel.service`）；
- 你们是 HA 双机部署（`mode=ha`，两台 unit 一律 disabled，由 `ha-promote` / `ha-demote` 按 registry 漂移）—— **备机上是否也配了同一个 token？** 如果备机没配，VIP 漂移后我们所有 HTTP 推送会 503 fail-closed，MQTT 兜底也会因为走同一个 `add()` 而缺少鉴权问题之外的其他影响。请确认两台一致，或告知我们漂移时的行为。
- **【2026-12-15 追加】`tokens.json` 会不会随 HA 双机同步？** 这是新机制带来的问题：若 `tokens.json` 属部署目录文件、不随双机同步（`panel.json` 走 filesync，`tokens.json` 是否也走？请明确），则 **VIP 漂到备机时我方这枚 `hbn_` 令牌在备机上不存在 → 推送直接 401**。
  我们的 id 全部带业务前缀（`culture-*` / `expo-*` / `motianlun:*` / `games-update`），**同 id 全量覆盖**——所以「漂移后 401」与「漂移后静默覆盖别人的卡」两种后果都不会发生，但推送会硬失败。请给一个明确答复：**令牌库是双机同步的，还是需要我们改推备机地址？**

**需求 3 —— MQTT 通道 `homebrief/notice` 请继续保留。** 它是我们 HTTP 失败时的兜底路径。如果你们打算下线 MQTT，请提前告知，我们改成「HTTP 失败 → 落 outbox → 下次重放」。

> **【2026-12-15 补充事实】** 我方实测：自 2026-12-14 21:4x 切换到 HTTP 主路至今，`notice-audit.log` 里
> **每一条推送都是 `channel: http` / `result: ok`**，`notice-outbox.jsonl` **至今零生成**（文件不存在）——
> **MQTT 兜底一次都没被触发过**。也就是说这条兜底路径目前处于「未被验证」状态。
> 请确认它**确实还在**（`homebrief/notice` 主题订阅仍有效）；若你们下线了，请提前告知。
> 另：我们这枚新令牌带 `notice:delete` scope，**撤回走 HTTP `DELETE /panel/notices/{id}` 已可用**，
> MQTT 匿名无鉴权、无撤回语义 —— 这也印证保留 MQTT 只作为「登记兜底」而非「撤回通道」是合理的。

**需求 4（可选）—— 是否支持多 token？** ~~若将来有第二个推送方接入…~~ **✅ 你们已实现**（`app/tokens.py`，`TOKEN_PREFIX = "hbn_"`，`TOKEN_SCOPES = ("notice:push", "notice:delete")`，`MAX_ACTIVE_TOKENS = 50`，支持 `expires_in_days` 与吊销保留记录，设置页 `/panel/tokens` 管理）。**我方这枚 `name=HIS` 的令牌已实测可用。** 我们用 `source` 前缀做 id 隔离的做法继续保留（冗余但无害，也防跨推送方误覆盖）。

**验收可复制**：

```bash
curl -s -X POST http://<VIP>:10060/panel/notice \
  -H "Authorization: Bearer <token>" \
  -H 'Content-Type: application/json' \
  -d '{"id":"h9-probe-1","title":"H-9 鉴权探测","level":"info","ttl_s":120}'
# 期望：200，返回体含 id / expires_at
```

### H-10 活动过期兜底按明细过滤，不要整条丢弃（P1）

**现状**：`_activity_passed()` 判定的是整条通知 —— 有一条明细日期过期，整条通知不返回。

**需求**：改成**按明细过滤** —— 过期的那条 `item` 不下发，卡本身照常出现在屏上。

```jsonc
// 期望行为：卡在，过期的那一条明细不在
{"id": "xxx", "level": "info", "items": [
   {"primary": "甲场", "meta": "12-10"},   // ← 过期，只滤这一条
   {"primary": "乙场", "meta": "12-20"}    // ← 保留
]}
```

如果屏端渲染暂时不支持「卡内过滤明细」，请回复说明，我们会在推送侧自行剔除过期明细（但那样每家推送方都要各写一遍，属于可以统一解决的问题）。

**顺带确认一个语义**：`meta` 里日期被识别为「活动日期」的规则目前是 `(\d{1,2})[/-](\d{1,2})`（即 `12-20` / `12/20` 这种两位月-两位日）。像 `2026-12-20` 这种带年份的会被匹配到 `12-20`；像 `12月20日` 则完全匹配不上。请确认这个识别范围是不是我们理解的意图 —— 如果是，我们会在推送侧主动用不触发它的格式，减少误伤。

**验收可复制**：

```bash
# 推一条含过期明细的卡
curl -s -X POST http://<VIP>:10060/panel/notice \
  -H "Authorization: Bearer <token>" -H 'Content-Type: application/json' \
  -d '{"id":"h10-probe-1","title":"H-10 明细过期探测","level":"info","ttl_s":3600,
       "layout":"list","items":[
         {"primary":"🕒 时间","meta":"01-01"},
         {"primary":"乙场演出","meta":"12-20"}]}'
# 期望：GET /panel/notices 里 h10-probe-1 仍在，items 只剩「乙场演出」
```

## 四、通用要求（G-1~G-4 落到本服务）

| # | 要求 | 本服务现状 |
|---|---|---|
| G-1 | `/health` 带 version | **⚠️ 实测无此字段**（顶层键：`ok/config_rev/mqtt_connected/ota_plan_rev/upstreams/ts`）—— 缺口，本单不要求改，但请知晓 |
| G-2 | 时间带时区 / epoch | ✅ `expires_at` / `created_at` 均为 epoch 秒 |
| G-3 | 错误体统一 | ✅ `{detail:...}` + 状态码；本单新增配置项不引入新错误码 |
| G-4 | 老客户端不破 | 本单要求：新配置项全部可选，缺省行为与现在一致（验收 §3 H-8 已覆盖） |

## 五、不请求

- **不要**按 `source` 做「语义过滤 / 关键词屏蔽 / 折叠显示」—— 哪些该上屏由我们（推送方）在 HIS 侧判断，HB 只按规则执行；
- **不要**改 kiosk 的四区布局 —— 本单只涉及「卡片能不能留下」，不涉及「长什么样」；
- **不要**给我们 panel 的 shell 权限或 notices.json 的写权限 —— 我们只走 `POST /panel/notice`；
- **不要**下线 MQTT 通道（见 H-9 需求 3）；
- **不要**因为我们请求配置化就改动现有默认配额 —— 默认值必须仍是 6/6/8。

---

**附：我们这边已经做完的（不依赖本单）**

- 推送链路已统一到 HIS 单一出口：HTTP `POST /panel/notice` 为主路 → 失败重试 1 次 → 同 id 全量 MQTT 兜底 → 双失败落 outbox + 审计，审计与 outbox 都落持久路径；
- 载荷统一按 `ttl_s` 相对时间发（由你们换算成绝对 `expires_at`），MQTT 兜底时我们自己换算成绝对时刻并带上 `title`，保证兜底路径不会被字段校验拒收；
- 所有 `accent` 已改成合法色板名（`teal` / `green` / `purple` / `blue`）；
- 每日重推的卡片用固定 id（如 `motianlun:digest`），靠同 id 覆盖更新，不重复占卡位。

**本单不阻塞我们上线**：H-8 未落地前，我们把每日聚合卡放在 `yellow` 档（该档 5/6，尚有余量）顶一顶；H-8 落地后再按你们的配额配置把档位调回去。
