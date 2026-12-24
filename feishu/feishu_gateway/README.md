# Feishu Doc Gateway（P1）

通用飞书云文档本地 HTTP 服务。零第三方依赖（Python 标准库），用应用 `tenant_access_token` 读飞书云文档。
把任意飞书链接解析成类型后，统一返回 JSON。

## 启动
```bash
cd /home/kali/workspace/homeinfoserver/feishu
/usr/bin/python3 -m feishu_gateway --config /home/kali/t2/testspace/feishu-gateway/config.json
```
配置同目录 `.env` 放 `FEISHU_APP_ID` / `FEISHU_APP_SECRET`（及可选 `GATEWAY_API_TOKEN`）。

**现网已改 systemd 托管**（2026-12-14，此前是裸进程）：

```bash
sudo systemctl status his-feishu-gateway
sudo systemctl restart his-feishu-gateway
sudo journalctl -u his-feishu-gateway -f
```

unit 在 `/etc/systemd/system/his-feishu-gateway.service`（源件 `feishu/systemd/his-feishu-gateway.service`），
用两个 `EnvironmentFile` 注入凭据：`.env`（飞书 app）+ `secrets/hb-notice.env`（HomeBrief 推送令牌）。

## 通知出口（notifier.py）

本目录的 `notifier.py` 是 **HIS 唯一通知出口** —— 飞书展览 / 游戏雷达 / 活动速报、摩天轮折扣，
全部从 `publish()` 出去。**别在调用方各写一套发送逻辑。**

```
HTTP POST /panel/notice  →  失败重试 1 次  →  同 id 全量 MQTT 兜底  →  双失败落 outbox + 审计
```

| 配置项（`config.json` 的 `notice` 段） | 说明 |
|---|---|
| `channel` | `http`（现行主路）/ `mqtt`（回退开关） |
| `http.url` | HB 推送端点。现网 `http://192.168.5.100:10060/panel/notice`（内网 VIP，跟随 HA 漂移） |
| `http.token_env` | 环境变量名，默认 `HB_NOTICE_TOKEN` |
| `http.token_file` | 600 受管文件路径（cron 独立脚本走这条；网关进程走 systemd 注入） |
| `mqtt.{host,port,topic}` | 兜底通道，`homebrief/notice` |
| `audit_log` | 审计落盘路径（禁 `/tmp`） |
| `outbox` | 双失败时的待重放记录 |

**HTTP 与 MQTT 的载荷口径不同**（别搞混）：

| | HTTP 主路 | MQTT 兜底 |
|---|---|---|
| 到期 | 相对 `ttl_s`（HB 服务端换算成绝对 `expires_at`） | **绝对 `expires_at`**（MQTT 通道只认绝对时刻） |
| 字段 | HB F17 白名单 | 同 id **全量**字段 + 绝对到期（缺 `title` 会直接失败） |

`replay_outbox(cfg)` 可重放 outbox 里的记录。

## 接口
| 方法 路径 | 说明 |
|---|---|
| `GET /health` | 存活 |
| `GET /resolve?url=` | 解析出 `{obj_type, token, title, table_id}` |
| `GET /read?url=` | **万能读**：docx→正文纯文本；bitable→表清单+提示；sheet→sheet清单+提示 |
| `GET /schema?url=&table=` | bitable 字段 / sheet 结构 |
| `GET /bitable/records?url=&table_id=&page_size=` | 多维表记录 |
| `GET /sheets/values?url=&range=SheetId!A1:C10` | 电子表格取值 |
| `GET /bitable/changes?url=&table=&days=&type=新增` | 解析「变更汇总」表→最近批次(或近N天)的新增/更新/删除明细 |
| `GET /docx/game-updates?url=` | 解析 docx「每日更新记录」→上次/本次更新时间、本次新增游戏(NS/NS2)、工具发布；**并列出具体新增游戏名**（见下） |
| `GET /expo/notify?url=&open_days=7&new_days=7&max=20&push=1` | 解析「展览活动表」→ **逐条**给出新开幕(`open_flag`)/新收录(`new_flag`)的展览，含 `record_id`；`push=1` 时每个展览单独一张卡 |

以上三个「解析」端点（`/bitable/changes`、`/docx/game-updates`、`/expo/notify`）加 `&push=1` 即把结果组装成 HomeBrief 通知**推送到墙屏**（出口见上节「通知出口」）。`/expo/notify` 默认排除「不关注」「已参观」两种状态（2026-12-13 起）。三者推送粒度不同：前两个是聚合卡，`/expo/notify` 是**每展览一张卡**（`id` 由 `record_id` 派生，重跑只更新不重复占位，端侧可逐卡划掉不感兴趣的）。

`/docx/game-updates` 的**具体新增名单**（2026-12-16）：「每日更新记录」段只写新增个数，没有名字；网关按游戏全表的 **TitleID 与快照 diff** 得出本次新增的具体游戏（中文名/英文名/日期/状态），写进 `parsed.added_games`，推送卡逐款列名。快照落 `notice.games_snapshot`（未配则从 `notice.outbox` 同目录推导 `games-catalog.json`），**只有 `push=1` 才推进水位**——先 dry-run 核对不会吃掉增量。首次无快照只建基线，不把全表误报为新增。

可选参数：`?app=<名>` 选应用身份；若配了 `GATEWAY_API_TOKEN`，需 `X-API-Token: <token>`（或 `?token=`）。

示例：
```bash
curl 'http://127.0.0.1:10093/read?url=https://xxx.feishu.cn/base/YOUR_BASE_APP_TOKEN'
curl 'http://127.0.0.1:10093/bitable/records?url=...base/YOUR_BASE_APP_TOKEN&table_id=tblXXXXXXXXXXXXXX&page_size=3'
curl 'http://127.0.0.1:10093/expo/notify?url=...base/YOUR_BASE_APP_TOKEN&open_days=7&max=5'   # 只看不推
```

## 权限
- 应用需被文档授权（多维表/表格加机器人协作者，或租户权限）。
- docx 读需 `docx:read`；wiki 需 `wiki:space:read`（未授会 99991672）。
- 写/评论（POST）留到 P3，当前返回 501。

## 扩展
新增文档类型：在 `adapters.py` 加一个类（实现 `read`/`schema`/`records`…）+ 在 `ADAPTERS` 注册一行即可。
常见2: 想用 FastAPI 替换 `http.server` 时，`adapters/resolver/auth` 层原样复用。
