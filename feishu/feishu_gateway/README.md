# Feishu Doc Gateway（P1）

通用飞书云文档本地 HTTP 服务。零第三方依赖（Python 标准库），用应用 `tenant_access_token` 读飞书云文档。
把任意飞书链接解析成类型后，统一返回 JSON。

## 启动
```bash
cd /home/kali/workspace/homeinfoserver/feishu
/usr/bin/python3 -m feishu_gateway --config /home/kali/t2/testspace/feishu-gateway/config.json
```
配置同目录 `.env` 放 `FEISHU_APP_ID` / `FEISHU_APP_SECRET`（及可选 `GATEWAY_API_TOKEN`）。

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
| `GET /docx/game-updates?url=` | 解析 docx「每日更新记录」→上次/本次更新时间、本次新增游戏(NS/NS2)、工具发布 |
| `GET /expo/notify?url=&open_days=7&new_days=7&max=20&push=1` | 解析「展览活动表」→ **逐条**给出新开幕(`open_flag`)/新收录(`new_flag`)的展览，含 `record_id`；`push=1` 时每个展览单独一张卡 |

以上三个「解析」端点（`/bitable/changes`、`/docx/game-updates`、`/expo/notify`）加 `&push=1` 即把结果组装成 HomeBrief 通知**推送到墙屏**（MQTT，配置见 `config.notice`）。`/expo/notify` 默认排除「不关注」「已参观」两种状态（2026-12-13 起）。三者推送粒度不同：前两个是聚合卡，`/expo/notify` 是**每展览一张卡**（`id` 由 `record_id` 派生，重跑只更新不重复占位，端侧可逐卡划掉不感兴趣的）。

可选参数：`?app=<名>` 选应用身份；若配了 `GATEWAY_API_TOKEN`，需 `X-API-Token: <token>`（或 `?token=`）。

示例：
```bash
curl 'http://127.0.0.1:8787/read?url=https://xxx.feishu.cn/base/YOUR_BASE_APP_TOKEN'
curl 'http://127.0.0.1:8787/bitable/records?url=...base/YOUR_BASE_APP_TOKEN&table_id=tblXXXXXXXXXXXXXX&page_size=3'
curl 'http://127.0.0.1:8787/expo/notify?url=...base/YOUR_BASE_APP_TOKEN&open_days=7&max=5'   # 只看不推
```

## 权限
- 应用需被文档授权（多维表/表格加机器人协作者，或租户权限）。
- docx 读需 `docx:read`；wiki 需 `wiki:space:read`（未授会 99991672）。
- 写/评论（POST）留到 P3，当前返回 501。

## 扩展
新增文档类型：在 `adapters.py` 加一个类（实现 `read`/`schema`/`records`…）+ 在 `ADAPTERS` 注册一行即可。
常见2: 想用 FastAPI 替换 `http.server` 时，`adapters/resolver/auth` 层原样复用。
