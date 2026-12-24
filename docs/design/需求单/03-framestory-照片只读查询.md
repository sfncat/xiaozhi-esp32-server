# 需求单 · framestory（10054 sync / 10055 fsembed）

> 收件方：framestory owner（`workspace/framestory`，服务 `fsembed_server`）
> 提出：HomeInfoServer　日期：2026-12-12　优先级：**P1**
> 补一句：照片是本项目「收集」环节里**信息密度最高**的一路，缺它这条链路只能算半条

## 一、我们怎么用它

语音里关于照片的问题几乎都带**时间或地点限定**——"去年夏天"、"上个月"、"在海边"。
纯语义检索（文搜图）解决"内容"，解决不了"哪段时间"。所以我们要的是
**元数据过滤 + 语义打分**两件并联，而不是替换它现有的检索。

### S1 带时间限定的找图

```
用户    找一张去年夏天在海边拍的照片
小智    调工具 search_photos(text="海边", from="2025-06-01", to="2025-08-31")
今天    POST /search/text {query:"海边"} 只能拿全局相似度排序
        → 结果里混着 2023 年、2026 年的海边照片，用户要翻很久才对
期望    /search/text 接受 filter（至少 taken_at 闭区间）→ 只在区间内排序
        → 返回 score 与 record_id，便于和元数据 join
回答    「找到 3 张，2025 年 7 月在青岛拍的，要显示在屏上吗？」
```

### S2 "上个月拍了多少张"

```
用户    上个月拍了多少张照片？
今天    无计数接口；10054 是同步协议，10055 只有检索
期望    GET /photos?from=&to=&limit=1 的响应里带 total（或 HEAD 拿 count）
回答    「八月拍了 412 张，比七月少了些」
```

### S3 屏端相框按日期取图

```
屏端    今日相框：取 5 年前的今天附近拍的 3 张
今天    只能靠同步协议全量同步下来自己存一份 → 等于把 framestory 的库复制一遍
期望    只读查询接口：GET /photos?from=&to=&limit=3&order=random，返回 thumb_url
        → 屏端直接拿缩略图地址，不碰原图、不做同步
```

### S4 探活误报

```
探活    GET http://192.168.5.100:10054/ → 426 {"error":"客户端版本过旧，请升级到 v4 后再同步"}
判断    服务是活的，是协议在拒；但脚本只看到"非 2xx"就报警
期望    426 带 machine-readable 字段，脚本能区分"协议不匹配"与"服务异常"
```

## 二、现状与证据

| 端点 | 现状 | 判定 |
|---|---|---|
| `10054` | **版本化同步协议**，非 v4 客户端直接 `426 {"error":"客户端版本过旧，请升级到 v4 后再同步"}` | 第三方读不了，也没打算让第三方读 |
| `10055` `fsembed_server.py` | 有 `/status`、`/embed/images`、`/embed/text`、`/index/add`、`/search/image`、`/search/text`、`/faces` | **文搜图有，结构化过滤没有** |
| `/search/text` | 返回相似度排序 | 无 `filter`，无 `taken_at` 限定 |

实测 `GET http://192.168.5.100:10054/` → `426`（服务活着）；
`10055` 经 VIP 目前 `502`，见 `../history/00-跨服务-VIP端口转发表.md` 的 G-0（本单不重复提）。

## 三、需求

**F-1（P1）**：提供一个**只读查询 API**（不必和同步协议共用端口，也不必改 10054 的协议语义），
分页返回照片元数据：

```jsonc
// GET /photos?from=2025-06-01&to=2025-06-30&place=青岛&limit=20&cursor=<opaque>
{"total":132,"results":[
  {"record_id":"...","taken_at":"2025-06-18T17:42:11+08:00","place":"青岛",
   "caption":"...","thumb_url":"/thumb/<id>","width":4032,"height":3024}],
 "next_cursor":"..."}
```

- `from` / `to` 闭区间，`taken_at` 本地日语义（见 G-2）。
- `thumb_url` 可以是相对路径，但**必须能直接 GET 到**（屏端不实现你的鉴权流程以外的任何逻辑）。
- `total` 存在，S2 直接可用。

**F-2（P1）**：`/search/text` 支持 `filter`（至少 `taken_at` 区间，能带 `place` 更好），
并返回 `score` 与 `record_id`，便于和 F-1 的元数据 join。现在只能拿到相似度排序，没法限定"去年夏天"。

**F-3（P2）**：10054 的 `426` 带 machine-readable 字段，例如
`{"code":"PROTOCOL_TOO_OLD","min":"v4","message":"客户端版本过旧…"}`。
纯中文句子让所有探活脚本只能靠字符串匹配，一改措辞就误判。

## 四、验收

```bash
# F-1：区间查询 + 缩略图可取
curl -s 'http://192.168.5.100:<新端口>/photos?from=2025-06-01&to=2025-06-30&limit=5' \
  | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d["total"],len(d["results"]));print(d["results"][0]["thumb_url"])'
curl -s -o /dev/null -w '%{http_code}\n' 'http://192.168.5.100:<新端口><上一步打印的 thumb_url>'
# 期望：total 是数、5 条结果、thumb_url 回 200

# F-2：检索带时间窗
curl -s -X POST 'http://192.168.5.100:<新端口>/search/text' -H 'Content-Type: application/json' \
  -d '{"query":"海边","filter":{"taken_at":{"gte":"2025-06-01","lte":"2025-08-31"}},"limit":5}'
# 期望：返回项全部落在区间内，且带 score + record_id

# F-3：协议错误可机读
curl -s http://192.168.5.100:10054/ | python3 -c 'import json,sys;print(json.load(sys.stdin).get("code"))'
# 期望：PROTOCOL_TOO_OLD
```

## 五、通用要求

| # | 本服务缺口 |
|---|---|
| G-1 | `/status` 建议对齐成 `{ok,name,version,serverTime,tz}`（现在有自己的形状，能加字段就行） |
| G-2 | `taken_at` 必须带时区偏移。EXIF 里常是**无时区的本地时间**，请明确按什么时区解释（我们建议 `Asia/Shanghai`，并在字段说明写死） |
| G-3 | `{"ok":false,"error":"中文"}` 缺 `code` —— 见 F-3，两个端口一起改 |
| G-4 | 新开的只读端口请登记 `/etc/ha-ports.registry`（用途、所在机、主备），并在本单回执里给出端口号 |

## 六、不请求

- **不请求**改 10054 的同步协议、不请求给第三方开同步通道（那套是给自家客户端的，第三方不该进）。
- **不请求**写接口（上传 / 改 caption / 删除）。
- **不请求**人脸聚类接口的改造（`/faces` 现在够用，我们暂不接）。
