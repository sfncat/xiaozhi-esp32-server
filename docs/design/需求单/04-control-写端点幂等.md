# 需求单 · control（10065）

> 收件方：control owner（`workspace/HomeMedia/control`，`server/control_server/api.py`）
> 提出：HomeInfoServer　日期：2026-12-12　优先级：**P1**
> 本单只针对**写端点**的一个问题：重复执行。读端点只求契约固化。

## 一、我们怎么用它

这是本项目里**唯一一类会改变物理世界**的调用。语音链路的重试不是"可能"，是常态：

```
ASR 流式识别 → function_call 出参 → 插件执行 → 结果回灌 LLM → TTS
```

其中任何一环超时、重放、或用户重说一遍，插件就会被执行第二次。
上层"自觉去重"不可靠（规范 §3.0 已经把"写操作只能走插件"作为闸门原因之一，
但插件本身也无法在两端网络抖动时保证只发一次）。**幂等必须由被调方兜住。**

### S1 电影模式被跑了两次

```
用户    「开电影模式」（说得有点含糊，模型先调了一次没拿到响应，用户又说了一遍）
调用1   POST /api/scenes/movie/run  → 客户端等 3s 超时（实际服务端在跑）
调用2   POST /api/scenes/movie/run  → 又跑一遍：窗帘重新闭合、灯再降一次、投影再触发一次
用户感受 「怎么又动了一下」
期望    同 Idempotency-Key → 第二次直接返回首次结果，不产生新 run
```

### S2 灯开了又关

```
用户    「把客厅灯打开」
风险    /api/devices/{id}/power 若是"切换"语义，重复调用 = 开了又关
        若是"置位"语义（state=on），重复调用本身无害，但会触发两次物理指令与两次状态广播
期望    同键同参 10 分钟内只执行一次，第二次返回首次结果（含原 run_id / 原状态）
```

### S3 上层超时重发（没人会说两遍）

```
情况    插件超时 1.5s 已到，HTTP 请求还在路上 → 插件判失败并降级
        但服务端 1.6s 收到了，照常执行 → 用户听到"没成功"，实际已经开好了
        用户于是手动再说一遍 → 第二次执行
今天    无解，服务端无法识别这是"同一次意图"
期望    Idempotency-Key 覆盖这条：第二次同键 → 返回首次结果，上层可以据此纠正语音播报
```

### S4 "现在家里什么状态"

```
用户    家里现在什么状态？/ 电视关了吗？
调用    GET /api/devices/status（缓存只读）、GET /api/runs/current
今天    能用；但字段列表没有固化，我们不敢深度依赖（怕对方加改名）
期望    README 把这两个响应的字段写成契约：加字段可以，删改先说
```

### S5 409 分不清是"忙"还是"不存在"

```
今天    POST /api/scenes/{id}/run 在已有场景运行时 → 409 {"error":"中文说明","current":{...}}
问题    上层要决定"告诉用户正在跑"还是"告诉用户没这个场景"，只能去匹配中文字符串
期望    409 带 code（SCENE_BUSY / SCENE_NOT_FOUND），我们按 code 分支
```

## 二、现状与证据

读 `server/control_server/api.py` 模块头（路由表就写在 docstring 里）：

| 路由 | 方法 | 语义 |
|---|---|---|
| `/api/scenes/{id}/run` | POST | 执行场景，运行中返回 `409 {"error":..., "current":...}` |
| `/api/runs/current` | GET | 当前 run |
| `/api/devices/{id}/power` | POST | 电源 |
| `/api/devices/{id}/action` | POST | 设备动作 |
| `/api/devices/status` | GET | 设备状态（缓存只读） |

- **没有任何幂等键**（`_run_scene` 只判"是否已在跑"，不认"这是不是同一次请求"）。
- `409` 与 `404`/`400` 的错误体都是 `{"error":"中文"}`，无 `code`。

## 三、需求

**C-1（P1）**：写端点（`/scenes/{id}/run`、`/devices/{id}/power`、`/devices/{id}/action`）接受幂等键，
**10 分钟内同键同参返回首次结果，不重复执行**。

```
请求头：Idempotency-Key: <uuid>     （或 body 里 "cmd_id"，二选一，别两个都要）
存储：  键 → {status, response_body, created_at}，TTL 10 min
冲突：  同键**不同参** → 409 {"code":"IDEMPOTENCY_CONFLICT","message":"..."}（不要静默按首次结果返回）
响应：  首次与重放都返回同一 `run_id` / 同一状态，可加 "replayed": true 区分
```

**C-2（P1）**：`GET /api/devices/status` 与 `GET /api/runs/current` 的字段在 README 固化为契约。
我们只读这两个；加字段随意，删改要先说。

**C-3（P2）**：`409` 增加 `code` 字段，例如 `{"code":"SCENE_BUSY","current":{...},"error":"..."}`，
与 `IDEMPOTENCY_CONFLICT`、`SCENE_NOT_FOUND` 区分开。保留 `error` 中文即可，别删（有人在读）。

## 四、验收

```bash
# C-1：同键连发两次 → 只产生一次 run
K=$(uuidgen)
curl -s -X POST http://192.168.5.100:10065/api/scenes/movie/run -H "Idempotency-Key: $K"
curl -s http://192.168.5.100:10065/api/runs/current | python3 -m json.tool | head -5   # 记下 id
curl -s -X POST http://192.168.5.100:10065/api/scenes/movie/run -H "Idempotency-Key: $K"
curl -s http://192.168.5.100:10065/api/runs/current | python3 -m json.tool | head -5
# 期望：两次 /runs/current 的 id 相同（第二次没有新建 run），第二次响应体与第一次一致

# 同键不同参
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://192.168.5.100:10065/api/scenes/other/run \
  -H "Idempotency-Key: $K"
# 期望：409，且 body 里 code == IDEMPOTENCY_CONFLICT

# C-3：忙时错误码可机读
curl -s -X POST http://192.168.5.100:10065/api/scenes/movie/run | python3 -c 'import json,sys;print(json.load(sys.stdin).get("code"))'
# 期望：SCENE_BUSY
```

## 五、通用要求

| # | 本服务缺口 |
|---|---|
| G-1 | `/health` 建议补 `version`（我们家有 4 份代码副本，靠 version 识别连的是哪套） |
| G-2 | 时间字段带时区偏移；`/runs/current` 若返回开始时间，请标明时区 |
| G-3 | 见 C-3，所有错误体统一 `{"error":{"code","message"}}`（或保留现有 `error` 字符串并**新增** `code`，我们都能适配） |

## 六、不请求

- **不请求**新增场景 / 设备管理接口（我们不改设备表）。
- **不请求**实时事件推送（WebSocket / SSE）。我们要的状态轮询够用，"推一句到屏"走 homebrief 那条（见 `02`）。
- **不请求**改 `/api/devices/{id}/power` 的语义（保持它现在的意思，别为了幂等改成 toggle）。
