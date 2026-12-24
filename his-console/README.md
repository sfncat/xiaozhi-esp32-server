# his-console · HIS 业务管理台

> 定位：**HIS 业务管理台**。状态 / 审计只读可见；写动作按放行登记开放（视图重启 / 受限同步 / 手动拉取 / 受管配置发布 / **手动推送**）；不进入语音数据链路，不改小智本体，不部署上游智控台。
> 形态：**配置驱动**。页面结构、分组、卡片、动作全部来自 `config.json`；接一个新业务只加一条配置。
>
> **定位（2026-12-19 更新）**：HISC = **HIS 业务管理台**，**已上线**；A1–A4 / B1–B6 / C2 / C3·C4 / D1–D4 已落地，写动作按放行登记开放。方案见 `docs/design/HISC业务管理台-方案-2026-12-18.md`。
>
> **升级进度（2026-12-18，按 [任务分解](../docs/design/HISC业务管理台-任务分解-2026-12-18.md) 启动）**：A1 资源盘点已出（[资源盘点](../docs/design/history/HISC业务管理台-资源盘点-2026-12-18.md)）；A3 预览副作用已修——摩天轮 dry-run 不再写共享价目表、DailyStack dry-run 停滞/异常不再写业务审计；A2 只读摘要框架已落地——`audit_log` 审计摘要 kind、`freshness_path`/`freshness_source` 新鲜度指标、API 响应约束（`data` 默认不外露 + `data_fields` 白名单 + section/整体体积上限），总览加「配置问题 / 数据陈旧」KPI；B1 授权收紧——资源**显式** `actions` 才出按钮（不再回退 kind）、严格 `allow_write`、停用资源执行端拒绝、登录限速、改密撤销旧会话并换发、HTTPS/代理下 `Secure` Cookie、写动作前审计可写检查；B2 操作审计——`state/operations.jsonl` 以**操作 ID** 成对记「意图 / 结果」（操作者、节点、参数摘要），写动作前先确认审计可写，异常标 `unknown` 并写 `operations-alert.log`、**不自动重放**，超 `operations_max_records` 行轮转；B3 二次确认 + 操作页——写动作（或标 `confirm` 的动作）走服务端短期一次性确认（绑定会话/对象/动作/参数摘要），重复提交复用结果不重复执行；「操作」页按操作 ID 展示已受理 / 执行中 / 成功 / 失败 / 结果未知。**写动作按放行登记开关**（`console.allow_write` + 动作白名单）控制，须经服务端授权 + 二次确认 + 持久审计；业务全量写仍按评审分期。
>
> **决策与进度（2026-12-19）**：**D1** = 明文 HTTP 直接转 HTTPS（`console.https_redirect_host`，反代带 `X-Forwarded-Proto` 不受影响）；**D2** = 登录即可管理（单一登录口令，不再分角色）；**D3** = 全部视图 unit 可重启（受限执行端 `/usr/local/bin/his-view-ctl`：unit 白名单 + 执行时刻校验 MASTER/VIP + 审计；成功以健康恢复为准）；**D4** = 全部业务配置纳入（C2 `config_management`：版本/差异、备份→写→校验→失败恢复、回滚；参数经二次确认绑定）。已部署：B4 受限执行端 + `systemd_unit`、D1 跳转；C2 框架 + 首个试点示例（airmonitor-view 配置）已入库，生产按业务逐个登记。

## 1. 配置驱动是怎么回事

```
config.json ──► schema.py（校验/归一化）
                    │
                    ├─ groups     侧栏与分页（顺序、显示、聚合）
                    └─ resources  卡片：id / name / group / kind / spec / fields / actions
                              │
                              └─ kinds/<kind>.py   一类数据源的适配器
                                        │
                                        └─ 统一视图模型 state/metrics/sections/data
                                                  │
                                            static/app.js（通用渲染，不认识业务）
```

- **加业务（已有数据源类型）**：只在 `resources` 加一条。不动 Python、不动前端。
- **加一类新数据源**：在 `kinds/` 加一个 `Kind` 子类并 `@register`。加文件，不改页面。
- **改展示**：`fields` 用路径表达式从 kind 的产出里挑值（如 `data.cursors.schedule.seq`），不用改代码。
- **改能点的动作**：资源**显式** `actions` + kind 声明 + `console.allow_actions` 全局白名单，三方取交集才出现按钮；资源没声明就是没有（默认拒绝，评审 P0-2）。

### 内置 kind（20 个）

| kind | 接什么 | 动作 | 典型用途 |
|---|---|---|---|
| `dailystack_subscriber` | `subscriber.py --status` | `preview`（`--dry-run --once`） | DailyStack 订阅游标/事件 |
| `subscription_admin` | 订阅器控制文件（`control_file`） | `pull`（写） | 触发常驻订阅器手动拉取（B6；管理台只写控制文件，不直接拉、不写回上游） |
| `info_hub` | HIS InfoHub `/health` + `/api/info/sources`（Bearer 管理令牌从 env 读） | —（只读 GET） | 源新鲜度/条目数/健康（只读） |
| `info_hub_items` | HIS InfoHub `/api/info/query`（管理令牌；limit≤50） | —（只读 GET） | 条目只读浏览（不写/不推） |
| `info_hub_facts` | HIS InfoHub `/api/info/facts`（管理令牌；limit≤50，source/level 筛选） | —（只读 GET） | fact 事件历史（签认单 §4.2：只列历史不判当前故障；不写/不推） |
| `notice_gateway` | HIS 通知出口的审计 / outbox / 价目表 | `probe` | 统一出口积压与上游可达 |
| `http_endpoint` | 任意 HTTP 健康端点 | `probe` | HB、网关、外部业务服务 |
| `tcp_port` | 任意 host:port | `probe` | 端口台账巡检 |
| `log_tail` | 任意文本文件尾部（脱敏） | — | cron / 网关日志 |
| `count_file` | jsonl / 日志行数 | — | 事件积压量 |
| `json_file` | JSON 快照（**默认只给摘要**；`keys` 投影或 `show_content` 才展示内容） | — | 价目表、状态文件 |
| `audit_log` | 多份审计/日志文件（`paths`） | — | 审计摘要：文件数/条目数/失败数/最近动作，**不返回原文** |
| `stream_log` | 多个 jsonl 事件源（`sources`：`path`/`direction`/`label`/`target`/`parser`） | — | 收发流水时间线：中文摘要 + 同批聚合（`group_window_s`），点条目看**脱敏原文**（接收 `ds_event` / 发送 `notice_audit`·`outbox`）；整页显示用 group `kind: full` |
| `info_hub_admin` | InfoHub `/api/info/admin/sync`（独立同步令牌） | `sync`（写） | 向 InfoHub 请求受限来源的手动同步（B5；不触发投递；需 `allow_write` + 二次确认） |
| `script_dryrun` | 命令（强制剥 `--push`） | `dry-run` | cron 脚本预览与排障 |
| `plugin_dir` | 插件源码目录（AST） | — | 工具名单 |
| `mcp_settings` | `.mcp_server_settings.json` | — | MCP 服务清单 |
| `mcp_catalog` | 共享 MCP 目录（签 Bearer） | `probe` | 共享服务是否可达 |
| `env_presence` | 环境变量名列表 | — | 凭据**是否存在** |
| `systemd_unit` | 受限执行端 `/usr/local/bin/his-view-ctl`（unit 白名单） | `status`（只读）/ `restart`（写）/ `start`（写，手动触发 oneshot 推送） | 受管视图 unit 状态 / 授权重启（成功以健康恢复为准，超时标未知）；`start` 用于推送组手动触发一次（真推走唯一出口 + 闸门去重） |
| `config_management` | 归属组件的配置文件（`path`） | `status`（只读）/ `publish`·`rollback`（写，需参数） | 受管配置：版本/差异、备份→写入→校验→失败恢复、回滚（C2） |

### 接入新业务：三步

```jsonc
// 1) config.json 的 groups 里加一个分组（可选，也可复用已有分组）
{ "id": "energy", "name": "能源", "note": "电表/逆变器采集" }

// 2) resources 里加一条，能复用 kind 就不要写代码
{
  "id": "solar-inverter",
  "name": "光伏逆变器",
  "group": "energy",
  "kind": "http_endpoint",
  "tags": ["Modbus", "采集"],
  "spec": { "url": "http://192.168.5.60/status", "expect": 200, "timeout": 4 },
  "fields": [
    { "label": "状态码", "path": "data.status", "tone": "ok" },
    { "label": "耗时", "path": "data.latency_ms" }
  ],
  "actions": ["probe"]
}

// 3) 校验并刷新页面
//    python3 console_server.py --check-config --config config.json
```

只有当这个业务的数据**不是**文件/HTTP/TCP/命令这些形状时，才在 `kinds/` 加适配器：
继承 `Kind`，实现 `build()`（返回 `state/detail/metrics/sections/data`），声明 `actions` 与 `params`。

## 2. 页面

**2026-12-20 起按信息流重做导航（重构阶段 1）**：侧栏两段——「信息中心」（总览 / 接入 / 数据 / 取用 / 推送 / 流水，各页一个 `ih-*.js`，数据来自 `/api/ih/*` 只读转调 IH 管理接口）+「运维」（旧通用卡片渲染器全量保留，按配置分组以页内子标签切换）。推送页阶段 1 是占位（规则表单随 R4.2 上线）；接入页的「添加信息源 / 立即同步」在阶段 2（R2.4）点亮，**「改名称」已提前落地（2026-12-21）**——给信息源编辑显示名称/别名（写回 IH 配置并立即生效；留空恢复内部 ID），取用页主体下拉 / 可看来源 / 信息源令牌、数据页、流水页、总览问题列表都优先显示该名称；**取用页的「签发 / 吊销 / 编辑令牌」已提前落地（2026-12-21）**——**界面按 DS 令牌管理风格重做（2026-12-21）**：①「已签发令牌」扁平列表（消费方 + 信息源统一列出，筛选全部/有效/已吊销，每枚一张卡：主体/类型/权限/状态/用途/签发/最近使用，行内展开编辑、吊销）；②「生成新令牌」表单（用途/备注、令牌给谁=消费方/信息源、主体下拉、权限=只读/可写，信息源锁只读；明文只显示一次 + 一键复制）；③「消费方与权限」卡片总览（可看类型/来源、可写路由、令牌来源、最近使用）。审计落 `state/console-audit.log`（不含明文）。**流水页「发出」栏（2026-12-22）**：每行从 IH `timeline` 取 `notice_type`，按「类别 + 成败 + 状态」分组，摘要写「发给 HomeBrief · 展览 共 N 张：已去重」，展开明细也带类别。

运维页子标签（来自 `config.json` groups，旧「接入」组名停用）：

| 分组（样例） | 来源 | 一期能力 | 明确不做 |
|---|---|---|---|
| 巡检 | 全部资源的聚合（`kind: summary`） | KPI（含配置问题 / 数据陈旧）+ 状态表，配置体检 | 不判断业务正确性 |
| 运行 | 受管 unit、视图配置、审计摘要、IH 健康卡 | unit 状态 / 授权重启；IH 健康与来源新鲜度 | 不判断业务正确性 |
| 订阅 | `dailystack-bridge --status`、`events.jsonl`、`audit.log`、IH 条目/fact/手动同步旧卡（R2.5 删） | 游标/事件数/尾部；`--dry-run --once` 试跑 | 不重置游标、不启停 unit |
| 流水 | `events.jsonl`（接收）+ 通知出口 `notice-audit.log`·`outbox`（发送） | **整页全宽**时间线；中文摘要 + 同批聚合；点条目展开看**脱敏原文**（信息流「流水」页是 IH 时间线，与此卡并行，R2.5 收口） | 不重放、不真推 |
| 通知出口 | 通知出口审计/outbox/价目表、网关 `/health`、脚本 dry-run | 看积压、预览载荷、日志 | **不真推**（无 `push=1`、无 `--push`） |
| 插件与端口 | 插件源码 AST、MCP 配置、共享目录、端口 | 名单 / 服务 / 可达 | 不显示凭据值、不在线改配置 |
| 凭据 | `env_presence` | 凭据存在性（含 `HIS_INFO_ADMIN_TOKEN`） | 不显示凭据值 |
| 操作 | `state/operations.jsonl`（`/api/operations`，任意页右上「操作」按钮浮层） | 写动作的操作 ID / 已受理 / 执行中 / 成功 / 失败 / 结果未知 | 不把「已受理」当成功；不自动重放 |
| 设置 | 侧栏「设置」 | **修改管理口令**（验证当前口令，落 600 override 文件 + 审计） | 不展示/不导出任何凭据值 |

统一事件层（DuckDB + markdown）**仍未实现**；本页直接读各源现状，不伪装成统一事件库。

**状态语义**：`正常 / 告警 / 异常` 是对数据源的判定；`未知`（muted）专指**没有资格判定**——未配置、缺凭据、文件不存在，卡片上直接给原因，不混进 `异常`；`停用` 对应 `enabled:false`。

## 3. 视觉与前端

- 设计令牌来自 `ui-ux-pro-max --design-system`：**Minimalism & Swiss + 技术暗色**，`density 8/10`（8px 间距网格）、`motion 3/10`。
- 令牌集中在 `static/style.css` 的 `:root`（`--bg/--card/--fg-dim/--accent/--warn/--bad`、`--s1..--s6`），改主题只改这一处。
- **不引外网字体**：声明 `Fira Sans / Fira Code` 但保留系统栈兜底，内网无外网也能正常渲染；数字统一 `tabular-nums`。
- 无障碍：跳转链接、`aria-current` 导航、`:focus-visible` 2px 环、`aria-live="polite"` 动作输出、`prefers-reduced-motion` 关闭动效、表格 `scope="col"`。
- 响应式：≥900px 侧栏 + 卡片网格；<700px 总览自动从表格切卡片，避免横向裁切。
- **零依赖**：无 npm / 无 CDN / 无构建。`app.js` 是外壳（登录、导航、hash 路由、api 封装、运维页旧渲染器），信息中心每页一个 `ih-*.js`（经 `window.CPAGES` 注册）；加页面文件必须同步后端 `STATIC_TYPES` 白名单。

## 4. 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/schema` | 分组、资源、kind 清单、配置体检结果 |
| GET | `/api/view?group=&refresh=1` | 视图模型（服务端 8s 缓存，`refresh=1` 绕过） |
| POST | `/api/action/<resource>/<action>` | 只跑白名单内动作；写动作（或标 `confirm` 的）需先 `{prepare:true}` 取 `confirm_token`，再带 token 执行（一次性，重复提交复用结果、不重复执行）；停用/未声明一律拒绝 |
| POST | `/api/password` | 需登录：`{current_password,new_password}` 改管理口令（8–128 位，写 `<config 目录>/console_password.json` 600，优先于 env hash；审计写 `<config 目录>/state/console-audit.log`，不记口令/hash） |
| GET | `/api/operations?limit=&pending=1` | 操作审计：操作 ID 串联的意图 / 结果记录；`pending=1` 只给已受理未出结果或 `unknown` 的 |
| GET | `/api/session` · POST `/api/login` · POST `/api/logout` | 会话（HttpOnly + SameSite=Lax；HTTPS/代理下加 `Secure`）；登录失败限速（默认 5 次/60s → 429） |
| GET | `/api/ih/<name>` | **IH 信息流只读转调**（2026-12-20，R1.2）：`name ∈ summary/config/items/timeline/consumers/deliveries/facts` 白名单，服务端持 env `HIS_INFO_ADMIN_TOKEN` 转调 IH 管理接口（`console.ih_admin_base`，同机回环）；需登录；**浏览器永远接触不到 IH 的任何令牌**；未配置地址/令牌 503、IH 不可达 502、IH 错误码透传 |
| POST | `/api/ih/tokens` | **令牌签发转调**（2026-12-21，R2.4 提前落地）：body `{subject_type, subject_id, scope(read/write), label}`，本层白名单校验后转调 IH 签发；需登录 + 审计可写门槛；**新令牌明文只进响应（页面显示一次），HISC 审计只记 id/主体/scope** |
| DELETE | `/api/ih/tokens/<id>` | **令牌吊销转调**（同上）：IH 侧幂等；失败也审计 |
| PATCH | `/api/ih/tokens/<id>` | **令牌修改转调**（2026-12-21）：`{label?, scope?}`，本层白名单校验后转调 IH；审计记 changes（from/to，提权可视）；无明文概念（明文不回显） |
| PATCH | `/api/ih/sources/<sid>` | **信息源显示名称/别名修改转调**（2026-12-21）：`{display_name}`（空串=清空别名回退内部 ID）；本层白名单校验后转调 IH（IH 落配置文件并立即生效）；审计 `ih.source.rename` 记来源 ID 与 from/to；失败也审计 |

## 5. 运行

### 5.1 本地运行（一条命令）

```bash
bash his-console/scripts/local-up.sh
# → http://127.0.0.1:10070/
```

首次运行做三件事：交互设置管理口令（不回显，只落 `pbkdf2` hash）→ 生成会话密钥 → 把 `config.example.json` 复制成实例 `run/config.json` 并体检；随后前台起服务，`Ctrl-C` 停。

| 变量 | 作用 |
|---|---|
| `HIS_CONSOLE_PORT` / `HIS_CONSOLE_BIND` | 覆盖端口/绑定（默认取配置：`127.0.0.1:10070`） |
| `HIS_CONSOLE_PYTHON` | 指定解释器（默认优先主仓 `.venv`，回退系统 `python3`） |
| `HIS_CONSOLE_ENV_FILE` | 凭据文件（默认 `~/.config/his-console/env`，600） |
| `HIS_CONSOLE_CONFIG` | 运行配置（默认 `his-console/run/config.json`，不入库） |
| `HIS_CONSOLE_EXTRA_ENV` | 追加一个 env 文件（如网关 `secrets/hb-notice.env`），本机试跑真实凭据时用 |
| `HIS_CONSOLE_PASSWORD` | 非交互引导口令，仅首次生成 hash 用 |

- 重置口令：删掉环境文件后重启脚本；若曾用页面「设置 → 修改管理口令」改过，还需删掉实例目录的 `console_password.json`（页面改密后它以 600 覆盖 env 初始 hash）。
- **env 值必须带引号**：`pbkdf2_sha256$200000$…` 里的 `$` 会被 shell 当变量展开（本地首次踩过；脚本已按单引号写入，systemd `EnvironmentFile=` 同样会剥引号）。
- 本地缺凭据不是页面故障：`HIS_DAILYSTACK_TOKEN` 在 `/etc/his-dailystack.env`（root 600），普通用户进程读不到 —— 订阅卡片仍正常，只有「试跑」会返回缺 token；`XIAOZHI_MANAGER_SECRET` 缺失时共享 MCP 目录显示「未知 · 未探测」，不判成故障。

### 5.2 部署（vip100 / home-a，2026-12-15 上线）

生产实例：**`http://192.168.5.100:10090/`**（vip100 当前落在 230 `kali-XM`，`home-a`）。
端口 `10070 → 10090`：10070 在 home-a 被 `download.service` 占用；**10080 是 Chrome/Firefox 的禁用端口（`ERR_UNSAFE_PORT`）**，所以整块用 10090+。发布件与 unit 样例见 `deploy/vip100/`。

| 项 | 值 |
|---|---|
| 部署根 | `/home/kali/runspace/homeinfoserver/` |
| 代码 | `…/his-console/`（`git archive HEAD` 发布副本，含 `static/`） |
| 实例配置 | `…/instances/his-console/config.json`（`bind 0.0.0.0`、`port 10090`） |
| unit | `his-console.service`（`User=kali`、`EnvironmentFile=/etc/his-console.env`），`active` + `enabled` |
| 凭据 | `/etc/his-console.env`（600 root:root）：口令 hash、会话密钥、`HIS_DAILYSTACK_TOKEN`、`HB_NOTICE_TOKEN`、`FEISHU_APP_*`；页面「设置 → 修改管理口令」写 `instances/his-console/console_password.json`（600，kali），存在时覆盖 env 里的初始 hash |
| 端口台账 | `10090|tcp|his-console|0.0.0.0|home-a`（已登记 230 的 registry） |
| 数据源 | 同机的 `dailystack-bridge`（`instances/his-dailystack/run`）与 `feishu-gateway`（`instances/feishu-gateway/run`） |
| 状态 | 15 资源 / 0 配置问题（2026-12-15 初版 13 资源正常 10 / 告警 1 / 未知 2；12-17 增 `info-hub` 健康卡与 `info-hub-items` 条目卡，生产测试实测均 `ok`） |

```bash
# 运维
ssh linux230 'sudo -n systemctl status his-console'
ssh linux230 'sudo -n systemctl restart his-console'
ssh linux230 'journalctl -u his-console -n 50 --no-pager'
# 未登录 401、登录后 /api/view 无 bad
curl -s -o /dev/null -w "%{http_code}\n" http://192.168.5.100:10090/api/schema
```

- **凭据只走受管位置**（unit `Environment=` 或 `/etc/his-console.env` 600），不写进 `config.json`、不入库。
- **env 值必须加引号**：`pbkdf2_sha256$…` 里的 `$` 会被 shell 当变量展开（systemd `EnvironmentFile=` 同样剥引号）。
- 口令轮换：页面「设置 → 修改管理口令」（写 `instances/his-console/console_password.json` 600 + 审计 `instances/his-console/state/console-audit.log`）；或改 `/etc/his-console.env` 的 `HIS_CONSOLE_PASSWORD_HASH` 后重启 unit（若存在 override 文件则先删）。旧的本地实例凭据在 `~/.config/his-console/env`（231 保留作回退）。
- **裸 HTTP 只适合可信内网**：本页绑定 `0.0.0.0` 没有前置 HTTPS；上公网前必须加反代 TLS。
- 小智语音在 vip100：**WS 10095 / piper 10096**（**OTA 10094 已关**，无 P4/C5；回用再启）。控制台的 `xiaozhi-http` 与 `mcp-catalog` 卡片已停用；插件目录用发布副本；`data/.mcp_server_settings.json` 未复制 → 卡片「未知（文件不存在）」，按 `muted` 处理，不算故障。
- **InfoHub 卡（2026-12-17 接入，生产实例）**：`info-hub` 健康/来源卡 + `info-hub-items` 条目只读卡（均只读，令牌走 `HIS_INFO_CONSOLE_TOKEN`，env 缺失为 `muted`、不回显）；230 已加 `HIS_INFO_CONSOLE_TOKEN` 与两个 resource，15 资源 / 0 问题；只读，不改生产旧链路/不推送/不启停。
- **设置菜单（2026-12-17）**：侧栏底部「设置」→ 修改管理口令；登录态 `POST /api/password`，8–128 位，写 `instances/his-console/console_password.json` 600 优先于 env hash，成功/失败均审计到 `instances/his-console/state/console-audit.log`（不记口令/hash）；**改后旧会话立即撤销**（`state/session-revoked-at` + 会话 `iat`），并给当前会话换发新令牌；执行前检查审计可写，不可写则 503 拒绝。生产备份 `*.bak-20261217-prePasswordUI`。

## 6. 测试

```bash
cd his-console
../main/xiaozhi-server/.venv/bin/python -m pytest tests -q     # 143 passed（2026-12-21）
```

覆盖：口令/会话签名；脱敏与 `--push` 剥离与路径表达式；配置校验（未知 kind / 分组 / 重复 id / 缺 spec / 未知字段）；示例配置 0 问题；`fields` 覆盖指标；单资源异常不影响整页；动作白名单；`script_dryrun` 剥 push；`dailystack` 只走 `--dry-run --once`；`notice_gateway` outbox 积压；`info_hub` 健康/来源表格/Bearer 头/令牌不回显/缺令牌 muted/401 warn；`info_hub_items` 列表/截断/缺令牌 muted/畸形 warn；改密覆盖优先级 + 全流程（错当前口令 400 / 旧口令 401 / 新口令 200 / override 600 / 审计脱敏）；kind 重名检查；服务端动作越权拒绝；**缺凭据不算故障**（MCP 配置不存在 / 共享目录缺 secret → `muted`，不报 `bad`）。

## 7. 开发纪律

- **零依赖**：只用标准库 + 静态资源。不建 venv、不 `pip install`；测试借主仓 `.venv` 的 pytest。
- **业务进配置，不进代码（2026-12-20 修订）**：本纪律约束**「运维」页**——新业务默认只加 `config.json`；运维页前端不得出现业务名/分组名硬编码。**信息中心专用页（总览/接入/数据/取用/推送/流水）不受此约束**：这里只有「信息中心」一个业务，按重构方案 §5.1 写专用表单与页面（`ih-*.js`），后续向导/写操作也在这些文件里做。
- **只读优先**：新增 kind 的动作默认只读；会改生产状态的动作要过范围确认 + 持久审计（时间/来源/参数/结果，失败也记），并在 `console.allow_write` 显式打开前一律拒绝。
- **授权默认拒绝**（B1 / 评审 P0-2）：资源必须**显式**声明 `actions` 才可能出现按钮，未声明/显式空一律无动作（不回退 kind）；`allow_write` 严格解析（字符串 `"false"`/`"0"` 不放行）；停用资源在执行端也拒绝；写动作执行前先确认审计可写，不可写即拒绝。
- **会话与登录防护**（B1）：改密后撤销所有旧会话并换发当前会话；`Secure` Cookie 只在 HTTPS / `X-Forwarded-Proto: https` 或 `console.secure_cookie` 时下发；登录失败限速（`login_max_failures` / `login_window_s`，默认 5/60s → 429）。
- **操作审计**（B2 / 方案 §5.4）：写动作执行前持久记「意图」（fsync），执行后记「结果」，用操作 ID 关联；审计不可写即拒绝执行；异常 / 失联标 `unknown` 并写 `state/operations-alert.log`，**不自动重放**；超 `operations_max_records`（默认 2000）行轮转。**不假设本机日志跨机可查**——双机聚合归 HA 同步（D1 / 运维）；真实告警出口待 D2 指定，当前只落标记与查询接口。
- **二次确认**（B3）：写动作（或 kind 标 `confirm` 的）执行前必须先在服务端取一张**短期一次性确认**（`confirmation_ttl_s`，默认 60s），绑定会话 + 对象 + 动作 + 参数摘要；重复提交复用已存结果或拒绝，不重复执行。只读动作不要求确认。
- **告警出口**（D2）：**全部送飞书**（webhook 凭据只走 env `HIS_ALERT_FEISHU_URL`，消息带关键词 `HIS_ALERT_FEISHU_KEYWORD`，默认 `homeinfoserver`）；**高级别（`console.alert_hb_level`，默认 high）加送 HB**（经唯一通知出口 `feishu_gateway.notifier.deliver_or_publish`，路径 `console.alert_feishu_gateway_dir` / `alert_notice_config`）。触发点：审计不可写、动作结果未知、执行异常。告警尽力而为，失败落 `state/alerts.log`。
- **真实推送与启停不做**：URL 强制剔 `push` 参数、argv 强制剔 `--push`。不要加"顺便真推一下"的按钮。
- **凭据不回显**：只从环境变量读、只显示是否存在；所有外部输出过 `adapters.redact()`；配置样例不得含真实 token。
- **默认不回传原文**（A2 / 评审 P0-6）：`/api/view` 的 `data` 只放行 `data_fields` 白名单，未声明即空；`json_file` 默认只给摘要，配 `keys` 投影或 `show_content` 才展示内容；section 行数/文本与整体响应受 `console.max_section_rows` / `max_section_text` / `max_view_bytes` 约束，超预算标 `truncated`。敏感数据只以字段级摘要出现。
- **新鲜度是声明式的**：资源用 `spec.freshness_path`（指向 `data` 里的年龄/时间）或 `spec.freshness_source: "mtime"`（文件 mtime）开启，阈值 `freshness_warn_s` / `freshness_bad_s`；总览据此聚合 `stale` / `max_age_s`。
- **端点配置化**（规范 C10）：IP / 端口 / 路径全走 `spec`，代码里不写死地址。
- **不改上游**：不碰 `main/xiaozhi-server` 与 `main/manager-*`。
- **部署变更要登记**：端口、unit、反代上线先写 `PROJECT_STATUS.md` 并记台账，再动真机。
