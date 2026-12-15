# 对接单 · framestory 语义搜图（fsembed）

> 收件方：framestory owner（`workspace/framestory`，服务 `fsembed_server`）
> 提出：HomeInfoServer　日期：2026-12-15　优先级：**P1**
> 缘起：2026-12-15 用户拍板 —— **语义搜图整块归 framestory 做**（建索引 + 检索端点 + 展示），HIS 只当**调用方**（语音/客户端入口）。
> 本单不是"请加一个接口"，而是**移交 + 契约确认**：接口你们已经有了，缺的是索引和一条生产契约。

## 一、这单要解决什么

语义搜图 = 说一句"找去年夏天在海边的照片" → 出图。这条链上四个环节：

| 环节 | 归谁 | 现状 |
|---|---|---|
| 照片索引（19 万张 → 向量） | **framestory** | ❌ **从没建过**，索引里只有 **12 条** |
| 检索端点（文搜图 / 图搜图） | **framestory** | ✅ 代码已有（`/search/text`、`/search/image`） |
| 展示（App 内 / 屏端 / 客户端） | **framestory** | 你们自己定 |
| 语音入口（"帮我找…" → 调检索 → 出图） | HIS | 等上面两项就绪后做，**不持索引** |

一句话：**瓶颈是索引，不是接口。** 接口早就能用，库里只有 12 张照片，所以谁调都是空。

## 二、现状与证据（2026-12-15 实测）

| 项 | 实测值 | 说明 |
|---|---|---|
| `GET 222:20004/status` | `ok:true`、`provider:CPUExecutionProvider`、`rss_mb:1600`、**`img_index_total:12`**、`dim:512`、`uptime_s:51002` | 服务活着，索引只有 12 条 |
| `222:20004` 索引文件 | `/home/kali/runspace/hif_models/fsembed/run/data/img.faiss` 24,762 B | 512×4 B=2048 B/条 → **≈12 条**，与 `/status` 一致 |
| `231:10055`（旧实例） | **无响应**；unit `fsembed-server.service` 已 `stop`、仍 `enabled`（重启会回来） | 日志尾部 `OSError: [Errno 98] Address already in use` |
| `231` 的 `runspace/framestory/fsembed_server/run/data/` | `img.faiss` 24,762 B + `meta.db` 8,192 B，mtime **2025-11-13** | 与 222 那套同源快照，之后没有任何写入 |
| 照片总量 | NAS `//192.168.5.211/Backup/Album_Main` → `/home/kali/nas/photos`（三台已挂）；`photos_score` 表 **192,368** 行 | 索引缺口 ≈ 19 万张 |
| `POST /search/text` | `{"text":"…","k":20}` → `{"hits":[[{score,root_key,rel,…}]]}` | **`hits` 是"每个 text 一组"的二维数组**，别按一维解 |
| 过滤能力 | **无** `filter` / `taken_at` / `place` 参数 | 03 号单 F-2 仍未落地 |
| `model_id` 指纹 | 不符 → **403**，且校验排在路径分发之前 | `/status` 的 `errors` 里已有 2 次 `model_id 不符（请求方空 ≠ chinese-clip-vit-base-patch16）` |

> 两条历史遗留别踩：
> ① 03 号单里写的 `/search/text {"query":…,"limit":…}` **与实现不符**（实现是 `text`/`texts` + `k`）。按 `query` 传会**静默返回空 hits**，不报错——这是最费时间的一种坏法，建议对未知键直接 400。
> ② `fsembed_server.py` 只读 `envs/fsembed.env`，**完全不看 `os.environ`**；用 systemd `Environment=` 注入参数不会生效。

## 三、framestory 侧要交付的（FS-1 ~ FS-6）

**FS-1（P1，核心）索引全量**
把 NAS 上约 19 万张照片的 CLIP 嵌入灌进正式索引（`batch_dirs.py` 已有按目录批量 + clip/face 并发的实现，可直接用）。需要一起给出：

- 实际入索引条数（以 `/status` 的 `img_index_total` 为准）与失败清单（读图失败 / 坏 EXIF / 非图片）；
- 索引真值在**哪台机、哪个目录**（只允许一份真值）；
- **增量策略**：新照片怎么进（同步时自动 / 定时扫描 / 手动 batch），失败怎么补；
- 预计耗时与占用的机型（58 有 22G 卡可批量，222/231 只能 CPU——CLIP 单图 CPU 是 **357 ms**，19 万张约 19 h，务必别在 222 上跑全量把 20001/20002/20003 挤死）。

**FS-2（P1）生产端点契约**
明确一个**唯一生产端点**，并写清：端口、所在机、unit 名（是否 systemd 托管 / 是否开机自启）、鉴权方式（`FSEMBED_TOKEN` 现状）、要求的 `model_id` 常量、`/status` 中可用于探活的字段。现在 231:10055 与 222:20004 两套并存，且 231 那套 `enabled` 还开着——**必须指定一套为准**，另一套建议 `disable`，否则重启后会出现"两个端口、两份索引"。

**FS-3（P1）时间/地点过滤**（承 03 号单 F-2）
`/search/text`、`/search/image` 支持 `filter`，至少 `taken_at` 闭区间，能带 `place` 更好；返回项带 `score` + `root_key`/`rel` + `taken_at`，便于调用方 join。语音里的照片问题几乎都带时间限定（"去年夏天""上个月"），纯相似度排序会把 2023 和 2026 的海边混在一起。

**FS-4（P2）缩略图可直接取**
`GET /thumb` 返回的 URL 要能被**非 framestory 客户端**直接 GET（相对路径可以，但要说明按什么前缀拼、要不要 token）。HIS 的客户端和屏端不实现你们的鉴权流程。

**FS-5（P2）错误机读**
`{"ok":false,"error":"中文"}` 补 `code`（如 `MODEL_ID_MISMATCH` / `EMPTY_TEXT` / `BAD_PATH`）。我们这边要区分"调用参数错"和"服务异常"，中文句子一改措辞就会误判。

**FS-6（P2）端口台账**
生产端点登记到 `/etc/ha-ports.registry`（**真值在 230，是软链，改之前先 `readlink -f`**），写清用途/所在机/主备。

## 四、HIS 侧只做这些（边界，先说清免得来回问）

1. **不做索引**、不复制索引、不持有照片库真值。19 万张的嵌入我们不碰。
2. 只做**入口**：语音 → 插件 → 调 FS-2 的端点 → 把结果（含缩略图地址）交给客户端/屏端。插件名暂定 `search_photos`，要不要做、什么时候做，**等 FS-2 端点确定后**再排。
3. 现有 `222:20004` 的 `hif-fsembed.service`（HIS 部署的 unit）**本轮先不动**（用户 2026-12-15 拍板"先不动"），但请知悉：它的索引是 12 条快照、**不是真值**；FS-2 定了之后，HIS 侧调用方一律走 FS 指定端点，这个实例的存废另行拍板。
4. **不改 framestory 的代码**。本单只提需求，改动全部由你们按自己仓库流程做。

## 五、验收（可直接复制）

```bash
BASE=http://192.168.5.231:10055        # 换成 FS-2 指定的端点
MID=chinese-clip-vit-base-patch16       # 换成 FS-2 指定的 model_id

# 1) 索引规模（FS-1）
curl -s --noproxy '*' $BASE/status | python3 -c \
 'import json,sys;d=json.load(sys.stdin);print("idx=",d["img_index_total"],"dim=",d["dim"],"prov=",d["provider"])'
# 期望：idx ≈ 19 万（不是 12）

# 2) 文搜图 + 时间窗（FS-3）
curl -s --noproxy '*' -X POST $BASE/search/text -H 'Content-Type: application/json' \
 -d "{\"model_id\":\"$MID\",\"text\":\"海边\",\"k\":5,\"filter\":{\"taken_at\":{\"gte\":\"2025-06-01\",\"lte\":\"2025-08-31\"}}}" \
 | python3 -c 'import json,sys;h=json.load(sys.stdin)["hits"][0];print(len(h));print(h[0])'
# 期望：5 条，全部落在 2025-06-01 ~ 2025-08-31，带 score + root_key/rel + taken_at

# 3) 缩略图可取（FS-4）
curl -s -o /dev/null -w '%{http_code}\n' --noproxy '*' "<上一步打印的 thumb 地址>"
# 期望：200

# 4) 错误机读（FS-5）
curl -s --noproxy '*' -X POST $BASE/search/text -H 'Content-Type: application/json' -d '{"model_id":"wrong","text":"x"}'
# 期望：403 且带 code（现在是中文句子）
```

## 六、回执

请在回执里给出：FS-1 的实际条数与失败清单路径、FS-2 的端点三件套（机/端口/unit）、FS-3 的参数形状、FS-6 的台账行原文。HIS 侧拿到 FS-2 就排语音插件的活。

## 七、不请求

- 不请求改 `10054` 的同步协议、不为第三方开同步通道。
- 不请求人脸聚类相关（`/faces` 那套按你们自己的 M5 节奏走，HIS 暂不接）。
- 不请求写接口（上传 / 改 caption / 删除）。
- 不请求为 HIS 单独做一套索引或单独的端口。
