# 展览雷达 · 新开/即将开展 → HomeBrief 推送

用**秘书马**（feishu-secretary 飞书应用）凭证读取「展览活动」多维表格（`app_token`/`table_id` 见部署目录本地 `config.json`，会随时更新），
筛出**最近新开**与**即将开展**的展览，经 **MQTT（内网 HomeBrief）** 或 **HTTP（Bearer）** 推到墙屏。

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
- `notice.mode`：`aggregate`（默认，最多 2 张卡：最近新开 / 即将开展）或 `per_exhibition`（每个展览一张卡）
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
# 试算（只打印，不推送）
/usr/bin/python3 expo_notify.py --config /home/kali/t2/testspace/feishu/config.json --dry-run

# 真实推送
/home/kali/t2/testspace/feishu/run.sh
```

## 定时（示例，每 6 小时跑一次）
```cron
0 */6 * * * /home/kali/t2/testspace/feishu/run.sh >> /home/kali/t2/testspace/feishu/logs/cron.log 2>&1
```

## 开发纪律

- **零依赖**：只用 Python 标准库 + 外部命令 `mosquitto_pub`。不引入 pip 包、不建 venv——目标机 `/usr/bin/python3` 直接跑。
- **代码与配置分离**：代码在本仓，`config.json` 与 `.env` 只在部署目录（`/home/kali/t2/testspace/feishu/`），**不入库**。入库的只有 `config.example.json`。
- **样例配置不得含真实资源 ID**：`app_token` / `table_id` / 群 ID 一律用占位符（一次真实 ID 曾进过仓库，`5362a849` 已清）。
- **幂等**：卡片 `id` 固定，重跑只更新不重复占位。改推送逻辑必须保住这条，否则每跑一次就多一张卡。
- **先试算再推**：任何改动先 `--dry-run` 看筛出的条目与载荷，再真实推送；`--dry-run` 不得有任何网络写操作。
- **契约在别处**：载荷字段以 HomeBrief NOTICE-API 为准，富列表方案见 `docs/HOMEBRIEF-notice-render-proposal.md`；要先改载荷，先改那份文档，再改代码。
- **失败要留痕**：cron 跑失败写 `logs/cron.log`，不要让异常静默退出（定时任务无人值守）。
- **新增解析 / 推送逻辑必须配离线用例**：放 `tests/`，用假 client 替掉飞书 SDK，**不联网、不推 MQTT**。跑法：`cd feishu && ../main/xiaozhi-server/.venv/bin/python -m pytest tests -q`（系统 `/usr/bin/python3` 没有 pytest，别用它跑）。
