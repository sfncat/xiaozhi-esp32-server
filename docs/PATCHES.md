# PATCHES.md — 本地补丁台账

上游 `origin/main` 与本 fork `my_version` 的差异登记表。规范要求（`docs/design/小智二次开发规范.md` §2.2）：**每个本地改动都要能独立表达**（最小侵入 + config 开关 + 注释四要素），**并在本表留一行**；升级前逐条核对，上游已修的补丁删掉，不留"以防万一"的死补丁。

查差异：`git diff --stat origin/main...my_version`。本表核对于 2026-12-12（上游 `origin/main` 检索结果：以下 6 项均不含）。

| # | 文件 | 改动 | 开关 | 上游(main)状态 | 升级检查 |
|---|---|---|---|---|---|
| 1 | `core/providers/llm/ollama/ollama.py` | qwen3 请求加 `extra_body={"reasoning_effort":"none"}` | 无（`is_qwen3` 判断模型名） | 未修 | 问一句短答，首 token 若回到 4.8s 说明开关失效 |
| 2 | `core/providers/tools/server_plugins/plugin_executor.py` | `get_lunar` 默认不加载（长描述让 1.7b 把 `get_weather` 输出成裸 JSON，实测 4/4） | `enable_lunar_tool` | 未修 | 打开开关复测是否仍退化 |
| 3 | `core/connection.py` | few-shot 默认关闭（1.7b 实测 3/3 退化） | `enable_tool_call_fewshot` | 未修 | 同上 |
| 4 | `core/connection.py` | 裸 JSON 工具调用兜底（模型把 `<tool_call>` 漏掉时按工具解析，不当文本念） | 无 | 未修 | 发一条应触发工具的话，看是否被 TTS 念出 JSON |
| 5 | `plugins_func/functions/get_weather.py` | 接 AirMonitor 自有预报（`fetch_airmonitor_forecast` / `build_airmonitor_report`） | `plugins.get_weather.airmonitor_url` | 未修 | 问"今天天气"看是否走本地数据源 |
| 5b | 同上（`build_airmonitor_report`） | **已知缺陷**：只格式化 `weather`/`temp_min`/`temp_max`/`rain_probability`，接口返回的 `aqi`、`humidity`、`wind_speed` 被丢弃。实测问"空气怎么样"因缺 AQI 而编造（`docs/design/android-语音入口-实测.md` §5） | 无 | — | 补上 `aqi` 后复测问空气是否报数值 |
| 6 | `airmonitor-base-prompt.txt`（新增）+ `airmonitor.config.example.yaml`（新增） | AirMonitor 专用提示词模板与配置样例 | `prompt_template` | 上游无此文件 | 起服务看日志加载的模板名 |
| 7 | `piper-tts/server.py`（新增，本仓自研） | 本地 TTS 薄包装 + 文本归一化（`29℃` / `60%` 之类） | `PIPER_MODEL` | 不适用（非上游文件） | 测"29℃""60%"播报是否念对 |
| 8 | `core/api/vision_handler.py` + `core/utils/image_utils.py`（新增） | 送 VLM 前把图等比缩到长边 ≤512（只缩不放），转 JPEG；原先是原图直送、只卡 5MB。实测 377×837 截图 334→118 视觉 token、prefill 5.2s→1.9s；4000×3000 手机照片约 11700 token（≈面积/1000），prefill 约 190s | `server.vision_max_side`（0=关闭） | 未修（上游无此预处理） | 发一张 4000×3000 图，看日志 `图片缩放 ... -> 长边≤512` 与端到端耗时是否回到 <5s |
| 9 | `plugins_func/functions/query_info.py`（新增，本仓自研） | 固定语音只读入口：调 HIS InfoHub `/api/info/voice/answer`（Bearer 令牌从 env 读），按 HIS 模板返回 ≤500 字口语（RESPONSE）；不直连业务源、无副作用；丢弃时间/类别填充词 keyword（生产「最近」「空气」实测；`d94ec804`） | `plugins.query_info.base_url` / `token_env`（默认 `HIS_INFO_VOICE_TOKEN`）；需在 `Intent.function_call.functions` 列全 | 不适用（业务新增） | 在配置加 `query_info` 后问「最近有什么展览/文章/资讯」，看是否调 InfoHub 且回答非编造；未配令牌/InfoHub 不可达应回可读 ERROR。1.7B 评测见 `info-hub/docs/history/EVAL-voice-1.7b-2026-12-17.md`（组合 78.6% 未达 85%，暂不启用现网） |

## 维护约定

- 新增补丁：同一次提交里加一行；注释里写清**四要素**（现象 / 实测数据 / 为什么这样改 / 开关名）。
- 升级上游：`git fetch origin` 后逐行核对本表，"上游(main)状态"列改为「已修 / 仍缺 / 已变」；已修的**删掉补丁与行**。
- 补丁重施加后必须重跑评测（规范 S6）——行为可能已变，历史数据不可直接对比。
- 没开关的补丁（1、4）升级风险最高：它们改的是主链路，且无法从配置关掉。
