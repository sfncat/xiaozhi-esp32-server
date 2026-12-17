> ⚠️ **历史参考（已归档）**：本单已于 2026-12-13 作废，**不再作为现状依据**；OCR 全家族唯一入口为 **222:20003（RapidOCR）**，当前部署见 [`../222模型层部署真值.md`](../222模型层部署真值.md)。完整索引见 [`../README.md`](../README.md)。

# 需求单 · PaddleOCR（58:10201）【已作废】

> **⚠️ 本单已作废（2026-12-13）**：收件方服务（58/231 的 `paddleocr.service`）已于 2026-12-13 `stop` + `disable`，OCR 全家族统一改由 **222 的 RapidOCR 服务（`http://192.168.5.222:20003`）** 提供。本单 S1–S4 的需求**大部分已在新服务上落地**（`/health` 不变、REST `/ocr` 契约同款），未落地项（`/health` 带 version/model/device、批量并发）如需推进请另开单对 222。留档原因：其中对"批量 OCR 会把语音链路拖死"的实测与结论，仍是理解 OCR 资源竞争的原始依据。
>
> 收件方（原）：PaddleOCR 服务维护方（`192.168.5.58:10201`）
> 提出：HomeInfoServer　日期：2026-12-12　优先级：**P2**
> 背景：该服务**计划迁到 route50**（见 `route50-部署形态规划.md`，历史参考），本单的需求请一并纳入迁移后的形态

## 一、我们怎么用它

OCR 是"看一眼"的场景：用户举起手机/对着屏，说一句"这上面写的什么"。这条链路对**延迟极敏感**，
对**准确率的解释**也很敏感——识别错一个字，用户会当成系统在胡说。

### S1 问票据上的数字，信不信得过

```
用户    （拍一张电费单）这个月多少钱？
调用    POST /ocr {image}
今天    返回文本，**没有置信度** → 小模型只能整段念，遇到模糊字也照念
        用户听到"这个月 248.5 元"，实际是 249 → 无法判断该不该信
期望    POST /ocr 返回 bbox + confidence + language
        → 置信度低于阈值时，语音改口为「这张有点糊，数字可能是 249，你确认一下」
```

### S2 连拍几张说明书

```
用户    （拍 3 张）这几页讲的什么？
今天    只能一张一张发 → 3 次往返，每次都吃满 CPU
期望    支持 images[] 批量（或明确只接受单图 + 给出并发上限，我们并行发）
```

### S3 排队比失败更糟

```
情况    语音链路插件超时 1.5s。CPU 单实例一次推理 2–3s
今天    若服务端排队 → 我们这边超时放弃，服务端却还在算；
        下一个请求又排上去 → 队列越排越长，最后把整条语音链路拖死
期望    明确并发上限（建议 1）+ 明确超时；**超限立刻 429，不要排队**
        我们收到 429 就降级成"识别服务忙"，用户不会被卡住
```

### S4 迁移之后怎么认

```
情况    route50 重装后 OCR 会换机器 / 换地址（10201 也要迁移登记）
今天    /health 只有健康与否，没有 version/model/device
期望    /health 带 {version, model, device} → 上层凭 version 判断连的是哪一套，而不是靠端口记忆
```

## 二、现状与证据

| 端点 | 现状 |
|---|---|
| `GET /health` | 有；无 version / model / device |
| `POST /ocr` | 有；返回文本，**无 confidence**；单图 |
| `POST /mcp` | 有 |

部署形态：CPU 推理，RSS ~0.7G，**单实例**，未声明并发上限与超时。
经 VIP `10201` 目前 `502`（转发表问题，见 `00-跨服务` 的 G-0），本单不重复提。

## 三、需求

**O-1（P2）**：`POST /ocr` 返回 `bbox` + `confidence` + `language`；支持多图批量，
或**明确写死"只接受单图"并给出并发上限**（二选一，我们都能适配，怕的是"看起来支持其实不支持"）。

```jsonc
// 请求（批量形态）
{"images":["<base64>","<base64>"],"lang":"ch"}
// 响应
{"ok":true,"results":[
  [{"text":"电费合计","bbox":[[x1,y1],[x2,y2],[x3,y3],[x4,y4]],
    "confidence":0.98,"language":"ch"}, ...],
  [...]],
 "elapsed_ms":1840}
```

**O-2（P2）**：明确并发上限与超时；**超限返回 `429`，不排队**。

```
429 {"error":{"code":"BUSY","message":"..."},"retry_after_ms":800}
```

这条是本单最重要的一条：**排队会把语音链路一起拖死**，而失败只会让一次问答降级。

**O-3（P2）**：`/health` 返回 `{version, model, device}`（叠加通用 G-1 的 `ok/name/serverTime/tz`）。

## 四、验收

```bash
curl -s http://192.168.5.58:10201/health | python3 -m json.tool
# 期望：含 version / model / device

curl -s -X POST http://192.168.5.58:10201/ocr \
  -H 'Content-Type: application/json' -d '{"image":"<base64>","lang":"ch"}' \
  | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d["results"][0][0])'
# 期望：单个文本块含 text / bbox / confidence / language

# O-2：并发超过上限时立刻 429（并发压一下）
seq 1 8 | xargs -P 8 -I{} curl -s -o /dev/null -w '%{http_code}\n' \
  -X POST http://192.168.5.58:10201/ocr \
  -H 'Content-Type: application/json' -d '{"image":"<base64>"}'
# 期望：出现 429（而不是全部 200 且耗时成倍增长）
```

## 五、通用要求

| # | 本服务缺口 |
|---|---|
| G-1 | 见 O-3 |
| G-2 | `elapsed_ms` 是时长没问题；若返回时间点，请带时区 |
| G-3 | 错误体带 `code`（见 O-2 的 `BUSY`） |
| G-4 | **迁移到 route50 后请重登 `/etc/ha-ports.registry`**（端口、所在机、主备），并同步更新 VIP 转发表 |

## 六、不请求

- 不请求表格结构化（cell / row 还原）、不请求版面分析、不请求手写体专项。当前只需要"文字 + 位置 + 可信度"。
- 不请求 GPU 化。CPU 够用，代价是并发上限低——这正是 O-2 要写清的原因。
