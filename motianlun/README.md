# motianlun — 摩天轮演出 → HIS 通知适配器

摩天轮（`motianlun.cn`）深圳演出数据的**抓取**与**推送**两件事。

- 抓取：调摩天轮 H5 接口拿演出列表（`molianlun_rss.py`）。
- 推送：把演出筛成**一张聚合通知卡**，交给 HIS 统一出口推给 HomeBrief（`notifier.py`）。

**接入形态 = 标准接入模式 B（HIS 侧适配器）**：业务侧（摩天轮）零改动，HIS 定时调它的只读接口，
自己判断要不要推、推哪些、什么等级。参见 `docs/design/角色定位与消息统一规范-2026-12-14.md`。

## 怎么跑

```bash
# 试算（默认行为，不推、不写屏）
/usr/bin/python3 notifier.py

# 真推（cron 用的就是这个）
/usr/bin/python3 notifier.py --push

# 只刷新给 InfoHub 读的只读快照（不推、不写价目表；上线 / 补数用）
/usr/bin/python3 notifier.py --snapshot-only

# 常用参数
--city 4403            # 城市码（4403 = 深圳）
--weeks 4              # 时间窗口（周）
--low-price 200        # 低价阈值（元）
--limit 6              # 单卡明细条数上限（HB 硬上限 8，建议 ≤6）
--max-pages 50         # 抓取分页上限
--notice-config PATH   # 出口配置（默认取网关的 config.json 的 notice 段）
--prices PATH          # 价目表路径（默认 <配置目录>/run/show-prices.json）
```

跑法：`cd motianlun && /usr/bin/python3 notifier.py --push`

## 文件

| 文件 | 作用 |
|---|---|
| `molianlun_rss.py` | API 客户端 + 分页 + 过滤（`should_include`）+ RSS 生成 + 日期工具 |
| `notifier.py` | HIS 侧适配器：抓取 → 过滤 → 跨源比价 → 定级 → 载荷 → 交 HIS 出口 |
| `docs/history/molianlun_rss.md` | 原始 RSS 用法与接口笔记（旧的独立推送路径，**保留不部署**） |
| `molianlun_rss_cron.sh` | 旧 RSS 的 cron 脚本（同上，**保留不部署**） |
| `tests/` | 离线用例（不联网、不推卡） |

## 载荷形状

单张聚合卡（**不逐场推**——逐场推会被 HB 配额淘汰殆尽，还会挤掉别的卡）：

```jsonc
{
  "id": "motianlun:digest",   // 固定 id → 重跑只更新不重复占位
  "title": "🎫 摩天轮折扣演出 · 6 场（共 79 场）",
  "source": "摩天轮折扣",
  "subtitle": "折扣力度优先 · 2026.12.15-2026.12.29",
  "layout": "list",
  "accent": "teal",           // 必须是 HB 色板名 blue/purple/green/teal
  "level": "yellow",          // 见下
  "ttl_s": 86400,             // 1 天
  "items": [ /* ≤6 条 */ ],
  "url": "https://www.motianlun.cn/show/<showId>?name=<slug>"
}
```

**`level` 为什么是 `yellow`**：2026-12-14 实测线上 `info` 档 **8/8 已满**，新卡推入即挤掉该档剩余
时间最短者（游戏更新卡）；`yellow` 档 5/6 有余量。HomeBrief 配额可配置后（整改单
`docs/design/需求单/10-homebrief-通知配额与档位分配.md` 的 H-8）再调回 `info`。`red` 是时效独占档，不占。

> **注意 yellow 档 6/6 零余量**：HB 的配额淘汰挑「同档里最早到期」的那张，而**同 id 覆盖会刷新
> `expires_at`** —— 被覆盖的卡就变成最早到期者，下一次该档满员时被挤掉的就是它。
> 稳态下速报 8:00 推、摩天轮 8:10 推，本卡永远比预售晚 10 分钟到期 → 预售先被挤，本卡安全；
> 但若速报在 8:00–8:10 之间被重跑，顺序会反转。**测试/探测用的临时卡不要用 yellow 档。**

## 今日折扣加大（`red` 单场卡，2026-12-23）

每次 `--push` 会拿本次演出与上一份只读快照 `run/shows-snapshot.json` 逐场比对：折扣数字变小
（如 `5.0折起 → 3.0折起`）或最低价变低 → 说明「同一个活动今天折扣又大了」，除聚合卡外**额外推一张
单场红卡** `id=motianlun:drop:<showId>`、`level=red`、`ttl_s=86400`、标题 `🔥 折扣加大 · <活动名>`，
最多 3 张（防刷屏）。新出现的场次不算「又大了」；快照在检测后写入，所以同一场只会在变化当天报一次。
白名单需放行 `motianlun:drop:*`（网关 `delivery_gate.notice_ids` 与 InfoHub `delivery.allowed_notice_ids` 两处）。

## 跨源比价（与飞书活动速报）

摩天轮与飞书速报都推深圳演出，**实测有 3 条完全同名**。去重口径：**谁便宜谁做主**。

- 两边都报得出最低票价 → 价低者做主，另一方让位；
- 一方无价（待查 / 免费）→ 不参与裁决；
- 归一只做**去书名号 / 标点 / 空白**，**不做模糊匹配**（宁可重复也不误杀）。

实现靠**共享价目表** `run/show-prices.json`（按 source 分槽持久化，带 `updated_at`，14 天 TTL）。
飞书 8:00 写自己的价，摩天轮 8:10 读并裁决 —— **与两个 cron 的执行顺序无关**。
**只有 `--push` 才写回价目表**（2026-12-18 评审 P0-3）：不带 `--push` 的试算 / 管理台预览只读裁决、不落盘，
真实 cron 带 `--push`，落盘行为不变。

共享的归一化 / 票价解析 / 价目表 / 裁决函数在 `feishu/common.py`（跨子项目共用一份实现）。

## InfoHub 只读投影（2026-12-19）

通知之外，演出列表也进 InfoHub 供 HB / 语音 / 控制台只读查询。**不另写抓取代码**：真跑（`--push`）时把「通过筛选的全部折扣 / 低价演出」落成 `run/shows-snapshot.json`（路径 = `<notice 配置目录>/run/`，与价目表同目录），InfoHub 用现成的 `http_json` connector 按路径读成 source `shows_motianlun`（kind 复用 `show`，与飞书活动速报同 kind、不同 source）。每日 timer 随 `--push` 刷新；上线 / 补数用 `--snapshot-only`（只落快照：不推、不写价目表）。

- **两源各留各的事实**：让位给飞书速报的场次也进快照，只带 `yield_to_feishu=true` + `feishu_price`；「谁便宜谁做主」的规则仍只 `feishu/common.py` 一份，IH 不重算。
- **抓取不完整不落快照**：上游报错 / 页数耗尽（`MotianlunClient.last_complete=False`）时跳过——IH 那边是「完整快照才提交」，半截列表会被当成「其余都下架了」。dry-run 一律不写（与价目表同一口径）。
- **`updated_at` 是「内容最近一次变化的时间」**（2026-12-20 起）：落盘前和上一份快照逐场比对（`load_previous_snapshot`，同 scope 才算数），没变的沿用旧值，新出现或有变化的才是本次生成时间；输出里的 `snapshot.changed` 就是后者的条数。背景：首次真跑（2026-12-20 08:10）后 IH 一次落了 77 条 updated——每天刷新都等于「全部演出今天更新」，门铃一次响几十下、IH 预设「按更新时间排序」也没了意义。让位裁决变了（`yield_to_feishu` / `feishu_price`）同样算变化。
- **字段在这里预整形**（IH 的声明式 mapping 只会按路径取字段）：`date_text` / `venue` / `price`（显示文本）/ `min_price` / `discount` / `yield_to_feishu` / `feishu_price` / `tags` / `url`；`expires_at` = 场次结束日 23:59:59，IH 的 active 查询据此滤掉已结束的场。改字段名要同步改 `info-hub/config.real-sources.example.json` 的 mapping 与 `info-hub/samples/motianlun-shows.json`。

## 开发纪律

- **零依赖**：只用 Python 标准库。目标机 `/usr/bin/python3`（3.12）直接跑，不建 venv、不引 pip 包。
- **业务侧零改动**：不往摩天轮加任何东西、不改它的接口；只读它的公开 H5 接口。
- **分页按实际条数推进**：**不信 `pageSize`**，按本页实际返回条数推进 offset，本页 0 新增即停。
  上游有页对齐 bug（请求 130 回 120）、有边界页超发（`offset=140` 返回 36 条且末尾 20 条是第 1 页内容）、
  有 `total` 虚高（156 → 312）。**以实际去重唯一条数为准，`total` 仅作参考。**
- **不要逐场推卡**：一张聚合卡（`items` ≤ 6）即可。HB `NOTICE_MAX_ITEMS = 8` 是硬上限。
- **`url` 必须自己拼**：摩天轮 API **没有 `showUrl` 字段**，直接取会得到空串 → 屏上点了跳不过去。用
  `molianlun_rss.show_url(showId, showName)`。
- **日期上屏用中文格式**：用 `molianlun_rss.format_date_cn()`（`12月25日`）。HomeBrief 的活动过期兜底
  按 `\d{1,2}[/-]\d{1,2}` 认日期，认到就可能把**整条**通知判过期而不下发；原格式 `2026.12.25-2027.01.02`
  会被它误解析成非法月日，靠对方的「异常即放过」侥幸不触发 —— 别依赖对方的实现细节。
- **出口只有一个**：走 HIS 唯一出口（`feishu/feishu_gateway/notifier.py` 的 `publish()`），**不要**自己发
  HTTP 或 MQTT。出口契约见 `feishu/README.md`。
- **幂等**：卡 `id` 固定为 `motianlun:digest`，重跑只更新不重复占位。
- **先试算再推**：先不带 `--push` 看筛出的条目与载荷，再真推。
- **IH 快照只认完整抓取**：`fetch_all` 的 `last_complete` 为假时不落快照；快照字段改名要同步 IH 的 mapping / 样例（见上「InfoHub 只读投影」）。
- **新增抓取 / 筛选 / 裁决逻辑必须配离线用例**：放 `tests/`，**不联网、不推卡**。跑法：
  `cd motianlun && ../main/xiaozhi-server/.venv/bin/python -m pytest tests -q`
  （系统 `/usr/bin/python3` 没有 pytest，别用它跑）。

## 部署

| 项 | 值 |
|---|---|
| 部署目录 | `/home/kali/workspace/homeinfoserver/motianlun/`（本仓即现场） |
| cron | `10 8 * * *`（每天 8:10，排在活动速报 8:00 之后 → 飞书侧先写价目表） |
| cron 日志 | `/home/kali/t2/testspace/feishu/logs/motianlun.log` |
| 出口配置 | `/home/kali/t2/testspace/feishu-gateway/config.json` 的 `notice` 段（与飞书共用） |
| 价目表 | `/home/kali/t2/testspace/feishu-gateway/run/show-prices.json`（与飞书共用） |
| 令牌 | `HB_NOTICE_TOKEN` —— 网关进程由 systemd `EnvironmentFile` 注入；独立脚本走
  `notice.http.token_file` 指向的 600 受管文件 |
