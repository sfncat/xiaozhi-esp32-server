# 需求单 · AirMonitor（10057）

> 收件方：AirMonitor owner（`workspace/AirMonitor/web_server/app.py`）
> 提出：HomeInfoServer　日期：2026-12-12　优先级：**P2**
> 已经接上了：`/api/forecast/latest` 已被我们接成 `get_weather` 的本地分支，是目前**唯一跑通**的收集链路

## 一、我们怎么用它

链路末端是一个**小模型**（当前 Qwen 系 4B/2B，端侧目标是 0.6B）。它不会算趋势，
给它一堆瞬时数值，它会自己编一个"比刚才好多了"。所以**判断要在服务端做完**，
我们只要"一句话 + 关键数值"。`/api/linkage/view` 已经这么干了（服务端算好 `advice`），这个方向是对的。

### S1 "今天空气怎么样"——现在答得像拍脑袋

```
用户    今天空气怎么样？
今天    插件取 /api/forecast/latest → 拿到若干数值 → 塞进 prompt
        小模型看到 "pm25: 12, pm10: 31, co2: 680" → 自己补一句"比昨天好一些"
问题    "比昨天好一些"是编的：没有任何历史对比数据进 prompt
期望    GET /api/summary?window=24h&node=auto → 服务端算好对比：
        {"text":"客厅 PM2.5 12，比昨天同时段降了 5，空气不错","level":"good","metrics":{...}}
回答    「客厅 PM2.5 是 12，比昨天这个时候降了 5，空气不错」
```

### S2 "客厅 PM2.5 多少"——数值在，趋势不在

```
用户    客厅 PM2.5 现在多少？
今天    /api/overview 有当前值，插件取回来直接播报 → 这一问目前能答对
但      「比一小时前呢？」就答不了：插件没有时间序列，小模型也不该自己算
期望    同一个 summary 端点，window=1h 即可覆盖
```

### S3 屏端要一行字

```
屏端    dashboard.air 需要一句人话（现在 homebrief 自己去上游凑）
期望    summary.text 直接可用 → 屏端、语音、飞书三处共用同一句话，口径不会分叉
```

### S4 换了个传感器，插件就崩了

```
今天    /api/history/{node}/{slug} 的两个路径参数是隐式约定
        插件里硬编码 "livingroom" / "pm25" → 换传感器 / 改房间名 = 改我们的代码
期望    GET /api/capabilities → {"nodes":[{"id":"livingroom","label":"客厅","slugs":[
          {"slug":"pm25","label":"PM2.5","unit":"µg/m³","period_s":60}, ...]}]}
        插件按 capabilities 动态生成，不硬编码
```

## 二、现状与证据

读码 `web_server/app.py`（约 678~1186 行，24 个路由）：

| 路由 | 用途 | 备注 |
|---|---|---|
| `/api/overview` | 当前值汇总 | 已在用 |
| `/api/history/{node}/{slug}` | 时间序列 | 路径参数是隐式约定 |
| `/api/forecast/latest` | 预报 | **已接成 `get_weather` 本地分支** |
| `/api/linkage/view` | 联动视图 | **已带服务端算好的 `advice`**，设计正确 |
| `/api/fresh_air` | 新风 | 未接 |

缺：一句话摘要、能力枚举。

## 三、需求

**A-1（P2）**：`GET /api/summary?window=1h|24h&node=auto` → **定长一句话 + 关键数值**

```jsonc
{"text":"客厅 PM2.5 12，比一小时前降了 5，空气不错",
 "level":"good|fair|bad",
 "metrics":{"pm25":12,"pm25_delta":-5,"pm10":31,"co2":680,"temp":22.4,"rh":48},
 "node":"livingroom","window":"1h","serverTime":"2026-12-12T16:40:00+08:00"}
```

要求：`text` 长度稳定（建议 ≤ 40 汉字），不带"根据数据""综上所述"这类元叙述——
它会被直接念出来。`text` 里的数字与 `metrics` 必须一致（我们可能只播报 `text`）。

**A-2（P2）**：`GET /api/capabilities` → 可用 `node` 与 `slug` 枚举（含 label、单位、采样周期）。
理由同上 S4：现在插件只能硬编码，换传感器就得改代码。

## 四、验收

```bash
curl -s 'http://192.168.5.100:10057/api/summary?window=1h&node=auto' | python3 -m json.tool
# 期望：text 非空且 <= 60 字；level ∈ {good,fair,bad}；metrics 里至少含 pm25 与 pm25_delta

curl -s http://192.168.5.100:10057/api/capabilities | python3 -c \
 'import json,sys;d=json.load(sys.stdin);print([n["id"] for n in d["nodes"]]);print(d["nodes"][0]["slugs"][:2])'
# 期望：节点列表与 slug（带 unit）可枚举

# 一致性：text 里的数字要能在 metrics 里找到
curl -s 'http://192.168.5.100:10057/api/summary?window=24h&node=auto' | grep -oE '[0-9]+' | head -3
```

## 五、通用要求

| # | 本服务缺口 |
|---|---|
| G-1 | `/health` 建议补 `version` 与 `tz` |
| G-2 | 时间字段带时区；`summary` 的 `window` 需明确是"滚动窗口"还是"自然窗口"（我们建议滚动） |
| G-3 | 错误体统一带 `code` |

## 六、不请求

- **不请求**改 `/api/linkage/view` 的 advice 逻辑（那套留在服务端是对的，别再往上层挪）。
- **不请求**新增告警规则 / 通知渠道（要推屏走 homebrief 的 `POST /panel/notice`，不是 AirMonitor 的事）。
- **不请求**历史数据导出（我们不建数据仓库，只读现算）。
