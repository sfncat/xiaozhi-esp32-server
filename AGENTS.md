# AGENTS.md

HomeInfoServer：以 `main/xiaozhi-server`（小智后端）为入口底座，把家庭内多个自研服务的信息串成**收集 → 汇总 → 处理 → 展示**一条链。
改工具 / 路由 / 提示词前必读 `docs/design/小智二次开发规范.md`；改架构或接新服务前读 `docs/architecture.md`。

## 怎么跑

**当前状态：本目录尚未建起可运行环境**——无 `.venv`，`main/xiaozhi-server/data/` 为空，依赖未安装。因此启动与测试命令**尚未在本目录验证过**，不要当成已知可用。

已实测：

- `uv python list` → 本机有 `cpython-3.10.22`（项目要求 3.10；系统 `python3` 是 3.13.12，跑不了本项目）
- `git status --short` / `git log --oneline -3` 正常；仓库是**完整克隆**（非 shallow），分支 `my_version`，`origin` = 自己的 fork `sfncat/xiaozhi-esp32-server`

起环境（顺序固定，见规范 §7.1 D5）：

1. `uv venv --python 3.10`，再装 `main/xiaozhi-server/requirements.txt`；`torch==2.2.2` 等锁死项不要升级（规范 D6）
2. 在 `main/xiaozhi-server/data/` 建 `.config.yaml`（**不入库**）；AirMonitor 语音定制的样例见 `main/xiaozhi-server/airmonitor.config.example.yaml`
3. `cd main/xiaozhi-server && python app.py` → 先看日志「当前支持的函数列表」→ 文本直连测一条 → 最后才测语音

已记录过的坑：

- 改配置改 `data/.config.yaml`，不要改 `config.yaml`；`Intent.function_call.functions` 是**整体替换**不是追加（规范 §4.1 C1）
- `plugin_executor.get_tools()` 用 `list(set(...))`，工具顺序**跨进程启动会变**（同进程内稳定），评测必须记进程启动次数（规范 §1.1 / E10）

## 项目地图

- `main/xiaozhi-server/`：ASR + LLM + TTS + function_call 本体，二次开发主战场。工具链从 `core/providers/tools/` 起读。
- `main/manager-api|web|mobile`：上游智控台，本项目未改；不要顺手动。
- `feishu/`：展览 / 游戏雷达 → HomeBrief 推送网关（纯标准库 + `mosquitto_pub`）。
- `piper-tts/`：本地 TTS，OpenAI 兼容薄包装，给 `core/providers/tts/openai.py` 用。
- `docs/design/`：本项目的调研与规范，**唯一真值**；`docs/` 其余文件是上游文档。
- `.tmp/`：草稿与调试日志（gitignore）。

### 子项目清单

进任一子项目前先读其纪律入口的「开发纪律」节；根约束与子项目纪律冲突时取更严者；新子项目入库前**必须**先登记此表并写纪律节。

| 简称 | 正式名称 | 目录 | 版本命名空间 | 纪律入口 |
|---|---|---|---|---|
| xiaozhi | 小智后端二次开发主体 | `main/xiaozhi-server/` | 跟上游 commit，不自建版本号 | `docs/design/小智二次开发规范.md` |
| manager | 上游智控台（api / web / mobile） | `main/manager-*` | 上游 | `main/README.md`（本项目不改） |
| feishu | 展览 / 游戏雷达推送 | `feishu/` | 无 | `feishu/README.md`「开发纪律」 |
| piper | 本地 TTS 包装 | `piper-tts/` | 无 | `piper-tts/README.md`「开发纪律」 |

非代码目录：`docs/`（设计文档 + 上游文档）、`.tmp/`（过程产物）。

## 硬约束

- **上游改动一律三段式**：最小侵入 + `config.get(...)` 开关 + 注释四要素（现象 / 实测数据 / 为什么这样改 / 开关名），并在同一次提交里补 `docs/PATCHES.md` 一行。未登记 = 未完成。
- **工具名跨源全局唯一**。MCP 与插件重名会**静默顶掉**（只留一行 warning）。现有名单不要手抄：`grep -rc "^@register_function(" main/xiaozhi-server/plugins_func/functions/*.py`。
- **新工具先定路径**（插件 / MCP，判据见规范 §3.0）；**写操作只能走插件**，且必须先过 A/B/C 分级 + 闸门；W8 故障注入用例没过之前不许上线。
- **端点地址一律配置化**：插件用 `config.get("<biz>.base_url", default)`，MCP 用 `.mcp_server_settings.json` 的 `url`。写死地址等于把一次配置变更升级成一次上线（规范 C10）。
- **凭据走受管位置**（unit `Environment=` 或 `/etc/<biz>.env` 600）；不得写进 `data/.config.yaml`、`.mcp_server_settings.json` 的 `headers`/`env`，也不得入库。
- `main/xiaozhi-server/data/`、`.env`、`.tmp/` 不入库；改 `data/` 下文件**前后各备份一次**（含 `.mcp_server_settings.json`）。
- **会改变生产状态的动作必须留审计日志**：时间 + 来源/经手 + 动作与参数 + 结果，失败也记，落持久路径（禁 `/tmp`）；只读 `status`/`probe` 不写。
- 工具结果不许把长 JSON 塞给模型：能 `RESPONSE` 就不 `REQLLM`，`REQLLM` 的 result ≤500 字符（规范 §3.4 / §3.7）。
- 不新增依赖、不升级 `requirements.txt` 锁死项；确需新增先说明理由，并在提交说明里写清现有工具为什么不够用。

## 完成的定义

1. `cd main/xiaozhi-server && python -m pytest -x -q` 全绿。**环境未建好时**，先写清卡在哪个依赖，不要写"应该能过"。
2. 改了工具 / 提示词 / 路由 → 跑规范 §5.1 六层用例里受影响的层，记录进程启动次数与工具顺序；只改文档且不改行为时写一句"本轮未跑评测"。
3. 自查**完整 diff**（含未跟踪的新文件），**连续两轮无新增改动才停**；每改一次重新计数；五轮不收敛就在提交说明里明说卡在哪。
4. 用户可见行为有变化 → 补一条 pytest 用例（规范 D8）。
5. 端点 / 端口 / 配置项有变 → **同一次提交**里改文档（规范 C6）。

## 不确定的时候

- 删或覆盖 `main/xiaozhi-server/data/` 下任何文件、删一条已有补丁、改上游公开接口（`register_function` 签名 / `ToolExecutor` 的三个方法）→ **先停下来问**。
- 新增依赖、改 Docker / 部署物、发版或推镜像 → 先说明理由，等确认。
- 要动 `main/manager-*`，或推翻 `docs/design/` 里已拍板的结论（A3/A5/A6/A7）→ 先问。
- 测试失败但看起来与本改动无关：先确认基线，不要为了让测试变绿而改测试。

## 工作产物位置

- 设计 / 调研 / 规范：`docs/design/`（入库）。
- 一坑一文件：`docs/notes/YYYY-MM-DD-主题.md`（首条真实的坑出现时再建目录）。
- 草稿 / 原型 / 调试日志：`.tmp/`（gitignore）。
- 本项目无版本号，**不建 `CHANGELOG.md`**；使用者能感知的变化进 `git log` 与 `PROJECT_STATUS.md`「最近完成」。

## 维护本文件

新规则先判影响范围：影响几乎每个任务放这里，只影响某目录放最近的子目录 `AGENTS.md`（或该子项目 README 的「开发纪律」节）。
能由测试或检查拦住的规则，从这里删掉，只留一句指路。
