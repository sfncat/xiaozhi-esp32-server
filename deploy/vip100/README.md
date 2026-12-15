# HIS 生产部署 · vip100（home-a）

> 2026-12-15 把 HIS 的「订阅 → 视图 → 管理台 → 通知网关」整条链从 231（home-b）迁到 vip100（`192.168.5.100`，当前落在 230 `kali-XM`，`home-a`）。
> 语音（`23101-23104`）与 `main/xiaozhi-server` 本体**不动**，仍在 231。
> 本目录只放**不含凭据**的部署件（unit + 实例配置模板）；凭据在目标机受管位置。

## 1. 端口与进程

| 端口 | 服务 | unit | 绑定 |
|---|---|---|---|
| 10090 | HIS 管理控制台 | `his-console.service` | `0.0.0.0` |
| 10091 | 日程/待买只读视图（HB 消费） | `his-schedule-view.service` | `0.0.0.0` |
| 10092 | AirMonitor 只读视图（HB 消费） | `his-airmonitor-view.service` | `0.0.0.0` |
| 10093 | 飞书网关 / HIS 通知出口 | `his-feishu-gateway.service` | `127.0.0.1` |
| — | DailyStack 订阅器（无端口） | `his-dailystack-subscriber.service` | — |

全部 `User=kali`、`enabled`；端口已登记 230 的 `/etc/ha-ports.registry`（`home-a`）。

> **为什么不是 10080**：10080 在 Chrome / Firefox 的禁用端口表里（实测 `ERR_UNSAFE_PORT`），
> 浏览器打不开；最初按 10080 上过一版，确认被拦后整块改到 10090-10093。

## 2. 目录布局（目标机）

```
/home/kali/runspace/homeinfoserver/
├── his-console/  schedule-view/  airmonitor-view/  dailystack-bridge/
├── feishu/  motianlun/
├── main/xiaozhi-server/plugins_func/functions/   # 控制台“接入”卡片用（发布副本）
├── instances/
│   ├── his-console/config.json
│   ├── his-dailystack/{config.json, run/}
│   ├── his-schedule-view/config.json
│   ├── his-airmonitor-view/config.json
│   └── feishu-gateway/{config.json, .env -> ../../secrets/feishu.env, run/}
├── secrets/        # 700 dir；feishu.env / hb-notice.env（600 kali）
├── logs/           # cron 输出（expo/culture/game/motianlun）
└── audit/          # 部署审计、crontab 备份
```

代码由仓库 `git archive HEAD` 发布（`his-console schedule-view airmonitor-view dailystack-bridge feishu motianlun main/xiaozhi-server/plugins_func/functions`）。
`/home/kali/workspace/homeinfoserver` 在目标机是指向 `/home/kali/runspace/homeinfoserver` 的**兼容符号链接**：
`feishu/culture_push.py` 里 `sys.path` 写死了 `/home/kali/workspace/homeinfoserver/feishu`。改代码时优先消掉这个写死路径，再删链接。

## 3. 凭据（不入库）

| 路径 | 权限 | 内容 |
|---|---|---|
| `/etc/his-console.env` | 600 root:root | `HIS_CONSOLE_PASSWORD_HASH`、`HIS_CONSOLE_SESSION_SECRET`、`HIS_DAILYSTACK_TOKEN`、`HB_NOTICE_TOKEN`、`FEISHU_APP_ID/SECRET` |
| `/etc/his-dailystack.env` | 600 root:root | `HIS_DAILYSTACK_TOKEN` |
| `/etc/his-view.env` | 600 root:root | `HIS_VIEW_TOKEN`（HB 读令牌） |
| `/etc/his-am-view.env` | 600 root:root | `HIS_AM_TOKEN`（HB 读令牌） |
| `…/secrets/feishu.env` | 600 kali | `FEISHU_APP_ID/SECRET/DOMAIN`、`GATEWAY_API_TOKEN`（网关 + cron 共用） |
| `…/secrets/hb-notice.env` | 600 kali | `HB_NOTICE_TOKEN`（网关与 cron 脚本走 `token_file`） |

- 视图令牌与 HB 的 `HB_HIS_VIEW_TOKEN` / `HB_HIS_AM_TOKEN` 必须一致；轮换时两边同时改并重启。
- `secrets/` 为 700；不要把令牌写进 `instances/*/config.json`。

## 4. 部署步骤（可重放）

```bash
# 0) 目标机：建目录、发布代码（从开发机执行）
ssh linux230 'mkdir -p /home/kali/runspace/homeinfoserver/{instances,logs,secrets,audit} && chmod 700 /home/kali/runspace/homeinfoserver/secrets'
git -C <repo> archive HEAD his-console schedule-view airmonitor-view dailystack-bridge feishu motianlun main/xiaozhi-server/plugins_func/functions \
  | ssh linux230 'tar -x -C /home/kali/runspace/homeinfoserver'

# 1) 实例配置（本目录 instances/ → 目标机）
tar -C deploy/vip100 -c instances | ssh linux230 'tar -x -C /home/kali/runspace/homeinfoserver'
ssh linux230 'cd /home/kali/runspace/homeinfoserver && mkdir -p instances/his-dailystack/run instances/feishu-gateway/run && ln -sfn ../../secrets/feishu.env instances/feishu-gateway/.env'

# 2) 凭据：按 §3 写入（从旧部署受管位置复制或重新生成；不要经过 shell history）

# 3) unit
scp deploy/vip100/systemd/*.service linux230:/tmp/ && \
ssh linux230 'sudo install -m 644 /tmp/*.service /etc/systemd/system/ && sudo systemctl daemon-reload'

# 4) 数据迁移（先停旧端再复制，避免事件流尾巴不一致）
#    旧端：sudo systemctl disable --now his-dailystack-subscriber his-schedule-view his-airmonitor-view his-feishu-gateway
rsync -a <old>/instances/his-dailystack/run/{cursor.json,events.jsonl,audit.log} linux230:/home/kali/runspace/homeinfoserver/instances/his-dailystack/run/
rsync -a <old>/instances/feishu-gateway/run/ linux230:/home/kali/runspace/homeinfoserver/instances/feishu-gateway/run/

# 5) 起服务
ssh linux230 'sudo systemctl enable --now his-dailystack-subscriber his-schedule-view his-airmonitor-view his-feishu-gateway his-console'
```

## 5. cron（230）

见 `crontab.example`：展览雷达 6h、活动速报 8:00、游戏雷达 7:50、摩天轮 8:10，全部指向 `127.0.0.1:10093` 或本机脚本。
`daily_game_check.sh`（游戏项目）仍在 231 的 7:00，不在本迁移范围。

## 6. HomeBrief 切换（同机）

`/etc/systemd/system/homebrief-panel.service.d/30-his-view-local.conf`：

```ini
[Service]
Environment=HB_HIS_VIEW_URL=http://127.0.0.1:10092
Environment=HB_HIS_SCHEDULE_URL=http://127.0.0.1:10091
```

`systemctl daemon-reload && systemctl restart homebrief-panel`；`curl 127.0.0.1:10060/health` 应看到
`upstreams.his_view.state=ok`、`feeds` 四项 ok、`schedule_sub.connected=true`。

## 7. 回滚

1. 230：`disable --now` 五个 unit；视需要恢复 registry 备份（`/home/kali/runspace/haServer/etc/ha-ports.registry.bak-20261215-*`）。
2. 231：`systemctl enable --now his-dailystack-subscriber his-schedule-view his-airmonitor-view his-feishu-gateway`；
   删掉 HB 的 `30-his-view-local.conf` 并重启（HB 默认地址本来就是 `.231:10069/10071`）。
3. 231 的 crontab 备份见 `/home/kali/t2/testspace/crontab.bak-20261215-*`；数据与配置未被删除。

## 8. 已知边界

- **不跟 VIP 漂移**：五个 unit 是 home-a 静态部署，没进 `/home/kali/runspace/haServer/etc/ha-business.registry`；VIP 若切到 231，这些服务仍在 230。
- 控制台是**裸 HTTP + 口令**，只适合可信内网；上公网必须前置 TLS 反代。
- 控制台的 MCP 配置卡显示「未知 · 文件不存在」（配置在小智本体 231，不复制）；`mcp_catalog` 因 230 无 `XIAOZHI_MANAGER_SECRET` 显示「未知 · 未探测」。
- 通知网关只绑 `127.0.0.1`，外部不可达；这是有意的（只有本机 cron 调它）。
