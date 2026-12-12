# 需求单 · netinv（10059）/ ha-toolkit（10050）

> 收件方：网络资产盘点与 HA 工具链维护方（`workspace/network_tools_for_home`）
> 提出：HomeInfoServer　日期：2026-12-12　优先级：**P2**
> 说明：两个服务形态相近（都以网页为主），需求合并成一份，回执可以分开写

## 一、我们怎么用它

"家里现在有多少设备、谁在线、这台是什么时候最后一次出现的"——这类问题在语音里出现的频率不低，
但**答案在网页里，不在接口里**。我们不可能为了播报一句"12 台在线"去爬 HTML：
对方一次改版，我们的插件就静默坏掉，而且坏得没有异常（返回 200 但解析出空列表）。

### S1 "家里有几台设备在线"

```
用户    家里现在有几台设备在线？
今天    netinv 只有网页 → 要么爬 HTML（改版即坏），要么答不了
期望    GET /api/assets?online=1 → {"total":12,"items":[{host,ip,mac,online,last_seen}]}
回答    「12 台在线，比平时多一台，是客厅的摄像头」
```

### S2 "谁在占带宽"（结合上一句的 MAC/主机名）

```
用户    网怎么这么慢，谁在下载？
今天    需要 IP/MAC/主机名 三元组才能和路由侧对上；网页里有，接口里没有
期望    同一份 JSON 带 host + ip + mac，我们自己做 join
```

### S3 屏端"家里有设备上线了"

```
链路    定时比对 → 发现新 MAC → POST /panel/notice（见 02 的 H-1）
今天    没有可比对的基线：要么每次爬页面，要么不做
期望    只读 JSON + `last_seen` 字段，增量比对才能做
```

### S4 10050 的鉴权把我们挡在门外

```
情况    ha-toolkit 带鉴权（历史上 `212:10050` 曾因鉴权被写成"读不到"）
问题    网页登录态（cookie/session）不适合机器调用；我们不想用一个人的账号跑自动化
期望    独立的**只读 token**（与网页登录态分离，可单独吊销），只管读
```

## 二、现状与证据

| 服务 | 端口 | 现状 |
|---|---|---|
| netinv | `10059` | 网页为主；经 VIP `200` 正常 |
| ha-toolkit | `10050` | 带鉴权；经 VIP `200` 正常；`212:10050` 曾因鉴权被记为"读不到" |

共性缺口：**没有面向机器的只读 JSON 端点**；schema 没有文档化（字段名只能从页面或源码里推）。

## 三、需求

**N-1（P2）**：提供一个只读 JSON 端点，返回资产清单，**带独立只读 token**。

```jsonc
// GET /api/assets?online=1&limit=200   Authorization: Bearer <readonly-token>
{"total":12,
 "items":[{"host":"livingroom-cam","ip":"192.168.5.61","mac":"aa:bb:cc:dd:ee:ff",
           "online":true,"last_seen":"2026-12-12T16:38:02+08:00",
           "vendor":"...","iface":"br-lan"}],
 "serverTime":"2026-12-12T16:40:00+08:00"}
```

- 只读 token：与网页登录态分离，可单独吊销，只能读这组端点。
- `last_seen` 带时区（G-2），是"最后一次见到"而不是"最后修改记录"。
- 无 `limit` 时给默认上限并返回 `total`（别一次吐全表）。

**N-2（P2）**：schema 固化并写进 README。加字段可以，删改要先说——我们已经吃过"字段静默消失"的账。

## 四、验收

```bash
# netinv
curl -s -H "Authorization: Bearer $RO" 'http://192.168.5.100:10059/api/assets?online=1&limit=5' \
  | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d["total"],len(d["items"]));print(d["items"][0])'
# 期望：total 是整数；items[0] 含 host/ip/mac/online/last_seen（且 last_seen 带时区）

# ha-toolkit：只读 token 能读、写操作仍被拒
curl -s -o /dev/null -w 'read=%{http_code}\n' -H "Authorization: Bearer $RO" \
  'http://192.168.5.100:10050/api/assets?limit=1'
curl -s -o /dev/null -w 'write=%{http_code}\n' -X POST -H "Authorization: Bearer $RO" \
  'http://192.168.5.100:10050/api/assets'
# 期望：read=200，write=403（只读 token 不能写）
```

## 五、通用要求

| # | 本服务缺口 |
|---|---|
| G-1 | `/health` 补 `{ok,name,version,serverTime,tz}` |
| G-2 | `last_seen` 必须带时区偏移（现在页面上的时间格式未声明时区） |
| G-3 | 错误体统一 `{"error":{"code","message"}}`；鉴权失败给 `UNAUTHORIZED` / `TOKEN_REVOKED` 区分 |
| G-4 | 若新增端口，登记 `/etc/ha-ports.registry` |

## 六、不请求

- 不请求写操作（不改资产备注、不触发扫描、不下发配置）。本项目只读。
- 不请求爬虫友好的页面改造（我们要的是 JSON，不是更好爬的 HTML）。
- 不请求历史趋势（在线时长统计一类的，暂不做）。
