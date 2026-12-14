# his-console · HIS 管理控制台

> 定位：**管理面旁路**。只读看板 + dry-run 试跑，不进入语音数据链路，不改小智本体，不部署上游智控台。
> 一期范围：`只读 + 试跑`；不真实推送、不启停服务、不在线改配置、不建统一事件库。

## 1. 能看什么 / 不能做什么

| 页面 | 数据来源 | 一期能力 | 明确不做 |
|---|---|---|---|
| 总览 | 各订阅状态 + 推送健康 + 端口探测 | 事件数、工具数、端口可达数、状态表 | 不判断业务正确性 |
| 订阅 | `dailystack-bridge --status`、`cursor.json`、`events.jsonl`、`audit.log` | 看游标/事件数/最近事件/审计；`--dry-run --once` 试跑 | 不重置游标、不启停 unit、不真实拉取落盘 |
| 推送 | 飞书网关 `/health`、dry-run URL、`culture_push.py` 无 `--push`、日志尾部 | 看规则健康、预览载荷、看历史日志 | **不点真实推送**（无 `push=1`、无 `--push`） |
| 接入 | 插件源码 AST、MCP 配置、共享目录、端口、凭据存在性 | 工具名单、MCP 服务、禁用工具文件、端口、凭据 **是否配置** | 不显示凭据值、不读 manager-api 数据库、不在线改配置 |
| 审计 | 配置文件列出的审计文件尾部 | 看订阅器写操作审计 | 本页自身只读请求不写审计（项目硬约束：只读不写） |

`docs/design/信息收敛与记忆层-讨论稿-2026-12-13.md` 的统一事件层（DuckDB + markdown）**尚未实现**；本页直接读各源现状，不伪装成统一事件库。

## 2. 端口

默认 `10067`，绑定 `127.0.0.1`。这是**候选端口**：本机台账未见占用，正式部署前必须登记到 230 上的 `/etc/ha-ports.registry`（真实路径先 `readlink -f`），并同步 `docs/architecture.md` 服务矩阵。

> 已知网络问题：经 VIP `192.168.5.100` 访问 `23101/23102` 有 502；配置里的小智地址先用 `.231` 直连。

## 3. 启动

凭据只走受管位置（unit `Environment=` 或 `/etc/his-console.env` 600），**不要写进 `config.json` 或入库**。

```bash
# 1) 生成口令 hash（交互输入，不落 shell history）
cd his-console
python3 console_server.py --hash-password

# 2) 准备 env 文件（示例，实际按部署路径）
sudo install -m 600 /dev/null /etc/his-console.env
sudo tee /etc/his-console.env >/dev/null <<'EOF'
HIS_CONSOLE_PASSWORD_HASH=pbkdf2_sha256$200000$...$...
HIS_CONSOLE_SESSION_SECRET=<随机长字符串>
XIAOZHI_MANAGER_SECRET=<manager-api.secret，仅查共享 MCP 目录用>
HIS_DAILYSTACK_TOKEN=<订阅器运行所需，预览 dry-run 时继承>
FEISHU_APP_ID=<飞书 dry-run 所需>
FEISHU_APP_SECRET=<飞书 dry-run 所需>
EOF

# 3) 复制样例配置并填真实部署路径（config.json 不入库）
cp config.example.json config.json
# 编辑 config.json：subscriber_py / config / run_dir / log / mcp_settings / ports

# 4) 起服务（开发）
set -a; . /etc/his-console.env; set +a
python3 console_server.py --config /path/to/config.json

# 5) 浏览器打开 http://127.0.0.1:10067/
```

若要 LAN 访问，把 `bind` 改成 `0.0.0.0` 并前置 HTTPS；直接裸 HTTP 传管理口令只适合可信内网。会话 cookie 为 HttpOnly + SameSite=Lax，8 小时过期（可在配置改 `session_hours`）。

## 4. 测试

```bash
cd his-console
../main/xiaozhi-server/.venv/bin/python -m pytest tests -q
```

用例覆盖：口令/会话签名、插件工具 AST 提取、dry-run URL 永不带 `push`、凭据脱敏、订阅禁用时不做探测、订阅试跑只走 `--dry-run`。

## 5. 开发纪律

- **零依赖**：只用 Python 标准库 + 静态 HTML/JS/CSS。不建 venv、不 `pip install`；跑测试借用主仓 `.venv` 里的 pytest。
- **只读优先**：新增接口默认只读；任何会改变生产状态的动作必须先过范围确认，并落持久审计（时间 + 来源 + 动作参数 + 结果，失败也记）。`status` / `probe` / dry-run 不写审计。
- **真实推送与启停不做**：网关 URL 在代码里强制剔除 `push` 参数；脚本命令在代码里强制剔除 `--push`。不要加"顺便真推一下"的按钮。
- **凭据不回显**：凭据只从环境变量读；页面只显示是否存在。所有外部输出经 `redact()` 脱敏。配置样例不得含真实 token / 资源 ID。
- **端点配置化**：所有 IP / 端口 / 域名 / 路径走 `config.json`（规范 C10）；不要把地址写死进代码。
- **不改上游**：不碰 `main/xiaozhi-server` 与 `main/manager-*`。需要新接口时先走规范三段式，不在这个子项目里偷改。
- **工具名不手抄**：插件名单从源码 AST 读；页面按名称排序，因为注册表顺序跨进程会变（规范 §1.1）。
- **部署变更要登记**：端口、unit、反代上线属部署变更，先在 `PROJECT_STATUS.md` 说明并记台账，再动真机。
