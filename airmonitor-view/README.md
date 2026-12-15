# airmonitor-view · HIS 侧 AirMonitor 只读视图

> 定位：**HIS 侧只读适配器**（模式 B），在 `docs/design/角色定位与消息统一规范-2026-12-14.md`
> §8「HB ← HIS ← 服务」里承担**前置 1**。这是 12 号单里「撤 `AirMonitorClient`」的**唯一前置**。

## 为什么需要它

HomeBrief 现在**直连 AirMonitor**（`10057`）拿天气/空气/联动建议。这条链路是**活的**——
屏上天气和空气一直有值（`/health` 的 `airmonitor.state=ok`，feeds 三项全 ok）。

按规范，目标形态是 `HB ← HIS ← 服务`：展示层不该自己连业务上游。所以 HIS 侧
先提供一个只读视图，HB 侧再把 `AirMonitorClient` 换成读这个视图。

**本服务是前置，不是替换。** 上线它不改变 HB 的任何行为；HB 切换之后才撤直连。

## 数据来源与口径

上游是 AirMonitor（本体在 home-a/home-b，VIP `192.168.5.100:10057`），只读三个**免 token**端点：

| 上游端点 | feed | 屏端消费面 | 映射函数 |
|---|---|---|---|
| `/api/forecast/latest?days=2` | `weather` | 今日/明日 最高最低温、天气、降水 | `map_forecast()` |
| `/api/overview` | `air` | 卧室 CO2 / PM2.5 / 温度 / 等级 | `map_overview()` |
| `/api/linkage/view?node=auto` | `air.linkage` | 天气联动建议（可开窗通风等） | `map_linkage()` |

**核心纪律：口径在服务端做完，展示层不复制。**

- 等级文案取自上游 `ratings.air`（上游没有时才用 `level` 整数兜底映射）
- 通风建议取自上游现算的 `assessment.advice`，本服务**不重算阈值、不自己拼解释**
- `reasons` 截前 2 条（屏端只显示这么多）

这条纪律的来源是 HomeBrief 对 AirMonitor 的既有约定：**等级口径全在 AirMonitor 的 `levels.py`，
面板不复制任何阈值。** 本服务继承它。

输出 shape 与 HB 现在的 `dashboard.weather` / `dashboard.air` **保持同构**，
这样 HB 侧切换时屏端（`kiosk.js`）一行都不用改。

## 降级纪律

照搬 HomeBrief `upstreams.py` 的语义：

- **TTL 缓存**（默认 15s）：屏端 30s 轮询不会反复打上游。
- **上游失败** → 沿用**最后一次成功值**并标 `stale=true` + `age_s`；**从未成功过** → 该 feed 为 `null`。
- **单个 feed 失败不拖垮其它 feed**（联动建议挂了 → 空气照常显示，只是没有角标）。
- `/health` 里每个 feed 单独报状态：`ok` / `stale` / `error` / `idle`。

## 端点

| 端点 | 鉴权 | 说明 |
|---|---|---|
| `GET /health` | 公开 | 健康检查 + 三个 feed 的状态 |
| `GET /api/view` | Bearer | 聚合视图（weather + air + linkage + upstreams） |
| `GET /api/weather` | Bearer | 只取天气 |
| `GET /api/air` | Bearer | 只取空气 + 联动建议 |

令牌从环境变量读（`token_env`，默认 `HIS_AM_TOKEN`），**不写进 config.json**。
**未配置令牌 → 503 fail-closed**，与 HB 的 notice 端点同纪律。

## 配置

见 `config.example.json`：

```json
{
  "listen_host": "0.0.0.0",
  "port": 10092,
  "token_env": "HIS_AM_TOKEN",
  "upstream_base": "http://192.168.5.100:10057",
  "node_id": "bedroom-air",
  "ttl_s": 15.0,
  "timeout_s": 3.0
}
```

- `upstream_base`：AirMonitor 地址（可配；VIP 或直连 `.230` 都可）
- `node_id`：取哪个节点的空气数据，默认 `bedroom-air`（与 HB 的 `HB_AIR_NODE` 默认值一致）
- `ttl_s` / `timeout_s`：缓存与超时

## 部署（vip100 / home-a）

> **2026-12-15 迁到 vip100**：端口 `10071 → 10092`，与 HomeBrief / AirMonitor 同机；
> 231 上的旧 unit 已 `disable --now`（文件保留可回退）。部署件见 `deploy/vip100/`。

- 代码：`/home/kali/runspace/homeinfoserver/airmonitor-view/`
- 配置：`/home/kali/runspace/homeinfoserver/instances/his-airmonitor-view/config.json`
- 端口：`10092`（已登记 230 的 `/etc/ha-ports.registry`，`home-a`）
- unit：`his-airmonitor-view.service`（`active` + `enabled`）
- 凭据：`/etc/his-am-view.env`（600 root:root），只放 `HIS_AM_TOKEN=...`
- 消费方：HomeBrief 已改 `HB_HIS_VIEW_URL=http://127.0.0.1:10092`

```bash
# 部署现场
sudo -n systemctl restart his-airmonitor-view.service
curl -s http://127.0.0.1:10092/health
curl -s -H "Authorization: Bearer $HIS_AM_TOKEN" http://127.0.0.1:10092/api/air
```

## 测试

```bash
cd airmonitor-view && python -m pytest tests -q
```

28 例离线用例：映射口径、TTL 命中/过期、stale 降级、单 feed 失败隔离、
鉴权三态（公开/401/503 fail-closed）、错误码、时间带时区偏移。**不联网**，上游用假 fetcher 打桩。

## 与 HB 的关系

本服务上线**不改变 HB 任何行为**。HB 侧要做的是：

1. 把 `AirMonitorClient` 的直连换成读本服务（新增 HIS 视图客户端）
2. 确认屏端显示与现在一致
3. 稳定后再删 `AirMonitorClient` + `HB_AIRMONITOR_URL`

**HB 侧改造前不要删 `AirMonitorClient`** —— 它现在是活的，删了屏上天气/空气直接没数据。
（与 DailyStack 那条线不同：DS 直连是死的，AM 直连是活的。）
