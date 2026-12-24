---
project: HomeInfoServer
path: /home/kali/workspace/homeinfoserver
status: active
owner_ai:
updated: 2026-12-24
---

# PROJECT_STATUS — 当前进展与待办决策

> **定位**：只记**当前最新进展、待办、待决策**，不是变更日志。功能变更 / 修复 / 上线流水见 [`CHANGELOG.md`](CHANGELOG.md)；部署执行与回退细节见 [`deploy/vip100/README.md`](deploy/vip100/README.md) §11；各组件现行契约与唯一真值见 [`docs/design/README.md`](docs/design/README.md) 与各子项目 README。同一件事只在一处写，这里只给状态与指针。

## 当前进展（2026-12-23 快照）

- **IH（InfoHub，正式生产 + HA 纳管）**：`1.6.3`，`127.0.0.1:10098` 随 VIP（vip100=230 / 备 212）启停，对外入口 `https://ih.669915.xyz`。7 路真实只读源、受控投递闸门（四路推送全量接管）、受控写闸门、fact 事件真发、变更门铃、本机回环管理接口（10099）均已上线。现状与契约真值见 [`info-hub/README.md`](info-hub/README.md)，版本演进见 [`CHANGELOG.md`](CHANGELOG.md)。
- **HISC（his-console，业务管理台）**：`https://his.669915.xyz/`（vip100:10090），27 资源，写动作按放行登记开放，取用页令牌生命周期闭环（签发 / 编辑 / 吊销）。现状见 [`his-console/README.md`](his-console/README.md)。
- **HB（HomeBrief）**：自 2026-12-20 起正式消费 IH（`/dashboard` 天气 / 空气 / 待办读 IH 预设 + 变更门铃）；预设名与消费方白名单为对外契约，见 [`docs/design/IH对接指南-消费方-只读查询-2026-12-19.md`](docs/design/IH对接指南-消费方-只读查询-2026-12-19.md) §11。
- **语音**：230 voiceserver 启用 `get_weather` + `query_info`，LLM 走 222:20001；生产 WS「查一下卧室空气」返回真实读数。1.7B 省略式 / 负面误触发限制未解，生产用显式「查一下…」；评测证据见 [`info-hub/docs/history/EVAL-voice-1.7b-2026-12-17.md`](info-hub/docs/history/EVAL-voice-1.7b-2026-12-17.md)。
- **订阅 / 视图**：`dailystack-bridge` 只订 `PLAN_TODO`（`?kind=todo`，SSE 主通道 + pull 兜底）；`schedule-view`（10091）、`airmonitor-view`（10092）口径在服务端做完，展示层不复制。真值见各目录 README 与 [`docs/design/dailystack-日程待办接入.md`](docs/design/dailystack-日程待办接入.md) §8/§9。
- **代码副本与端口**：唯一可改副本 `workspace/homeinfoserver`（分支 `my_version`，提交后先给人看、不 push）；现网跑在 vip100（10090–10097）+ 222 模型层（20001–20005）；端口台账真值 `/etc/ha-ports.registry`。详见 [`AGENTS.md`](AGENTS.md) 与 [`deploy/vip100/README.md`](deploy/vip100/README.md) §1。

## 已定边界 / 已知限制

- **HA 演练未做**：G3 VIP 切换（含 InfoHub 自身 E1/E2）、SQLite 恢复 / 断电两阶段由 HA 统一管理，需用户明确放行，未做前不宣称 exactly-once；212 的 `/etc/his-info-hub.env` fact 令牌双写归 HA 运维（未写前备机 fact 请求 401，无副作用）。
- **IH 查询侧边界**：无游标分页 / `delta`；变更走门铃 `GET /api/info/events`（SSE，帧只当闹钟、内容回拉快照，30 天保留）；受控写路径仅 `deliver` 与 `fact`；所有查询 / 权限 / 新鲜度过滤在服务端；凭据只走 600 env/drop-in，不打印 / 不入库。详见 `info-hub/README.md`。
- **1.7B 语音路由未达规范 §5.1 准入门槛**：计入裸 JSON 兜底后 L5 5/6（「把客厅电视打开」→ 只读 `query_info(category=空气)`，无写副作用但答非所问）、L3 3/4；省略式「卧室空气怎么样」仍可能不调工具。不改提示词前先复测。
- **凭据与配置纪律**：`query_info` 令牌在 230 语音 drop-in 的 `HIS_INFO_VOICE_TOKEN`；`Intent.function_call.functions` 是整体替换不是追加；his-console 改密后旧会话立即撤销，页面改密写 `console_password.json` 覆盖 env hash（回退删该文件）。
- **HISC 写边界**：生产 `allow_write=true`（订阅手动拉取、接入 IH 手动同步、运行=视图重启 + 配置发布/回滚、推送=手动推 4 源 + 重推积压），所有写动作走二次确认 + 操作 ID 审计；真推、outbox 重放、高影响配置未开放（E1/E2 另评）。

## 等你决策

1. **1.7B 路由方案**：保持显式「查一下…」/ 改提示词再评 / 换模型或加服务端判路。
2. **真实源数据口径验收**：飞书展览 / 活动速报 / 游戏全表三源已接 IH 只读运行，待你验收口径；可选后续：摩天轮演出是否接 IH、活动速报 docx 的源 owner 维护节奏。
3. **HA 漂移演练放行**（G3 / E1 / E2）：会打断家用服务，需你明确批准。
4. **合一客户端与 HB 多终端方案**（[`docs/design/合一客户端与HB多终端方案-2026-12-17.md`](docs/design/合一客户端与HB多终端方案-2026-12-17.md) §7 九项待拍板）：Android 语音模块已先合入 control Android，构建过、未真机 / 未发版；其余未实施。
5. **挂着的旧决策**：测试环境三件细节（端口 / 同步方式 / 模型来源）、「汇总」层存哪（旁路沉淀，不是流水线的一站）、HTTP 文本入口鉴权方案、v1 是否给 23101/23102 加 TLS 反代、1.7B L4 多轮门槛是否放宽。

## TOP 待办

| # | 任务 | 状态 | 备注 |
|---|---|---|---|
| 1 | Android client demo → 合入 control 后真机验收 / Harmony 对齐 | 进行中 · demo 0.3.3 验收已过 · 语音模块已合入 control Android（构建过未真机、未发版） | 里程碑见 `client/android/README.md`；规划与协议基线见 `docs/design/client-demo-规划.md`、`android-语音入口-实测.md` |
| 2 | `get_schedule` 只读插件（接线 DailyStack） | 可开工（阻塞已解） | 读 `dailystack-bridge` 的 `run/events.jsonl`；契约见 `docs/design/dailystack-日程待办接入.md` §8/§9，路径按 `小智二次开发规范.md` §3.0 |
| 3 | `build_airmonitor_report()` 补 `aqi`/`humidity` | 待开始 | 一行级改动，见 `docs/design/android-语音入口-实测.md` §5 |
| 4 | 逐条比对 `docs/PATCHES.md` 的「上游状态」列 | 待开始 | 只读操作，不需要运行环境 |
| 5 | §5.1 六层 72 条用例落成可跑脚本 | 待开始 | 依赖测试基线（已完成） |
| 6 | `feishu/` 补 `/bitable/changes`、`/docx/game-updates` 离线用例 | 进行中 · 剩 2 个端点 | 其余端点已覆盖，见 `feishu/tests/`；见 `docs/design/飞书与摩天轮接入HIS-消息机制梳理-2026-12-14.md` §6.7 |
| 7 | 照片共享挂载做持久化（`//192.168.5.211/Backup/Album_Main`） | 待开始 | `/home/kali/nas/photos` 已挂通但未持久化、重启即丢；CIFS 3.1.1，与 230 的 NFS 挂载是两套 |
| 8 | 语义搜图移交 framestory（13 号单，FS-2 就绪后排 `search_photos`） | 已发单，待 FS 排期 | 瓶颈是索引（12 条）不是接口；见 `docs/design/需求单/13-framestory-语义搜图对接.md` |

## 测试基线（最近一次）

- 根仓 `cd main/xiaozhi-server && uv run pytest -q`：**436 passed / 5 skipped**（2026-12-18）
- `info-hub/tests`：**198 passed / 30 subtests**（2026-12-23，IH `1.6.3` 后）
- `his-console/tests`：**143 passed**（2026-12-21）
- `feishu` + `motianlun`：**107 passed**（2026-12-23）；`dailystack-bridge/tests` **40 passed**；`schedule-view` / `airmonitor-view` 各 28 例
- HomeBrief panel：**158 passed**（`580917d` 时；本轮未改 HB 代码）

## 收尾纪律

改代码必跑 `main/xiaozhi-server/.venv/bin/python -m pytest ...`、`info-hub/tests`、`his-console`（在 `his-console/` 目录跑，借主仓 venv）；生产动作一律备份 + 持久审计 + 回退说明，凭据不落盘。
