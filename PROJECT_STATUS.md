---
project: HomeInfoServer
path: /home/kali/workspace/homeinfoserver
status: active
owner_ai:
updated: 2026-12-12
---

## 当前进展

文档体系已成型（文档初始化 + 4 份设计文档自网络仓迁入 + Python 侧转 uv 工程），代码体仍是上游小智 + 三处自研（feishu 推送、piper TTS、AirMonitor 语音定制）。原型阶段：**测试环境只打算跑本体、不重复部署模型**，模型继续用现网那套；正式部署时再做完整部署。开发副本本身仍未建起运行环境，六层评测基线一次都没跑过。

## 等你决策

- **测试环境的三件细节**：`t2/testspace/infoserver` 里 manager-api 已跑（8002），本体没跑。① 端口：config 默认 8000/8003，要不要改成与现网一致（23101/23102）？② 同步方式：给测试仓加本地 remote 指向开发副本 `git pull`，还是 rsync？③ 测试环境的模型从哪读（指现网 `t2/runspace/voiceserver` 的模型目录，还是各自软链）。不决会挡住"原型阶段怎么验证改动"这件事。
- **「汇总」层存哪**：收集来的信息（空气/屏端/照片/网络资产/展览）落 SQLite、落文件，还是复用各服务自己的 DB 只做联邦查询？不决会挡住 `docs/architecture.md` 里「汇总」环节的设计，以及后面所有数据侧工具。
- **HTTP 文本入口开不开**：规范 §8.3 C5 的鉴权没设计（谁可调 / 怎么认证 / 限不限网段）之前按已拍板结论不开；要开就得先定鉴权方案。

## TOP 待办

| # | 任务 | 状态 | 负责 AI | 备注 |
| --- | --- | --- | --- | --- |
| 1 | `uv sync` 建 3.10 环境（torch CPU 版），跑 `uv run pytest -x -q` 留基线 | 待开始 | | 锁文件已生成但未装；见 `docs/uv-迁移说明.md` |
| 2 | 逐条比对 `docs/PATCHES.md` 的「上游状态」列（`git diff origin/main`） | 待开始 | | 只读操作，不需要运行环境 |
| 3 | 把 §5.1 六层 72 条用例落成可跑脚本 | 待开始 | | 依赖第 1 项 |
| 4 | 给 `feishu/` 补离线用例（纯标准库，可先做） | 待开始 | | 需要 mock 飞书 API 返回 |
| 5 | 架构页补「收集」环节的服务清单核对（端口逐个实测） | 待开始 | | 现状数字来自调研，未逐端口复测 |

## 最近完成

- 2026-12-12 调研/规范/评审/route50 四份文档自 `network_tools_for_home` 迁入 `docs/design/`，原仓删副本并留迁出指针
- 2026-12-12 `main/xiaozhi-server` 转 uv 工程：`pyproject.toml` 为唯一真值 + `uv.lock`，`requirements.txt` 降为导出物，CI/Docker/Makefile 同步
- 2026-12-12 写 `docs/design/route50-部署形态规划.md`（50 下电中，只规划不实施）
- 2026-12-12 项目定名 HomeInfoServer，目录迁至 `workspace/homeinfoserver`，分支 `my_version` 指向自己的 fork
- 2026-12-12 完成文档初始化：`AGENTS.md`、`PROJECT_STATUS.md`、`docs/architecture.md`、`docs/PATCHES.md`
- 2026-12-12 纳入飞书展览/游戏雷达推送网关（纯标准库，配置样例入库）
- 2026-12-12 加 AirMonitor 语音定制与本地 Piper TTS
