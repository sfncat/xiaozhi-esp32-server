---
project: HomeInfoServer
path: /home/kali/workspace/homeinfoserver
status: active
owner_ai:
updated: 2026-12-12
---

## 当前进展

项目已定名并完成文档初始化（`AGENTS.md` / 架构页 / 设计文档归位 / 补丁台账），代码体仍是上游小智 + 三处自研（feishu 推送、piper TTS、AirMonitor 语音定制）。本目录**尚未建起运行环境**，依赖没装、`data/.config.yaml` 为空，六层评测基线一次都没跑过。

## 等你决策

- **调研/规范两份文档的归属**：卡在 `network_tools_for_home/docs/` 下还有一份原稿，现已复制进 `docs/design/` 当真值。选项：① 原稿改成一行指针（推荐，杜绝两份真相漂移）；② 原稿删除；③ 两份并存。不决会挡住后续所有对规范的修订（不知道改哪份）。
- **运行态落地位置**：现网跑在 `t2/runspace/voiceserver/xiaozhi-server`（23101/23102），本仓是工作区副本。选项：① 本仓直接作为运行目录（改完即生效，但要补回滚备份）；② 仍走「工作区改 → 拷贝到 runspace」（要定备份命名与回滚步骤）。不决会挡住规范 §7.1 D3/D4 的路径约定。
- **「汇总」层存哪**：收集来的信息（空气/屏端/照片/网络资产/展览）落 SQLite、落文件，还是复用各服务自己的 DB 只做联邦查询？不决会挡住 `docs/architecture.md` 里「汇总」环节的设计，以及后面所有数据侧工具。
- **HTTP 文本入口开不开**：规范 §8.3 C5 的鉴权没设计（谁可调 / 怎么认证 / 限不限网段）之前按已拍板结论不开；要开就得先定鉴权方案。

## TOP 待办

| # | 任务 | 状态 | 负责 AI | 备注 |
| --- | --- | --- | --- | --- |
| 1 | 建 3.10 venv 装依赖，跑 `pytest -x -q` 留第一份基线 | 待开始 | | 卡在 torch 体积，需确认是否装在本机 |
| 2 | 逐条比对 `docs/PATCHES.md` 的「上游状态」列（`git diff origin/main`） | 待开始 | | 只读操作，不需要运行环境 |
| 3 | 把 §5.1 六层 72 条用例落成可跑脚本 | 待开始 | | 依赖第 1 项 |
| 4 | 给 `feishu/` 补离线用例（纯标准库，可先做） | 待开始 | | 需要 mock 飞书 API 返回 |
| 5 | 架构页补「收集」环节的服务清单核对（端口逐个实测） | 待开始 | | 现状数字来自调研，未逐端口复测 |

## 最近完成

- 2026-12-12 项目定名 HomeInfoServer，目录迁至 `workspace/homeinfoserver`，分支 `my_version` 指向自己的 fork
- 2026-12-12 完成文档初始化：`AGENTS.md`、`PROJECT_STATUS.md`、`docs/architecture.md`、`docs/PATCHES.md`，两份调研/规范归位 `docs/design/`
- 2026-12-12 纳入飞书展览/游戏雷达推送网关（纯标准库，配置样例入库）
- 2026-12-12 加 AirMonitor 语音定制与本地 Piper TTS
