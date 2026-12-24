# 摩天轮（motianlun.cn）深圳演出折扣 RSS 爬虫 —— 部署与对接文档

> ⚠️ **历史参考（已归档）**：旧独立 RSS 推送路径，已声明不部署；摩天轮现行推送口径与 HIS 适配真值见 [`../../README.md`](../../README.md)。
>
> **2026-12-14 更新**：本文件描述的 **RSS 对外订阅路径已保留但不部署**（无 `/var/www/rss`、无 nginx location、无订阅者）。
> **墙屏推送走另一条路**：`motianlun/notifier.py`（HIS 侧适配器）→ HIS 统一出口 → HomeBrief。
> 推送相关的口径、部署、纪律见 **`motianlun/README.md`**；本文只讲 RSS 抓取与部署。

## 1. 产出位置

| 文件 | 用途 |
|------|------|
| `molianlun_rss.py` | 主爬虫（Python 标准库，零第三方依赖） |
| `molianlun_rss_cron.sh` | cron 定时 wrapper（自动建目录、输出日志） |
| `notifier.py` | **墙屏推送适配器**（2026-12-14 新增，见 `motianlun/README.md`） |

## 2. 运行环境

- **Python**：3.8+（只用到 `urllib.request`、`xml.etree.ElementTree`、`argparse`、`datetime` 标准库）
- **OS**：Linux / macOS / WSL（需要 `bash` 用于 cron wrapper）
- **网络**：服务器必须能直连 `www.motianlun.cn:443`（HTTPS）

## 3. 直接跑（手动 / 调试）

```bash
cd /home/kali/t2/workspace/AirMonitor

# 默认参数：深圳（cityId=4403），4 周窗口，200 元低价阈值
python3 tools/molianlun_rss.py --out /tmp/molianlun-shenzhen.xml

# 常用参数组合
python3 tools/molianlun_rss.py --out - --all          # stdout 输出，不过滤
python3 tools/molianlun_rss.py --city 4403 --weeks 6 --low-price 300 --verbose

# 指定其他城市（需要先查到城市的 cityId）
python3 tools/molianlun_rss.py --city 3102 --city-name "上海" --out /tmp/molianlun-shanghai.xml
```

### 参数说明

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--city` | `4403` | 城市 cityId（深圳=4403，上海=3102，广州=4401——在浏览器 DevTools 里调接口看 response 里的 cityId） |
| `--city-name` | `深圳` | 城市中文名，用于 RSS channel 标题 |
| `--out` | `/tmp/molianlun-shenzhen.xml` | RSS 输出路径，`-` 表示 stdout |
| `--weeks` | `4` | 只保留演出时间在未来 N 周内的 |
| `--low-price` | `200` | 低价阈值；≥ 该价且无折扣的演出会被排除 |
| `--all` | 关 | 不过滤，全部演出都输出 |
| `--max-pages` | `50` | 最多拉多少页（每页 20 条，防 API 炸） |
| `--verbose` | 关 | `--verbose` 或 `-v`，把每条 include/skip 的原因打印到 stderr |

### 当前硬编码的过滤规则（改代码位置见下方 §4）

- `showType.name == "Children"` → 排除（儿童亲子）
- `price > 800` → 排除（高价演唱会）
- 已经过期的演出 → 排除
- 超出 `--weeks` 时间窗口 → 排除
- 既不是低价（`price ≤ --low-price`）也没有折扣 → 排除

## 4. 改过滤规则

所有过滤和排序都在 `molianlun_rss.py` 里，直接改代码：

| 想改什么 | 改哪里 |
|----------|--------|
| 去掉儿童类 | 已经排除；想恢复就删 `if stype.get("name") == "Children"` 那三行 |
| 高价阈值 800 | 改 `if price > 800:` 里的数字 |
| 加排除类型 | 在 `should_include()` 函数里加类似 `if stype.get("name") in ("Exhibition","Sports"): return False, "排除展览/体育"` |
| 改排序优先级 | 改 `_sort_key()` 返回元组的字段顺序；要折扣力度优先就 `(disc_num, price)`，要价格优先就 `(price, disc_num)` |

### showType.name 完整枚举（2026-12-13 实测）

| name | displayName |
|------|-------------|
| `Concert` | 音乐会 |
| `VocalConcert` | 演唱会 |
| `Drama` | 话剧歌剧 |
| `LOCAL_LIFE` | Livehouse |
| `Dancing` | 舞蹈芭蕾 |
| `Children` | 儿童亲子 |
| `Acrobatics` | 曲艺杂谈 |
| `Sports` | 体育赛事 |
| `Exhibition` | 展览市集 |

## 5. 服务器部署

### 5.1 基础部署（单 cron + 本地文件）

```bash
# 1. 复制脚本到服务器
scp tools/molianlun_rss.py tools/molianlun_rss_cron.sh user@server:/srv/rss-crawler/

# 2. 本地测试一遍
ssh user@server "python3 /srv/rss-crawler/molianlun_rss.py --out /tmp/molianlun-test.xml --verbose"
# 看输出里有没有 "[OK]" 和 item 数量

# 3. 设 cron（每天 8:00 刷新）
crontab -e
# 加一行（注意：cron 里不要用 ~，写绝对路径）：
# 0 8 * * * bash /srv/rss-crawler/molianlun_rss_cron.sh /srv/rss-crawler/output/molianlun-shenzhen.xml >> /var/log/molianlun-rss.log 2>&1

# 4. 日志轮转（可选，防 log 无限增长）
sudo tee /etc/logrotate.d/molianlun-rss <<'EOF'
/var/log/molianlun-rss.log {
    daily
    rotate 7
    compress
    missingok
    notifempty
}
EOF
```

### 5.2 让 RSS 可被订阅（3 种常见方案）

RSS 阅读器需要通过 HTTP/HTTPS 拉取这个 `.xml`。AirMonitor 的 web_server 只提供 `index.html` 单文件，**没有通用静态目录路由**，所以需要单独解决：

**方案 A：放在已有 nginx 反代的目录下（最简单，推荐）**

```bash
# 假设你的 nginx 已经反代 web_server 到 am.669915.xyz
# 找一个 nginx 配置里允许直接访问文件的目录
# 比如 /var/www/rss/

mkdir -p /var/www/rss
# 改 cron 输出路径直接指到这里：
crontab -e
# 0 8 * * * bash /srv/rss-crawler/molianlun_rss_cron.sh /var/www/rss/molianlun-shenzhen.xml >> /var/log/molianlun-rss.log 2>&1

# 如果 nginx 还没有对 /rss/ 路径的直接文件服务，加一段：
# server {
#     ...
#     location /rss/ {
#         alias /var/www/rss/;
#         autoindex off;
#         expires 6h;
#         add_header Cache-Control "public";
#     }
# }
```

→ 最终订阅 URL：`https://am.669915.xyz/rss/molianlun-shenzhen.xml`

**方案 B：用 GitHub Pages / Cloudflare Pages 免费托管**

把 RSS xml 存仓库、用 Actions 每天刷新 Pages。适合不想碰服务器 nginx 的情况。略。

**方案 C：作为 AirMonitor web_server 的附加 endpoint**

在 `web_server/app.py` 里加一个单独的 route 直接 FileResponse RSS 文件。如果你已经在这个代码仓里部署了 FastAPI：

```python
# web_server/app.py 里加
from fastapi.responses import FileResponse

@app.get("/rss/molianlun-shenzhen.xml")
def rss_molianlun():
    rss_path = Path(__file__).parent / "static" / "rss" / "molianlun-shenzhen.xml"
    if not rss_path.exists():
        raise HTTPException(404, "RSS not generated yet")
    return FileResponse(rss_path, media_type="application/rss+xml")
```

然后改 cron 输出到 `web_server/static/rss/molianlun-shenzhen.xml` 并重启 web_server。

## 6. RSS 结构速览

```xml
<?xml version='1.0' encoding='utf-8'?>
<rss version="2.0">
  <channel>
    <title>摩天轮 深圳 演出折扣速递</title>
    <link>https://www.motianlun.cn/深圳</link>
    <description>深圳地区摩天轮平台折扣演出自动聚合。筛选条件：票价 ≤ ¥200 或有折扣标记，演出时间在未来 4 周内。数据源：motianlun.cn 公开 API（非登录态）。</description>
    <language>zh-CN</language>
    <pubDate>Sun, 13 Dec 2026 08:00:00 GMT</pubDate>
    <lastBuildDate>Sun, 13 Dec 2026 08:00:00 GMT</lastBuildDate>
    <generator>molianlun_rss.py</generator>
    <ttl>360</ttl>

    <!-- 排序规则：折扣力度大→小，同折扣下便宜→贵 -->
    <item>
      <title>12月11-13日法语音乐剧《茶花女》  ￥300起</title>
      <link>https://www.motianlun.cn/show/6aa61ee32a00f200015b352a?name=...</link>
      <guid isPermaLink="false">6aa61ee32a00f200015b352a</guid>
      <pubDate>Sat, 12 Dec 2026 16:00:00 GMT</pubDate>
      <category>话剧歌剧</category>
      <description>
        <!-- 纯 HTML，RSS 阅读器直接渲染 -->
        🔥 折扣：3.4折起
        类型：话剧歌剧 🎟️
        时间：2026.12.13
        场馆：深圳坪山大剧院-大剧场（深圳）
        票价：¥300起
        <img src="海报URL" ... />
      </description>
    </item>
    <!-- ... 更多 item -->
  </channel>
</rss>
```

- `item.title` 里包含演出名 + 票价；`description` 里有完整信息 + 折扣徽章 + 海报缩略图
- `pubDate` 取演出的**开始日期**（方便按时间线排序）
- `ttl=360` 表示 RSS 阅读器建议 6 小时刷新一次（和 cron 每天 8 点刷对齐）

## 7. 订阅方式

把最终的 HTTP URL（比如 `https://am.669915.xyz/rss/molianlun-shenzhen.xml`）贴进：

| 客户端 | 怎么加 |
|--------|--------|
| Feedly | Add Content → 贴 URL |
| NetNewsWire (Mac/iOS) | + → Add Feed → 贴 URL |
| Inoreader | Add new subscription → 贴 URL |
| RSSHub Radar 浏览器扩展 | 直接在 motianlun.cn 页面上点它的 RSS 图标（如果我们未来把 RSS 挂到了 API 输出里） |
| 浏览器自带 | 直接访问 URL，Firefox/Opera 会自动识别 RSS |

## 8. API 底层（2026-12-13 实测，可能变）

爬虫直接打 motianlun.cn 前端用的公开 API，**不需要登录**，但 CloudWAF 要求带对 headers：

```
POST https://www.motianlun.cn/mtl_recommendapi/pub/search/v4/find_show_list?src=web&time=XXX&ver=6.94.1

Headers:
  User-Agent: 正常桌面浏览器 UA
  Content-Type: application/json
  Origin: https://www.motianlun.cn
  Referer: https://www.motianlun.cn/shenzhen
  src: web
  ver: 6.94.1
  X-Requested-With: XMLHttpRequest

Body:
  {"cityId":"4403","showCityList":["4403"],"offset":0,"length":50,"sorting":"weight",...}
```

深圳 cityId = `4403`。折扣字段在响应的每个 item 里：`displayDiscount: true` + `discountInfo: {"num":"3.4","suffix":"折起"}`。

### API 维护风险

- **`ver=6.94.1` 是硬编码**。摩天轮前端版本升级（7.x）可能导致 API 返回异常。爬虫里 `API_VER` 常量在文件顶部，改一个数字就行；也可以先去浏览器 F12 Network 面板看前端实际用的 `ver`。
- CloudWAF 如果升级加了浏览器指纹，纯 curl 可能被拦。那时退换成 Playwright/Requests + undetected-chromedriver 方案（大约 10 行改动）。
- 不建议打太快：`fetch_all()` 里有 0.5s 间隔，保持住。

### 接口发现过程（备忘）

1. 先试了旧域名 `momolive.com` → **已经卖掉**（Spaceship 上挂 $10,000）
2. 查真实域名 → `motianlun.cn`（国内版）+ `moretickets.com`（海外版）
3. moretickets.com 的 JS bundle 里暴露了 `unify.moretickets.com` 网关 + `/user/foundation/pub/hot_sell/page/v1` 路径
4. 但 moretickets.com 只覆盖 HK/MO/SG/JP 等海外城市，`location/options/v1` 不返回内地
5. 用 Playwright 浏览器 Agent 抓 motianlun.cn 的 Network tab，拿到中文站的真实 API：
   - 网关 = `www.motianlun.cn`（直接在主域下挂 API 路径）
   - 路径 = `/mtl_recommendapi/pub/search/v4/find_show_list`
   - cityId 通过 `showCityList: ["4403"]` 过滤
6. curl 复现 → 成功；Python urllib 复现 → 成功

## 9. 常见问题排查

### cron 跑了但 RSS 文件没生成

```bash
# 1. 手动跑一遍看 stderr
python3 /srv/rss-crawler/molianlun_rss.py --out /tmp/test.xml --verbose 2>&1 | tail -20

# 2. 查 cron 日志
tail -50 /var/log/molianlun-rss.log

# 3. 查 cron 环境（关键！cron 里 PATH 可能没 python3）
which python3                # 确认在哪
crontab -l                    # 确认是用绝对路径调的
# 如果 python3 不在 cron PATH：
#   - 要么 crontab 里写 python3 的绝对路径（/usr/bin/python3）
#   - 要么 crontab 开头加 PATH=/usr/local/bin:/usr/bin:/bin
```

### API 返回 418 或 "疑似攻击行为"

CloudWAF 拦截了。检查 `molianlun_rss.py` 里的 `DEFAULT_HEADERS`，特别是：
- `X-Requested-With: XMLHttpRequest`（必须）
- Origin / Referer 对不对
- User-Agent 不要太短

### API 返回 200 但 item 全是 null

检查 `cityId` 是不是真的是 `"4403"`（字符串不是数字），以及 `showCityList: ["4403"]` 格式对不对。

### RSS 阅读器拉不到（404 / 空）

```bash
# 1. 确认文件在
ls -la /var/www/rss/molianlun-shenzhen.xml

# 2. 确认 nginx 能直接 GET
curl -sI https://am.669915.xyz/rss/molianlun-shenzhen.xml

# 3. 确认是合法 RSS
python3 -c "import xml.etree.ElementTree as ET; ET.parse('/var/www/rss/molianlun-shenzhen.xml'); print('OK')"
```

### 想换其他城市

浏览器 F12 → Network → 切换城市 → 看 `find_show_list` 请求 body 里 `cityId` 字段，抄下来给 `--city`。
