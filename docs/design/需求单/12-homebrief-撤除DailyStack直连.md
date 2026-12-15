# 整改单 · homebrief 撤除 DailyStack 直连（死代码清理）

> 收件方：HomeBrief owner（`workspace/HomeBrief`，panel `10060` / 生产 `https://hb.669915.xyz`）
> 提出：HomeInfoServer　日期：2026-12-15　优先级：**P1**
> 编号：**H-11 / H-12 / H-13**（承接 10 号单的 H-8/H-9/H-10，编号不冲突）
> 前置：**本单无前置，可立即执行**（DS 这条线从未通过，撤除零风险 —— 见 §一 S12）
> 性质：本单按**整改单**处理。三条都是「撤除与清理」，不改你们的业务逻辑。
> 依据：`docs/design/角色定位与消息统一规范-2026-12-14.md` §2 硬规矩②、§7.3、§8.3 第 4 步
> **版本**：2026-12-15 v2（**改掉了 v1 的「必须先切后撤」前置** —— 理由不成立，见 §一 S12；并修正了 v1 的行号与「环境变量残留」两处事实错误，见 §二）

## 〇、一句话

**把 `DailyStackClient` 这套代码直接删掉 —— 不用等 11 号单，不用观察期。**
理由很简单：**它从来没有通过过**，屏上待办一直就是空的，撤掉它屏上不会有任何可见变化。

## 一、我们怎么用它

### S12 这条直连从来没通过过，所以直接撤，没有「先切后撤」这回事

```
现状    线上实测（2026-12-15 00:25，230 / VIP 10060 都一样）：

            GET /health →
            "upstreams": {
              "airmonitor": { "state":"ok", "ok":true, "age_s":6,
                              "feeds": {"weather":{"ok":true},
                                        "air":{"ok":true},
                                        "linkage":{"ok":true}} },
              "dailystack": { "url":"https://ds.669915.xyz",
                              "configured": false,     ← 从来没配过令牌
                              "state": "idle",
                              "ok": false, "age_s": null, "err": null }
            }

            GET /dashboard → "todo": null

        代码层面也解释了为什么（panel/app/upstreams.py:301）：

            if UPSTREAM_DISABLE or not self.token:
                return None          ← 没有令牌，连请求都不发

        结论：这条直连从来没取到过任何一条待办。屏上「待办」区从上线到现在
        一直显示「待办 暂无数据」。

问题    我们自己前一份稿子（v1）写的是「必须先做完 11 号单 → 观察 3~7 天 →
        再撤」，理由是「先撤后接会让屏上待办空窗」。

        这个理由在 DS 这条线上**不成立** —— 空窗的前提是「原来有数据」，
        而原来根本没有数据。按那条要求做，等于让你们为了一个不存在的风险
        多等一周、多发一次版。

        所以这一版改成：**DS 直接撤，不设前置、不设观察期。**

期望    撤掉之后屏上待办仍然是「待办 暂无数据」（和现在一模一样），
        不会有任何可见变化，也不会有空窗。
        真正的变化在 11 号单：接上 HIS 之后，待办区才**第一次**真的有数据。
```

> **最省事的做法：与 11 号单合并成一次改造。**
> 两边要动的文件是同一批（`panel/app/upstreams.py`、`panel/app/main.py`）。
> 建议在**同一个 PR** 里既加 `HisViewClient`、又删 `DailyStackClient` ——
> 屏上待办就从「永远空」直接变成「有数据」，中间无空窗，也不用发两次版。
> 本单不强制你们怎么做，只是把「前置依赖」这条约束撤掉了。

### S13 别顺手把天气/空气那条线也撤了 —— 它是**在工作的**，跟 DS 不一样

```
现状    同样那次实测里，AirMonitor 是完全正常的：

            "airmonitor": { "state":"ok", "ok":true, "age_s":6,
                            "feeds": {"weather":{"ok":true},
                                      "air":{"ok":true},
                                      "linkage":{"ok":true}} }

        /dashboard 里 weather 与 air 也都有值。

        所以两条线的性质完全不同：
          · DailyStack 直连 = 死代码（令牌从未配置，从未取到过数据）
          · AirMonitor 直连 = 活的生产链路（屏上天气/空气/联动都靠它）

        我们只撤第一条。

今天    如果现在把 AirMonitorClient 也删了，屏上「天气」「空气」「联动建议」
        三个区会直接变空 —— 因为没有任何东西接替它们。

        我们给你们的修改前提是：
        前置 1（HIS 侧 AM 只读适配器）已于 **2026-12-15 11:05 交付并实测**
              → 天气/空气**有前置了，但本单仍不撤**（本单只管 DS 一条）。
              撤 AM 直连的改造要求见 **14 号单**（`14-homebrief-天气空气改从HIS取.md`），
              那边有完整的字段契约与顺序要求。
        前置 2（DS bridge + HIS 视图端点）已于 2026-12-15 交付并实测 → 日程**现在就可以撤**。

期望    本单只撤 DailyStack 一条。AirMonitorClient 保持现状，
        按 14 号单切到 HIS 视图后再撤。
```

### S14 以后要新增业务，别再让 HB 改一次代码

```
现状    规范 §2 硬规矩②：展示层只认 HIS，新增业务时 HB 默认零改动。
        这条要能在代码里被检查，而不是只写在文档里。

今天    HB 的 dashboard 每加一个上游就多一个 client 类、一次 grep 改动。

期望    ① 验收里加一条 grep 检查（§四），作为「别再长回来」的机器可执行约束；
        ② 新增业务接入 HIS 的标准动作写在你们的 AGENTS.md / 开发文档里
           （一句话即可：「新业务找 HIS，不在 panel 里加 client」）。
```

## 二、现状与证据

> 全部为 **2026-12-15 00:2x 在 230 实测**，逐行读的是部署副本
> `/home/kali/runspace/homebrief/panel`（你们的 git 仓库在 `D:/workgit/HomeBrief`，
> 部署副本与仓库可能有小偏差，**所以下面给的是符号名 + 行号，行号以你们仓库为准**）。

### 2.1 需要撤除的代码

| 项 | 符号 / 位置（部署副本行号） | 处置 |
|---|---|---|
| `DailyStackClient` 类 | `panel/app/upstreams.py:284-334`（含 `todo()` 300-323、`status()` 325-334） | **删除** |
| `DAILYSTACK_URL` / `DAILYSTACK_TOKEN` / `DAILYSTACK_DB` 常量 | `panel/app/upstreams.py:30-32`（29 是注释行，一并删） | **删除** |
| `map_todo()` 函数 | `panel/app/upstreams.py:116-143` | **删除**（口径已在 HIS 做完，见 11 号单 S-2；全仓只有 `DailyStackClient.todo()` 一处调用它） |
| **import 行** | `panel/app/main.py:57`　`from .upstreams import AirMonitorClient, DailyStackClient` | **改成只 import `AirMonitorClient`**（漏了这行会 ImportError 起不来） |
| 实例化 | `panel/app/main.py:133`　`dailystack = DailyStackClient()` | **删除** |
| `/health` 组装 | `panel/app/main.py:213`　`"upstreams": {"airmonitor": ..., "dailystack": dailystack.status()}` | **删掉 `dailystack` 段**；接了 HIS 客户端后加报 `his_view`（11 号单 S-5） |
| 取数行 | `panel/app/main.py:246`　`todo = dailystack.todo() if cfg.modules["todo"].on else None` | **改为**从 HIS 视图客户端取；**过渡期请保留 `"todo": None` 占位**（schema 恒定，见 §三 H-11 需求 3） |
| **前端标签** | `panel/app/web/app.js:689`　`const labels = { airmonitor: "...", dailystack: "DailyStack（待办）" }` | **删 `dailystack` 键**；加了 `his_view` 就补一个 `his_view: "HIS 视图（待办）"`（不补的话设置页会显示原始 key） |
| **文档** | `panel/README.md:26-28`（`HB_DAILYSTACK_*` 三行）+ `panel/README.md:34`（`/dashboard` 说明里提到 "DailyStack 待办"） | **同步改掉**（文档与代码不一致就是下一个接手人的坑） |

> ### ⚠️ 不要误删：`_Cache` 与 `_state` 是共用的
> `panel/app/upstreams.py:191` 的 `class _Cache` 和 `:170` 的 `def _state()` **被 `AirMonitorClient` 共用**
> （`:254` / `:260` / `:266` 三处 `_state(self._weather|_air|_linkage)`）。
> 撤 DS 时**只删 `DailyStackClient` 自己的成员，别动这两个共用工具类** ——
> 删了 AirMonitor 当场崩，屏上天气/空气全灭。

### 2.2 配置与凭据 —— 实测结论：**没有实物可删**

| v1 稿的说法 | 实测结果 | 结论 |
|---|---|---|
| 「`HB_DAILYSTACK_URL` / `HB_DAILYSTACK_TOKEN` / `HB_DAILYSTACK_DB` 在 unit / EnvironmentFile 里 → 删除」 | 线上 unit 只有 **4 个变量**：`HB_PANEL_DIR`、`HB_MQTT_HOST`、`HB_MQTT_PORT`（unit 本体）+ `HB_NOTICE_TOKEN`（drop-in `10-notice-token.conf`）。全 `/etc` 递归 grep `HB_DAILYSTACK` → **零命中** | **这项没有实物可删。**真正要删的是代码里读这三个变量的三行（`upstreams.py:30-32`）与 README 文档行 |
| 「若你们有独立的 DS token 文件 → 吊销」 | `configured:false` + 全 `/etc` 零命中 → **HB 侧从未拿到过 DS 令牌** | **无令牌可吊销。**DS 令牌只发给了我方订阅器，不在你们那边，也不该在 |
| 「`HB_DAILYSTACK_TOKEN` 本来就没配」 | ✅ 属实，保留 | — |

**请注意区分清楚，别删错**：
- `HB_DAILYSTACK_*` = DailyStack 直连的三个变量 → 本单要**从代码与文档里删掉**；
- `HB_NOTICE_TOKEN` = 我方推通知给你们的令牌 → **不动**（10 号单 H-9 正在用）；
- `HB_AIRMONITOR_URL` / `HB_AIR_NODE` → **不动**（S13）。

### 2.3 明确不动、不在整改范围的部分

先说清楚，免得重复劳动或误伤：

| 项 | 结论 |
|---|---|
| `AirMonitorClient` + `HB_AIRMONITOR_URL` / `HB_AIR_NODE` | **不动**（见 S13；AM 直连是**活的**，撤它的要求见 **14 号单** —— 前置已于 2026-12-15 交付） |
| `_Cache` / `_state()` 两个共用工具类 | **不动**（见 §2.1 的告警框） |
| `HB_NOTICE_TOKEN` / `POST /panel/notice` 接收侧 | **不动**（10 号单 H-9） |
| MQTT：`homebrief/status|event|notice`、下发 `config/cmd/ota` | **不动**（HB 自身设备控制面，规范 §0 明确排除） |
| 设备探测 / OTA 下载 | **不动**（HB 自身业务） |
| `/dashboard` 的 `todo` 字段形状 | **不动**（`[{id, text, done}]` 保持） |
| `kiosk.js` 渲染逻辑 | **不动**（`renderTodoCard()` 在 `kiosk.js:838-850`，取前 6 条、`t.time`/`t.title`/`t.text` 都照旧读） |
| `modules.todo.on` 开关语义 | **不动** |
| `HB_UPSTREAM_TIMEOUT` / `HB_UPSTREAM_TTL` / `HB_UPSTREAM_DISABLE` | **不动**（AirMonitor 共用；`UPSTREAM_DISABLE` 在 `:210` 与 `:301` 两处用，删 `:301` 那处即可） |

## 三、需求

### H-11 撤除 DailyStack 直连代码（必须）

**需求 1 —— 删除上述 §2.1 的全部代码位置。**（含 import 行、前端 labels、README 文档行 —— 漏 import 行会直接起不来）

**需求 2 —— 保留一条「HIS 视图客户端」的接缝**（不要把新代码也写成一次性死代码）：

```python
# panel/app/upstreams.py（建议）
class HisViewClient:
    """HIS 只读视图客户端（统一接入点）。

    新业务一律找 HIS，不在 panel 里为每个业务加一个 client ——
    见 docs/design/角色定位与消息统一规范-2026-12-14.md §2 硬规矩②。
    """
    def __init__(self, base_url=..., token=..., timeout=..., ttl=...): ...
    def schedule(self, scope="all") -> list[dict] | None: ...
    def shopping(self) -> list[dict] | None: ...
    # AM 适配器已于 2026-12-15 交付 → 空气/天气也归到这一个客户端
    # （字段契约与顺序要求见 14 号单）
```

**理由**：撤掉 `DailyStackClient` 不是为了少一个类，是为了**把「接新业务」的位置收敛成一处**。如果新代码还是「一个业务一个 client」，下个业务又会长出 `FooClient`，整改就白做了。

**需求 3 —— 过渡期保持 schema 恒定。**

撤掉 DS 客户端、但还没接上 HIS 客户端的那段窗口里，请**保留 `"todo": None` 这个键**，不要把 `todo` 从 `/dashboard` 的返回体里整个删掉。

理由：`kiosk.js:314` 的 `dataState()` 是 `if (data == null) return "empty";` —— `undefined` 也满足 `== null`，
屏端仍会显示「待办 暂无数据」，不会崩。但 `/dashboard` 的**字段形状会变**（键消失），
与规范 §8.4「`/dashboard` 保持 schema 恒定」冲突，也容易让下游误判。

### H-12 清理配置与凭据（必须，但**大部分已无实物**）

**需求 1 —— 代码与文档里不再出现 `HB_DAILYSTACK_*`**（§2.2）。systemd 层实测已经没有，不用动 unit。

**需求 2 —— 无令牌可吊销。** HB 侧从未拿到过 DS 令牌（`configured:false` 已实测），所以本项无实物。
请**不要**为了「显得完整」而去申请/分发一个 DS 令牌 —— 那等于恢复一条跨业务直连。

**需求 3 —— 不要写进任何文档或仓库。** 我方视图读令牌按 11 号单 S-4 走受管文件。

### H-13 把「展示层零直连」落成可执行约束（建议，但很便宜）

**需求 1 —— 在你们的 CI 或验收脚本里加一条检查**：

```bash
# 期望：无输出（OTA 域名 dl.669915.xyz 除外）
grep -R -n -E "ds\.669915\.xyz|/api/db/query|HB_DAILYSTACK" panel/app/
```

**需求 2 —— 在你们的开发文档（`AGENTS.md` 或 `docs/`）加一条**：

> 新增展示数据 → 找 HIS 拿只读视图，不在 `panel/app/upstreams.py` 里为该业务加 client。
> 依据：`homeinfoserver/docs/design/角色定位与消息统一规范-2026-12-14.md` §2 硬规矩②。

## 四、验收

```bash
cd <你们的 HB 仓库根>

# 1) 代码无残留（本单的核心验收）—— 按符号 grep，别按行号
grep -R -n -E "DailyStackClient|map_todo|DAILYSTACK_URL|DAILYSTACK_TOKEN|DAILYSTACK_DB|HB_DAILYSTACK" panel/app/ \
  && echo "❌ 还有残留" || echo "✅ 无残留"

# 2) import 行已改（漏这行服务直接起不来）
grep -n "from .upstreams import" panel/app/main.py
# 期望：只 import AirMonitorClient（没有 DailyStackClient）

# 3) 不再直连 DS（注意：OTA 域名 dl.669915.xyz 是例外，别误伤）
grep -R -n "ds\.669915\.xyz\|/api/db/query" panel/app/ \
  && echo "❌ 还有 DS 直连" || echo "✅ 无 DS 直连"
grep -R -n "669915\.xyz" panel/app/ | grep -v "dl\.669915\.xyz" \
  && echo "❌ 还有别的域名" || echo "✅ 只剩 OTA 域名"

# 4) 前端标签与文档同步
grep -n "dailystack" panel/app/web/app.js panel/README.md \
  && echo "❌ 前端/文档还有 dailystack 字样" || echo "✅ 已同步"

# 5) 共用工具类没被误删（删了 AirMonitor 当场崩）
grep -n "class _Cache\|^def _state" panel/app/upstreams.py
# 期望：两处都有命中

# 6) AirMonitorClient 必须还在（我们明确不撤它）
grep -n "class AirMonitorClient" panel/app/upstreams.py
# 期望：有命中

# 7) 屏端其他模块不受影响
curl -s http://192.168.5.100:10060/dashboard \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print('weather:',bool(d.get('weather')),'air:',bool(d.get('air')),'todo:',json.dumps(d.get('todo'),ensure_ascii=False)[:120])"
# 期望：weather True、air True；
#      todo 为 null（撤了但还没接 HIS）或数组（已接 HIS）—— 两种都对

# 8) 服务起来不报错，health 里不再有 dailystack 段
curl -s http://192.168.5.100:10060/health | head -c 400
# 期望：ok:true，且 upstreams 里没有 dailystack

# 9) 既有测试基线不降
#    注：230 上的部署副本没有 tests 目录；你们 git 仓库里若存在 panel/tests/ 则跑一下
pytest panel/tests/ -q
```

## 五、通用要求（G-1~G-4 落到本服务）

| # | 要求 | 本服务现状 |
|---|---|---|
| G-1 | `/health` 带 version | ⚠️ **HB 现在没有** —— 实测顶层键 `ok / config_rev / mqtt_connected / ota_plan_rev / upstreams / ts`，无 `version`。本单不要求补（撤除不涉及），顺手补是好事 |
| G-2 | 时间带时区 / epoch | ✅ 撤除不涉及 |
| G-3 | 错误体统一 | ✅ 撤除不涉及；新错误来自 HIS 侧，格式已统一 |
| G-4 | 端口登记 | 本单不新增端口；HIS 侧 `10069` 已登记 |

## 六、不请求

- **不请求**你们现在就撤 `AirMonitorClient`（S13，缺前置；且它是**在工作的**）；
- **不请求**你们支持写日程 / 打勾 —— 写入仍走 DailyStack 自有端，HIS 只做只读；
- **不请求**你们改 `/dashboard` 的字段形状或屏端渲染 —— 保持不变；
- **不请求**你们动 MQTT / OTA / 设备探测；
- **不请求**删 `HB_NOTICE_TOKEN`（那是 10 号单 H-9 的东西，与本单无关）；
- **不请求**你们等 11 号单做完再撤 —— **不用等**，本单可立即执行（§一 S12）。

---

## 附一：本单与 11 号单的关系（改了 v1 的说法）

```
v1（本单初稿）的说法：              v2（本版）的说法：
  必须先做完 11 号单                   本单无前置，可立即执行
  ↓                                  ↓
  观察 3~7 天                        无观察期
  ↓                                  ↓
  才撤 DailyStack                    撤掉它屏上没有任何可见变化
  ↓                                  ↓
  理由：反序会让屏上待办空窗          理由：原来就没有数据，不存在空窗
```

**v2 的取舍**：我们不再要求你们分两次发版。如果你们愿意，**把 11 号单的 HIS 客户端和本单的删除放进同一个 PR**
会更省事；但**顺序上不强制**，先撤也行。

## 附二：v1 → v2 改了什么（供你们对照，别照着旧稿做）

| # | v1 的问题 | v2 的更正 |
|---|---|---|
| 1 | **方向性**：写「必须先切后撤 + 观察 3~7 天」，理由是「反序会让屏上待办空窗」 | **不成立** —— 直连从未通过（`configured:false`、`todo` 恒为 null），没有数据可丢。改为**无前置、立即执行** |
| 2 | **事实**：写「`HB_DAILYSTACK_*` 在 unit / EnvironmentFile 里 → 删除」 | **实测无实物**：全 `/etc` grep 零命中，unit 只有 4 个变量。真正要删的是代码三行 + README 文档行 |
| 3 | **行号**：`DailyStackClient` 写作 `upstreams.py:284-323` | 实为 **284-334**（含 `status()`）；`map_todo()` 的 116-143 正确 |
| 4 | **漏项**：没列 `main.py:57` 的 import 行 | 补上（漏了会 ImportError 起不来） |
| 5 | **漏项**：没列 `app/web/app.js:689` 的 labels、前端会显示原始 key | 补上 |
| 6 | **漏项**：没列 `panel/README.md:26-28 / :34` 的文档残留 | 补上 |
| 7 | **漏项**：没提醒 `_Cache` / `_state` 被 AirMonitor 共用 | 补上告警（误删会让天气/空气全灭） |
| 8 | **漏项**：验收里写 `pytest panel/tests/`，但 230 部署副本无 tests 目录 | 改为「仓库里有才跑」，并补齐其余可执行检查 |
