# 对接单 · homebrief panel 改从 HIS 取日程/待买

> 收件方：HomeBrief owner（`workspace/HomeBrief`，panel `10060`）
> 提出：HomeInfoServer　日期：2026-12-15　优先级：**P1**
> 编号：**S-1 / S-2 / S-3**（HB 侧日程取数改造；与需求单 02 的 H-3、10 号单的编号不冲突）
> 依据：`docs/design/角色定位与消息统一规范-2026-12-14.md` §8（HB 整改专项）、§2 硬规矩 ①②
> 性质：本单**只给接口契约与改造要求**，不改你们的代码。你们按自己仓库的流程排期。
> **我们这边的端点已经上线并实测通过**（2026-12-15 00:16，231 `192.168.5.231:10069`），可以立即联调。
> **与 12 号整改单的关系**：12 号单（撤除 DS 直连）**不再以本单为前置** —— 那条直连从来没通过过，撤除零风险。
> 两单可并行，也可**合并成一次改造**（要动的文件是同一批）。

## 〇、一句话

**你们把 `DailyStackClient` 换成读 HIS 的只读视图端点，地址/令牌/口径全部由我们提供。**
改完之后屏上待办从「永远空」变成「有数据」—— 因为你们现在的直连**根本没配令牌**，是一直不工作的（见 §二）。

## 一、我们怎么用它

### S1 屏端待办卡要有内容（当前是空的）

```
现状    你们 panel 的 DailyStackClient 直连 https://ds.669915.xyz，
        靠环境变量 HB_DAILYSTACK_TOKEN 鉴权。
        线上实测（2026-12-14 16:10，GET http://192.168.5.100:10060/health）：

            "dailystack": {
              "url": "https://ds.669915.xyz",
              "configured": false,     ← 令牌没配
              "state": "idle",
              "ok": false
            }

        → GET /dashboard 的 todo 段实测返回 null
        → 屏上「待办」区一直显示「待办 暂无数据」

        这不是坏了，是**从来没通过**：令牌缺失时客户端直接不发请求。
        我们没有 DS 令牌也发给你们过，所以这条线一直是空的。

期望    屏上待办区显示真实日程；数据来自 HIS，我们负责保证新鲜与口径。
```

### S2 屏端要能显示「日期 + 标题」

```
现状    你们现有的 map_todo() 把 DS 原始行映射成 {id, text, done}：
        · 丢掉日期（屏端渲染用的是 t.time / t.title，你们的 map 没给 time）
        · 自己做「记录类不算待办」的判断
        · 自己做「done = 状态=='已完成'」的判断

        也就是说：**同一件待办的「算不算待办」「做完没」有两处代码在判**
        —— 一处在 DailyStack 网页端 mergePlan()，一处在你们 map_todo()。
        两处一旦分叉，同一件事在网页上是「未完成」、在屏上是「已完成」，用户会怀疑数据错了。

        这正是我们的架构规范 §2 硬规矩②要消除的：展示层不复制业务口径。

期望    口径只有一处（HIS），你们不再判断「算不算待办」「做完没」，
        也不需要知道 DailyStack 的中文字段名。
```

### S3 别再让屏端自己去拉全库

```
现状    你们现在打的是 POST /api/db/query {pageSize:100} —— 拉 100 条回来自己在本地筛、
        截前 50。条目变多以后这就是「每 15 秒拉几百条只为了显示 6 条」。
        （这条我们在 2026-12-12 的 `01-DailyStack-日程待办只读.md` S4 里就提过。）

期望    你们只发一个 GET，带 scope 参数；服务端已经把「今天/本周/全部」筛好了。
```

## 二、现状与证据

### 2.1 你们的直连现状（代码位置 + 线上实测）

| 项 | 事实 | 位置（230 部署副本行号） |
|---|---|---|
| 客户端类 | `DailyStackClient.todo()`：无令牌 → `return None`，**不发请求** | `panel/app/upstreams.py:284-334`（`todo()` 在 300-323） |
| 地址/令牌/库 ID | `HB_DAILYSTACK_URL`（默认 `https://ds.669915.xyz`）、`HB_DAILYSTACK_TOKEN`、`HB_DAILYSTACK_DB` | `panel/app/upstreams.py:30-32`（29 是注释行） |
| 令牌实际来源 | **只有环境变量**，unit 与进程 environ 里都没有 → `configured:false` | 线上 `/health` 实测（2026-12-15 00:25） |
| 面板组装 | `todo = dailystack.todo() if cfg.modules["todo"].on else None` | `panel/app/main.py:246` |
| 屏端消费 | `renderTodoCard()` 读 `t.time` / `t.title` / `t.text`，取前 6 条 | `panel/app/web/kiosk.js:838-850` |
| 空态语义 | `dataState()`：`null` → `empty`（屏上「暂无数据」）；`data.stale` → `stale` | `panel/app/web/kiosk.js:314-318` |

**已核实无需你们改的部分**（免得重复劳动）：

| 项 | 结论 |
|---|---|
| `/dashboard` 的 `todo` 字段形状 | 保持 `[{id, text, done}]` 不变，**屏端零改动**（`kiosk.js` 的渲染逻辑不动） |
| 屏端渲染（取前 6 条、空态、stale） | 不用动，我们给的契约天然兼容 |
| `modules.todo.on` 的开关语义 | 不用动 |
| MQTT / OTA / 设备探测 | 与本单无关，**不动** |
| `AirMonitorClient` | **本单不管**（天气/空气那条线另议，见 §五） |

### 2.2 我们这边已经做完的（不依赖本单）

- **DS 订阅器已上线**：`dailystack-bridge`（231，unit `his-dailystack-subscriber.service`），SSE 主通道 + pull 兜底，首轮落盘 96 条事件，游标 schedule 204 / shopping 205。
- **HIS 只读视图端点已上线**：`his-schedule-view`（231，`192.168.5.231:10069`），unit `his-schedule-view.service`，active + enabled，已登记 `/etc/ha-ports.registry`（`10069|tcp|his-schedule-view|0.0.0.0|home-b`）。
- **端点不持任何 DS 凭据**：它只读本地已落盘的事件流，折叠成当前状态。DS 令牌只在 HIS 的订阅器里（`/etc/his-dailystack.env`，600 root）。

## 三、需求

### S-1 把待办来源从 DailyStack 换成 HIS 视图（必须）

**请求**：

```http
GET http://192.168.5.231:10069/api/schedule?scope=all
Authorization: Bearer <读令牌>
```

> **地址请用 `.231` 直连，不要用 VIP `192.168.5.100`** —— 实测 VIP 上 10069 不通（VIP 转发只覆盖部分端口）。若你们希望走 VIP，请告诉我们，我们去改转发配置。

**查询参数**：

| 参数 | 默认 | 取值 | 含义 |
|---|---|---|---|
| `scope` | `all` | `all` / `today` / `week` / `pending` | `today`=今天；`week`=本周（周一至周日）；`pending`=今天及以后且未完成 |
| `limit` | `50` | 1..200 | 返回条数上限 |
| `include_done` | `1` | `0` / `1` | `0` = 只要未完成 |

> **没有 `include_notes` 参数**：「记录」类不是待办，视图**不提供出口**（2026-12-15 收口）。
> 传 `include_notes=1` 会被静默忽略 —— 记录类不会出现在结果里。

**响应**：

```jsonc
{
  "ok": true,
  "version": "1",
  "serverTime": "2026-12-15T00:16:13+08:00",
  "scope": "all",
  "items": [
    {
      "id": "e8829914d0ceba51d8f10c12338ddc53",  // 幂等键，你们用作 React key / 划掉态的键
      "title": "宽厚里",                            // 待办标题（原 DS「内容」）
      "date": "2026-09-12",                        // 本地日 YYYY-MM-DD
      "list": "生活",                               // 原 DS「类型」
      "status": "待完成",                           // 原 DS「状态」
      "item_kind": "todo",                          // 恒为 todo（记录类已在上游滤掉）
      "done": false,                                // 归一化后的完成态
      "updated_at": "2026-09-13T15:20:02.639019+00:00"
    }
  ],
  "count": 9
}
```

**统一视图端点**（可选，给你们省一次请求用）：

```http
GET http://192.168.5.231:10069/api/view
```

一次返回日程 + 待买 + 游标 + 统计：

```jsonc
{
  "ok": true, "version": "1", "serverTime": "...", "tz": "+08:00",
  "source": "homeinfoserver:dailystack-bridge",
  "cursors": {"kfcOwpte1qIqLkJaUI4Tnf": 204, "qc474m7rUNsB79z4mtmK3l": 205},
  "schedule": [ /* 同上 */ ],
  "shopping": [
    {"id": "509109751a184994a39d636f656afdd1", "name": "卫生纸",
     "quantity": "2", "price": 0.0, "bought": false, "note": "",
     "updated_at": "2026-12-14T05:25:47.989599+00:00"}
  ],
  "counts": {"schedule": 9, "shopping": 1, "events_total": 96, "events_malformed": 0}
}
```

**健康端点（公开，不带令牌）**：

```http
GET http://192.168.5.231:10069/health
→ {"ok":true,"name":"his-schedule-view","version":"1","serverTime":"...","tz":"+08:00"}
```

### S-2 口径由 HIS 判定，你们不再复制（必须）

**「什么算待办」的口径已经在服务端做完**：

| 判定 | 规则 | 出处 |
|---|---|---|
| 记录类不是待办 | `种类=="记录"` 或 `状态=="已记录"` → `item_kind="note"`，**永不进待办列表** | DailyStack 网页端 `mergePlan()` |
| 完成态 | `状态=="已完成"` → `done=true`（记录类恒 false） | 同上 |
| 删除 | 记录被删 → 不出现在结果里 | DS `changes` 表的 `deleted` 行 |

**这三条原本你们在 `map_todo()` 里也判了一遍**（而且注释里记着一次 v1.17 的口径订正）。改造后请**删掉那段判断**，直接用我们给的 `done` 和 `item_kind`。

这样做的好处：网页端、语音端、屏端三处看到的「待办」是同一套判定，不会分叉。

### S-3 保持 `/dashboard` 对外形状不变（必须）

```
请求    你们把 items 映射成你们现有的形状：
        {id, text: item.title, done: item.done}
        —— /dashboard.todo 的形状保持 [{id, text, done}] 不变，
        屏端 kiosk.js 的渲染逻辑不用改一行。

建议    若你们想显示日期，可自行加 t.time = item.date（kiosk.js 本来就读 t.time），
        但这属于你们的展示增强，不是本单要求。
```

**降级纪律照搬你们现有的**（`upstreams.py` 文档字符串里写的那套，请保持）：

| 情况 | 要求 |
|---|---|
| 超时 | 短（建议 3s），沿用 `UPSTREAM_TIMEOUT` |
| TTL 缓存 | 沿用 `UPSTREAM_TTL`（15s），别每次 `/dashboard` 都打我们 |
| 失败 | 沿用最后一次成功快照 + 标 `stale`；从未成功过 → 该字段 `null`（屏端显示「暂无数据」），**不要抛异常、不要让整个 /dashboard 挂掉** |
| 模块开关 | `modules.todo.on == false` 时不发请求 |

### S-4 读令牌怎么配（必须）

我们生成了一枚只读令牌，会单独发给你（**不写进任何文档、不进版本库**）。

请放在 **panel 运行环境的受管文件**里（与你们 `HB_NOTICE_TOKEN` 同样的做法）：

```bash
# 例如 /etc/homebrief-panel.service.d/20-his-view-token.conf
[Service]
Environment=HIS_VIEW_TOKEN=<我们给你的令牌>
```

**要求**：
- 文件权限 `600`，属主 root（与 `10-notice-token.conf` 一致）；
- **不要**写进 `panel.json`、不要进仓库、不要进 `Environment=` 以外的明文配置文件；
- 令牌**只读**，只能取视图，不能写；
- 换令牌请告诉我们，我们改 `/etc/his-view.env` 后你们重启 panel 即可。

我们这边令牌在 `/etc/his-view.env`（600 root:root），服务未拿到令牌时 **503 fail-closed**（与你们 `POST /panel/notice` 同一纪律）。

### S-5 `/health.upstreams` 怎么报（建议）

现在 `/health` 的 `upstreams.dailystack` 段请改成报 HIS 视图状态：

```jsonc
"upstreams": {
  "his_view": {
    "url": "http://192.168.5.231:10069",
    "state": "ok", "ok": true, "age_s": 0, "err": null,
    "feeds": { "schedule": {"state":"ok","ok":true,"age_s":0,"err":null} }
  }
}
```

**配套要改的两处（漏了会显示原始 key / 文档与代码不一致）**：

| 位置 | 现状 | 改成 |
|---|---|---|
| `panel/app/web/app.js:689`　`const labels = { airmonitor: "...", dailystack: "DailyStack（待办）" }` | 前端设置页按 key 取显示名 | 删 `dailystack` 键，**补 `his_view: "HIS 视图（待办）"`** —— 不补的话设置页会直接显示 `his_view` 这个原始 key |
| `panel/README.md:26-28 / :34` | 文档里还写着 `HB_DAILYSTACK_*` 三行与 "DailyStack 待办" | 同步改成 HIS 视图读令牌与新端点 |

> 这两处的完整撤除清单在 **12 号整改单** §2.1。若两单合并成一次改造，一并改掉即可。

### S-6 过渡期保持 `/dashboard` 的 `todo` 字段形状恒定（必须）

撤掉 DS 客户端、还没接上 HIS 客户端的那段窗口里，请**保留 `"todo": None` 这个键**，不要把 `todo` 从 `/dashboard` 返回体里整个删掉。

理由：`kiosk.js:314` 的 `dataState()` 是 `if (data == null) return "empty";` —— `undefined` 也满足 `== null`，屏端仍显示「待办 暂无数据」，不会崩。但字段形状会变（键消失），与规范 §8.4「`/dashboard` 保持 schema 恒定」冲突，也容易让下游误判。

## 四、验收

```bash
V=http://192.168.5.231:10069
T=<我们的读令牌>

# 1) 健康（公开）
curl -s $V/health
# 期望：{"ok":true,"name":"his-schedule-view","version":"1","serverTime":"...","tz":"+08:00"}

# 2) 鉴权三态
curl -s -o /dev/null -w "%{http_code}\n" $V/api/view                          # 期望 401
curl -s -o /dev/null -w "%{http_code}\n" -H "Authorization: Bearer wrong" $V/api/view   # 期望 401
curl -s -o /dev/null -w "%{http_code}\n" -H "Authorization: Bearer $T" $V/api/view      # 期望 200

# 3) 拿到待办
curl -s -H "Authorization: Bearer $T" "$V/api/schedule?scope=all" | python3 -m json.tool | head -20
# 期望：items 数组，每条有 id/title/date/list/status/item_kind/done；count 与 items 长度一致

# 4) scope 生效
for s in all today week pending; do
  echo -n "$s → "
  curl -s -H "Authorization: Bearer $T" "$V/api/schedule?scope=$s" \
    | python3 -c "import json,sys;d=json.load(sys.stdin);print(d['count'],'条')"
done
# 期望：pending ≤ today ≤ all；week 覆盖本周

# 5) 统一视图
curl -s -H "Authorization: Bearer $T" $V/api/view \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print('日程',len(d['schedule']),'待买',len(d['shopping']),'游标',d['cursors'])"

# 6) 端点改造后，HB 侧自查（你们自己跑）
cd HomeBrief && grep -R -n -E "HB_DAILYSTACK_TOKEN|ds\.669915\.xyz" panel/app/ && echo "还有残留" || echo "无残留 ✅"
# 期望：无残留（撤除动作的完整清单在 12 号整改单 §2.1/§四，本单只要求「接上 HIS 后不再直连 DS」）

# 7) 屏端真的显示出来了
curl -s http://192.168.5.100:10060/dashboard \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print('todo=',json.dumps(d.get('todo'),ensure_ascii=False)[:300])"
# 期望：todo 不再是 null，而是一个数组
```

**故障注入（我们建议你们也做一次）**：把 `HIS_VIEW_TOKEN` 改成错的值 → `/dashboard` 的 `todo` 应为 `null` 或 stale，**屏端不崩、其他模块（天气/空气）不受影响**。

## 五、通用要求（G-1~G-4 落到本服务）

| # | 要求 | 本服务现状 |
|---|---|---|
| G-1 | `/health` 带 version | ⚠️ **你们现在没有** —— 实测顶层键只有 `ok / config_rev / mqtt_connected / ota_plan_rev / upstreams / ts`，**无 `version`**。本单不要求补，但改 `upstreams` 段时顺手加上是好事（我们这边 `schedule-view` 的 `/health` 是带 `version` 的） |
| G-2 | 时间带时区 / epoch | ✅ 我们给的 `serverTime` / `updated_at` 均带 `+08:00` 或 `+00:00` 偏移 |
| G-3 | 错误体统一 | ✅ 我们返回 `{"error":{"code","message"}}`，code 为大写蛇形（`UNAUTHORIZED` / `BAD_SCOPE` / `BAD_LIMIT` / `NOT_FOUND` / `TOKEN_NOT_CONFIGURED`） |
| G-4 | 端口登记 | ✅ `10069` 已登记台账（`10069|tcp|his-schedule-view|0.0.0.0|home-b`） |

## 六、不请求

- **不请求**你们支持写日程 —— 打勾、新增、改期一律仍走 DailyStack 自有端。HIS 侧只做**只读**。
- **不请求**你们改屏端渲染 —— `/dashboard.todo` 形状不变，`kiosk.js` 不用动。
- **不请求**你们现在就删 `AirMonitorClient` —— 本单只动 `DailyStackClient`。天气/空气那条线的改造要求见 **14 号单**（AM 直连是**活的**，前置已于 2026-12-15 交付，但撤它有顺序要求）。
- **不请求**你们把 DS 令牌给我们 —— 我们不需要，我们自己有订阅器用的令牌，与你们要的这枚**不是同一个**。
- **不请求**双向通信 —— 屏上点一下回传给 HIS 不在这次范围。

## 七、通用要求之外的两个提醒

1. **今天的日程在 DS 里是空的**。实测 `/api/schedule?scope=today` 会返回 0 条 —— 你的 DS 日程库里最近的待办是 2026-09 的（`试验-读回-单次-明天上午`、`MC2路径2` 等）。改造后屏上「待办」区**可能仍然是空的**，那是因为真没数据，不是因为没接上。你可以在 DS 网页里加一条日程，等 1~2 秒后重查 `scope=today` 验证。
2. **我们的数据延迟**：DS 变更 → HIS 落盘实测 **0.13 秒**（端到端推送），但下游兜底拉取周期是 60 秒，所以最坏情况 60 秒内可见。你们的 TTL 缓存是 15 秒，两者叠加，最坏 ~75 秒。

---

**附：我们这边为这次对接做的准备（已完成，不依赖你们）**

- DS 订阅器已上线并稳定运行（96 条事件，游标 204/205，事件幂等、重启续拉实测通过）；
- HIS 只读视图服务已上线（`his-schedule-view.service`，active + enabled），**28 个离线用例**全绿（含折叠口径、scope 过滤、鉴权三态、错误码）；
- 视图端点**不持 DS 凭据**，DS 令牌只在订阅器里；HB 拿到的是一枚独立的只读令牌；
- 端口已登记台账，HA 双机漂移时 `home-b` 上的本服务随 231 走，VIP 转发问题我们来处理。

**本单不阻塞我们**：HS 侧不依赖 HB 改造；语音插件（`get_schedule`）直接读同一份事件流，与你们互不影响。

---

## 八、2026-12-15 追加：SSE 订阅端点（按 DS 同款机制）

> 用户拍板「按 DS」：`HIS → HB` 不再只靠 HB 定时拉，补上与 DS 订阅同形态的 SSE 端点；原 `/api/schedule` 快照保留不删。

- **端点**：`GET /api/schedule/events?since=<seq>`，Bearer 鉴权同 `/api/schedule`；也认 `Last-Event-ID` 头。
- **帧**：`retry: 3000` 开头；变更帧 `id: <seq>` + `event: change` + `data: <事件 JSON>`；
  控制帧 `gap`（replay/尾部超过 256 条，带 `latest_seq`）与 `bye`（连接满 600s 正常轮换）；
  空闲 30s 发 `: ping` 注释心跳。
- **位点对齐**：`/api/schedule` 响应新增 `latest_seq`（事件流最大 seq）。消费方流程同 DS→HIS：
  收到 `change` 只当闹钟，立即重拉 `/api/schedule` 快照刷新，断线/gap 后先取快照用 `latest_seq`
  重连；TTL 15s 轮询保留作兜底。
- **错误码**：`since` 非法/负数 → `400 BAD_SINCE`；其余同原错误表。
