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
- **部署**：`/home/kali/t2/testspace/feishu/`
  - `config.json`  实际配置（表 id / 窗口 / 通道 / 阈值）
  - `.env`         密钥：`FEISHU_APP_ID` `FEISHU_APP_SECRET`（秘书马应用）+ 可选 `HB_NOTICE_TOKEN`
  - `run.sh`       包装脚本（固定用 /usr/bin/python3 跑代码目录的主程序）
  - `logs/`        运行日志

## 判据
- **最近新开**：`活动开始时间 <= now`、`活动结束时间 >= now`、`now - 开始 <= new_window_days`（默认 14 天）
- **即将开展**：`开始 > now`、`开始 - now <= upcoming_window_days`（默认 30 天）、`结束 >= now`
- 排除 `展览状态 ∈ exclude_statuses`（默认 `["不关注"]`；可加 `已参观`）

## 推送
- `notice.channel`：`mqtt`（默认，内网免鉴权 `192.168.5.100:10066`，topic `homebrief/notice`）或 `http`（需 `HB_NOTICE_TOKEN`）
- **展览默认逐展一张卡**（2026-12-13 起）：cron 直接调网关 `/expo/notify?push=1`，`id=expo-<record_id>` 幂等
- `expo_notify.py` 的 `notice.mode`：`aggregate`（2 张卡）或 `per_exhibition`——聚合脚本已退出定时，仅供手动对照
- MQTT 载荷带绝对 `expires_at`（= now + ttl_s），不带 ttl_s（符合 NOTICE-API 文档）
- `id` 幂等：重跑只更新卡片，不重复占位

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
curl -s -G 'http://127.0.0.1:8787/expo/notify' \
  --data-urlencode 'url=https://ccnku63d6gcn.feishu.cn/base/<app_token>?table=<table_id>' \
  --data-urlencode 'open_days=7' --data-urlencode 'new_days=7' --data-urlencode 'max=20'   # 去掉 push=1 即只看不推

# 活动速报（默认 dry，--push 才真推）
/usr/bin/python3 culture_push.py                     # dry（每场一张）
/usr/bin/python3 culture_push.py --push              # 真推
/usr/bin/python3 culture_push.py --mode aggregate    # 回退旧版 3 张分类卡

# 游戏雷达（经网关；无新增且无工具发布时返回 skipped，不是错误）
curl -s 'http://127.0.0.1:8787/docx/game-updates?url=https://ccnku63d6gcn.feishu.cn/docx/<doc_token>&push=1'

# 游戏列表增量比对（只更新本地快照，不推送）
/usr/bin/python3 nx2android_games.py --doc <doc_token>
```

## 定时（2026-12-13 现行 crontab）

```cron
# 展览雷达：每 6 小时经 feishu_gateway 逐展推卡（每展一张，端侧可逐卡划掉）
0 */6 * * * curl -s -m 120 -G 'http://127.0.0.1:8787/expo/notify' --data-urlencode 'url=<base链接>' --data-urlencode 'open_days=7' --data-urlencode 'new_days=7' --data-urlencode 'max=20' --data-urlencode 'push=1' >> /home/kali/t2/testspace/feishu/logs/expo-gateway.log 2>&1
# 活动速报：每天 8:00
0 8 * * * /usr/bin/python3 /home/kali/workspace/homeinfoserver/feishu/culture_push.py --push >> /home/kali/t2/testspace/feishu/logs/culture.log 2>&1
# 游戏雷达：每天 7:50（依赖 7:00 daily_game_check 已更新文档）
50 7 * * * curl -s -m 60 'http://127.0.0.1:8787/docx/game-updates?url=<game docx链接>&push=1' >> /home/kali/t2/testspace/feishu/logs/game.log 2>&1
```

前置：网关常驻 `systemctl --user status feishu-gateway`（unit `~/.config/systemd/user/feishu-gateway.service`，Restart=on-failure）。

排除状态：逐展模式默认排除 `["不关注", "已参观"]`（`parsers.parse_expo_push`）；聚合脚本走 `config.json` 的 `filter.exclude_statuses`，同样含「已参观」。

## 开发纪律

- **零依赖**：只用 Python 标准库 + 外部命令 `mosquitto_pub`。不引入 pip 包、不建 venv——目标机 `/usr/bin/python3` 直接跑。
- **代码与配置分离**：代码在本仓，`config.json` 与 `.env` 只在部署目录（`/home/kali/t2/testspace/feishu/`），**不入库**。入库的只有 `config.example.json`。
- **样例配置不得含真实资源 ID**：`app_token` / `table_id` / 群 ID 一律用占位符（一次真实 ID 曾进过仓库，`5362a849` 已清）。
- **幂等**：卡片 `id` 固定，重跑只更新不重复占位。改推送逻辑必须保住这条，否则每跑一次就多一张卡。
- **先试算再推**：任何改动先 `--dry-run` 看筛出的条目与载荷，再真实推送；`--dry-run` 不得有任何网络写操作。
- **契约在别处**：载荷字段以 HomeBrief NOTICE-API 为准，富列表方案见 `docs/HOMEBRIEF-notice-render-proposal.md`；要先改载荷，先改那份文档，再改代码。
- **失败要留痕**：cron 跑失败写 `logs/cron.log`，不要让异常静默退出（定时任务无人值守）。
- **新增解析 / 推送逻辑必须配离线用例**：放 `tests/`，用假 client 替掉飞书 SDK，**不联网、不推 MQTT**。跑法：`cd feishu && ../main/xiaozhi-server/.venv/bin/python -m pytest tests -q`（系统 `/usr/bin/python3` 没有 pytest，别用它跑）。
