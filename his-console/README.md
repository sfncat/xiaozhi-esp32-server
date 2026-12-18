# his-console · HIS 管理控制台

> 定位：**管理面旁路**。只读看板 + dry-run 试跑，不进入语音数据链路，不改小智本体，不部署上游智控台。
> 形态：**配置驱动**。页面结构、分组、卡片、动作全部来自 `config.json`；接一个新业务只加一条配置。
>
> **定位升级（2026-12-18，评审中）**：HISC 的目标是 **HIS 业务管理台**——业务接入调通后，通过界面管理和配置 HIS 自己的业务。当前实现仍是只读 + dry-run；升级方案见 `docs/design/HISC业务管理台-方案-2026-12-18.md`。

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
- **改能点的动作**：`actions` 声明 + `console.allow_actions` 全局白名单，两层同时满足才出现按钮。

### 内置 kind（14 个）

| kind | 接什么 | 动作 | 典型用途 |
|---|---|---|---|
| `dailystack_subscriber` | `subscriber.py --status` | `preview`（`--dry-run --once`） | DailyStack 订阅游标/事件 |
| `info_hub` | HIS InfoHub `/health` + `/api/info/sources`（Bearer 管理令牌从 env 读） | —（只读 GET） | 旁路试点源新鲜度/条目数/健康（不推送） |
| `info_hub_items` | HIS InfoHub `/api/info/query`（管理令牌；limit≤50） | —（只读 GET） | 旁路试点条目只读浏览（不写/不推） |
| `info_hub_facts` | HIS InfoHub `/api/info/facts`（管理令牌；limit≤50，source/level 筛选） | —（只读 GET） | fact 事件历史（签认单 §4.2：只列历史不判当前故障；不写/不推） |
| `notice_gateway` | HIS 通知出口的审计 / outbox / 价目表 | `probe` | 统一出口积压与上游可达 |
| `http_endpoint` | 任意 HTTP 健康端点 | `probe` | HB、网关、外部业务服务 |
| `tcp_port` | 任意 host:port | `probe` | 端口台账巡检 |
| `log_tail` | 任意文本文件尾部 | — | cron / 网关日志 |
| `count_file` | jsonl / 日志行数 | — | 事件积压量 |
| `json_file` | JSON 快照 | — | 价目表、状态文件 |
| `script_dryrun` | 命令（强制剥 `--push`） | `dry-run` | cron 脚本预览与排障 |
| `plugin_dir` | 插件源码目录（AST） | — | 工具名单 |
| `mcp_settings` | `.mcp_server_settings.json` | — | MCP 服务清单 |
| `mcp_catalog` | 共享 MCP 目录（签 Bearer） | `probe` | 共享服务是否可达 |
| `env_presence` | 环境变量名列表 | — | 凭据**是否存在** |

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

| 分组（样例） | 来源 | 一期能力 | 明确不做 |
|---|---|---|---|
| 总览 | 全部资源的聚合（`kind: summary`） | KPI + 状态表，配置体检 | 不判断业务正确性 |
| 订阅 | `dailystack-bridge --status`、`events.jsonl`、`audit.log` | 游标/事件数/尾部；`--dry-run --once` 试跑 | 不重置游标、不启停 unit |
| 推送 | 通知出口审计/outbox/价目表、网关 `/health`、脚本 dry-run | 看积压、预览载荷、日志 | **不真推**（无 `push=1`、无 `--push`） |
| 接入 | 插件源码 AST、MCP 配置、共享目录、端口、凭据 | 名单 / 服务 / 可达 / 存在性 | 不显示凭据值、不在线改配置 |
| 设置 | 侧栏底部「设置」菜单 | **修改管理口令**（验证当前口令，落 600 override 文件 + 审计） | 不展示/不导出任何凭据值 |

统一事件层（DuckDB + markdown）**仍未实现**；本页直接读各源现状，不伪装成统一事件库。

**状态语义**：`正常 / 告警 / 异常` 是对数据源的判定；`未知`（muted）专指**没有资格判定**——未配置、缺凭据、文件不存在，卡片上直接给原因，不混进 `异常`；`停用` 对应 `enabled:false`。

## 3. 视觉与前端

- 设计令牌来自 `ui-ux-pro-max --design-system`：**Minimalism & Swiss + 技术暗色**，`density 8/10`（8px 间距网格）、`motion 3/10`。
- 令牌集中在 `static/style.css` 的 `:root`（`--bg/--card/--fg-dim/--accent/--warn/--bad`、`--s1..--s6`），改主题只改这一处。
- **不引外网字体**：声明 `Fira Sans / Fira Code` 但保留系统栈兜底，内网无外网也能正常渲染；数字统一 `tabular-nums`。
- 无障碍：跳转链接、`aria-current` 导航、`:focus-visible` 2px 环、`aria-live="polite"` 动作输出、`prefers-reduced-motion` 关闭动效、表格 `scope="col"`。
- 响应式：≥900px 侧栏 + 卡片网格；<700px 总览自动从表格切卡片，避免横向裁切。
- **零依赖**：无 npm / 无 CDN / 无构建；`app.js` 只认 `/api/schema` 与 `/api/view` 两个契约。

## 4. 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/schema` | 分组、资源、kind 清单、配置体检结果 |
| GET | `/api/view?group=&refresh=1` | 视图模型（服务端 8s 缓存，`refresh=1` 绕过） |
| POST | `/api/action/<resource>/<action>` | 只跑白名单内只读动作 |
| POST | `/api/password` | 需登录：`{current_password,new_password}` 改管理口令（8–128 位，写 `<config 目录>/console_password.json` 600，优先于 env hash；审计写 `<config 目录>/state/console-audit.log`，不记口令/hash） |
| GET | `/api/session` · POST `/api/login` · POST `/api/logout` | 会话（HttpOnly + SameSite=Lax） |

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
- **InfoHub 旁路试点卡（2026-12-17）**：`info-hub` 健康/来源卡 + `info-hub-items` 条目只读卡（均只读，令牌走 `HIS_INFO_CONSOLE_TOKEN`，env 缺失为 `muted`、不回显）；生产测试实例（230）已加 `HIS_INFO_CONSOLE_TOKEN` 与两个 resource，15 资源 / 0 问题；不改生产旧链路/不推送/不启停。
- **设置菜单（2026-12-17）**：侧栏底部「设置」→ 修改管理口令；登录态 `POST /api/password`，8–128 位，写 `instances/his-console/console_password.json` 600 优先于 env hash，成功/失败均审计到 `instances/his-console/state/console-audit.log`（不记口令/hash）；改后旧会话不强制失效。生产备份 `*.bak-20261217-prePasswordUI`。

## 6. 测试

```bash
cd his-console
../main/xiaozhi-server/.venv/bin/python -m pytest tests -q     # 33 passed
```

覆盖：口令/会话签名；脱敏与 `--push` 剥离与路径表达式；配置校验（未知 kind / 分组 / 重复 id / 缺 spec / 未知字段）；示例配置 0 问题；`fields` 覆盖指标；单资源异常不影响整页；动作白名单；`script_dryrun` 剥 push；`dailystack` 只走 `--dry-run --once`；`notice_gateway` outbox 积压；`info_hub` 健康/来源表格/Bearer 头/令牌不回显/缺令牌 muted/401 warn；`info_hub_items` 列表/截断/缺令牌 muted/畸形 warn；改密覆盖优先级 + 全流程（错当前口令 400 / 旧口令 401 / 新口令 200 / override 600 / 审计脱敏）；kind 重名检查；服务端动作越权拒绝；**缺凭据不算故障**（MCP 配置不存在 / 共享目录缺 secret → `muted`，不报 `bad`）。

## 7. 开发纪律

- **零依赖**：只用标准库 + 静态资源。不建 venv、不 `pip install`；测试借主仓 `.venv` 的 pytest。
- **业务进配置，不进代码**：新业务默认只加 `config.json`；前端不得出现业务名/分组名硬编码。发现要改 `app.js` 才能接业务，说明 `kind` 抽象漏了一层，先补 kind。
- **只读优先**：新增 kind 的动作默认只读；会改生产状态的动作要过范围确认 + 持久审计（时间/来源/参数/结果，失败也记），并在 `console.allow_write` 显式打开前一律拒绝。
- **真实推送与启停不做**：URL 强制剔 `push` 参数、argv 强制剔 `--push`。不要加"顺便真推一下"的按钮。
- **凭据不回显**：只从环境变量读、只显示是否存在；所有外部输出过 `adapters.redact()`；配置样例不得含真实 token。
- **端点配置化**（规范 C10）：IP / 端口 / 路径全走 `spec`，代码里不写死地址。
- **不改上游**：不碰 `main/xiaozhi-server` 与 `main/manager-*`。
- **部署变更要登记**：端口、unit、反代上线先写 `PROJECT_STATUS.md` 并记台账，再动真机。
