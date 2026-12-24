# info-hub · HIS 信息中心（正式生产，HA 纳管）

> **定位：正式生产（2026-12-18 转正）。** 统一查询 + 受控投递闸门；四路通知推送（展览/速报/游戏/摩天轮）已全量接管、走唯一出口 `notifier.publish()`；服务 `mode=ha`，随 VIP 在 230/212 双机启停。
> 七路真实源在线（飞书展览/活动/游戏 + AirMonitor 空气 + schedule-view + 天气预报 + 摩天轮折扣演出；样例源已下线）。查询侧是只读列表契约（无游标分页/`delta`）+ **变更门铃** `GET /api/info/events`（SSE，帧只当闹钟、内容回拉快照）；**通知投递闸门已全量接管四路推送**（独立令牌 `POST /api/info/deliver`，内容指纹去重 + 唯一出口 `notifier.publish()`）；**fact 事件接入已上线真发**（`POST /api/info/fact`，2026-12-18 签认契约，首批 route50 netwatch）。
> **`1.6.3`（2026-12-23）**：投递去重指纹加入**投递日**——相对 TTL 卡（活动速报/摩天轮等正文跨天不变的卡）同一天内重跑仍去重，跨天允许重发续期（HB 同 id 覆盖）；修复「首日发过一次后每天 already_sent、HB 卡到期后一张不剩」。同日白名单放行 `motianlun:drop:*`（摩天轮当日折扣加大/降价红卡）；活动速报今日开票与今日/周末卡、摩天轮折扣加大卡走 HB 的 `level=red` 高优先级（详见 `feishu/README.md`、`motianlun/README.md`）。**`1.6.2`（2026-12-22）**：流水「发出」行与管理接口 `GET /api/admin/timeline?channel=out` 补 `notice_type`（按通知 id 前缀推断类别：展览 / 活动速报 / 摩天轮 / 游戏 / 空气 / 日程；认不出回退「通知」）；HISC 流水页发出栏按类别分组并显示。**`1.6.1`（2026-12-21）**：信息源显示名称/别名可编辑（`source.display_name`，HISC 接入页「改名称」）；令牌签发主体、消费方可看来源、源令牌列表、条目/流水/问题列表都优先显示编辑后的名称，内部 ID 仍做键。**`1.2.0`（2026-12-19 22:04 已上线生产，提交 `aa6077f9`）**：变更门铃 + 上游变更订阅（`source.wake`，待办秒级跟进）+ 新增两路真实源——`weather_view`（天气预报，读空气视图 `/api/weather`）与 `shows_motianlun`（摩天轮折扣演出，读 `motianlun/notifier.py` 落的快照）——共七路；空气条目 `attributes.linkage` 原样透传（开窗高亮 / reasons / 室外天气角标）。**首个终端消费方 HomeBrief 于 2026-12-20 接入**（`/dashboard` 数据 + 变更门铃）；预设名与消费方白名单从此是对外契约——已登记消费方、稳定性承诺与确认记录见对接指南 §11，纪律见 §5 第 9 条。
> SQLite 是局部物化/查询索引 + 投递账本 + 源水位，**恢复点由 HA datasync 管理**（不 rsync 活库/WAL）；长期汇总层落点仍是首期边界外的待拍板项。
> 纯 Python 标准库（无第三方依赖、无 Node/前端构建）。入 HA 的运维步骤见 `docs/design/InfoHub入HA纳管交接单-2026-12-18.md`。

## 1. 首期范围（已实现）

- **统一写入路径**（`InfoStore.ingest_snapshot` / `ingest_rolling`）：item + event + 源状态/提交序号同一事务；重放无变化不新建 event；失败保留上一份快照与水位，隔离错误并标 stale；绝不静默删数据。
- **两种同步语义**：
  - `snapshot`：声明权威 `scope`；完整快照成功后才提交；只有同一 scope 的权威全量才把缺失判为 tombstone；`complete=False`/畸形/scope 不一致整批拒收。
  - `rolling_window`：RSS/Atom 按 `guid`/`id`（缺失才用稳定 link）合并；滚出窗口**不删除**；同 key 内容修订不重置首次观察时间、不重复发新条目通知；缺稳定 id 隔离并报 `health_note`；缺发布时间不伪造；HTTP 304 成功无变化；DTD/ENTITY 拒绝；解析失败保留旧数据并标 stale。
  - `delta`：契约占位，首期配置校验直接拒绝（不可用）。
- **声明式配置白名单**：`kinds/sources/presets/consumers` 严格白名单校验；字段映射支持路径/常量默认（空串同样回落）/显式类型/时间格式转换（含 `epoch_unit: ms` 毫秒时间戳）/`map`+`fallback` 枚举归一/字典链接字段提取、固定分页策略（`none`/`page` 且有完整性确认）；固定 shadow 触发器（`new_item`）；**不执行任意脚本/表达式/SQL/模板**；配置非法拒绝加载。
- **真实飞书只读源**：`feishu_bitable`（多维表全量分页 + `total` 核对，展览）、`feishu_docx_culture`（活动速报 docx 薄适配器）、`feishu_docx_games`（nx2android 游戏全表快照）——凭据只从 `FEISHU_APP_ID`/`FEISHU_APP_SECRET` 环境变量读，资源 ID 只在部署配置。
- **周期刷新 + 上游订阅**：服务后台调度线程按每个 enabled source 的 `poll_every_s`（默认 900s）同步；失败只标该源 stale，不影响其它源。配了 `wake` 的源另起一条订阅线程连上游 SSE（如 schedule-view `/api/schedule/events`），**帧只当闹钟**——一有变更帧就立刻拉快照，不等下一个轮询点；订阅断了只影响快慢、不影响对错（轮询兜底仍在；续传游标取本源 cursor 的 `latest_seq`，连上/断线都补拉一次）。
- **消费方权限**：Bearer 令牌来自环境变量（配置只写 `token_env`）；非管理消费方必须显式配置 `kinds/sources/fields` 白名单；查询/预设/自描述/新鲜度统一过滤；`sources` 非管理方不返回地址/原始错误；无权限返回 403、不返回内容。
- **只读查询契约**：有上限列表（1..50）+ `truncated` 标记；时间窗口口径明确（`overlap` 与 `point`，家用时区 +08:00）；排序带 `source/kind/id` 次级键；多源返回各自 freshness（`ok`/`stale`/`never_synced`/`error`，`rolling_window` 带已采集范围提示）；**无模式 C / 无写入接口**。
- **变更门铃 `GET /api/info/events`（2026-12-19，`1.2.0`）**：SSE 长连接，形态/语义对齐 schedule-view `/api/schedule/events`。先 replay `seq > since` 再 tail；`event: change` 的 `id` 是 `events.seq`，`data` 只有 `seq/source/kind/op/observed_at`（**不带 item_id / 标题**，内容一律回拉 `/api/info/query`）；`ready` 帧的 `cursor` 是本连接已送到的最大 seq，断线拿它续传；单批超过 256 条发 `gap` 并断开，游标领先本机水位（HA 漂到库更小的那台）也发 `gap`；30s `: ping` 保活、10 分钟 `bye` 轮换；并发长连接上限 32（超出 503 `TOO_MANY_STREAMS`）。`/api/info/query` 的返回带全局水位 `latest_seq`：**先取快照、再用它的 `latest_seq` 开订阅**（IH 先读水位再读条目，至多多拉一次、不会漏）。非管理消费方只收到自己 source/kind 白名单内的事件；连接可用 `?source=a,b&kind=x,y` 在白名单内再收窄（空气源 15s 一变，只关心待办的连接不必被它吵）。`events` 表只服务续传、没有别的读者，按 `server.events_retention_days`（默认 30 天，0 = 不清理）每日清一次；`since` 之后那段已被清掉时发 `gap(replay_expired)` 而不是假装追平。**门铃只做唤醒，不是可重放事件流**。
- **天气 + 摩天轮只读投影（2026-12-19，`1.2.0`）**：`his_weather_view` connector 读 airmonitor-view `/api/weather`，`today` / `tomorrow` 原样透传（视图降级时带 `stale: true`），**单独成源**——天气挂了只标它 stale，房间读数照常；摩天轮走现成的 `http_json` connector 读 `motianlun/notifier.py` 真跑时落的 `run/shows-snapshot.json`（不另写抓取代码），kind 复用 `show`、source 为 `shows_motianlun`，**两源各留各的事实**：让位给飞书速报的场次也进，只带 `attributes.yield_to_feishu=true` + `feishu_price`，裁决规则仍只在适配器一份；适配器抓取不完整就不落快照（IH 只认完整快照，半截列表会被当成「其余都下架了」）。
- **通知投递闸门（已全量接管）**：四路推送经独立令牌 `POST /api/info/deliver` 收口，内容指纹 + 投递日去重账本落 `delivery_intents`（同一内容同一天内重跑去重；相对 TTL 卡跨天重推续期，HB 同 id 覆盖），走唯一出口 `notifier.publish()`；`status='shadow'` 意图仅保留为无副作用的兼容只读入口。
- **固定语音只读入口**：`/api/info/voice/answer` 按 kind 的受限口语模板拼 ≤500 字回答，缺字段兜底；不动态把所有 kind 塞进提示词。

## 2. 首个可见效果

用受控样例跑本地只读页面：

```bash
bash info-hub/scripts/selftest-up.sh
# 脚本会：生成本地 run/selftest.env（600，随机令牌）→ 同步 samples 样例 → 起 127.0.0.1:10098
```

打开 <http://127.0.0.1:10098/>，粘贴终端打印的 `HIS_INFO_CONSOLE_TOKEN`（管理员）或 `HIS_INFO_HB_TOKEN`：

- 预设「近期展览」看到 **2 条** upcoming 展览（`ex-2026-000` 旧展被窗口过滤），按开始时间排序；
- 预设「最近文章」看到 RSS 样例的 **2 条**（缺稳定 ID 的第 3 条被隔离并体现在来源健康提示）；
- 「来源新鲜度」同时显示 `expo_sample`（snapshot）与 `engineering_news`（rolling_window + 已采集范围提示）；
- 管理员令牌点「查看影子通知」看到 **2 条 shadow 意图**（无任何生产推送）；
- 所有查询走通用 `/api/info/query` 或 `/api/info/preset/{name}`，页面只做通用渲染，不认识业务字段。

> 这只是**本地离线自检**（`selftest-up.sh` + `samples/`）：不写 HB/Pi、不调飞书/control、不改生产配置；生产实例另在 10098 双机运行（见 §3）。

同一份数据已在三个通用消费端跑通（本地样例走查 + 生产实例验证，互不改旧契约）：

- **语音固定只读入口**：`main/xiaozhi-server/plugins_func/functions/query_info.py`（`query_info(category?, keyword?)` → InfoHub `/api/info/voice/answer`，Bearer 令牌从 `HIS_INFO_VOICE_TOKEN` 读，≤500 字 `RESPONSE`；不写业务字段/kind 逻辑）。本地已实调通返回「城市摄影年展；2026 深圳国际艺术展」；**生产已启用**（drop-in 注入 `HIS_INFO_VOICE_TOKEN`，`get_weather` + `query_info`）；1.7B 路由评测未达准入（见下），已做生产 WS 直连实测（样例展览/真实空气），仍待真人 134 语音回归。
- **HB 通用列表**：`HomeBrief/panel/app/info_feed.py` + `GET /panel/feed` + `GET /pilot/feed`（HB 只接一次 `/api/info/query`/`preset`/`kinds`，按 kind 字段提示/`card_fields` 通用渲染；Bearer 只用 `HB_INFO_HUB_TOKEN`，不让 console 令牌进 HB；**不改旧 `/dashboard`、`/kiosk` 与 Pi 路径**）。本地在 `http://127.0.0.1:10099/pilot/feed` 可看到同一个展览/文章条目。
- **his-console 只读卡**：`his-console/kinds/info_hub.py` 含 `info_hub`（健康/来源 freshness/条目数）与 `info_hub_items`（通用条目只读表，limit≤50；令牌走 `HIS_INFO_CONSOLE_TOKEN`、不回显）；生产实例现为 27 资源，两张卡均 `ok`。

## 3. 运行与测试

> **2026-12-18 正式生产**：230/212 双机 `his-info-hub.service`（`127.0.0.1:10098`，env 令牌，DB `instances/info-hub/run/info.db`，`mode=ha` 随 VIP 启停）；语音 `query_info`、his-console `info-hub` 卡、通知网关闸门已接同一实例；展示类消费方的接入按其自身节奏实现（对接指南 `docs/design/IH对接指南-消费方-只读查询-2026-12-19.md`，HB 侧未接是 HB 自己的排期，不是 IH 未上线）。**只用真实只读源**：`expo_feishu`（飞书展览多维表全量 158 条）、`culture_feishu`（活动速报 21 条，其中 15 条未过期）、`games_feishu`（游戏全表 173 条）、`air_view`（AirMonitor 投影 1 条）、`schedule_view`（schedule-view pending 当前 0 条）；样例源已下线。**四路通知推送已全量接管**（走受控闸门 + 唯一出口）；1.7B 省略式问句路由仍受限。SQLite 恢复/断电两阶段演练未做，不宣称 exactly-once。
>
> **源 id 改名（2026-12-19）**：`air_pilot` → `air_view`、`schedule_pilot` → `schedule_view`（去掉 pilot 字样；离线样例源 `expo_pilot` → `expo_sample`）。生产配置与 DB 已同步迁移，名字以本节为准。
> **`1.2.0`（2026-12-19 22:04 已上线生产）**：新增 `weather_view`（天气预报 1 条）与 `shows_motianlun`（摩天轮折扣演出，首抓 149 场中 77 场）两路真实源，共七路；`recent_shows` 预设显式收窄到速报源（输出不变），新增预设 `home_weather` / `discount_shows`。**生产机预演**（临时实例、投递 / fact / 管理同步全关、对真上游）：天气 / 空气联动 / 摩天轮 / 待办 / 门铃 / 上游订阅全通；**正式部署后（22:04）逐项复验通过**，记录见 `deploy/vip100/README.md` §11.4。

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

- 脚本：`info-hub/scripts/voice_eval.py`（文本直连 222:20001，不改生产配置）；报告见 `info-hub/docs/history/EVAL-voice-1.7b-2026-12-17.md`。
- 初次结论：`query_info` 直述展览/文章路由可用、JSON 100% 合法、P50 774ms；但组合 L2+L3+L6 78.6% < 85% 门槛（L4 多轮 0%、部分既有工具词与 ASR 错字未命中）。追加提示词规则 4 的对照更差，**不修改 `airmonitor-base-prompt.txt`**；工具描述保留「展览、文章、资讯」。
- **口径更正**：生产 `connection.py` 有裸 JSON 工具调用兜底，评测已计入（2026-12-17 17:1x 复跑）：L5 5/6（「把客厅电视打开」→ 只读 `query_info(category=空气, keyword=电视)`，无写副作用但答非所问），L3 3/4。**仍不达生产准入**；生产按「查一下…」显式说法使用，语音自动路由未切全量/未改提示词（与 InfoHub 服务转正无关）。详见 `docs/history/EVAL-voice-1.7b-2026-12-17.md`。

### 接口（只读查询 + 受控投递 + fact 事件接入）

| 路径 | 鉴权 | 用途 |
|---|---|---|
| `GET /health` | 公开 | 存活、`version=1.6.3`、`mode=production` |
| `GET /` | 公开（页面壳） | 通用只读页（数据接口仍需令牌） |
| `GET /api/info/query?kind=&source=&q=&window=&status=&sort=&order=&limit=` | 消费方令牌 | 统一有上限只读列表 + freshness + truncated |
| `GET /api/info/preset/{name}` | 消费方令牌 | 配置化预设（`upcoming_exhibitions` / `recent_articles` / `recent_collected`） |
| `GET /api/info/kinds` | 消费方令牌 | 可见 kind 字段提示/别名/模板 |
| `GET /api/info/presets` | 消费方令牌 | **预设枚举**（`1.3.0`）：可见预设名 + kind + 查询参数，按 kind 白名单过滤（不在的「不出现」），配置页免手填 |
| `GET /api/info/sources` | 消费方令牌 | 可见来源新鲜度（非管理方隐藏地址/原始错误；带 `display_name`） |
| `GET /api/info/shadow-notices` | 仅管理令牌 | 影子通知意图（兼容只读入口，无副作用） |
| `GET /api/info/voice/answer?preset=...` | 消费方令牌 | 固定语音只读入口（模板 ≤500 字） |
| `GET /api/info/events?since=<seq>` | 消费方令牌 | **变更门铃**（SSE）：帧只当闹钟，收到就回拉快照；`since` 缺省回落 `Last-Event-ID`（见 §1 与对接指南 §5.5） |
| `GET /api/info/facts?source=&level=&since=&limit=` | **仅管理令牌** | fact 历史只读查询（`since` 是筛选不是游标；`truncated` 不称回放；不展示「当前故障」） |
| `POST /api/info/deliver` | **独立投递令牌** `HIS_INFO_DELIVERY_TOKEN` | 受控投递闸门：内容指纹去重 + 唯一出口 `notifier.publish()`（默认关闭，白名单 notice id 前缀匹配） |
| `POST /api/info/fact` | **独立 fact 令牌**（如 `HIS_INFO_FACT_NETWATCH`，令牌↔source 绑定） | fact 事件接入（2026-12-18 签认契约）：幂等三分（同 id 同内容 `duplicate` / 同 id 异内容 `409 conflict` / 永久拒绝 `400` 隔离落审计），commit 后才 `200`，默认关闭，**不触发任何通知** |
| `POST /api/info/admin/sync` | **独立同步令牌** `HIS_INFO_SYNC_TOKEN`（不复用查询/fact/投递） | 管理同步（B5）：请求受限来源的手动同步，与后台调度共享「抓取→提交」锁；**默认关闭**（`admin_sync.enabled`），受 `allowed_sources` 白名单约束；**不触发任何投递** |

查询接口其余 `POST/PUT/DELETE` 一律 405 `READ_ONLY`（`deliver`/`fact`/`admin/sync` 三个受控写路径除外）。

### 管理接口（2026-12-20，重构阶段 1 / R1.1 + R1.5）

同进程**第二个 HTTP 监听**：只绑 `127.0.0.1`（写死，配置里没有 bind 项），独立端口 `server.admin_port`
（属「需重启」项，缺省 = 管理接口关闭），独立令牌 `HIS_INFO_ADMIN_TOKEN`（env，常数时间比对）。
不经反代、不进 registry 域名行，只有同机 HISC 能调（HISC 经 `/api/ih/*` 转调，浏览器碰不到令牌）。
阶段 1 只读 + 令牌签发/吊销；**信息源显示名称/别名**（`source.display_name`）可经界面编辑并立即生效（2026-12-21 提前落地，见下）；其余配置写操作在阶段 2（R2.2）。

| 路径 | 方法 | 用途 |
|---|---|---|
| `/api/admin/summary` | GET | 总览：类型/来源/状态条数、消费方数、今日发送成败、问题列表 |
| `/api/admin/config` | GET | 当前配置（`_tz` 等运行时键剔除，密钥形键值脱敏） |
| `/api/admin/items?kind=&source=&status=&q=&limit=&offset=` | GET | 条目列表（管理口径全字段）+ `kind_counts`，翻页/筛选 |
| `/api/admin/timeline?channel=in/out/all&limit=&offset=` | GET | 流水：进入=events、发出=投递审计（每行带 `notice_type` 类别） |
| `/api/admin/consumers` | GET | 消费方表：权限/白名单/令牌来源（env 名与库内签发令牌元数据，无任何令牌值；消费方令牌带 `subject_type/subject_id/subject_display`，另有顶层 `source_tokens`） |
| `/api/admin/deliveries?limit=&status=` | GET | 发送账本（`kind='delivery'` 真实发送） |
| `/api/admin/facts?source=&level=&since=&limit=` | GET | fact 历史只读（同 `/api/info/facts` 口径；未启用时回 `enabled:false`） |
| `/api/admin/tokens` | POST | **签发令牌**（`{subject_type: consumer/source, subject_id, label, scope?}`，scope 缺省 read）；明文只在响应出现一次 |
| `/api/admin/tokens/{id}` | DELETE | **吊销令牌**（立刻生效；幂等） |
| `/api/admin/tokens/{id}` | PATCH | **修改令牌**（2026-12-21：`{label?, scope?}`，明文不变、scope 即时生效；审计记 changes from/to；带 subject 等其他键 400——换绑请吊销重签；已吊销为终态不可改） |
| `/api/admin/sources/{id}` | PATCH | **修改信息源显示名称/别名**（2026-12-21：`{display_name}`，空串=清空别名、回退内部 ID）；写回配置文件（原子替换、保留权限、白名单校验通过才生效）并立即更新内存；审计记 from/to，失败也记 |

**页面签发令牌**（`tokens.py`，R1.5）：库表 `api_tokens` 只存哈希（pbkdf2_sha256），明文只在签发
响应出现一次；签发/吊销全量审计且不含明文（`server.admin_audit_log`，缺省只进 stderr）。令牌与主体
绑定：`consumer` → 充当该消费方的取数令牌（白名单跟消费方配置走，主查询接口在 env 令牌未命中后回落查库）；
`source` → 阶段 2 送数据入口用。消费方配置的 `token_env` 现在可省略（省略 = 只用页面签发令牌）；
已有 env 令牌优先且不受影响，吊销只影响库内令牌。库文件随 datasync 通道同步备机，重启后令牌仍有效。

**信息源显示名称/别名（2026-12-21，`1.6.1`）**：`sources.<id>.display_name`（≤40 字符单行，可选）；
内部 ID 仍是键与配置引用，页面/令牌主体/消费方可看来源/条目/流水等引用处优先显示 `display_name`，缺省回退内部 ID。
HISC「接入」页可改（走 `PATCH /api/admin/sources/{id}`）；写回 `instances/info-hub/config.json` 并立即在内存生效，
不需重启；清空即恢复内部 ID。消费方令牌记录在 `/api/admin/consumers` 的 `source_tokens` 里带 `subject_display`。

**管理审计**：令牌写操作落 `server.admin_audit_log`（JSONL：时间/经手/动作/对象/结果）；读操作不写审计
（照既有纪律）。阶段 2 的配置写操作沿用同一审计文件（R2.2 起全量覆盖管理写动作）。

**受控写闸门（2026-12-20 写控制收进 IH，2026-12-21 写回内化，需求单 15 修订 v3）**：`POST /api/write/<route>`
（主端口，与读同一令牌库）。**双重授权**才放行：库签发令牌 `scope=write`（env 令牌永远只读）∧
消费方配置 `allow_write` 含该路由（缺省 = 只读；引用未登记路由配置校验直接拒绝）。放行后交执行器，
两种形态：
- **内化（当前，待办写回）**：`executor=todo_done` → IH 进程内 `todo_write.py` 直接写 DS
  （pull 拿当前 rev → 幂等 → 带 baseRev 写 → 409 交人工 → 写 B6 控制文件触发订阅器 pull）。
  **10101 独立服务已下线、无新端口**；DS 写令牌走 IH 进程 env（`ds_token_env`，当前
  `HIS_DAILYSTACK_WRITE_TOKEN`），每次请求现读、换发即时生效。配置：`executor` / `ds_base_url` /
  `ds_token_env` / `control_file` / `database_id` / `device_id` / `max_body_bytes`≤65536 / `timeout_s`≤30。
- **HTTP 透传（旧形态，保留兼容其它路由）**：无 `executor` → body 原样转 `backend_url`，
  后端令牌走 `backend_token_env`；执行器不可达 → 502，状态码/body 原样回传。

DS 写令牌缺失 → 503 fail-closed；409/404/400 等执行器语义原样回传。写闸门审计
`run/write-audit.log`（时间/消费方/路由/状态码/outcome/结果，不记 body）。写令牌兼有同消费方读权
（读仍受该消费方白名单收窄）；要纯只读就签 read 令牌。

**fact 契约**：信封 `{v,id,source,type,key,occurred_at,payload}`，`ts` 由服务端赋值（请求携带即 400）；
`key` 语义=故障折叠键（对规范 §3.1「源侧主键」的**已签认偏离**，源侧主键=id 本身）；首批仅 route50
`netwatch` 的 9 类 P0/P1 + 对应 `_recovered` 关闭记录（只入历史不投递，允许乱序）；扩 type/扩生产者走
双仓评审 + 来源注册。契约真值：`docs/design/InfoHub-fact接入-HIS签认单-2026-12-18.md`（network 回签单在其仓 `docs/netmon-his-fact-network-signoff-2026-12-18.md`）。

## 3.1 真实只读源适配（代码/离线验证 + 生产已启用）

在受控样例之外，新增 **五个真实只读 connector**（示例模板 `info-hub/config.real-sources.example.json` 默认 `enabled:false`、资源 ID 为占位符；**生产配置已启用真实源并下线样例**）：

| connector | 上游 | 保留语义 |
|---|---|---|
| `his_air_view` | `GET /api/view`（AirMonitor 只读视图；Bearer `token_env`，默认 `HIS_AM_TOKEN`） | 房间读数转 `kind=air` item：只输出上游已给的 CO2/PM2.5/温度/等级/advice（**不编造 AQI/湿度、不重算阈值**），并把 `air.linkage` **原样透传**到 `attributes.linkage`（开窗高亮 `ventilation` / `reasons` / 室外天气 `outdoor_weather` / `temp_suitable`；2026-12-19，屏端走 IH 不再退化成只剩一句建议）；`source_ts` 作 measurement/updated 时间；上游缺 `air`/失败保留最后成功快照标 stale |
| `his_schedule_view` | `GET /api/schedule?scope=pending`（只读投影；Bearer `HIS_VIEW_TOKEN`） | 转 `kind=schedule`；`latest_seq` 存 source cursor 供对账；`projection:true` 时条目移出 pending 视图记 **`view_exit`**（不冒充 DS 删除）；沿用 schedule-view 既有「什么算待办」口径；配 `wake` 后订阅其 `/api/schedule/events`，**SSE 帧只当闹钟**（叫醒调度立刻拉快照），帧内容不当数据用 |
| `his_weather_view` | `GET /api/weather`（AirMonitor 只读视图；Bearer `token_env`，默认 `HIS_AM_TOKEN`） | 今明两天预报转 1 条 `kind=weather` item（id `forecast`）：`attributes.today` / `tomorrow`（date/high/low/text/precip/precip_mm）与 `source` 原样透传，视图降级时带 `stale: true`；摘要拼成「今天 小雨 11~19℃ 降水概率 60%；明天 …」供语音 / 通用卡；`source_ts` 作 updated 时间；上游缺今日预报 / 失败保留最后成功快照标 stale |
| `http_json` → `shows_motianlun` | `motianlun/notifier.py` 落的 `run/shows-snapshot.json`（按路径读；每日 timer 刷新，`--snapshot-only` 可手动补） | 转 `kind=show`（与飞书活动速报同 kind、不同 source）：折扣 / 低价演出全量，`expires_at` = 场次结束日 23:59:59，让位给速报的场次带 `attributes.yield_to_feishu=true` + `feishu_price`；完整快照语义，快照里消失即 tombstone；文件缺失 / 损坏保旧标 stale |
| `feishu_bitable` | 飞书多维表 `records`（全量 `page_token` 分页 + `total` 条数核对；`app_token`/`table_id` 只在部署配置，凭据 `FEISHU_APP_ID`/`FEISHU_APP_SECRET`） | 转 `kind=exhibition`：`record_id` 为稳定键、毫秒时间戳字段 `epoch_unit: ms`、状态枚举 `map`+`fallback`（`不关注`/`已参观` → cancelled、`已结束` → expired，其余 active）、空简介/空票价回落默认值；缺页/条数不一致整批拒收保旧标 stale |
| `feishu_docx_culture` | 飞书「活动速报」docx（`doc_token`；自由文本表格式文档，L2 薄适配器） | 转 `kind=show`：按已测表头/板块解析，稳定 id `culture-<名称sha1前8位>`；从「时间/演出时间/展期」解析日期（支持 `YYYY/M/D`、`M/D`、`M/D-D` 与跨年推断）判 expired/expires_at；文档格式变化/无条目拒收保旧 |
| `feishu_docx_games` | 飞书「nx2android 支持游戏列表」docx（`doc_token`；全表快照） | 转 `kind=game`：TitleID 为稳定键，全表即权威目录（移除条目标 tombstone，不伪造差量），属性保留英文名/类型/状态/开始支持日期；无游戏解析结果拒收保旧 |

- 通用能力：`http_json`（既有）+ 上述 connector；`token_env`/`app_id_env`/`app_secret_env` 只写 env 名不写 secret；`projection` 开关；`poll_every_s` 由服务后台调度线程按时刷新（默认 900s）；`wake`（可选，`{url, token_env?}`）订阅上游 SSE 当闹钟。样例里 `air_view` 15s（对齐视图自身 15s 缓存；上游没有 SSE，只能轮询）、`schedule_view` 60s 兜底 + `wake`。`config.real-sources.example.json --check-config` 通过。**全链路实测（2026-12-19，本机真 schedule-view + 真 IH 进程，IH 轮询故意设 600s）**：往 schedule-view 事件流追加一条待办 → 约 1s 后 IH 门铃发出 `change`、查询出现新待办；再追加「完成」→ 约 1s 后发出 `view_exit`。
- **语音日期格式化**：`voice_template` 渲染把 ISO 时间转成「12月18日 / 12月18日 10:00」（不再直接念 `2026-12-18T10:00:00+08:00`）。
- **上线时状态（2026-12-17 18:51，当时快照）**：5 源全 ok，`expo_feishu` 158 条（`upcoming_exhibitions` 命中 131 条）、`culture_feishu` 21 条（15 条未过期）、`games_feishu` 173 条、`air_view` 1 条真实读数、`schedule_view` 0 条（生产 pending 当前空）；HB `/panel/feed?kind=展览` / `?kind=游戏` 及语音 `展览/活动/游戏/空气` 模板均返回真实数据。`query_info` 描述含「空气/待办」，并丢弃 `keyword == category` 与时间填充词（commit `d94ec804`）。
- 离线用例：`RealSourceConnectorTests`（Air/Schedule）+ `FeishuConnectorTests`（多维表全量分页与 total 不完整拒收、ms 映射/枚举/空值/链接提取、活动速报日期与过期/坏文档保旧、游戏全表 tombstone/坏文档保旧）+ `SchedulerTests`（`poll_every_s` 到期判定）——全量 **18 passed / 18 subtests**。
- **生产测试落地（2026-12-17 17:0x + 18:5x，230，可回退）**：17:0x 已启用 `air_view`/`schedule_view`；18:5x 启用 `expo_feishu`/`culture_feishu`/`games_feishu` 并下线样例源（重建 `run/info.db`，旧库备份保留）。`/etc/his-info-hub.env` 追加 `FEISHU_APP_ID`/`FEISHU_APP_SECRET`（备份 `.bak-20261217-preFeishuSources`）；配置备份 `config.json.bak-20261217-preFeishuSources`；代码备份 `info_hub.py.bak-20261217-preFeishuSources` / `server.py.bak-...`；打包备份 `/home/kali/info-hub-backup-20261217-preFeishuSources.tgz`。回退：HA demote → 停服务 → 还原旧代码/配置/`info.db.bak-...`/env 备份 → 重启；详见 `deploy/vip100/README.md` §11.1。**2026-12-18 已转正：纳管 mode=ha、212 有副本、正式生产。**

## 4. 配置与样例

- `config.example.json`：声明 `exhibition`/`article` kinds、`expo_sample`（受控展览 JSON snapshot，字段名/时间格式与契约不同，验证声明式映射）与 `engineering_news`（受控 RSS rolling_window）、3 个预设、3 个消费方（`hb`/`voice`/`console`，令牌只写环境变量名）。
- `samples/exhibitions.json`：受控结构化展览快照（3 条，1 条过期用于窗口过滤，explore 映射/时间格式/shadow 过期跳过）。
- `samples/engineering_news.xml` / `.atom.xml`：受控 RSS/Atom 样例（含缺稳定 ID 隔离样例、缺发布日期由用例覆盖）。
- `server.events_retention_days`（缺省 30，0 = 不清理）：变更门铃 `events` 表的保留期，调度线程每日清一次；`air_view` 15s 一变时约 17 万行/月，不设上限库会一直涨。
- `server.admin_port`（缺省无 = 管理接口关闭）+ `server.admin_audit_log`（缺省 stderr）：管理接口独立端口与管理审计路径（见上「管理接口」节）；端口编号部署时从端口台账取（登记后再入实例配置，不进代码）。
- `sources.<id>.display_name`（可选，≤40 字符单行）：信息源显示名称/别名；界面可编辑并写回本配置文件；缺省/清空时引用处显示内部 ID。
- 第二同 kind 源只加配置的验证在 `tests/test_info_hub.py::SnapshotTests::test_mapping_and_page_pagination_config_only`（不同字段路径/时间格式/`page` 分页 `has_more_path`，以及分页部分失败保旧）；**不改任何消费端或 connector 代码**。

## 5. 开发纪律

1. **正式生产 / 投递边界**：查询侧只读（不写 HB/Pi，业务不直推展示层）；通知只经受控闸门 + 唯一出口 `notifier.publish()` 发 HB，四个发送点命中闸门后本进程不再本地发（单发送者）；新增推送源/扩白名单须走变更 + 审计。生产变更一律备份 + 审计 + 回退说明。
   - **fact 接入边界**（2026-12-18 签认契约）：fact 是外部推入的写路径，与 notice 闸门**完全独立**——独立路由/独立令牌（令牌↔source 绑定，授权不看请求体自报）/独立限流/独立审计；**fact 入库不触发通知、不产生 HB 卡片**；`payload.action` 任何下游不得执行；扩 type/扩生产者走双仓评审 + 来源注册，不随代码放开；跨来源/未注册来源拒绝并落审计。
2. **零依赖**：只用 Python 标准库 + `sqlite3`；不引 pip 包、不加 Node/前端构建。
3. **凭据**：令牌默认只走环境变量（配置只写 `token_env` 名字）；**登记例外（2026-12-20 拍板）**：页面签发的
   读令牌与送数据令牌存 IH 本地库哈希（`api_tokens` 表，明文只在签发响应出现一次，库文件 700/600、不入库），
   管理令牌 / HB 推送令牌 / 飞书密钥 / 管理台口令仍只在环境文件。`info-hub/run/`（DB、本地 env）不入库、
   不提交；样例不得含真实令牌/真实源地址。
4. **配置不可越权**：只用白名单 engine；非法配置加载时拒绝、不替换运行中有效配置；源配置不能提高推送等级/扩大可见性；不执行任意脚本/表达式/SQL/模板。
5. **写入纪律**：所有 connector 走统一写入路径；快照必须声明 scope 且完整才提交；不完整/畸形/失败保留旧快照与水位；`rolling_window` 滚出 ≠ 删除；无可靠版本不冒充 delta；通知影子试算只写 `delivery_intents(status='shadow')`，**正式投递只走 `POST /api/info/deliver` + 唯一出口**，不得在 InfoHub 内自带 HTTP/MQTT 发送。
6. **权限默认拒绝**：非管理消费方必须显式 source/kind/字段白名单；查询/预设/kinds/sources/voice 同一授权过滤；`sources` 对非管理方不返回地址/凭据引用/原始错误。
7. **范围边界**：查询侧不做游标分页/`delta`/跨源比价；变更只走**门铃**（SSE 帧只当闹钟——不当数据、不冒充可重放事件流；上游 `wake` 订阅同理，帧一到只拉快照）；fact 接入**已上线真发**（2026-12-18 签认契约，见上表；入口 `ih.669915.xyz`，首批 route50 netwatch；HA 侧 G3 切换演练待做）。fact 与 notice 闸门完全独立：**fact 入库不触发 `notifier.publish()`、不产生 HB 卡片**；扩 type 走双仓评审。通知切流与 HA 生产化已完成（2026-12-18）；SQLite 恢复/断电两阶段演练见交接单，未做前不宣称 exactly-once（见设计文档 §6）。
8. **测试**：任何行为改动补离线用例；提交前跑 `info-hub/tests` 与根仓 `main/xiaozhi-server` 基线；文档/索引/`PROJECT_STATUS.md` 同批更新。
9. **预设名与消费方白名单是对外契约**（2026-12-20，首个终端消费方 HomeBrief 接入后定）：已上线预设不改名、不下线、不改 kind / source 归属；已登记消费方的白名单只增不减。要改先走对接指南 §11 的流程（变更预告 + 知会 + 过渡期）；新增 kind / source / 预设时同批更新对接指南的预设表并点名已登记消费方。`RegisteredConsumerContractTests` 拦改名 / 下线 / 收窄——要改那张表，先改对接指南。

## 6. 尚未实现（后续阶段，按设计文档另批）

- `delta` connector（契约占位）；可重放事件流 / 独立消费位点（门铃只做唤醒，不承诺完整性）；
- 跨源**裁决**仍在适配器（IH 只把结论当属性带上、不重算）、历史归档；
- SQLite 恢复点/断电两阶段演练（见 `docs/design/InfoHub转正收尾交接单-2026-12-18.md`）——未做前不宣称 exactly-once，不影响当前单发送者不双发；
- 固定语音入口的 1.7B 真机评测/现网配置启用（插件 `query_info` 已启用，显式「查一下…」可用；省略式路由未达标）；
- 展示类消费方的终端级路由（消费方按 `docs/design/IH对接指南-消费方-只读查询-2026-12-19.md` 自行实现；IH 侧只提供契约/预设/令牌，不替消费方改码）。

**已完成（原列在此）**：四路通知接管/单发送者切换/投递意图账本（`delivery_intents`）、既有源正式迁移（展览/活动/游戏已接只读源）、SQLite/端口台账/HA 纳管与 212 副本、生产部署件、样例源下线；**变更门铃 `GET /api/info/events` + 上游订阅 `wake` + air `linkage` 透传 + 天气 `weather_view` + 摩天轮 `shows_motianlun` 只读投影**（2026-12-19，`1.2.0`；起因是 HB 评估改接 IH 时列出三条退化——待办即时性 / 开窗角标 / 新鲜度，均在 IH 侧补齐）。
