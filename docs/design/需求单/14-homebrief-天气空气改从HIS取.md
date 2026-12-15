# 需求单 · HomeBrief 天气/空气改从 HIS 取（AM 直连收敛）

> 收件方：HomeBrief owner（`workspace/HomeBrief`，部署副本 `230:/home/kali/runspace/homebrief/panel`）
> 提出：HomeInfoServer　日期：2026-12-15　优先级：**P1**
> 编号：**S-7 / S-8**（本单只管 HB 侧改造；编号接 11 号单的 S-1~S-6）
> 依据：`docs/design/角色定位与消息统一规范-2026-12-14.md` §8.3 前置 1、§2 硬规矩 ①②
> 性质：本单**只给接口契约与改造要求**，不改你们的代码。你们按自己仓库的流程排期。
> **我们这边的端点已经上线并实测通过**（2026-12-15 11:05，231 `192.168.5.231:10071`），可以立即联调。

---

## 一、为什么有这单

规范 §8.3 的目标形态是 `HB ← HIS ← 服务`：展示层不该自己连业务上游。
HomeBrief 现在**直连 AirMonitor**（`10057`）拿天气、空气、联动建议。

这跟 DailyStack 那条线**性质完全不同**，请注意区分：

| 上游 | 直连状态 | 撤除的前置 |
|---|---|---|
| **DailyStack** | **死的** —— 令牌从未配置，`configured:false`，屏上待办长期 `null` | **无**，可立即撤（12 号单） |
| **AirMonitor** | **活的** —— `state:ok`，feeds 三项全 ok，屏上天气/空气一直有值 | **有** —— 等本单的 HIS 视图（**现已交付**） |

所以：**今天先别删 `AirMonitorClient`**。等你们切到 HIS 视图、确认屏上显示一致后再删。
本单交付后，AM 这条线的**前置已经具备**。

## 二、我们这边已经上线的东西

### 端点

| 项 | 值 |
|---|---|
| 地址 | `http://192.168.5.231:10071` |
| unit | `his-airmonitor-view.service`（231，active + enabled，NRestarts=0） |
| 端口登记 | ✅ `10071\|tcp\|his-airmonitor-view\|0.0.0.0\|home-b`（已入 230 的 `ha-ports.registry`） |
| 读令牌 | 环境变量 `HIS_AM_TOKEN`，**不入库**。我们提供一枚独立的只读令牌 |
| 实测 | 230 → 231 跨机 `/api/view` = **200**，三个 feed 全 `ok` |

### 端点清单

| 端点 | 鉴权 | 返回 |
|---|---|---|
| `GET /health` | 公开 | 健康 + 三个 feed 的状态（`ok`/`stale`/`error`/`idle`） |
| `GET /api/view` | Bearer | **聚合视图**（下面 S-7 的契约） |
| `GET /api/weather` | Bearer | 只取天气 |
| `GET /api/air` | Bearer | 只取空气 + 联动建议 |

### 鉴权三态（实测）

```bash
V=http://192.168.5.231:10071
curl -s -o /dev/null -w "%{http_code}\n" $V/health                              # 200（公开）
curl -s -o /dev/null -w "%{http_code}\n" $V/api/view                            # 401（无令牌）
curl -s -o /dev/null -w "%{http_code}\n" -H "Authorization: Bearer wrong" $V/api/view   # 401（错令牌）
curl -s -o /dev/null -w "%{http_code}\n" -H "Authorization: Bearer $TOKEN" $V/api/view  # 200（真令牌）
```

**未配置令牌 → 503 fail-closed**（我们不静默放行），错误体统一 `{"error":{"code","message"}}`。

## 三、HB 侧要做什么

### S-7 新增 HIS 视图客户端，替换 `AirMonitorClient` 的直连

在 `panel/app/upstreams.py` 里加一个 `HisViewClient`，**照搬你们现有 `AirMonitorClient` 的降级纪律**
（TTL 缓存 + stale + 单 feed 失败不拖垮其它 feed）——**我们不重造这套语义**。

要点：

1. **base URL 配置化**：读环境变量，例如 `HB_HIS_VIEW_URL`（默认 `http://192.168.5.231:10071`）。
   不要写死在代码里。
2. **令牌只读环境变量**：例如 `HB_HIS_AM_TOKEN`。**不进代码、不进 `panel.json`、不进仓库**。
   令牌没配 → 视为该 feed 不可用（返回 `None`），**不是** 503 崩整个 dashboard。
3. **输出 shape 与现在的 `dashboard.weather` / `dashboard.air` 保持同构** ——
   这样 `kiosk.js` **一行都不用改**，屏端渲染逻辑完全复用。

我们给的 `/api/view` 返回（实测真实数据）：

```jsonc
{
  "ok": true,
  "version": "1",
  "name": "his-airmonitor-view",
  "serverTime": "2026-12-15T11:05:16+08:00",
  "tz": "+08:00",
  "source": "homeinfoserver:airmonitor-view",

  "weather": {
    "today":    { "date": "2026-12-15", "high": 22, "low": 15, "text": "多云",
                  "precip": 0,  "precip_mm": 0.0 },
    "tomorrow": { "date": "2026-12-16", "high": 20, "low": 18, "text": "小雨",
                  "precip": 60, "precip_mm": 0.0 },
    "source": "airmonitor",
    "source_ts": 1797285640
  },

  "air": {
    "bedroom": { "co2": 475, "pm25": 21, "temp": 22.3, "level": "优" },
    "source": "airmonitor",
    "source_ts": 1797303868,
    "linkage": {
      "advice": "可开窗通风",
      "ventilation": "optional",
      "comfort_space": true,
      "temp_suitable": true,
      "reasons": ["室外 18.0℃ 低于室内 21.9℃，可开窗降温",
                  "天气「晴」适宜自然通风"],
      "outdoor_weather": { "temperature": 18.0, "text": "晴" },
      "source_ts": 1797303126
    }
  },

  "upstreams": {
    "weather":  { "state": "ok", "ok": true, "age_s": 12, "err": null },
    "air":      { "state": "ok", "ok": true, "age_s": 12, "err": null },
    "linkage":  { "state": "ok", "ok": true, "age_s": 12, "err": null }
  }
}
```

**字段对照表**（我们 → 你们现在直连 AM 时的输出）：

| 我们的路径 | 你们现在 `map_*` 的输出 | 屏端读法 |
|---|---|---|
| `weather.today` / `weather.tomorrow` | `map_forecast()` 的 `today` / `tomorrow` | `kiosk.js` `weatherLines(d.weather, …)` |
| `air.bedroom.{co2,pm25,temp,level}` | `map_overview()` 的 `bedroom` | `kiosk.js` `d.air.bedroom` |
| `air.linkage` | `map_linkage_view()` 的返回值 | `kiosk.js` `d.air.linkage` |

**所以：你们的 `map_forecast()` / `map_overview()` / `map_linkage_view()` 三个映射函数在切到本服务后
不再需要** —— 口径我们在服务端做完了（见下）。

### S-8 口径在服务端做完，撤掉客户端的映射与阈值

这是本单的核心，不是可选优化。

**我们这边已经做完的**（照搬你们对 AirMonitor 的既有纪律：等级口径全在 `levels.py`，面板不复制阈值）：

| 事项 | 谁算 | 说明 |
|---|---|---|
| 空气等级文案（优/良/预警/危险） | **AirMonitor 上游的 `ratings`** | 上游没给时才用 `level` 整数兜底映射；我们**不重算阈值** |
| 通风建议（`advice`） | **AirMonitor 现算的 `assessment.advice`** | 我们**不自己拼解释** |
| `reasons` | **上游给的**，截前 2 条 | 屏端只显示这么多 |
| 温度/降水数值 | 上游原值 | `precip_mm` 保留 1 位小数（与你们现在的 `map_forecast` 同款） |

**所以你们撤掉 `AirMonitorClient` 时，这三样一起撤**：

```
panel/app/upstreams.py
  ├─ class AirMonitorClient            ← 整段删（:199~281）
  ├─ def map_forecast                   ← 删（:47~78）
  ├─ def map_overview                   ← 删（:80~113）
  ├─ def map_linkage_view               ← 删（:146~167）
  ├─ AIRMONITOR_URL                     ← 删（:23）
  ├─ _BEDROOM_NODE                      ← 删（:35）
  └─ LEVEL_TEXT                         ← 删（:33）  ← 等级口径不留在面板
```

> ⚠️ **但 `class _Cache`（`:191`）和 `def _state()`（`:170`）不能删** ——
> 它们被 `AirMonitorClient` 共用，但**你们的 `HisViewClient` 也会用同一套**。
> 照搬过来即可，**别重新造一套缓存**。

**改造顺序很重要**（别反）：先加 `HisViewClient` → 切 `main.py` 的取数 → 确认屏上显示正常 → **最后**删上面那三段。

### 配套改动清单

| 文件 | 位置 | 改什么 |
|---|---|---|
| `panel/app/upstreams.py` | 新增 | `HisViewClient`（TTL + stale + 令牌从环境变量读） |
| `panel/app/upstreams.py` | `:23` `:33` `:35` | 删 `AIRMONITOR_URL` / `LEVEL_TEXT` / `_BEDROOM_NODE` |
| `panel/app/upstreams.py` | `:47~78` `:80~113` `:146~167` | 删三个 `map_*` 映射函数 |
| `panel/app/upstreams.py` | `:199~281` | 删 `class AirMonitorClient` |
| `panel/app/upstreams.py` | `:191` `:170` | **保留** `_Cache` / `_state()` |
| `panel/app/main.py` | `:57` | import 行：`from .upstreams import AirMonitorClient, DailyStackClient` → 改成 import 你们的新客户端 |
| `panel/app/main.py` | `:248~253` | `airmonitor.weather()` / `airmonitor.air()` / `airmonitor.linkage()` → 改成读新客户端 |
| `panel/app/main.py` | `:213` | `/health` 的 `upstreams` 段：`airmonitor` → 报 HIS 视图状态（同时按 11 号单 S-5 报 `his_view`） |
| `panel/app/web/app.js` | `:689` | `labels` 里的 `airmonitor` 键 → 改成 `his_view`（不补的话设置页显示原始 key） |
| `panel/README.md` | AM 相关行 | 文档残留清理 |

> **行号以 2026-12-15 11:00 在 230 上的部署副本为准**，你们按自己仓库的实际行号对。

## 四、验收（你们自己跑）

```bash
# 1. HIS 视图可达（先确认我们这边是好的）
V=http://192.168.5.231:10071
curl -s $V/health | python3 -m json.tool | head -20
# 期望：ok=true，upstreams 三个 feed 都是 state=ok

# 2. 带令牌取视图
curl -s -H "Authorization: Bearer $HB_HIS_AM_TOKEN" $V/api/view \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print(json.dumps(d.get('air'),ensure_ascii=False,indent=2))"
# 期望：bedroom 三个数值有值，linkage.advice 有值

# 3. 你们的 dashboard 确实改成了走 HIS
curl -s http://192.168.5.100:10060/dashboard \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print('weather=',json.dumps(d.get('weather'),ensure_ascii=False)[:200]);print('air=',json.dumps(d.get('air'),ensure_ascii=False)[:200])"
# 期望：weather 和 air 都有值（形状与改之前一致）

# 4. /health 不再报 airmonitor 直连
curl -s http://192.168.5.100:10060/health | python3 -c "import json,sys;print(json.dumps(json.load(sys.stdin).get('upstreams'),ensure_ascii=False,indent=2))"
# 期望：有 his_view 段，没有 airmonitor 直连段

# 5. 残留检查：AM 直连代码删干净了
grep -n "AirMonitorClient\|HB_AIRMONITOR_URL\|map_forecast\|map_overview\|map_linkage_view" panel/app/
# 期望：无命中

# 6. 共用工具没被误删（误删 → 屏上天气/空气当场崩）
grep -n "class _Cache\|def _state" panel/app/upstreams.py
# 期望：两个都还在

# 7. 屏端真的显示出来了
curl -s http://192.168.5.100:10060/dashboard \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print('weather.today=',(d.get('weather') or {}).get('today'))"
# 期望：不是 null
```

**故障注入（建议你们也做一次）**：把 `HB_HIS_AM_TOKEN` 改成错的值 →
`/dashboard` 的 `weather` / `air` 应为 `null` 或 stale，**屏端不崩**，
其他模块（待办、通知、设备）不受影响。

## 五、通用要求（G-1~G-4）

| # | 要求 | 本服务现状 |
|---|---|---|
| G-1 | `/health` 带 version | ✅ 我们的 `/health` 带 `version`；**你们自己的 `/health` 目前没有** `version` 字段（实测顶层键只有 `ok / config_rev / mqtt_connected / ota_plan_rev / upstreams / ts`），改 `upstreams` 段时顺手补上是好事 |
| G-2 | 时间带时区 / epoch | ✅ `serverTime` / `source_ts` 均带 `+08:00` 偏移或 epoch 毫秒/秒整数 |
| G-3 | 错误体统一 | ✅ `{"error":{"code","message"}}`，code 大写蛇形（`UNAUTHORIZED` / `NOT_FOUND` / `TOKEN_NOT_CONFIGURED`） |
| G-4 | 端口登记 | ✅ `10071` 已登记台账 |

## 六、不请求

- **不请求**你们支持写天气/空气 —— HIS 侧只做**只读**，写操作一律仍走 AirMonitor 自有端。
- **不请求**你们改屏端渲染 —— 输出形状与现在同构，`kiosk.js` 不用动。
- **不请求**你们现在就删 `AirMonitorClient` —— **本单交付后前置已具备，但请按 S-8 的顺序**：
  先切、后确认、再删。**反序会让屏上天气/空气直接没数据**（这条与 DailyStack 那条线相反，
  DS 直连是死的所以能直接撤，AM 直连是活的所以有顺序要求）。
- **不请求**你们把令牌写进代码或配置文件 —— 只走环境变量。
- **不请求**双向通信 —— 屏上点一下回传给 AirMonitor 不在这次范围。

## 七、与 11 / 12 号单的关系

**三份单子可以合并成一次改造**，要动的文件是同一批：

| 单号 | 范围 | 前置 | 撤除顺序要求 |
|---|---|---|---|
| `11-homebrief-日程改从HIS取.md` | 待办 → HIS（`10069`） | ✅ 已交付 | 无（DS 直连是死的） |
| `12-homebrief-撤除DailyStack直连.md` | 撤 `DailyStackClient` + 清理残留 | ✅ 无前置 | 无 |
| **本单**（14） | 天气/空气 → HIS（`10071`） | ✅ **已交付（本单）** | **有**：先切后删 |

合并做的时候建议顺序：

1. 加两个 HIS 客户端（`10069` 日程 + `10071` 天气/空气）
2. 切 `main.py` 取数
3. **确认屏上显示与现在一致**
4. 再删 `DailyStackClient`（无风险）+ `AirMonitorClient`（此时才安全）

---

**附：我们这边为这次对接做的准备（已完成，不依赖你们）**

- HIS AirMonitor 只读视图服务已上线（`his-airmonitor-view.service`，active + enabled）；
- 端口已登记台账（`10071|tcp|his-airmonitor-view|0.0.0.0|home-b`）；
- **28 个离线用例**全绿（映射口径、TTL 命中/过期、stale 降级、单 feed 失败隔离、鉴权三态、错误码、时间带时区偏移）；
- 真实上游实测：三个 feed 全 `ok`，映射结果与你们现在直连 AM 的输出**逐字段一致**；
- 跨机实测：230 → `192.168.5.231:10071` = **200**；
- **本视图不持 AirMonitor 凭据**（上游三个端点免 token），HB 拿到的是一枚独立的只读令牌。

**本单不阻塞我们**：HIS 侧不依赖 HB 改造；语音侧（`get_weather` 等插件）互不影响。
