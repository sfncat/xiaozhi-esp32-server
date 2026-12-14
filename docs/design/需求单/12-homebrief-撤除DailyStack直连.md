# 需求单（整改单）· homebrief 撤除 DailyStack 直连与凭据残留

> 收件方：HomeBrief owner（`workspace/HomeBrief`，panel `10060` / 生产 `https://hb.669915.xyz`）
> 提出：HomeInfoServer　日期：2026-12-15　优先级：**P1**
> 编号：**H-11 / H-12 / H-13**（承接 10 号单的 H-8/H-9/H-10，编号不冲突）
> 前置：**11 号对接单**（`11-homebrief-日程改从HIS取.md`）必须先做完 —— **先切后撤，反序会让屏上待办直接没数据**
> 性质：本单按**整改单**处理，请在你们的整改流程里排期。三条都是「撤除与清理」，不改你们的业务逻辑。
> 依据：`docs/design/角色定位与消息统一规范-2026-12-14.md` §2 硬规矩②、§7.3、§8.3 第 4 步

## 一、我们怎么用它

本单只做三件收尾的事：**把已经用不上的直连代码撤掉、把已经用不上的凭据撤掉、把「以后别再长回来」的纪律落成可执行约束。**

### S12 屏端已经改从 HIS 取数了，`DailyStackClient` 就是死代码

```
现状    你们按 11 号单把待办来源换成了 HIS 只读视图端点。
        此时 panel/app/upstreams.py 里的 DailyStackClient 仍然在，
        环境变量 HB_DAILYSTACK_URL / HB_DAILYSTACK_TOKEN / HB_DAILYSTACK_DB
        仍然可能在你们的 unit / env 文件里。

        问题不是「它还在跑」——它已经不会被调用了（main.py 里的
        `dailystack.todo()` 那行会删掉）。问题是：

        ① 死代码留在仓库里，下一个读代码的人会以为「HB 还连着 DailyStack」，
           我们的架构规范 §8.1 把它列为整改对象，文档与代码就不一致了；
        ② 环境变量没清，将来谁在 unit 里误配一个 HB_DAILYSTACK_TOKEN，
           就等于悄悄给 HB 恢复了一条跨业务直连 —— 正是规范 §2 要消除的模式；
        ③ 令牌是长期有效的业务凭据，留在不需要它的机器上没有理由。

期望    直连代码与相关配置项一并撤除，仓库里 grep 不到，unit 里也没有。
```

### S13 不要顺手把天气/空气那条线也撤了

```
现状    规范 §8.1 列了两条整改对象：AirMonitorClient 与 DailyStackClient。
        但我们这边的 AirMonitor 只读适配器**还没做**。

今天    如果你们现在就把 AirMonitorClient 也删了，屏上「天气」「空气」
        两个区会直接变空 —— 因为没有任何东西接替它们。

        我们给你们的修改前提是：
        前置 1（HIS 侧 AM 只读适配器）尚未交付 → 天气/空气**暂不撤**。
        前置 2（DS bridge + HIS 视图端点）已于 2026-12-15 交付并实测 → 日程**可以撤**。

期望    本单只撤 DailyStack 一条。AirMonitorClient 保持现状，
        等我们出了 AM 适配器会另开一单（编号预留 H-14）。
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

### 2.1 需要撤除的代码（11 号单做完后）

| 项 | 位置 | 处置 |
|---|---|---|
| `DailyStackClient` 类 | `panel/app/upstreams.py:284-323` | **删除** |
| `DAILYSTACK_URL` / `DAILYSTACK_TOKEN` / `DAILYSTACK_DB` 常量 | `panel/app/upstreams.py:30-32` | **删除** |
| `map_todo()` 函数 | `panel/app/upstreams.py:116-143` | **删除**（口径已在 HIS 做完，见 11 号单 S-2） |
| `dailystack = DailyStackClient()` 实例化 | `panel/app/main.py:133` | **删除** |
| `todo = dailystack.todo() if ...` 取数行 | `panel/app/main.py:246` | **改为**从 HIS 视图客户端取（11 号单做） |
| `/health` 里的 `upstreams.dailystack` 段 | `panel/app/main.py`（health 组装处） | **改为**报 `upstreams.his_view`（11 号单 S-5） |

### 2.2 需要清理的配置与凭据

| 项 | 位置 | 处置 |
|---|---|---|
| `HB_DAILYSTACK_URL` | panel 的 systemd `EnvironmentFile` / unit | **删除** |
| `HB_DAILYSTACK_TOKEN` | 同上 | **删除**（**注意**：这是 DailyStack 令牌，与 `HB_NOTICE_TOKEN` 是两个东西，后者不动） |
| `HB_DAILYSTACK_DB` | 同上 | **删除** |
| DS 令牌本身 | 若有独立的 token 文件 | **吊销**（我们提供吊销方式，或你们直接联系 DS owner） |

> **区分清楚，别删错**：
> - `HB_DAILYSTACK_TOKEN` = DailyStack 令牌 → **本单要删**；
> - `HB_NOTICE_TOKEN` = HIS 推通知给你们的令牌 → **不动**（10 号单 H-9 正在用）。

### 2.3 明确不动、不在整改范围的部分

先说清楚，免得重复劳动或误伤：

| 项 | 结论 |
|---|---|
| `AirMonitorClient` + `HB_AIRMONITOR_URL` | **不动**（见 S13；等我们出 AM 适配器另开单） |
| `HB_NOTICE_TOKEN` / `POST /panel/notice` 接收侧 | **不动**（10 号单 H-9） |
| MQTT：`homebrief/status|event|notice`、下发 `config/cmd/ota` | **不动**（HB 自身设备控制面，规范 §0 明确排除） |
| 设备探测 / OTA 下载 | **不动**（HB 自身业务） |
| `/dashboard` 的 `todo` 字段形状 | **不动**（`[{id,text,done}]` 保持） |
| `kiosk.js` 渲染逻辑 | **不动** |
| `modules.todo.on` 开关语义 | **不动** |

## 三、需求

### H-11 撤除 DailyStack 直连代码（必须）

**需求 1 —— 删除上述 §2.1 的 6 处代码。**

**需求 2 —— 保留一条「HS 视图客户端」的接缝**（不要把新代码也写成一次性死代码）：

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
    # 将来 AM 适配器上线 → 这里加 air() / weather()，不动 dashboard 结构
```

**理由**：撤掉 `DailyStackClient` 不是为了少一个类，是为了**把「接新业务」的位置收敛成一处**。如果新代码还是「一个业务一个 client」，下个业务又会长出 `FooClient`，整改就白做了。

### H-12 清理配置与凭据（必须）

**需求 1 —— 删除 `HB_DAILYSTACK_*` 三个环境变量**（§2.2），并确认 panel 重启后仍正常。

**需求 2 —— 吊销已发出的 DailyStack 令牌。**

我们确认过：目前 `HB_DAILYSTACK_TOKEN` **本来就没配**（线上 `/health` 的 `configured:false` 实测），所以现实里没有令牌在用。如果你们的其他环境（开发机 / 测试机）配过，请一并清理；如需吊销已发令牌，请告诉我们或直接联系 DS owner。

**需求 3 —— 不要写进任何文档或仓库。** 我们给你们的视图读令牌按 11 号单 S-4 走受管文件。

### H-13 把「展示层零直连」落成可执行约束（建议，但很便宜）

**需求 1 —— 在你们的 CI 或验收脚本里加一条检查**：

```bash
# 期望：无输出（OTA 域名 dl.669915.xyz 除外）
grep -R -E "10057|ds\.669915\.xyz|HB_DAILYSTACK_TOKEN|/api/db/query" panel/app/
```

**需求 2 —— 在你们的开发文档（`AGENTS.md` 或 `docs/`）加一条**：

> 新增展示数据 → 找 HIS 拿只读视图，不在 `panel/app/upstreams.py` 里为该业务加 client。
> 依据：`homeinfoserver/docs/design/角色定位与消息统一规范-2026-12-14.md` §2 硬规矩②。

## 四、验收

```bash
# 1) 代码无残留（本单的核心验收）
cd HomeBrief
grep -R -E "DailyStackClient|map_todo|HB_DAILYSTACK" panel/app/ && echo "❌ 还有残留" || echo "✅ 无残留"

# 2) 不再直连 DS / AM
grep -R -E "10057|ds\.669915\.xyz|/api/db/query" panel/app/ && echo "❌ 还有直连" || echo "✅ 无直连"
#    注：AirMonitor 那条按 S13 暂不撤，所以 10057 允许命中 —— 
#    本条单独检查 DS：grep -R "ds.669915.xyz\|/api/db/query" panel/app/

# 3) 运行环境无残留配置
systemctl show homebrief-panel.service -p Environment -p EnvironmentFiles | grep -i dailystack \
  && echo "❌ 还有配置" || echo "✅ 配置已清"

# 4) 屏端正常（待办来自 HIS，不是空）
curl -s http://192.168.5.100:10060/dashboard \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print('todo=',json.dumps(d.get('todo'),ensure_ascii=False)[:200])"
# 期望：todo 是数组（今天可能为空数组，因为你的 DS 日程库里今天确实没安排 —— 那说明接线成功但真没数据）

# 5) 其他模块不受影响（撤除不能连累天气/空气）
curl -s http://192.168.5.100:10060/dashboard \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print('weather:',bool(d.get('weather')),'air:',bool(d.get('air')))"
# 期望：weather 与 air 仍为 True

# 6) 故障注入：把 HIS_VIEW_TOKEN 改错 → todo 变 null/stale，其他模块不受影响，屏端不崩
#    （11 号单 §四 已列）

# 7) 既有测试基线不降
cd HomeBrief && pytest panel/tests/ -q
```

## 五、通用要求（G-1~G-4 落到本服务）

| # | 要求 | 本服务现状 |
|---|---|---|
| G-1 | `/health` 带 version | ✅ 已有；本单要求把 `upstreams.dailystack` 段换成 `upstreams.his_view`（11 号单 S-5） |
| G-2 | 时间带时区 / epoch | ✅ 撤除不涉及 |
| G-3 | 错误体统一 | ✅ 撤除不涉及；新错误来自 HIS 侧，格式已统一 |
| G-4 | 端口登记 | 本单不新增端口；HIS 侧 `10069` 已登记 |

## 六、不请求

- **不请求**你们现在就撤 `AirMonitorClient`（S13，缺前置）；
- **不请求**你们支持写日程 / 打勾 —— 写入仍走 DailyStack 自有端，HIS 只做只读；
- **不请求**你们改 `/dashboard` 的字段形状或屏端渲染 —— 保持不变；
- **不请求**你们动 MQTT / OTA / 设备探测；
- **不请求**删 `HB_NOTICE_TOKEN`（那是 10 号单 H-9 的东西，与本单无关）。

---

**附：撤除的时序（不能反）**

```
①  11 号对接单做完：HB 改读 HIS 视图端点，屏上待办有数据了
②  观察一段（建议 3~7 天）：确认 HIS 视图稳定、无 stale 堆积
③  本单：撤 DailyStackClient + 清理 HB_DAILYSTACK_* + 加 grep 检查
④  12 号之后我们另开 H-14（AM 适配器交付后）→ 届时再撤 AirMonitorClient
```

**反序的后果**：先撤后接 → 屏上待办区在 ①~③ 之间直接变空；而由于原来的直连本来就没令牌（一直是空的），
你们不会从「有数据变没数据」中发现问题，只会觉得「一直是这样的」。所以顺序必须是先切后撤。
