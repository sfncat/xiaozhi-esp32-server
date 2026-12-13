# 需求单 · homebrief notice 等级（level）与优先级淘汰

> 收件方：HomeBrief owner（`workspace/HomeBrief`，panel `10060` / 生产 `https://hb.669915.xyz`）
> 提出：HomeInfoServer 飞书推送方（秘书马）　日期：2026-12-13　优先级：**P0**
> 编号：承接 `02-homebrief-屏端外部通知.md` 的 H-1~H-3，本单为 **H-4 / H-5 / H-6**

## 一、我们怎么用它

推送方当前有三条雷达往通知区推卡：展览（每展一张）、活动速报（每场一张）、游戏（一条聚合）。活动类消息时效极强：

| 场景 | 用户说的话 | 消息内容 | 今天坏在哪 |
|---|---|---|---|
| **S6** 今晚的演出 | 「今晚有什么能去的」 | 「🎭 今天/周末 · 某脱口秀 · 19:00 · ¥80」 | 卡在今天 23:59 到期才对；实际推上去几分钟内就被挤掉，屏上根本看不到 |
| **S7** 今天 10:30 首开票 | 「xx 开票了吗」 | 「🎫 预售 · 某音乐剧 · 10:30 首开」 | 同上——过了 10:30 这张卡就该消失；但它连「出现」都做不到 |
| **S8** 展期三个月的展览 | 「有什么展」 | 「🆕 新开幕 · 某展 · 2026-12-11→2027-05-05」 | 这张 72h TTL 的卡永远挤得掉 S6/S7 |

期望：**我们全推、带等级**；接收端按等级决定「谁留下、谁折叠、谁淘汰」，让 S6/S7 永远在屏上，S8 退居次位。

## 二、现状与证据

### 2.1 实测（2026-12-13 12:0x，生产）

推送方按「每场一张」推了 21 张活动 + 6 张展览 = **27 条**（`expires_at` 分层：今天/周末=当日 23:59:59；预售=24h；其余=72h）。`GET https://hb.669915.xyz/dashboard` 回读：

| 类别 | 条数 | 屏上剩余 |
|---|---|---|
| 🎭 今天/周末（red，当日 23:59 到期） | 6 | **0** |
| 🎫 预售（yellow，24h） | 3 | 2 |
| 🎭 两周内 / 中高价 / 免费（info，72h） | 12 | 12 |
| 展览（info，72h） | 6 | 6 |

**即：时效最强的一类消息，因为到期最早，第一个被淘汰。**

### 2.2 源码证据

`panel/app/notices.py`：

```python
MAX_NOTICES = 20                                    # L31
...
# 超上限：按 expires_at 最早淘汰（None 视为最远，不淘汰）
self._notices.sort(key=lambda n: n.expires_at or float("inf"))
while len(self._notices) > MAX_NOTICES:             # L94-96
    ...  # pop(0) 最早到期
```

`panel/app/models.py`：`Notice` 模型忽略未知字段 → 推送方已在发的 `level` 被**静默丢弃**（`/dashboard.notices` 回读 `level: null`，推送侧 exit 0、无任何报错）。

## 三、需求

### H-4 接收并透传 `level`（必须，P0）

```jsonc
// 推送载荷（HTTP POST /panel/notice 与 MQTT homebrief/notice 同一套）
{"id": "culture-2f6c48ce",
 "title": "🎭 今天/周末 · 某脱口秀",
 "level": "red",            // red | yellow | info，缺省 info（老载荷行为不变）
 "layout": "list", "accent": "#E4572E",
 "items": [...],
 "expires_at": 1765639199}   // 或 HTTP ttl_s
```

`/dashboard.notices` 回读须带 `level`（缺省 `info`）。要求**裁剪不拒收**：非法值降级为 `info` 并记 WARN，不要 422 整条拒收。

### H-5 淘汰规则改为「等级优先，同级看到期」（必须，P0）

满 20 条时：

1. 先淘汰 **最低等级** 中 `expires_at` 最早的；
2. **`red` 不得被 `yellow`/`info` 挤掉**；`yellow` 不得被 `info` 挤掉；
3. 同级之内仍按到期最早淘汰（现状逻辑）；
4. 常驻（`expires_at=None`）规则不变——仍不参与淘汰、封顶 6 条。

> 现行为：只看到期时间，`red` 天生最短命 → 必然第一个死。这是本单的核心。

### H-6 配额或读侧过滤（建议，P1）

任选其一即可，按你们觉得改动最小的做：

- **配额**：`red ≤ 6 / yellow ≤ 6 / info ≤ 8`，某档满了新来的同档条目淘汰该档最早到期者；
- **读侧过滤**：`GET /dashboard?level_min=red`（kiosk 可用），服务端只下发 ≥ 该等级的 notice；
- **折叠**：`info` 在屏上只显示最新 N 条，其余进「详情」。

### H-7（可选，P2）MQTT 撤回

推送方走 MQTT、没有 `HB_NOTICE_TOKEN`，无法 `DELETE /panel/notices/{id}`。建议支持 `homebrief/notice/revoke` 载荷 `{"id": "..."}`，语义同 HTTP 撤回。H-4/H-5 落地后此条不紧急。

## 四、验收（可复制）

```bash
# 1. level 透传：推一条 red，回读应有 level
mosquitto_pub -h 192.168.5.100 -p 10066 -t homebrief/notice -m \
 '{"id":"t-red-1","title":"测试 red","level":"red","expires_at":9999999999}'
curl -s https://hb.669915.xyz/dashboard | jq '.notices[] | select(.id=="t-red-1") | .level'
# 期望："red"

# 2. 老载荷兼容：不带 level 仍入库，回读 level 为 "info"
mosquitto_pub -h 192.168.5.100 -p 10066 -t homebrief/notice -m \
 '{"id":"t-old-1","title":"测试旧载荷","expires_at":9999999999}'

# 3. 等级优先淘汰：灌满 20 条 info（TTL 短）后推一条 red（TTL 长），red 必须仍在
#    被淘汰的应是 info 中 expires_at 最早者
```

## 五、通用要求（G-1~G-4 落到本服务）

| # | 要求 | 本服务现状 |
|---|---|---|
| G-1 | `/health` 带 version | 已有（kiosk 从 `/panel/status.screen.version` 取，不改） |
| G-2 | 时间带时区 / epoch | ✅ `expires_at` / `created_at` 均为 epoch 秒 |
| G-3 | 错误体统一 | ✅ `{detail:...}` + 状态码；本单新增字段不要引入新错误码 |
| G-4 | 老客户端不破 | 本单要求：新字段可选、旧载荷行为不变（验收 §4.2 覆盖） |

## 六、不请求

- 不要你们实现「按 source 语义过滤」「关键词屏蔽」——规则在我们这边配，只需 H-4/H-5 的机制；
- 不要改 kiosk 布局（四区定稿不动），`level` 不要求有视觉样式，先能透传+淘汰即可；
- 不要给我们分发 `HB_NOTICE_TOKEN`（我们继续走 MQTT）。

---

**附：推送方已做（不依赖本单）**：`level` 已按 red/yellow/info 发出；TTL 分层为 今天=当日 23:59:59 / 预售=24h / 其余=72h；本单落地前，发送侧暂按等级缩量（red 全推、yellow 3、info 3），避免红卡被自己的信息量淹掉。
