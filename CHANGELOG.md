# 变更记录

面向使用者 / 运维的版本演进记录。本项目无统一版本号，按 **InfoHub（IH）版本** / **HISC 管理台** / **部署事件** 分块；最新在最上面。
当前进展、待办与待决策见 `PROJECT_STATUS.md`；部署执行与回退细节见 `deploy/vip100/README.md` §11；实现细节见 `git log`。同一件事只在本文件记一次，其它地方只引用。

> 依据：条目从 `PROJECT_STATUS.md`「最近完成」滚动归档与 git 提交提炼，只记可确认的上线 / 发版 / 部署事实。

## InfoHub（IH）版本

### 1.6.3 - 2026-12-23
- 投递去重指纹带**投递日**：同一天内重跑仍去重，跨天允许重发续期（修活动卡首日后被永久 `already_sent`、HB 卡消失后回不来）
- **推送优先级**：`red > yellow > info`——今天活动 / 今天开票 / 摩天轮今日折扣加大升 red；摩天轮折扣加大单独推 `motianlun:drop:<showId>` 单场卡

### 1.6.2 - 2026-12-22
- 管理接口 `/api/admin/timeline?channel=out` 每行补 `notice_type`（展览 / 活动速报 / 摩天轮 / 游戏 / 空气 / 日程），HISC 流水页发出栏按类别分组显示

### 1.6.1 - 2026-12-21
- 信息源**显示名称 / 别名可编辑**（`PATCH /api/admin/sources/<id>`）：取用页 / 数据页 / 流水页 / 总览优先显示别名，内部 ID 仍做键；七源补默认中文名

### 1.6.0 - 2026-12-20
- **受控写闸门上线**：`POST /api/write/<route>` 双重授权（库签发写令牌 `scope=write` ∧ 消费方 `allow_write`），HB 待办写回收此门；10101 写端点下线

### 1.5.1 - 2026-12-21
- 令牌管理补「修改」：`PATCH /api/admin/tokens/<id>`（改备注 / 读写权限，明文不变、scope 即时生效）

### 1.5.0 - 2026-12-21
- HISC 取用页令牌**签发 / 吊销界面化**：新令牌明文只显示一次，审计只记 id/主体/scope

### 1.4.0 - 2026-12-20
- **本机回环管理接口**：`server.admin_port=10099` 只绑 127.0.0.1、独立令牌；只读端点（summary / config / items / timeline / consumers / deliveries / facts）

### 1.3.0 - 2026-12-20
- 新增**预设枚举** `GET /api/info/presets`（按消费方白名单过滤），HB 设置页免手填预设名

### 1.2.0 - 2026-12-19
- **变更门铃** `GET /api/info/events`（SSE，帧只当闹钟、内容回拉快照；30 天保留）
- 待办上游订阅（秒级）、空气 `attributes.linkage` 透传；两路新源（天气 `weather_view`、摩天轮折扣演出 `shows_motianlun`）

### 1.1.0 - 2026-12-18
- **fact 事件接入**上线：`POST /api/info/fact` + `GET /api/info/facts`（首批生产者 route50 netwatch），fact 不触发通知

### 1.0.0 - 2026-12-18
- InfoHub 正式**转正生产**：去 pilot、`/health mode=production`、`mode=ha` 纳管双机（230/212 随 VIP 启停）
- **受控投递闸门全量接管四路推送**（展览 / 活动速报 / 游戏 / 摩天轮）：内容指纹幂等账本 + 唯一出口，单发送者零双发

## HISC（his-console）

### 2026-12-21 取用页重做
- 按 DS 令牌管理页结构重做：已签发令牌扁平列表 + 生成新令牌表单 + 消费方 / 权限总览

### 2026-12-19 一期管理开放
- 写动作按放行登记开放（视图重启 / IH 同步 / DS 拉取 / 配置发布回滚 / 推送手动触发与重推积压）；「流水」页上线（收发事件时间线，同批聚合）；告警出口（全部送飞书，高级别加送 HB）

### 2026-12-15 17:00 上线
- `his-console.service` 上线 vip100:10090（只读看板）；同批 schedule-view 10091 / airmonitor-view 10092 / 飞书网关 10093 迁到 vip100

## 部署 / 链路事件

- **2026-12-20** HB 正式消费 IH：`/dashboard` 天气 / 空气 / 待办改读 IH 预设 + 订阅变更门铃；预设名与消费方白名单成为对外契约
- **2026-12-15 19:0x** 整族纳管 mode=ha 双机：HIS 四件（10090–10093）+ 语音三件（10095–10097）+ DailyStack 订阅器进 registry
- **2026-12-15** 小智语音迁 vip100（WS 10095 / piper 10096 / voice-ctl 10097，OTA 10094 关），LLM 走 222:20001
- **2026-12-14** 飞书 + 摩天轮接入 HIS 唯一出口（HB 侧一行未改）；DailyStack 订阅器上线（SSE 主通道 + pull 兜底）
- **2026-12-17** Android 语音模块合入 `HomeMedia/control/client/android`（`voice/` 包 + `VoiceScreen`，构建过、未真机/未发版；见 `docs/design/合一客户端与HB多终端方案-2026-12-17.md`）
- **2026-12-15** `dailystack-bridge` 切 `PLAN_TODO` 只订待办（DS 1.9.7 上游修复 + HIS 侧删「取记录」兜底）；`schedule-view` 移除 `include_notes`（见 `docs/design/dailystack-日程待办接入.md` §9）
- **2026-12-15** `schedule-view`（10091）、`airmonitor-view`（10092）只读视图上线，口径在服务端做完（见各目录 README）
- **2026-12-15** 语义搜图移交 framestory（13 号单：FS 建索引 + 检索端点 + 展示，HIS 只当语音入口）
- **2026-12-14** 需求单按服务拆分（见 `docs/design/需求单/README.md`）；HIS 管理网页一期 `his-console/` 落地
- **2026-12-13** OCR 全家族统一到 222:20003（58/231 paddleocr 停）
- **2026-12-12** 项目定名 HomeInfoServer；`main/xiaozhi-server` 转 uv 工程（`pyproject.toml` + `uv.lock` 唯一真值，见 `docs/uv-迁移说明.md`）
- **2026-12-12** 视觉输入尺寸预处理（补丁 8，见 `docs/PATCHES.md`）；飞书网关逐展览推送 `/expo/notify`（见 `feishu/README.md`）
- **2026-12-12** `client/android` 语音入口 demo 0.1.0 → 0.3.3 真机验收通过（里程碑见 `client/android/README.md`，协议基线见 `docs/design/android-语音入口-实测.md`）
