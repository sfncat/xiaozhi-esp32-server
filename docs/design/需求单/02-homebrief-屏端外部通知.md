# 需求单 · homebrief panel（10060）

> 收件方：homebrief owner（`workspace/homebrief/panel`）
> 提出：HomeInfoServer　日期：2026-12-12　优先级：**P0**（本项目「展示」环节的唯一硬缺口）
> 我们已有的交集：它的 `DailyStackClient` 已经在读 DailyStack；我们接下来也要读同一份，`todo` 口径必须一致

## 一、我们怎么用它

HomeInfoServer 的目标是"收集 → 汇总 → 处理 → **展示**"。屏端是最主要的展示面（家里抬头就能看见），
语音是第二展示面。语音这条路已经通了（小智 WS + Piper TTS），**屏端目前一条外部写入都没有**：

panel 现在能显示的一切（`weather` / `air` / `todo` / `reminders` / `alerts` / `devices`）都是
**它自己按上游算出来的**，`POST /panel/cmd` 只能改 `mode` / `ttl_s` / `alert_through`。
也就是说：外部进程"知道了一件事"，没有任何办法让屏上出现这句话。

### S1 让屏上出一句话（最核心的场景）

```
用户    「小智，跟客厅的屏说一声，快递放门口了」
小智    调工具 notify_panel(text="快递放门口了", level="info", ttl=600)
今天    无处可发 —— panel 没有接收外部文本的入口。只能退化成"记在汇总层，等下次有人问"
期望    POST /panel/notice → 屏上出现一张 info 卡，10 分钟后自己消失
```

### S2 事件型提示（不由用户发起）

```
触发    飞书展览雷达发现"目标展开展"、或汇总层里有条到点提醒
链路    定时任务 → 判断该不该打扰 → POST /panel/notice {level:"yellow", ttl_s:3600}
今天    只能推飞书群，屏上什么都不显示
期望    屏上一句「国博《海岱朝宗》已开展，展到 3 月」，一小时无人处理自动消失
```

### S3 语音问答的"落地回执"

```
用户    「明天上午十点提醒我交材料」
小智    写汇总层 → 同时推一句到屏
期望    屏上出现「明天 10:00 交材料（已记录）」，用户抬头能看到"它真记下了"
今天    只有语音回一句，说完就没了——用户没有可回看的地方，会怀疑没记住
```

### S4 同一路消息不要叠成一列

```
情况    10 分钟内空气连续 3 次告警 → 若每次都新增一张卡，屏上会被同一个来源刷满
期望    后到的同 source 消息 supersede 先到的（同 id 覆盖，或按 source 只留最新一条）
今天    N/A（没有入口），但有入口之后这是第一个会踩的坑，请在设计时就带上
```

### S5 屏重启后不能"复活"过期消息

```
情况    panel 重启 / 重新拉 /dashboard
期望    已过 expires_at 的 notice 不返回；未过期的照旧（这就要求通知**先落盘再发布**）
反面    若只放内存，重启即丢；若只放内存又回放队列，重启会把过期消息全弹一遍
```

## 二、现状与证据

读码 `panel/app/main.py`、`panel/app/upstreams.py`：

| 端点 | 能力 | 关键实现细节 |
|---|---|---|
| `GET /dashboard` | 聚合读：`weather/air/todo/reminders/alerts/devices` | 各上游独立超时，失败沿用最后成功快照 |
| `POST /panel/cmd` | 改 `mode(auto\|off\|dim)` + `ttl_s` + `alert_through` | **有 `cmd_id` 幂等**、**绝对 `expires_at`**（做对了，照这个来） |
| `POST /panel/mute`、`/panel/brightness` | 静音 / 亮度 | 同款参数风格 |
| — | **无外部文本推送** | `alerts` 是 panel 自己算的，外部无法写入 |

`alerts` 的数据源是上游（AirMonitor 等）算好的结果，panel 只做展示与排序——这个分工是对的，
`/panel/notice` 应该沿着同一条路走，而不是让外部直接改 `alerts`。

## 三、需求

**H-1（P0）**：新增 `POST /panel/notice` —— 推一条临时文本块。

```jsonc
// 请求
{"id":"hin-20261212-1",                  // 唯一，重复 id 视为同一条（updated）
 "level":"info|red|yellow",
 "text":"客厅空气偏差，已开新风",          // 纯文本，最长建议 60 字（屏上放不下更多）
 "ttl_s":600,                            // 相对秒数，服务端立刻换算成绝对 expires_at
 "source":"homeinfoserver",              // 来源标识，用于 supersede 与排查
 "cmd_id":"<幂等键>"}                     // 同 cmd_id 同参 → 返回首次结果
// 响应
{"ok":true,"expires_at":"2026-12-12T17:02:11+08:00"}
```

四条纪律，照 `/panel/cmd` 的既有做法（这不是我们提的新规矩，是它自己已经有的）：

1. **绝对到期**：内部只存 `expires_at`，不存"还剩多少秒"。相对 TTL 只作为入参。
2. **`cmd_id` 幂等**：重放同 `cmd_id` 不复活已过期的消息，也不再刷新 `expires_at`。
3. **先落盘再发布**：进程重启后 `/dashboard` 的口径不变（不能重启就把未过期的丢了）。
4. **同 `source` 可 supersede**：后来的同 source 消息顶掉先前的（避免 S4 刷屏），或按 `id` 覆盖，二选一，写进文档。

**H-2（P0）**：`GET /dashboard` 增加 `external` 数组。

```jsonc
"external":[{"id":"hin-20261212-1","level":"info","text":"快递放门口了",
             "expires_at":"2026-12-12T17:02:11+08:00","source":"homeinfoserver"}]
```

`expires_at` 已过的不返回。渲染位置沿用现有 `alerts` 那块即可，不必新增版面。

**H-3（口径约束，非新接口）**：`/dashboard.todo.done` 的判定必须继续照 `mergePlan()`：
`done = (状态=="已完成")`，且 `种类=="记录" || 状态=="已记录"` 的不算待办。
我们接下来也读 DailyStack，会用**同一口径**，两边不能分叉（否则同一件事在屏上是"未完成"、在语音里是"已完成"）。

## 四、验收

```bash
# 1) 能发
curl -s -X POST http://192.168.5.100:10060/panel/notice \
  -H 'Content-Type: application/json' \
  -d '{"id":"t1","level":"info","text":"接口联调测试","ttl_s":60,
       "source":"homeinfoserver","cmd_id":"c1"}'
# 期望：{"ok":true,"expires_at":"..."}，且 expires_at 是绝对时间

# 2) 能读
curl -s http://192.168.5.100:10060/dashboard \
  | python3 -c 'import json,sys;print(json.load(sys.stdin).get("external"))'
# 期望：包含上面那条

# 3) 幂等：同 cmd_id 再发一次，expires_at 不应被刷新
sleep 30 && curl -s -X POST http://192.168.5.100:10060/panel/notice \
  -H 'Content-Type: application/json' \
  -d '{"id":"t1","level":"info","text":"接口联调测试","ttl_s":60,
       "source":"homeinfoserver","cmd_id":"c1"}'

# 4) 到期消失：60s 后再读
curl -s http://192.168.5.100:10060/dashboard \
  | python3 -c 'import json,sys;print(json.load(sys.stdin).get("external"))'
# 期望：空数组
```

## 五、通用要求

| # | 本服务缺口 |
|---|---|
| G-1 | `/health` 建议补 `version` 与 `tz`（有 version 才能判断屏端连的是哪一版） |
| G-2 | `expires_at` 请带时区偏移（`+08:00`），不要返回裸的本地时间字符串 |
| G-3 | 错误统一 `{"error":{"code","message"}}`；本单新增端点的失败码建议 `BAD_NOTICE` / `DUPLICATE_ID` |

## 六、不请求

- **不请求**允许外部直接改 `alerts` 或 `todo`（那是它的计算结果，不是外部数据）。
- **不请求**做卡片模板 / Markdown / 富文本。`text` 就是一行纯文本，渲染交给屏端现有样式。
- **不请求**双向通信（屏上点一下回传给 HomeInfoServer）。当前只需要"推得上去、看得见、会过期"。
