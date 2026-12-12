---
project: HomeInfoServer
path: /home/kali/workspace/homeinfoserver
status: active
owner_ai:
updated: 2026-12-12
---

## 当前进展

文档体系已成型（文档初始化 + 4 份设计文档自网络仓迁入 + Python 侧转 uv 工程 + 需求单按服务拆分 + Android 入口实测），代码体仍是上游小智 + 三处自研（feishu 推送、piper TTS、AirMonitor 语音定制）。原型阶段：**测试环境只打算跑本体、不重复部署模型**，模型继续用现网那套；正式部署时再做完整部署。开发副本已建 uv 环境、pytest 基线 **383 passed / 5 skipped**（13.4s）。

2026-12-12 用 `tools/probe/ws_probe.py` 实测三种问句，得到一条硬结论：**语音通道已经通了，缺的是数据侧**——问天气（注入 AirMonitor）答对；问空气答"状况良好"但 AQI 被格式化丢弃、属编造；问日程答"没有特别的事"但根本没有日程工具。详见 `docs/design/android-语音入口-实测.md` §5。

## 下个会话：Android client demo

**目标**：手机上装 APK，按住说话 → 出文字 → 听到回答 → 能打断。开工文档是 `docs/design/client-demo-规划.md`（含状态机、线程模型、四个 Android 坑、6 条验收、降级路径），照它做，不要重新设计。

开工前先跑一遍探针确认服务端活着（非 0 就先去查 `voiceserver`，别调客户端）：

```bash
main/xiaozhi-server/.venv/bin/python tools/probe/ws_probe.py --text "你好"
```

三条边界（规划文档 §二已展开）：**服务端一行代码不改**；demo 用**半双工**（播报时停录音）绕开 AEC；不做唤醒词 / 前台服务 / TLS。新目录 `client/android/` 建起来时，同一次提交里要在 `AGENTS.md`「子项目清单」登记一行并写该目录 README 的「开发纪律」节。

## 等你决策

- **DailyStack 的 token 怎么发**：日程/待办来源已定为 DailyStack（只读，契约见 `docs/design/dailystack-日程待办接入.md`）。插件要跑起来需要一枚设备令牌：`POST http://192.168.5.100:10052/api/auth/token`（要输 DailyStack 入口密码，明文只下发一次）。**存放口径已按 homebrief 先例收敛为环境变量**（`homebrief/panel` 用 `HB_DAILYSTACK_TOKEN`，本项目拟用 `HIS_DAILYSTACK_TOKEN`），仍缺的是"谁去执行一次换令牌"。
- **拉全量还是请上游加过滤**：DailyStack 的 `/api/db/query` 没有服务端过滤（`pageSize` 上限 200，`startCursor` 即 offset），查"今天的待办"得先拉全量再本地筛。行数还没量（需要 token）。选项：① 先全量 + 本地缓存；② 请 DailyStack 加 `日期`/`状态` 查询参数（要动另一个项目）。
- **测试环境的三件细节**：`t2/testspace/infoserver` 里 manager-api 已跑（8002），本体没跑。① 端口：config 默认 8000/8003，要不要改成与现网一致（23101/23102）？② 同步方式：给测试仓加本地 remote 指向开发副本 `git pull`，还是 rsync？③ 测试环境的模型从哪读（指现网 `t2/runspace/voiceserver` 的模型目录，还是各自软链）。不决会挡住"原型阶段怎么验证改动"这件事。
- **「汇总」层存哪**：收集来的信息（空气/屏端/照片/网络资产/展览/日程）落 SQLite、落文件，还是复用各服务自己的 DB 只做联邦查询？不决会挡住 `docs/architecture.md` 里「汇总」环节的设计，以及后面所有数据侧工具。**注意：汇总层是旁路沉淀（每次工具调用追加一条事件），不是流水线的一站。**
- **HTTP 文本入口开不开**：规范 §8.3 C5 的鉴权没设计（谁可调 / 怎么认证 / 限不限网段）之前按已拍板结论不开；要开就得先定鉴权方案。
- **Android 走哪条路**：已按 **B（原生 App）** 推进 demo，理由见 `android-语音入口-实测.md` §6（浏览器路线要先绕 secure context）。仍未定的是 **v1 要不要给 23101/23102 加 TLS 反代**——加了所有客户端都要走 wss，不加则手机只能在局域网用。demo 不需要这条，v1 之前必须定。

## TOP 待办

| # | 任务 | 状态 | 负责 AI | 备注 |
| --- | --- | --- | --- | --- |
| 1 | **Android client demo**（按住说话 → 出文字 → 听回答 → 能打断） | 下一会话 | | 开工文档 `docs/design/client-demo-规划.md`；本机能出 APK（JDK21 + SDK + gradle 缓存均已实测） |
| 2 | `uv sync` 建 3.10 环境（torch CPU 版），跑 `uv run pytest -x -q` 留基线 | 已完成 | | 2026-12-12：383 passed / 5 skipped，13.4s；见 `docs/uv-迁移说明.md` |
| 3 | 写 `get_schedule` 只读插件（接线 DailyStack） | 待开始 | | 契约已就绪，卡在「等你决策」第 1 条（谁去换 token） |
| 4 | `build_airmonitor_report()` 补 `aqi`/`humidity`（实测被丢弃 → 问答编造） | 待开始 | | 一行级改动；接口已有 `aqi:28`，见实测 §5 |
| 5 | 逐条比对 `docs/PATCHES.md` 的「上游状态」列（`git diff origin/main`） | 待开始 | | 只读操作，不需要运行环境 |
| 6 | 把 §5.1 六层 72 条用例落成可跑脚本 | 待开始 | | 依赖测试基线（已完成） |
| 7 | 给 `feishu/` 补离线用例（纯标准库，可先做） | 待开始 | | 需要 mock 飞书 API 返回 |

## 最近完成

- 2026-12-12 写 `docs/design/client-demo-规划.md`：下个会话的开工文档（范围/不做、本机构建环境实测、状态机与线程模型、4 个 Android 坑、6 条验收、降级路径）；实测本机 JDK21 + 两处完整 SDK + gradle 8.5 缓存齐备，**能出 APK**
- 2026-12-12 **Android 语音入口实测**（`docs/design/android-语音入口-实测.md`）：协议链通（含三轮延迟）、secure context 三点对照（`http://IP` 拿不到麦克风）、现成页面在 HTTPS 下跑通 6 轮；顺带实测出「问空气靠编、问日程无工具」。新增 `tools/probe/ws_probe.py` 作常驻探针
- 2026-12-12 需求单**按服务拆分**为 `docs/design/需求单/`（8 份 + 索引）：每份可单独剪给对方 owner，含「交互场景 → 现状证据 → 需求 → 验收 → 通用要求 → 不请求」六节；首版单文件已删（git 历史保留）
- 2026-12-12 写首版 `服务接口需求单-2026-12-12.md`：P0×2（VIP 转发表失联、homebrief 缺外部推送口）、P1×4、P2×4
- 2026-12-12 定下日程/待办的唯一来源为 DailyStack，写契约页 `docs/design/dailystack-日程待办接入.md`（VIP 地址、Bearer 令牌、`DB_PLAN` 字段、3 个坑已实测）
- 2026-12-12 调研/规范/评审/route50 四份文档自 `network_tools_for_home` 迁入 `docs/design/`，原仓删副本并留迁出指针
- 2026-12-12 `main/xiaozhi-server` 转 uv 工程：`pyproject.toml` 为唯一真值 + `uv.lock`，`requirements.txt` 降为导出物，CI/Docker/Makefile 同步
- 2026-12-12 写 `docs/design/route50-部署形态规划.md`（50 下电中，只规划不实施）
- 2026-12-12 项目定名 HomeInfoServer，目录迁至 `workspace/homeinfoserver`，分支 `my_version` 指向自己的 fork
- 2026-12-12 完成文档初始化：`AGENTS.md`、`PROJECT_STATUS.md`、`docs/architecture.md`、`docs/PATCHES.md`
- 2026-12-12 纳入飞书展览/游戏雷达推送网关（纯标准库，配置样例入库）
- 2026-12-12 加 AirMonitor 语音定制与本地 Piper TTS
