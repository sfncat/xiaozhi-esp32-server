# info-hub · HIS 信息中心旁路试点

> **定位：不接生产、不真实推送、不切旧链的旁路试点**（`docs/design/HIS信息中心统一接入与多消费方案-2026-12-17.md` 评审修订版 v2 §6）。
> SQLite 只是首期局部物化/查询索引，**不是生产真值库**；长期汇总层落点、生产端口/HA/通知接管仍待试点后另批。
> 纯 Python 标准库（无第三方依赖、无 Node/前端构建）。

## 1. 首期范围（已实现）

- **统一写入路径**（`InfoStore.ingest_snapshot` / `ingest_rolling`）：item + event + 源状态/提交序号同一事务；重放无变化不新建 event；失败保留上一份快照与水位，隔离错误并标 stale；绝不静默删数据。
- **两种同步语义**：
  - `snapshot`：声明权威 `scope`；完整快照成功后才提交；只有同一 scope 的权威全量才把缺失判为 tombstone；`complete=False`/畸形/scope 不一致整批拒收。
  - `rolling_window`：RSS/Atom 按 `guid`/`id`（缺失才用稳定 link）合并；滚出窗口**不删除**；同 key 内容修订不重置首次观察时间、不重复发新条目通知；缺稳定 id 隔离并报 `health_note`；缺发布时间不伪造；HTTP 304 成功无变化；DTD/ENTITY 拒绝；解析失败保留旧数据并标 stale。
  - `delta`：契约占位，首期配置校验直接拒绝（不可用）。
- **声明式配置白名单**：`kinds/sources/presets/consumers` 严格白名单校验；字段映射支持路径/常量默认/显式类型/时间格式转换、固定分页策略（`none`/`page` 且有完整性确认）；固定 shadow 触发器（`new_item`）；**不执行任意脚本/表达式/SQL/模板**；配置非法拒绝加载。
- **消费方权限**：Bearer 令牌来自环境变量（配置只写 `token_env`）；非管理消费方必须显式配置 `kinds/sources/fields` 白名单；查询/预设/自描述/新鲜度统一过滤；`sources` 非管理方不返回地址/原始错误；无权限返回 403、不返回内容。
- **只读查询契约**：有上限列表（1..50）+ `truncated` 标记；时间窗口口径明确（`overlap` 与 `point`，家用时区 +08:00）；排序带 `source/kind/id` 次级键；多源返回各自 freshness（`ok`/`stale`/`never_synced`/`error`，`rolling_window` 带已采集范围提示）；**无 events 流 / 无模式 C / 无写入接口**。
- **通知影子试算**：只写 `delivery_intents(status='shadow')`，不调 `notifier`/不发 HTTP/MQTT；过期条目不再生成影子通知。
- **固定语音只读入口**：`/api/info/voice/answer` 按 kind 的受限口语模板拼 ≤500 字回答，缺字段兜底；不动态把所有 kind 塞进提示词。

## 2. 首个可见效果

用受控样例跑本地只读页面：

```bash
bash info-hub/scripts/pilot-up.sh
# 脚本会：生成本地 run/pilot.env（600，随机令牌）→ 同步 samples 样例 → 起 127.0.0.1:10098
```

打开 <http://127.0.0.1:10098/>，粘贴终端打印的 `HIS_INFO_CONSOLE_TOKEN`（管理员）或 `HIS_INFO_HB_TOKEN`：

- 预设「近期展览」看到 **2 条** upcoming 展览（`ex-2026-000` 旧展被窗口过滤），按开始时间排序；
- 预设「最近文章」看到 RSS 样例的 **2 条**（缺稳定 ID 的第 3 条被隔离并体现在来源健康提示）；
- 「来源新鲜度」同时显示 `expo_pilot`（snapshot）与 `engineering_news`（rolling_window + 已采集范围提示）；
- 管理员令牌点「查看影子通知」看到 **2 条 shadow 意图**（无任何生产推送）；
- 所有查询走通用 `/api/info/query` 或 `/api/info/preset/{name}`，页面只做通用渲染，不认识业务字段。

> 这只是单机只读试点：**没有**写 HB/Pi、没有调飞书/control、没有改生产配置。

同一份数据已在两个通用消费端跑通（均为旁路试点、互不改旧契约）：

- **语音固定只读入口**：`main/xiaozhi-server/plugins_func/functions/query_info.py`（`query_info(category?, keyword?)` → InfoHub `/api/info/voice/answer`，Bearer 令牌从 `HIS_INFO_VOICE_TOKEN` 读，≤500 字 `RESPONSE`；不写业务字段/kind 逻辑）。本地已实调通返回「城市摄影年展；2026 深圳国际艺术展」；**230 生产测试已启用**（drop-in 注入 `HIS_INFO_VOICE_TOKEN`，`get_weather` + `query_info`）；1.7B 路由评测未达准入（见下），已做生产 WS 直连实测（样例展览/真实空气），仍待真人 134 语音回归。
- **HB 通用列表**：`HomeBrief/panel/app/info_feed.py` + `GET /panel/feed` + `GET /pilot/feed`（HB 只接一次 `/api/info/query`/`preset`/`kinds`，按 kind 字段提示/`card_fields` 通用渲染；Bearer 只用 `HB_INFO_HUB_TOKEN`，不让 console 令牌进 HB；**不改旧 `/dashboard`、`/kiosk` 与 Pi 路径**）。本地在 `http://127.0.0.1:10099/pilot/feed` 可看到同一个展览/文章条目。
- **his-console 只读卡**：`his-console/kinds/info_hub.py` 含 `info_hub`（健康/来源 freshness/条目数）与 `info_hub_items`（通用条目只读表，limit≤50；令牌走 `HIS_INFO_CONSOLE_TOKEN`、不回显）；生产测试实例 15 资源，两张卡均 `ok`。

## 3. 运行与测试

> **2026-12-17 生产测试已部署（旁路只读、可回退）**：230 `his-info-hub.service`（`127.0.0.1:10098`，env 令牌，DB `instances/info-hub/run/info.db`）；HB `/pilot/feed`、his-console `info-hub` 卡、语音 `query_info` 已接同一实例（详见 `deploy/vip100/README.md` §11/§11.1 与 `PROJECT_STATUS.md`）。**已追加真实只读源** `air_pilot`/`schedule_pilot`（AirMonitor/schedule-view 投影，生产 pending 当前 0 条），HB `/panel/feed?kind=空气` 与语音「查一下卧室空气」返回真实读数；样例展览/RSS 仍在。**尚未**接真实展览/活动/游戏、不真实推送、未纳管 mode=ha；1.7B 省略式问句路由仍受限。

```bash
# 只校验配置（不启动、不碰数据）
python3 info-hub/server.py --config info-hub/config.example.json --check-config

# 手动同步样例（DB 在 info-hub/run/info.db，run/ 不入库）
python3 info-hub/server.py --config info-hub/config.example.json --sync

# 起只读服务（默认 127.0.0.1:10098，令牌从环境变量取）
HIS_INFO_HB_TOKEN=... HIS_INFO_VOICE_TOKEN=... HIS_INFO_CONSOLE_TOKEN=... \
  python3 info-hub/server.py --config info-hub/config.example.json --serve

# 离线用例（纯标准库、无外网、无真实令牌）
main/xiaozhi-server/.venv/bin/python -m pytest info-hub/tests -q
```

### 1.7B 语音路由评测（2026-12-17）

- 脚本：`info-hub/scripts/voice_eval.py`（文本直连 222:20001，不改生产配置）；报告见 `info-hub/EVAL-voice-1.7b-2026-12-17.md`。
- 初次结论：`query_info` 直述展览/文章路由可用、JSON 100% 合法、P50 774ms；但组合 L2+L3+L6 78.6% < 85% 门槛（L4 多轮 0%、部分既有工具词与 ASR 错字未命中）。追加提示词规则 4 的对照更差，**不修改 `airmonitor-base-prompt.txt`**；工具描述保留「展览、文章、资讯」。
- **口径更正**：生产 `connection.py` 有裸 JSON 工具调用兜底，评测已计入（2026-12-17 17:1x 复跑）：L5 5/6（「把客厅电视打开」→ 只读 `query_info(category=空气, keyword=电视)`，无写副作用但答非所问），L3 3/4。**仍不达生产准入**；生产测试按「查一下…」显式说法使用，未切正式生产/未改提示词。详见 `EVAL-voice-1.7b-2026-12-17.md`。

### 接口（仅 GET）

| 路径 | 鉴权 | 用途 |
|---|---|---|
| `GET /health` | 公开 | 存活与 `mode=pilot-readonly` |
| `GET /` | 公开（页面壳） | 对照/试点只读页（数据接口仍需令牌） |
| `GET /api/info/query?kind=&source=&q=&window=&status=&sort=&order=&limit=` | 消费方令牌 | 统一有上限只读列表 + freshness + truncated |
| `GET /api/info/preset/{name}` | 消费方令牌 | 配置化预设（`upcoming_exhibitions` / `recent_articles` / `recent_collected`） |
| `GET /api/info/kinds` | 消费方令牌 | 可见 kind 字段提示/别名/模板 |
| `GET /api/info/sources` | 消费方令牌 | 可见来源新鲜度（非管理方隐藏地址/原始错误） |
| `GET /api/info/shadow-notices` | 仅管理令牌 | 影子通知意图（`status=shadow`，无副作用） |
| `GET /api/info/voice/answer?preset=...` | 消费方令牌 | 固定语音只读入口（模板 ≤500 字） |

`POST/PUT/DELETE` 一律 405 `READ_ONLY`；模式 C ingest 不存在。

## 3.1 真实只读源适配（代码/离线验证 + 230 生产测试已启用）

在受控样例之外，新增两个 **只读投影 connector**（示例模板 `info-hub/config.real-sources.example.json` 默认 `enabled:false`；**230 生产测试配置已启用**）：

| connector | 上游 | 保留语义 |
|---|---|---|
| `his_air_view` | `GET /api/view`（AirMonitor 只读视图；Bearer `token_env`，默认 `HIS_AM_TOKEN`） | 房间读数转 `kind=air` item：只输出上游已给的 CO2/PM2.5/温度/等级/advice（**不编造 AQI/湿度、不重算阈值**）；`source_ts` 作 measurement/updated 时间；上游缺 `air`/失败保留最后成功快照标 stale |
| `his_schedule_view` | `GET /api/schedule?scope=pending`（只读投影；Bearer `HIS_VIEW_TOKEN`） | 转 `kind=schedule`；`latest_seq` 存 source cursor 供对账；`projection:true` 时条目移出 pending 视图记 **`view_exit`**（不冒充 DS 删除）；沿用 schedule-view 既有「什么算待办」口径，不抓 SSE 帧 |

- 支持 `http_json`（既有）与这两个 connector 的通用 `token_env`（只写 env 名，不写 secret）与 `projection` 开关；配置白名单校验通过 `info-hub/config.real-sources.example.json --check-config`。
- **语音日期格式化**：`voice_template` 渲染把 ISO 时间转成「12月18日 / 12月18日 10:00」（不再直接念 `2026-12-18T10:00:00+08:00`）。
- **生产测试状态**：`air_pilot`/`schedule_pilot` 已启用（`projection:true`；schedule pending 当前空）；`query_info` 描述含「空气/待办」，并丢弃 `keyword == category` 与时间填充词（commit `d94ec804`）；语音「查一下卧室空气」实测返回真实 CO2/PM2.5/温度/等级/建议。
- 离线用例：`info-hub/tests/test_info_hub.py::RealSourceConnectorTests`（Air 投影/不编造字段/故障保旧 stale；Schedule `latest_seq`/`view_exit`/畸形保旧/语音日期格式）——全量 **12 passed / 11 subtests**。
- **生产测试落地（2026-12-17 17:0x，230，可回退）**：`/etc/his-info-hub.env` 已注入 `HIS_AM_TOKEN`/`HIS_VIEW_TOKEN`（备份 `.bak-20261217-preRealSources`），生产 `config.json` 已加 `air`/`schedule` kinds、`air_pilot`/`schedule_pilot`（`enabled:true`、`projection:true`）、presets 与消费方白名单（备份 `config.json.bak-20261217-preRealSources`，代码/配置打包备份 `/home/kali/info-hub-backup-20261217-preRealSources.tgz`）；`his-info-hub` active，sources `air_pilot=ok(1)`、`schedule_pilot=ok(0)`，4/4 ok。仅真实只读源回退：恢复上述 config/env 备份并重启 `his-info-hub`；全量回退见 `deploy/vip100/README.md` §11。**未纳管 mode=ha / 212 无副本 / 非生产切流。**

## 4. 配置与样例

- `config.example.json`：声明 `exhibition`/`article` kinds、`expo_pilot`（受控展览 JSON snapshot，字段名/时间格式与契约不同，验证声明式映射）与 `engineering_news`（受控 RSS rolling_window）、3 个预设、3 个消费方（`hb`/`voice`/`console`，令牌只写环境变量名）。
- `samples/exhibitions.json`：受控结构化展览快照（3 条，1 条过期用于窗口过滤，explore 映射/时间格式/shadow 过期跳过）。
- `samples/engineering_news.xml` / `.atom.xml`：受控 RSS/Atom 样例（含缺稳定 ID 隔离样例、缺发布日期由用例覆盖）。
- 第二同 kind 源只加配置的验证在 `tests/test_info_hub.py::SnapshotTests::test_mapping_and_page_pagination_config_only`（不同字段路径/时间格式/`page` 分页 `has_more_path`，以及分页部分失败保旧）；**不改任何消费端或 connector 代码**。

## 5. 开发纪律

1. **旁路试点**：不改生产服务/不推 HB/Pi/飞书/小智、不启动真实推送；不把 `info-hub` 写进生产 unit/端口台账前须另行批准（10098 仅是本地候选）。
2. **零依赖**：只用 Python 标准库 + `sqlite3`；不引 pip 包、不加 Node/前端构建。
3. **凭据**：令牌只走环境变量（配置只写 `token_env` 名字）；`info-hub/run/`（DB、本地 env）不入库、不提交；样例不得含真实令牌/真实源地址。
4. **配置不可越权**：只用白名单 engine；非法配置加载时拒绝、不替换运行中有效配置；源配置不能提高推送等级/扩大可见性；不执行任意脚本/表达式/SQL/模板。
5. **写入纪律**：所有 connector 走统一写入路径；快照必须声明 scope 且完整才提交；不完整/畸形/失败保留旧快照与水位；`rolling_window` 滚出 ≠ 删除；无可靠版本不冒充 delta；通知只 shadow。
6. **权限默认拒绝**：非管理消费方必须显式 source/kind/字段白名单；查询/预设/kinds/sources/voice 同一授权过滤；`sources` 对非管理方不返回地址/凭据引用/原始错误。
7. **范围边界**：不做事件流/游标分页/模式 C/通知切流/跨源比价/历史归档/HA 生产化；生产切换前另验（见设计文档 §6）。
8. **测试**：任何行为改动补离线用例；提交前跑 `info-hub/tests` 与根仓 `main/xiaozhi-server` 基线；文档/索引/`PROJECT_STATUS.md` 同批更新。

## 6. 尚未实现（后续阶段，按设计文档另批）

- `delta` connector（契约占位）、事件流/独立消费位点、模式 C 统一 ingest；
- 真实通知接管/单发送者切换/投递意图账本（目前只 shadow）、跨源比价迁移、历史归档；
- 既有源（日程/空气/展览飞书全量分页/游戏当前目录/活动摩天轮）正式迁移与本服务的兼容壳切换；
- SQLite 生产化/HA 恢复点演练、端口台账登记、生产部署件；
- 固定语音入口的 1.7B 真机评测/现网配置启用（插件 `query_info` 与本地 REST 联调已做）；
- HB 通用列表的正式展示区/终端级路由（目前是旁路 `/pilot/feed` 与 `/panel/feed`，未进 `/dashboard`/`/kiosk`，Pi 旧路径不动）；
- `his-console` 的 InfoHub 源健康/条目只读卡已接入示例配置（`kind: info_hub`，生产测试已接 230 实例；条目浏览卡待做）。
- 真实展览/活动/游戏源接入（飞书全量分页/游戏当前目录未验）；`his_air_view`/`his_schedule_view` 已在 230 生产测试启用（见 §11.1）。
