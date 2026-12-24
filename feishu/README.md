# 家庭信息雷达 · HomeBrief 墙屏推送

用**秘书马**（feishu-secretary 飞书应用）凭证读飞书数据，经 **MQTT（内网 HomeBrief `192.168.5.100:10066`）** 推卡到墙屏。三条雷达：

| 雷达 | 数据源 | 推送粒度 | 触发 |
|---|---|---|---|
| 展览雷达 | 「展览活动」多维表（`app_token`/`table_id` 见部署目录 `config.json`） | **每展一张卡**（`id=expo-<record_id>`，端侧可逐卡划掉） | cron 6h → 网关 `/expo/notify?push=1` |
| 活动速报 | 「活动速报」docx `EUZwd8qtDoLD9ZxeYG6cGjX1nab` | **每场一张卡**（`id=culture-<name哈希前8位>`，跨板块稳定）；`--mode aggregate` 可回退 3 张分类卡 | cron 每天 08:00 → `culture_push.py --push` |
| 游戏雷达 | 「nx2android 支持游戏列表」docx `NzQFdvJMOowEKNxUAj2ctTM3nli` | 1 张聚合卡（新增游戏/工具发布） | cron 每天 07:50 → 网关 `/docx/game-updates?push=1` |

展览聚合模式（`expo_notify.py`，2 张卡）保留但不再定时，仅作手动 dry-run 对照。

## 目录约定
- **代码**：`/home/kali/workspace/homeinfoserver/feishu/`
  - `expo_notify.py`  主程序（纯标准库 + `mosquitto_pub`，无 pip 依赖）
  - `config.example.json`  配置样例
  - `feishu_gateway/`  HTTP 网关（通用飞书云文档读服务 + HomeBrief 推送，接口见该目录 `README.md`）
  - `tests/`           离线用例（纯标准库 + 假 client，不联网、不推 MQTT）
- **部署**（2026-12-15 起生产在 vip100/home-a）：`/home/kali/runspace/homeinfoserver/`
  - 代码：`feishu/`（`git archive` 发布副本；231 的开发副本仍在仓库）
  - `instances/feishu-gateway/config.json`  实际配置（表 id / 窗口 / 通道 / 阈值）
  - `secrets/feishu.env`（600，`FEISHU_APP_ID` `FEISHU_APP_SECRET` 等）与 `secrets/hb-notice.env`（600，HB 令牌）
  - `logs/`  运行日志（cron 输出）
  - 231 旧部署目录 `/home/kali/t2/testspace/feishu/` 保留作回退，cron 已停

## 判据
- **最近新开**：`活动开始时间 <= now`、`活动结束时间 >= now`、`now - 开始 <= new_window_days`（默认 14 天）
- **即将开展**：`开始 > now`、`开始 - now <= upcoming_window_days`（默认 30 天）、`结束 >= now`
- 排除 `展览状态 ∈ exclude_statuses`（默认 `["不关注"]`；可加 `已参观`）

## 推送

**HIS 唯一出口**（2026-12-14 整改）：所有通知都从 `feishu_gateway/notifier.py` 的 `publish()` 出去，
谁都不许自己发 HTTP 或 MQTT。链路是：

```
HTTP POST /panel/notice  →  失败重试 1 次  →  同 id 全量 MQTT 兜底  →  双失败落 outbox + 审计
```

- `notice.channel`：`http`（**现行主路**，2026-12-14 起）or `mqtt`（回退开关，配置一行切回旧行为）
- **展览默认逐展一张卡**（2026-12-13 起）：cron 直接调网关 `/expo/notify?push=1`，`id=expo-<record_id>` 幂等
- `expo_notify.py` 的 `notice.mode`：`aggregate`（2 张卡）或 `per_exhibition`——聚合脚本已退出定时，仅供手动对照
- **HTTP 主路用相对 `ttl_s`**（HB 服务端换算成绝对 `expires_at`）；**MQTT 兜底用绝对 `expires_at`**（MQTT 通道只认绝对时刻，不认 `ttl_s`）
- `id` 幂等：重跑只更新卡片，不重复占位
- **活动速报优先级（`level`，2026-12-23）**：「今天/周末」板块 `red`；`开票状态` 写明今天开票
  （今天/今日/今晚 + 开票）的预售/两周内卡也升 `red`，标题前缀 `🎟 今日开票 · `，并在板块截断前排最前；
  其余预售 `yellow`、两周内 `info`。`level` 交给 HB 排序与配额（red 排最前）。
- 令牌：只从环境变量 `HB_NOTICE_TOKEN` 或 `notice.http.token_file` 指向的 **600 受管文件**取，**绝不写进 config.json**

### 出口凭据

| 场景 | 取法 |
|---|---|
| 网关进程（展览雷达 / 游戏雷达） | systemd unit 的 `EnvironmentFile` 注入 `HB_NOTICE_TOKEN` |
| cron 独立脚本（活动速报 / 摩天轮） | `notice.http.token_file` 指向的 600 文件（`secrets/hb-notice.env`） |

现网文件（不入库；2026-12-15 起在 vip100/home-a）：

```
/home/kali/runspace/homeinfoserver/secrets/feishu.env           # 飞书 app 凭据，600
/home/kali/runspace/homeinfoserver/secrets/hb-notice.env        # HB 推送令牌，600
```

> 08 号需求单曾写「不要分发 `HB_NOTICE_TOKEN`（我们继续走 MQTT）」——**已作废**，
> 口径变更见 `docs/design/需求单/10-homebrief-通知配额与档位分配.md` 的 H-9。

### 审计与 outbox

| 项 | 路径 |
|---|---|
| 审计（每次推送都记，含 ok / reason） | `/home/kali/runspace/homeinfoserver/instances/feishu-gateway/run/notice-audit.log` |
| outbox（HTTP + MQTT 双失败才写） | `/home/kali/runspace/homeinfoserver/instances/feishu-gateway/run/notice-outbox.jsonl` |
| 价目表（跨源比价，飞书 / 摩天轮共用） | `/home/kali/runspace/homeinfoserver/instances/feishu-gateway/run/show-prices.json` |

**禁 `/tmp`**（AGENTS.md 硬约束）。outbox 里的记录可用 `feishu_gateway.notifier.replay_outbox(cfg)` 重放。

## HTTP 网关：逐展览推送（`/expo/notify`）

主程序是「聚合推送」（一张卡装 2 条以内）。要让端侧能**逐卡划掉不感兴趣的展览**，走网关这条：

```
GET /expo/notify?url=<多维表链接>&open_days=7&new_days=7&max=20[&push=1]
```

- 逐条判定：`open_flag` = 开始时间在近 `open_days` 天内且未结束（实际新开幕）；`new_flag` = 创建时间在近 `new_days` 天内（新收录）；命中任一即返回。
- 每条带 `record_id`，`push=1` 时卡片 `id` 由它派生（`expo-<record_id>`），**重跑只更新不重复占位**。
- 排除 `展览状态=不关注`；已结束的一律不返回。
- 不带 `push=1` 只返回 JSON，用于核对筛出条目（等价于主程序的 `--dry-run`）。

两者分工：`expo_notify.py` 适合 cron 定时汇总；`/expo/notify` 适合「有新展就单独占一张卡」。载荷字段仍以 HomeBrief NOTICE-API 为准。

## 用法
```bash
# 展览·聚合模式试算（只打印，不推送；目前不作定时）
/usr/bin/python3 expo_notify.py --config /home/kali/t2/testspace/feishu/config.json --dry-run

# 展览·逐展模式（现在的正式路径，经网关）
curl -s -G 'http://127.0.0.1:10093/expo/notify' \
  --data-urlencode 'url=https://ccnku63d6gcn.feishu.cn/base/<app_token>?table=<table_id>' \
  --data-urlencode 'open_days=7' --data-urlencode 'new_days=7' --data-urlencode 'max=20'   # 去掉 push=1 即只看不推

# 活动速报（默认 dry，--push 才真推）
/usr/bin/python3 culture_push.py                     # dry（每场一张）
/usr/bin/python3 culture_push.py --push              # 真推
/usr/bin/python3 culture_push.py --mode aggregate    # 回退旧版 3 张分类卡

# 游戏雷达（经网关；无新增且无工具发布时返回 skipped，不是错误）
curl -s 'http://127.0.0.1:10093/docx/game-updates?url=https://ccnku63d6gcn.feishu.cn/docx/<doc_token>&push=1'

# 游戏列表增量比对（只更新本地快照，不推送）
/usr/bin/python3 nx2android_games.py --doc <doc_token>
```

## 定时（2026-12-15 迁到 vip100 / home-a）

> 四条 cron 已从 231 迁到 230（`crontab -l`）；网关端口 `8787 → 10093`（仍只绑 `127.0.0.1`）。
> 231 上只保留 7:00 的 `daily_game_check.sh`（游戏项目，非 HIS）。

```cron
# 展览雷达：每 6 小时经 feishu_gateway 逐展推卡（每展一张，端侧可逐卡划掉）
0 */6 * * * curl -s -m 120 -G "http://127.0.0.1:10093/expo/notify" --data-urlencode "url=<base链接>" --data-urlencode "open_days=7" --data-urlencode "new_days=7" --data-urlencode "max=20" --data-urlencode "push=1" >> /home/kali/runspace/homeinfoserver/logs/expo-gateway.log 2>&1
# 活动速报：每天 8:00
0 8 * * * /usr/bin/python3 /home/kali/runspace/homeinfoserver/feishu/culture_push.py --push --env-file /home/kali/runspace/homeinfoserver/secrets/feishu.env --notice-config /home/kali/runspace/homeinfoserver/instances/feishu-gateway/config.json >> /home/kali/runspace/homeinfoserver/logs/culture.log 2>&1
# 游戏雷达：每天 7:50（依赖 7:00 daily_game_check 已更新文档）
50 7 * * * curl -s -m 60 "http://127.0.0.1:10093/docx/game-updates?url=<game docx链接>&push=1" >> /home/kali/runspace/homeinfoserver/logs/game.log 2>&1
# 摩天轮折扣演出：每天 8:10（排在活动速报之后 → 飞书侧先写价目表，跨源比价才有对手价）
10 8 * * * /usr/bin/python3 /home/kali/runspace/homeinfoserver/motianlun/notifier.py --push --notice-config /home/kali/runspace/homeinfoserver/instances/feishu-gateway/config.json >> /home/kali/runspace/homeinfoserver/logs/motianlun.log 2>&1
```

**顺序不能反**：活动速报 8:00 写价目表 → 摩天轮 8:10 读价目表裁决。价目表带 14 天 TTL，
即便 8:00 那次失败，8:10 仍能用上一轮的价裁决（执行顺序无关，但先写后读更准）。

### 网关托管（2026-12-14 起；2026-12-15 迁 vip100）

网关**从裸进程改为 systemd 托管**（此前是手工起的裸进程，重启即失）：

| 项 | 值 |
|---|---|
| unit | `/etc/systemd/system/his-feishu-gateway.service`（源件在 `deploy/vip100/systemd/`） |
| 监听 | `127.0.0.1:10093`（原 8787；只给本机 cron 用） |
| 凭据 | `EnvironmentFile=…/secrets/feishu.env`（飞书）；HB 令牌走配置里的 `token_file=…/secrets/hb-notice.env` |
| 运维 | `systemctl status / restart / enable --now his-feishu-gateway` |

```bash
sudo systemctl restart his-feishu-gateway        # 改配置或换令牌后
sudo journalctl -u his-feishu-gateway -f          # 看日志
```

> 旧 README 写的 `systemctl --user status feishu-gateway` **作废**（那个 user unit 并不存在）。

排除状态：逐展模式默认排除 `["不关注", "已参观"]`（`parsers.parse_expo_push`）；聚合脚本走 `config.json` 的 `filter.exclude_statuses`，同样含「已参观」。

## 开发纪律

- **零依赖**：只用 Python 标准库 + 外部命令 `mosquitto_pub`。不引入 pip 包、不建 venv——目标机 `/usr/bin/python3` 直接跑。
- **代码与配置分离**：代码在本仓，`config.json` 与 `.env` 只在部署目录（vip100 为 `instances/feishu-gateway/` + `secrets/`；231 旧目录保留作回退），**不入库**。入库的只有 `config.example.json`。
- **样例配置不得含真实资源 ID**：`app_token` / `table_id` / 群 ID 一律用占位符（一次真实 ID 曾进过仓库，`5362a849` 已清）。
- **幂等**：卡片 `id` 固定，重跑只更新不重复占位。改推送逻辑必须保住这条，否则每跑一次就多一张卡。
- **先试算再推**：任何改动先 `--dry-run` 看筛出的条目与载荷，再真实推送；`--dry-run` 不得有任何网络写操作。
- **契约在别处**：载荷字段以 HomeBrief NOTICE-API 为准，现行优先级 / 配额 / 去重口径见 [`../docs/design/需求单/08-homebrief-notice-level与优先级淘汰.md`](../docs/design/需求单/08-homebrief-notice-level与优先级淘汰.md) 与 [`10-homebrief-通知配额与档位分配.md`](../docs/design/需求单/10-homebrief-通知配额与档位分配.md)；2026-12-12 富列表渲染提案已归档 [`docs/history/HOMEBRIEF-notice-render-proposal.md`](docs/history/HOMEBRIEF-notice-render-proposal.md)，仅作历史参考。
- **出口只有一个**：所有通知都走 `feishu_gateway.notifier.publish()`，**不许自己发 HTTP 或 MQTT**。改了推送逻辑就在那里改，别在调用方各写一套。
- **`accent` 必须是 HB 色板名**（`blue` / `purple` / `green` / `teal`）：传 `#RRGGBB` 会被 HB 静默丢弃、回落主题色（2026-12-14 修正）。
- **过期活动要在推送侧剔掉**：HB 的活动过期兜底是**整条通知**粒度 —— 一条明细的日期过期，整张卡就不下发，而推送方拿到的是 `ok: true`（静默失配）。2026-12-14 生产实测：6 张「今天/周末」卡因 meta 里写着 12/12、12/13 被静默剔除。`culture_push.filter_expired()` 按**最晚**活动日期过滤（口径与 HB 一致）。
- **失败要留痕**：cron 跑失败写 `logs/cron.log`，不要让异常静默退出（定时任务无人值守）。
- **新增解析 / 推送逻辑必须配离线用例**：放 `tests/`，用假 client 替掉飞书 SDK，**不联网、不推 MQTT**。跑法：`cd feishu && ../main/xiaozhi-server/.venv/bin/python -m pytest tests -q`（系统 `/usr/bin/python3` 没有 pytest，别用它跑）。
