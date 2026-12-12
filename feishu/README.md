# 展览雷达 · 新开/即将开展 → HomeBrief 推送

用**秘书马**（feishu-secretary 飞书应用）凭证读取「展览活动」多维表格（`app_token`/`table_id` 见部署目录本地 `config.json`，会随时更新），
筛出**最近新开**与**即将开展**的展览，经 **MQTT（内网 HomeBrief）** 或 **HTTP（Bearer）** 推到墙屏。

## 目录约定
- **代码**：`/home/kali/workspace/xiaozhi-esp32-server/feishu/`
  - `expo_notify.py`  主程序（纯标准库 + `mosquitto_pub`，无 pip 依赖）
  - `config.example.json`  配置样例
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
