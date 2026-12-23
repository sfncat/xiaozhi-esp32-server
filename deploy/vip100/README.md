# HIS 生产部署 · vip100（home-a）

> 2026-12-15 把 HIS 的「订阅 → 视图 → 管理台 → 通知网关」整条链从 231（home-b）迁到 vip100（`192.168.5.100`，当前落在 230 `kali-XM`，`home-a`）。
> 同一天也把小智语音迁到 vip100（**10095-10097**；OTA 10094 当前关闭，无 P4/C5）；LLM 不再用本机 ollama，改走 **222:20001**（Qwen3-1.7B，OpenAI 兼容）。
> 本目录只放**不含凭据**的部署件（unit + 实例配置模板）；凭据在目标机受管位置。

## 1. 端口与进程

| 端口 | 服务 | unit | 绑定 |
|---|---|---|---|
| 10090 | HIS 管理控制台 | `his-console.service` | `0.0.0.0` |
| 10091 | 日程/待买只读视图（HB 消费） | `his-schedule-view.service` | `0.0.0.0` |
| 10092 | AirMonitor 只读视图（HB 消费） | `his-airmonitor-view.service` | `0.0.0.0` |
| 10093 | 飞书网关 / HIS 通知出口 | `his-feishu-gateway.service` | `127.0.0.1` |
| 10098 | HIS 信息中心（HB/语音本机代理 + 待办写回内化执行器） | `his-info-hub.service` | `127.0.0.1` |
| — | DailyStack 订阅器（无端口） | `his-dailystack-subscriber.service` | — |

全部 `User=kali`。**2026-12-15 起整链 + 小智语音纳管 mode=ha 双机（§10）：unit 双机 disabled，
启停由 ha-promote/ha-demote 按 registry 调度，不再 enabled**；端口台账 `/etc/ha-ports.registry` 两机已登记。
四个推送 timer 与 DailyStack 订阅器的启停挂靠见 §10。

> **10101 已下线（2026-12-21，需求单 15 v3）**：待办写回最初做成独立服务（10101
> `his-todo-write.service`），但 HB 对 HIS 就是客户端、写 DS 没有理由绕一个独立端口+unit+HA 登记。
> 写回已内化到 10098 写闸门（`executor=todo_done` → IH 进程内 `todo_write.py` 直接写 DS）。
> 两机已停 unit、删 registry 10101 行、移走 unit 文件（备份 `.bak-20261221-preTodoInternalize`）；
> 原 v2 的 10101 登记作废。详见 §12 与需求单 15 §〇之二。

> **为什么不是 10080**：10080 在 Chrome / Firefox 的禁用端口表里（实测 `ERR_UNSAFE_PORT`），
> 浏览器打不开；最初按 10080 上过一版，确认被拦后整块改到 10090-10093。

## 2. 目录布局（目标机）

```
/home/kali/runspace/homeinfoserver/
├── his-console/  schedule-view/  airmonitor-view/  dailystack-bridge/
├── feishu/  motianlun/
├── main/xiaozhi-server/plugins_func/functions/   # 控制台“接入”卡片用（发布副本）
├── instances/
│   ├── his-console/config.json
│   ├── his-dailystack/{config.json, run/}
│   ├── his-schedule-view/config.json
│   ├── his-airmonitor-view/config.json
│   └── feishu-gateway/{config.json, .env -> ../../secrets/feishu.env, run/}
├── secrets/        # 700 dir；feishu.env / hb-notice.env（600 kali）
├── logs/           # cron 输出（expo/culture/game/motianlun）
└── audit/          # 部署审计、crontab 备份
```

代码由仓库 `git archive HEAD` 发布（`his-console schedule-view airmonitor-view dailystack-bridge feishu motianlun main/xiaozhi-server/plugins_func/functions`）。
`/home/kali/workspace/homeinfoserver` 在目标机是指向 `/home/kali/runspace/homeinfoserver` 的**兼容符号链接**：
`feishu/culture_push.py` 里 `sys.path` 写死了 `/home/kali/workspace/homeinfoserver/feishu`。改代码时优先消掉这个写死路径，再删链接。

## 3. 凭据（不入库）

| 路径 | 权限 | 内容 |
|---|---|---|
| `/etc/his-console.env` | 600 root:root | `HIS_CONSOLE_PASSWORD_HASH`、`HIS_CONSOLE_SESSION_SECRET`、`HIS_DAILYSTACK_TOKEN`、`HB_NOTICE_TOKEN`、`FEISHU_APP_ID/SECRET` |
| `/etc/his-dailystack.env` | 600 root:root | `HIS_DAILYSTACK_TOKEN` |
| `/etc/his-view.env` | 600 root:root | `HIS_VIEW_TOKEN`（HB 读令牌） |
| `/etc/his-am-view.env` | 600 root:root | `HIS_AM_TOKEN`（HB 读令牌） |
| `…/secrets/feishu.env` | 600 kali | `FEISHU_APP_ID/SECRET/DOMAIN`、`GATEWAY_API_TOKEN`（网关 + cron 共用） |
| `…/secrets/hb-notice.env` | 600 kali | `HB_NOTICE_TOKEN`（网关与 cron 脚本走 `token_file`） |

- 视图令牌与 HB 的 `HB_HIS_VIEW_TOKEN` / `HB_HIS_AM_TOKEN` 必须一致；轮换时两边同时改并重启。
- `secrets/` 为 700；不要把令牌写进 `instances/*/config.json`。

## 4. 部署步骤（可重放）

```bash
# 0) 目标机：建目录、发布代码（从开发机执行）
ssh linux230 'mkdir -p /home/kali/runspace/homeinfoserver/{instances,logs,secrets,audit} && chmod 700 /home/kali/runspace/homeinfoserver/secrets'
git -C <repo> archive HEAD his-console schedule-view airmonitor-view dailystack-bridge feishu motianlun main/xiaozhi-server/plugins_func/functions \
  | ssh linux230 'tar -x -C /home/kali/runspace/homeinfoserver'
# 版本戳：filesync 状态的 version 字段从这里读（2026-12-15 纳管双机起必写）
git -C <repo> rev-parse --short HEAD | ssh linux230 'cat > /home/kali/runspace/homeinfoserver/VERSION'

# 1) 实例配置（本目录 instances/ → 目标机）
tar -C deploy/vip100 -c instances | ssh linux230 'tar -x -C /home/kali/runspace/homeinfoserver'
ssh linux230 'cd /home/kali/runspace/homeinfoserver && mkdir -p instances/his-dailystack/run instances/feishu-gateway/run && ln -sfn ../../secrets/feishu.env instances/feishu-gateway/.env'

# 2) 凭据：按 §3 写入（从旧部署受管位置复制或重新生成；不要经过 shell history）

# 3) unit
scp deploy/vip100/systemd/*.service linux230:/tmp/ && \
ssh linux230 'sudo install -m 644 /tmp/*.service /etc/systemd/system/ && sudo systemctl daemon-reload'

# 4) 数据迁移（先停旧端再复制，避免事件流尾巴不一致）
#    旧端：sudo systemctl disable --now his-dailystack-subscriber his-schedule-view his-airmonitor-view his-feishu-gateway
rsync -a <old>/instances/his-dailystack/run/{cursor.json,events.jsonl,audit.log} linux230:/home/kali/runspace/homeinfoserver/instances/his-dailystack/run/
rsync -a <old>/instances/feishu-gateway/run/ linux230:/home/kali/runspace/homeinfoserver/instances/feishu-gateway/run/

# 5) 起服务
ssh linux230 'sudo systemctl enable --now his-dailystack-subscriber his-schedule-view his-airmonitor-view his-feishu-gateway his-console'
```

## 5. 推送定时（2026-12-15 起为 systemd timer，不再是 crontab）

原 `crontab.example` 四条（展览雷达 6h、活动速报 8:00、游戏雷达 7:50、摩天轮 8:10）改为
`systemd/his-{expo-notify,culture-push,game-updates,motianlun-notify}.{service,timer}` 八个 unit：
- service/timer 都写 `PartOf=his-feishu-gateway.service`（网关 stop/restart 传播到推送件）；
- 网关 drop-in `systemd/dropins/30-his-timers.conf` 写 `Wants=<五个 timer>`（**start 传播**——
  PartOf 不传播 start，promote 里 `systemctl start` 网关时靠它把 timer 带起来）；
- unit 不带 `[Install]`（`is-enabled` 显示 static），双机 disabled：只有持 VIP 节点的网关被
  promote 拉起时 timer 才 active，备机绝不推。日志沿用原 `logs/*.log` 重定向。
- 首次安装后需手动 `systemctl start <timer>` 一次（网关已在跑，start 传播不会补发）。
`daily_game_check.sh`（游戏项目，非 HIS）留在 231 的 7:00，不在本迁移范围。

## 6. HomeBrief 切换（同机）

`/etc/systemd/system/homebrief-panel.service.d/30-his-view-local.conf`：

```ini
[Service]
Environment=HB_HIS_VIEW_URL=http://127.0.0.1:10092
Environment=HB_HIS_SCHEDULE_URL=http://127.0.0.1:10091
```

`systemctl daemon-reload && systemctl restart homebrief-panel`；`curl 127.0.0.1:10060/health` 应看到
`upstreams.his_view.state=ok`、`feeds` 四项 ok、`schedule_sub.connected=true`。

## 7. 语音（小智 10095-10097，同批迁入；OTA 10094 已关）

| 端口 | 服务 | unit | 本机依赖 |
|---|---|---|---|
| ~~10094~~ | xiaozhi HTTP/OTA | `voiceserver.service` | **已关**：`http_port=0`（无 P4/C5；回用改 10094） |
| 10095 | xiaozhi WebSocket 通话流 | `voiceserver.service` | LLM = `192.168.5.222:20001/v1`（OpenAI 兼容） |
| 10096 | piper TTS | `voiceserver-piper.service` | 模型在 `piper-tts/voices/` |
| 10097 | S3 语音开关（`X-Voice-Token`） | `airmonitor-voice-ctl.service` | 只起停本机两个 unit |

- 部署根：`/home/kali/runspace/voiceserver/`（`xiaozhi-server/` + `piper-tts/`，从 231 复制，含 `.venv` 与 `models/`）。
  复制完成后写 `/home/kali/runspace/voiceserver/VERSION`（部署批次戳，如 `vip100-20261215`；`voice`/`voice-tts`
  清单的 sync 状态 version 从这里读）。
- venv 依赖的 uv CPython 3.10 解释器一并复制到 `/home/kali/.local/share/uv/python/cpython-3.10.22-linux-x86_64-gnu`（软链 `cpython-3.10-linux-x86_64-gnu`）。
- 实配：`…/xiaozhi-server/data/.config.yaml` —— `server.websocket=ws://192.168.5.230:10095/xiaozhi/v1/`、
  `selected_module.LLM=QwenLLM`（`type: openai`、`base_url: http://192.168.5.222:20001/v1`、`model_name: qwen3-1.7b`）；
  旧的 `OllamaLLM` 段保留作回退，本机不再跑 ollama。模板见 `deploy/vip100/voice/config.example.yaml`。
- 语音开关：`/etc/airmonitor-voice-ctl.env`（600 root，复制自 231；追加 `VOICE_OLLAMA_MODELS=` 置空）；
  `/var/lib/airmonitor-voice-ctl/last=1`；AirMonitor web 的 `VOICE_CTL_URL` 改为 `http://192.168.5.230:10097` 并重启 `airmonitor-web`。
- **OTA 当前关闭**：无 P4/C5，Pi 不走语音端口。回用时把 `http_port` 改回 10094，并让设备 NVS `ota_url` 指向
  `http://192.168.5.100:10094/xiaozhi/ota/`；OTA 下发 WS 是 `ws://192.168.5.100:10095/`。
  **2026-12-15 起语音三件纳管 mode=ha 双机**（registry `voice`/`voice-tts`/`voice-ctl`），unit 双机 disabled，
  随 VIP 漂移；`.venv`（2.0G）与 `models/`（901M）不走同步通道，种子手工 rsync（见 `sync/voice.env` 头注）。
- **OTA 使用情况（2026-12-15 核实）**：真实设备最近一次 OTA 是 **12-08 07:00**（`dc:b4:d9:36:56:dc`），之后只有
  12-12 的两个「Web测试设备」和我们的探针；迁移后没有真实设备请求。**用户确认不再使用 P4/C5，当前只有 Pi（Pi 不走语音端口），
  所以 OTA 已关闭（`http_port: 0`）**，10094 不再占用。回用：改回 `http_port: 10094`，并把设备 NVS `ota_url` 指到
  `http://192.168.5.230:10094/xiaozhi/ota/`。
- 端到端验收（OTA 关闭后 `ws_probe` 的 OTA 流程不可用）：直接用 WebSocket 握手验证 10095（发 `hello` 应收到 `hello`），
  或用带 OTA 的旧版本临时开启 10094 再跑 `ws_probe`。OTA 关闭前实测
  `stt=1.70s / llm=7.43s / first_audio=7.73s`（含 get_weather 一轮工具调用），下行 233 KB 音频。
- ASR 模型冷加载约 60s（2C/4T），首次 WS 连接要留够时间；231 上的旧 unit 已 `disable --now`（模型与配置保留可回退）。

## 8. 回滚

1. 230：`disable --now` 五个 unit；视需要恢复 registry 备份（`/home/kali/runspace/haServer/etc/ha-ports.registry.bak-20261215-*`）。
2. 231：`systemctl enable --now his-dailystack-subscriber his-schedule-view his-airmonitor-view his-feishu-gateway`；
   删掉 HB 的 `30-his-view-local.conf` 并重启（HB 默认地址本来就是 `.231:10069/10071`）。
3. 231 的 crontab 备份见 `/home/kali/t2/testspace/crontab.bak-20261215-*`；数据与配置未被删除。
4. **语音回滚**：230 `disable --now voiceserver voiceserver-piper airmonitor-voice-ctl` →
   恢复 230 `airmonitor-web.env.bak-20261215-1746` 里的 `VOICE_CTL_URL=http://192.168.5.231:23104` 并重启 `airmonitor-web` →
   231 `systemctl enable --now voiceserver voiceserver-piper airmonitor-voice-ctl`（231 的 `.config.yaml` 没改，仍指本机 ollama）→
   需要 LLM 时 `systemctl start ollama`（其 unit 仍 enabled）→ 设备 `ota_url` 改回 `http://192.168.5.231:23101/xiaozhi/ota/`。

## 9. 已知边界

- **~~不跟 VIP 漂移~~（2026-12-15 已翻 mode=ha，见 §10）**：五个 unit + 语音三 unit 已全部进
  `ha-business.registry`，双机 disabled，随 VIP 漂移；本节其余「单机静态部署」表述为历史记录。
- 控制台是**裸 HTTP + 口令**，只适合可信内网；上公网必须前置 TLS 反代。
- 控制台的 MCP 配置卡显示「未知 · 文件不存在」（小智部署副本没有 `data/.mcp_server_settings.json`）；`mcp_catalog` 卡已随 OTA 口一起停用。
- 通知网关只绑 `127.0.0.1`，外部不可达；这是有意的（只有本机 cron 调它）。
- ~~**语音不跟 VIP 漂移**~~（2026-12-15 已翻 mode=ha）：`voiceserver` / piper / voice-ctl 进 registry
  `voice`/`voice-tts`/`voice-ctl`，双机 disabled 随 VIP 漂移。
- 230 是 2C/4T、无 CUDA：ASR 冷加载约 60s，LLM 走 222 GPU（不占本机）；整机内存余量约 3.6G。
- **设备侧**：当前只有 Pi（显示端，连 HB 10060，不走语音端口）；P4/C5 回用时再开 OTA 10094 并改设备 NVS。

## 10. 双机纳管（2026-12-15，用户拍板「全部双机部署」）

HIS 全链（10090-10093）+ 小智语音（10095-10097）+ DailyStack 订阅器（无端口）整族纳管 mode=ha。
纳管层改动归 network_tools_for_home 双机体系，本目录收录纳管配套部署件：

- **registry**（保存链写入，双机同构）：新增 `his-console`（域名 `his.669915.xyz`，wan=on 进 tailnet 控面）、
  `his-schedule-view`、`his-airmonitor-view`、`his-feishu-gateway`（仅 127.0.0.1，无域名）；
  `voice`/`voice-tts`/`voice-ctl` 由 single(230) 翻 ha。保存链 sha `f52fc512…`，
  route50 DNS 18 域名、控面 extra_records 12 条全绿。
- **同步清单**：`sync/*.env` 八份（7 registry 行 + `his-dailystack.env` 订阅器专用）；
  无 sqlite 库，全部 `SYNC_NO_DATA=on`；白名单式 include，`/secrets/` 受管双写不随通道；
  `voice.env` 排除 `.venv`/`models`（种子手工 rsync）。
- **timer 挂靠**：`systemd/dropins/` 三个 drop-in —— 网关 `Wants=` 四个推送 timer（start 传播）、
  console `Wants=` subscriber、subscriber `PartOf=console`；推送件自身 `PartOf=网关`（stop/restart 传播）。
- **配置收口（翻 ha 后客户端一律指 VIP）**：`airmonitor-web.env` `VOICE_CTL_URL=http://192.168.5.100:10097`；
  `.config.yaml` `websocket=ws://192.168.5.100:10095/xiaozhi/v1/`；console 卡片 spec host→VIP。
- **双机 unit 纪律**：8 个 service unit 两台 `is-enabled` 必须 disabled（timers 为 static）；
  验收实测 230 七行 `MASTER·running`、212 七行 `BACKUP·standby`；故障注入 `HA_PEER=invalid` 失败留痕通过。
- **遗留**：① 部署无 `VERSION` 文件（sync 状态 version 空，待补）；② E1/E2 VIP 切换演练待用户批准；
  ③ 212 的 `/home/kali/workspace/homeinfoserver` 兼容 symlink 与 uv cpython-3.10.22 已随种子就位。

## 11. InfoHub（正式生产，HA 纳管；2026-12-18 转正）

> **正式生产**：只用真实只读源（飞书展览/活动速报/游戏全表 + `air_pilot` 10092 + `schedule_pilot` 10091），样例源已下线（旧 DB 备份保留）；**四路通知推送已全量接管**（受控闸门 + 唯一出口）；`mode=ha` 双机随 VIP 启停（230/212）。展示类消费方（HB）是否接入由其 owner 按 `docs/design/IH对接指南-消费方-只读查询-2026-12-19.md` 决定——HB 未接是其自身排期，不是 IH 未上线。
>
> **源 id 改名（2026-12-19）**：`air_pilot` → `air_view`、`schedule_pilot` → `schedule_view`（去掉 pilot 字样）。本文以下历史小节（11.1/11.2）仍保留改名前的旧 id 作为当时记录；生产配置与 DB 已迁移到新 id。
> 来源修订：`homeinfoserver` 提交 `6e8141ed`、`3b8305c9`、`14e54b85`、`d94ec804`、`672a0ceb`、`64974c85`、`f970f901`；`HomeBrief` 提交 `580917d`。
> **当前生产状态**：InfoHub 5 源全 ok（`expo_feishu` 158 条、`culture_feishu` 21 条/15 未过期、`games_feishu` 173 条、`air_pilot` 1 条真实读数、`schedule_pilot` 0 条）；his-console 15 资源 / 0 问题；HB 未接 IH（接入由其 owner 决定，见对接指南）；语音生产 WS「查一下卧室空气」返回真实读数、固定 REST 入口展览/活动/游戏/空气均真实；1.7B 省略式问句/负样本误触发限制未解决（见 `info-hub/EVAL-voice-1.7b-2026-12-17.md`，未重新做完整 WS 评测）。

| 项 | 值 |
|---|---|
| 服务 | `his-info-hub.service`（230 active；`127.0.0.1:10098`；只本机访问） |
| 代码/配置/DB | `/home/kali/runspace/homeinfoserver/info-hub`、`instances/info-hub/config.json`、`instances/info-hub/run/info.db` |
| 凭据 | `/etc/his-info-hub.env`（600 root：`HIS_INFO_HB_TOKEN`/`HIS_INFO_VOICE_TOKEN`/`HIS_INFO_CONSOLE_TOKEN`，随机生成；另含 `HIS_AM_TOKEN`/`HIS_VIEW_TOKEN` 与 18:5x 追加的 `FEISHU_APP_ID`/`FEISHU_APP_SECRET`，只从受管文件注入不外显） |
| 端口台账 | `/home/kali/runspace/haServer/etc/ha-ports.registry` 增 `10098|tcp|his-info-hub|127.0.0.1|home-a`（备份 `.bak-20261217-preInfoHub`） |
| HB 通用列表 | `homebrief-panel` 代码更新至 `20261217-580917d`（备份 `/home/kali/hb-backup-20261217-preInfoFeed.tgz`）；drop-in `/etc/systemd/system/homebrief-panel.service.d/40-info-hub.conf`（600 root）配 `HB_INFO_HUB_URL=http://127.0.0.1:10098` + `HB_INFO_HUB_TOKEN`；`/health.upstreams.info_hub` 可观测 |
| HB 页面 | `https://hb.669915.xyz/pilot/feed`（实际 `https://hb.669915.xyz/pilot/feed`，200；数据接口 `/panel/feed`） |
| console | 代码更新 `his-console/kinds/{info_hub.py,registry.py}` + `info_hub_items` + 设置改密菜单；实例 `config.json` 增 `info-hub`、`info-hub-items` resource 与 `HIS_INFO_CONSOLE_TOKEN`（`/etc/his-console.env` 备份 `*.bak-20261217-preInfoHub`）；当前 15 资源 0 配置问题、两张 InfoHub 卡 `ok`；改密 override 写 `instances/his-console/console_password.json`（600）+ `state/console-audit.log` |
| voice | 230 语音部署副本增 `plugins_func/functions/query_info.py`；`.config.yaml`（备份 `.bak-20261217-preInfoHub`）functions=`[get_weather, query_info]` + `plugins.query_info`（base_url `http://127.0.0.1:10098`、env `HIS_INFO_VOICE_TOKEN`）；drop-in `voiceserver.service.d/40-info-hub-token.conf`（600 root）；生产 WS 直连实测 `最近有什么展览` → ASR→`query_info`→两条展览 |
| 审计 | `/home/kali/runspace/homeinfoserver/audit/deploy-audit.log`（持续追加：时间/来源/动作/结果）；console 改密另记 `instances/his-console/state/console-audit.log` |

### 11.1 追加真实只读源（2026-12-17 17:0x，同一生产测试实例）

- **变更**：`info-hub` 代码 `14e54b85`（新增 `his_air_view`/`his_schedule_view` + 语音日期格式化）；生产配置备份 `instances/info-hub/config.json.bak-20261217-preRealSources` 后加入 `air`/`schedule` kinds、`air_pilot`（`http://127.0.0.1:10092/api/view`、`token_env HIS_AM_TOKEN`）与 `schedule_pilot`（`http://127.0.0.1:10091/api/schedule?scope=pending`、`token_env HIS_VIEW_TOKEN`，均 `enabled:true`、`projection:true`）、presets `home_air`/`pending_schedule` 及消费方字段白名单；`/etc/his-info-hub.env` 备份 `.bak-20261217-preRealSources` 后追加 `HIS_AM_TOKEN`/`HIS_VIEW_TOKEN`（从 `/etc/his-am-view.env`、`/etc/his-view.env` 受管文件复制，未外显）；代码/配置备份 `/home/kali/info-hub-backup-20261217-preRealSources.tgz`。
- **验证**：`--check-config` 通过；`his-info-hub` active；sources `air_pilot=ok(1)`（卧室 CO2 543 / PM2.5 8 / 温度 21.7℃ / 优 / 可开窗通风，值随测量变化）、`schedule_pilot=ok(0)`（当前生产 pending 为空，口径由 schedule-view 负责）；`/api/info/preset/home_air`、HB `/panel/feed?kind=空气`、`/api/info/voice/answer?kind=空气` 返回真实读数；`schedule` 只读投影语义（`latest_seq` 入 cursor、移出视图记 `view_exit`）离线用例覆盖。
- **语音补充**：`query_info.py` 更新描述含「空气/待办」并丢弃与 category 相同的 keyword（commit `d94ec804`），部署到 230 voiceserver 后重启；**生产 WS 直连实测**「查一下卧室空气」→ ASR→`query_info`→「卧室空气，CO2 543，PM2.5 8，温度 21.7℃，等级 优，可开窗通风」。注意 1.7B 对「空气怎么样」这类省略式问句仍可能不调工具（既有模型路由弱点，本次未改提示词）；显式「查一下…」可用。
- **仅回退真实源**：恢复 `config.json.bak-20261217-preRealSources` 与 `/etc/his-info-hub.env.bak-20261217-preRealSources`（sudo cp + chmod 600），`sudo systemctl restart his-info-hub`；语音插件可保留或按下述全量回退删除。全量回退仍按下面第 1–5 步。
- **追加（18:2x）his-console「设置 → 修改管理口令」**：`console_server.py` + `static/{index.html,app.js,style.css}`（备份 `*.bak-20261217-prePasswordUI`）；新增登录态 `POST /api/password`（8–128 位，写 `instances/his-console/console_password.json` 600 覆盖 env 初始 hash，审计 `instances/his-console/state/console-audit.log`）；`his-console` active、`--check-config` 15 资源/0 问题、当前口令登录 200、错当前口令返回 400。回退：恢复上述 4 个备份并重启 his-console；若页面改过口令，删除 `console_password.json` 即回退到 `/etc/his-console.env` 的 hash。
- **追加（17:1x）his-console 条目只读卡**：`info_hub_items` kind + 生产实例 resource `info-hub-items`（备份 `adapters.py/.bak-20261217-preItemsCard`、`kinds/info_hub.py.bak-...`、`config.json.bak-...`）；`his-console` 资源 14→15、0 配置问题、active；`info-hub` 卡来源 4/正常 4，`info-hub-items` 卡条目 5/总数 5（2 展览+2 文章+1 空气）；未写/未推送。

### 11.2 切换全部真实只读源（2026-12-17 18:5x，用户授权直接上线）

- **变更**：`homeinfoserver` 代码 `f970f901`（新增 `feishu_bitable`/`feishu_docx_culture`/`feishu_docx_games` connector、映射支持 ms/枚举/空值/链接字段、服务后台按 `poll_every_s` 周期刷新）；生产配置备份 `instances/info-hub/config.json.bak-20261217-preFeishuSources` 后改为**仅 5 个真实源**（`expo_feishu` 展览多维表全量、`culture_feishu` 活动速报 docx、`games_feishu` 游戏全表 docx、`air_pilot`、`schedule_pilot`；样例源与 `article` kind/preset 移除；新增 `show`/`game` kind、`city` 字段与 `recent_shows`/`recent_games` preset 及消费方白名单）；`/etc/his-info-hub.env` 追加 `FEISHU_APP_ID`/`FEISHU_APP_SECRET`（从 `secrets/feishu.env` 受管复制，备份 `.bak-20261217-preFeishuSources`）；代码备份 `info_hub.py.bak-20261217-preFeishuSources`、`server.py.bak-20261217-preFeishuSources`、`run/info.db.bak-20261217-preFeishuSources`，打包备份 `/home/kali/info-hub-backup-20261217-preFeishuSources.tgz`；停服务后重建空 `run/info.db` 再启动（`--sync-on-start` 全量同步真实源）。
- **验证**：`--check-config` 通过；`his-info-hub` active；首轮同步 `expo_feishu` 158 条 / `culture_feishu` 21 条（15 未过期）/ `games_feishu` 173 条 / `air_pilot` 1 条 / `schedule_pilot` 0 条，5 源均 `ok`；管理员 `/api/info/sources` 计数一致；HB `http://127.0.0.1:10060/panel/feed?kind=展览` 返回 `ok 20/131`、`?kind=游戏` `ok 20/173`；预设 `upcoming_exhibitions`/`recent_shows`/`recent_games`/`home_air`/`pending_schedule` 与语音固定入口 `展览/活动/游戏/空气/日程` 返回真实数据；`his-info-hub`/`his-console`/`homebrief-panel`/`voiceserver` 均 active；18:53 journal 实测后台调度 `scheduled sync: 2 source(s), ok=2`（air/schedule 120s 到期），飞书三源 3600s 周期。
- **仅回退飞书真实源（回到 17:0x 样例+air/schedule 状态）**：
  ```bash
  ssh linux230 'sudo systemctl stop his-info-hub && cd /home/kali/runspace/homeinfoserver \
    && cp info-hub/info_hub.py.bak-20261217-preFeishuSources info-hub/info_hub.py \
    && cp info-hub/server.py.bak-20261217-preFeishuSources info-hub/server.py \
    && cp instances/info-hub/config.json.bak-20261217-preFeishuSources instances/info-hub/config.json \
    && cp instances/info-hub/run/info.db.bak-20261217-preFeishuSources instances/info-hub/run/info.db \
    && sudo cp /etc/his-info-hub.env.bak-20261217-preFeishuSources /etc/his-info-hub.env \
    && sudo chmod 600 /etc/his-info-hub.env && sudo systemctl start his-info-hub'
  ```
- **本轮未做**：真实通知推送接管、mode=ha 纳管/212 同步、1.7B 提示词/完整 WS 评测重跑、摩天轮源接 InfoHub。

### 11.3 fact 事件接入上线（2026-12-18 18:3x，用户拍板部署；G0 已关，G1–G4 待走）

- **契约**：`docs/design/InfoHub-fact接入-HIS签认单-2026-12-18.md`（HIS `ccb7cf23`，network 回签 + 9 类映射表随其回签单；发送端 `netwatch-fact.sh` 通道默认关闭零出站）。
- **变更**：① 代码 1.0.0→1.1.0（`fact.py` 新增 + `server.py` `POST /api/info/fact`、`GET /api/info/facts`、保留期清理 + 配置白名单 `fact` 节），代码备份 `info-hub/{server,info_hub}.py.bak-20261218-1833-preFact`、打包 `/home/kali/info-hub-backup-20261218-1833-preFact.tgz`；② `/etc/his-info-hub.env` 追加 `HIS_INFO_FACT_NETWATCH`（600，备份 `.bak-20261218-1833-preFact`；**212 同名 env 双写归 HA 运维**，业务侧不 scp 备机）；③ 生产配置 `instances/info-hub/config.json` 新增 `fact` 节（enabled=true、netwatch 18 type、限流 60/min、保留 90 天、审计 `run/fact-audit.log`，备份 `.bak-20261218-1833-preFact`，`--check-config` 过）；④ 域名入口 `ih.669915.xyz`（**InfoHub 统一对外域名**，用户拍板）：registry 保存链 `his-info-hub` 行加 `domain=ih.669915.xyz`、`tls=on`、`upstream=127.0.0.1`（保存链 7 步全绿 ×2）；**ha-toolkit 生成器扩展**（network 仓 `610334e`，ha 行允许显式 loopback upstream，414 passed）已 `ha-deploy.sh` 部署两机并重启 `ha-view`。
- **验证**：`/health`=1.1.0、横幅 `delivery=on, fact=on`、5 源全 ok；环回 smoke 六例（accepted/duplicate/conflict/401/403/400）+ `GET /api/info/facts` 全过；LAN 经 `https://ih.669915.xyz` POST → accepted、重发 → duplicate、泛证书校验通过（`ssl_verify=0`）；**备机拒收实测**：`--resolve` 打 212 → 502（备机 InfoHub 被 fencing 停着，发送方按临时失败退避补发，符合签认单 §1.5）；两机 vhost 同构（`proxy_pass http://127.0.0.1:10098`）；`fact-audit.log` 全量记录。审计 `deploy-audit.log` 追加 `info-hub.fact-deploy`。
- **回退（仅关 fact，不动查询/投递）**：230 配置 `fact.enabled` 改 false → `sudo systemctl restart his-info-hub`；彻底回滚代码用 `.bak-20261218-1833-preFact` 三件套 + env 备份还原后重启。域名撤销 = registry 保存链去掉 domain/tls/upstream 三字段。
- **本轮未做（门槛未到）**：~~G1 隔离联调~~（**2026-12-18 20:4x 已双侧完成**：network 隔离实例六类注入 + HIS 生产端六类注入，含幽灵对账 replay→accepted；见 `PROJECT_STATUS.md`）；~~G2 影子~~（用户拍板提前真发，G2 提前终止）；**route50 真发已激活**（通道 on、watchdog `*/3` flush）。**剩余**：G3 HA 切换演练（含 InfoHub 自身 E1/E2）+ 212 env 双写（均归 HA），放行批准人=用户；console fact 历史卡已上线。

### 11.4 IH `1.1.0→1.2.0`：变更门铃 + 上游订阅 + air linkage 透传 + 天气 / 摩天轮只读投影（2026-12-19 22:04 **已部署**）

- **起因**：HB 评估改接 IH 时列出三条退化（待办即时性：IH 无推送通道；开窗角标：air 只投影 `advice`；新鲜度：IH 120s 才拉一次视图），外加两条 12-17 方案遗留（视图顶层的天气预报 IH 没投影；摩天轮只接管了通知、演出数据源没进 IH）。IH 侧一次补齐，起因与验证见 `PROJECT_STATUS.md`「最近完成」2026-12-19。
- **变更**：
  - ① 代码：`info-hub/{server,info_hub}.py`——新增 `GET /api/info/events`（SSE 门铃）、`/api/info/query` 返回 `latest_seq`、`source.wake` 上游订阅线程、air `attributes.linkage` 透传、新 connector `his_weather_view`；`motianlun/{notifier,molianlun_rss}.py`——真跑时落 `instances/feishu-gateway/run/shows-snapshot.json`（抓取不完整不落）+ `--snapshot-only`（只落快照、不推、不写价目表）。
  - ② 生产配置 `instances/info-hub/config.json`——**用脚本改，不手改**（`deploy/vip100/scripts/ih-migrate-config-1.2.0.py <生产 config> <仓库 info-hub/config.real-sources.example.json> <输出>`，幂等、只增不减；输出先 `--check-config`，通过再替换生产配置）：新增 kind `weather`、源 `weather_view`（空气视图 `/api/weather`，令牌沿用 `HIS_AM_TOKEN`）与 `shows_motianlun`（读上面的快照文件，无需令牌）、预设 `home_weather` / `discount_shows`，`recent_shows` 显式只含 `culture_feishu`（输出不变）；`schedule_view` 加 `"wake": {"url": "http://127.0.0.1:10091/api/schedule/events"}`（令牌沿用 `HIS_VIEW_TOKEN`）并把 `poll_every_s` 120→60（兜底）；`air_view` `poll_every_s` 120→15；消费方 `hb` / `voice` 的 kinds / sources / fields 白名单与 `admin_sync.allowed_sources` 同步放宽。**不需要新凭据**。
  - ③ 无新端口、无新 unit、无 schema 变更（`events` 表沿用）。门铃事件保留期 `server.events_retention_days` 取缺省 30 天（生产配置不写也是 30，不必加）；门铃连接级过滤 `?source=…&kind=…` 是纯服务端能力，不改配置。212 备机：`info-hub/` 与 IH 配置走 IH 的 filesync 清单，`motianlun/` 与快照文件走网关的清单（`instances/feishu-gateway/` 整目录），**清单不用改**。
- **步骤**（230；先备份后动手）：`info-hub/{server,info_hub}.py`、`motianlun/{notifier,molianlun_rss}.py`、`instances/info-hub/config.json`、`run/info.db`（`sqlite3 .backup` 取一致快照）各备份为 `.bak-20261219-<HHMM>-preDoorbell` → `git archive HEAD info-hub motianlun | tar -x` 同步新代码 → 跑 transform 改配置 → `python3 info-hub/server.py --config instances/info-hub/config.json --check-config` → 落首份快照 `python3 motianlun/notifier.py --snapshot-only --notice-config …/instances/feishu-gateway/config.json` → 重启 `his-info-hub`（HA 纳管件，按 §10 口径）→ 验证 → `audit/deploy-audit.log` 追加 `info-hub.doorbell-deploy`（时间/来源/动作/结果）。
- **验证**：`/health` `version=1.2.0`；`/api/info/sources` 7 源全 ok；`preset/home_weather` 出「今天 … ；明天 …」；`/api/info/query?kind=空气` 条目带 `attributes.linkage`；`preset/discount_shows` 有数据、`recent_shows` 只含 `culture_feishu`；`curl -N … "http://127.0.0.1:10098/api/info/events?since=0"` 先出 `ready`、之后每 30s 一行 `: ping`（空气源 15s 一变，不带过滤时会夹着 `change`；加 `&source=schedule_view` 后只剩 `ping`）；在 DS 改一条待办，journal 约 1s 内多一行 `scheduled sync: 1 source(s)`（`wake` 生效，而不是等 60s）；经 `https://ih.669915.xyz` 订阅同样出 `ready` / `ping`（反代不缓冲，响应头带 `X-Accel-Buffering: no`）。**以上检查已收成只读脚本 `deploy/vip100/scripts/ih-verify.py`**（含 HomeBrief 要求单点名的七个预设）。脚本只在仓库里、不在生产机的 runspace（那里只有发布出来的服务目录），先拷到临时目录再跑：`scp deploy/vip100/scripts/ih-verify.py <vip>:/tmp/ih-verify/`，然后 `sudo bash -c 'set -a; . /etc/his-info-hub.env; set +a; python3 /tmp/ih-verify/ih-verify.py'`（必须 `set -a`，否则令牌不导出、全 401），全部 `PASS`、退出码 0 即通过；约 3 分钟（要跨过两个 30s 心跳），跑完删掉临时目录。端点 / 端口 / 域名走环境变量（`IH_BASE` / `IH_PUBLIC_HOST` / `IH_WAKE_DPORT` / `IH_UNIT`），HA 漂移演练后可原样复跑。
- **回退**：还原四件 `.bak-…-preDoorbell` → `--check-config` → 重启。只想去掉上游订阅：删配置里的 `wake` 节并重启（门铃接口照常，旧消费方不受影响）。快照文件留着无害（旧代码不读它）。
- **实施记录（2026-12-19）**：提交 `aa6077f9`；备份后缀 `.bak-20261219-2203-preDoorbell`（`info-hub/{server,info_hub}.py`、`motianlun/{notifier,molianlun_rss}.py`、`instances/info-hub/config.json`、`run/info.db` 一致快照）；`git archive HEAD info-hub motianlun` 发布（四个代码文件 sha256 与提交一致，生产 Python 3.12.3 `py_compile` 通过）→ 配置用幂等脚本迁移（结构化 diff 只有上述增量，消费方 / 预设 / 闸门 / fact 只增不减）→ `--check-config` 通过 → 首份快照 78 场（其中 2 场让位速报；价目表未动）→ **22:04:41 重启**。**验证**：`/health` 1.2.0 / production；7 源全 ok；`home_weather`「今天 阴 11~19℃ 降水概率 60%；明天 多云 8~15℃ 降水概率 0%」，`today` / `tomorrow` 整块透传；`home_air` 的 `linkage` 含 `ventilation` / `reasons` / `outdoor_weather` / `temp_suitable` / `comfort_space`；`discount_shows` 20/78、`recent_shows` 13 条全为 `culture_feishu`；语音 `kind=天气` 可答；门铃本机与 `https://ih.669915.xyz` 都 `ready` 即到、30s `ping` 即到（nginx 不缓冲；`X-Accel-Buffering` 是给 nginx 看的内部控制头，客户端侧看不到属正常）；`source=nope` / `kind=nope` / `since=abc` → 400，无令牌 401；IH → 10091 的 wake 连接 ESTABLISHED；调度稳定在空气 15s / 待办 60s；进程 0.3% CPU、31 MB、3 线程；重启以来 journal 无错误；HIS 全族 unit active。**审计** `audit/deploy-audit.log` `info-hub.doorbell-deploy`；`VERSION`=`aa6077f9`。**212 备机**：filesync 已把 `info-hub/`、`motianlun/`、IH 配置与快照文件同步过去（只读核对：212 上 `HUB_VERSION=1.2.0`、7 源 + wake、快照在位），清单未改。**配置迁移脚本已入库**：`deploy/vip100/scripts/ih-migrate-config-1.2.0.py`（部署当时用的是它的 `.tmp` 原稿）；入库版把 `wake` 地址改成从生产配置里 `schedule_view.url` 推导、脚本不再写死地址，对现网配置重跑的输出与现网**逐字节一致**（2026-12-19 23:28 实测）。

### 11.5 摩天轮快照 `updated_at` 只对真变化更新（2026-12-20 11:02 **已部署**；提交 `fd35d59b`）

- **起因**：`1.2.0` 上线后的第一次真跑（2026-12-20 08:10 timer）推送正常（走闸门 `ok / channel=gate`）、快照 80 场，但 IH 一次落了 **77 条 updated**——快照把每个条目的 `updated_at` 都写成本次生成时间，等于「全部演出今天更新」：变更门铃一次响几十下（HomeBrief 当天上午刚接入），IH 预设 `discount_shows`「按更新时间排序」也失去意义。
- **变更**：只动 `motianlun/notifier.py`——落盘前读上一份快照（`load_previous_snapshot`，同 scope 才算数、损坏当没有），逐场比对（除 `updated_at` 外逐字段相同 = 没变），没变的沿用旧 `updated_at`；输出多一个 `snapshot.changed`。让位裁决变了（`yield_to_feishu` / `feishu_price`）同样算变化。IH 代码不变、不重启任何服务。
- **步骤**（230）：备份 `motianlun/notifier.py` 与快照文件 → `git archive HEAD info-hub motianlun` → `python3 -m py_compile` → `notifier.py --snapshot-only`（不推、不写价目表）→ 验证 → `audit/deploy-audit.log` `motianlun.updated-at-fix-deploy`。
- **验证**：`--snapshot-only` rc=0，快照 82 场、`changed=8`，其余 74 场沿用 08:10 的时间；IH 在 11:04:56 的轮询只落 **8 条**事件（1 created + 7 updated），不再是 80 条。
- **回退**：还原 `motianlun/notifier.py.bak-20261220-1102-preUpdatedAt`（快照文件还原与否无妨）。
- **同日修订 `ih-verify.py`**：原先判源状态看的是不存在的 `error` 键，源变成 `stale` 也会 PASS；改为按 `freshness == ok` 判，journal 里的同步失败若该源现已恢复只记为「已恢复」、不再算未恢复错误。改完当场抓到一次 `expo_feishu` 的飞书内部错误（`code=1254002`，一过性）：用 `POST /api/info/admin/sync` 手动同步一次即恢复，复跑 40 项全过（审计 `info-hub.manual-sync-expo-recover`）。

### 11.6 IH `1.2.0→1.3.0`：预设枚举 `GET /api/info/presets`（2026-12-20 13:07 **已部署**；提交 `d176e72a`）

- **起因**：HIS 建议——HB kiosk「信息流区」预设名是网页手填，加自描述枚举口免手填（HB 侧 `/panel/ih-presets` 代取 + 设置页 datalist 候选，同日上线 `20261220-a4e1335`）。
- **变更**：只动 `info-hub/server.py`（新路由 `_presets()`）与 `info_hub.py`（`HUB_VERSION` 1.3.0）。按消费方 kind 白名单过滤（不在的「不出现」），管理消费方看全部；只回名字与查询参数，无条目内容、无新端口/无配置变更/无新凭据。
- **步骤（230）**：备份 `info-hub/{server,info_hub}.py.bak-20261220-0950-prePresets` → `git archive HEAD info-hub | tar -x` → `py_compile` + `--check-config` → 重启 `his-info-hub` → 验证 → 审计 `info-hub.presets-endpoint-deploy`。
- **验证**：`/health` `version=1.3.0`；`/api/info/presets`（hb 令牌）200、7 预设含 `kind_display_name`（discount_shows（活动）/ home_air（空气）/ home_weather（天气）/ pending_schedule（待办）/ recent_games（游戏）/ recent_shows（活动）/ upcoming_exhibitions（展览））；重启后 HB 门铃自动重连（journal `GET /api/info/events?since=3412`）。
- **回退**：还原两份 `.bak-20261220-0950-prePresets` → 重启（HB 设置页回到手填输入框，`/panel/ih-presets` 返回空表不报错）。212 随 IH filesync 清单同步（本轮已显式发布，unit disabled 未重启）。

### 11.7 IH `1.3.0→1.4.0` 管理接口 + HISC 信息流七页（重构阶段 1 / R1.1–R1.6；2026-12-20 22:0x **已部署**；提交 `e3ac48ab`）

代码已入库（本提交），**上线按下面步骤执行**（D-A 端口取号 → 备份 → 发布 → 验证 → 审计）：

> **执行记录（2026-12-20 22:0x，230 + 212）**：D-A 取定 **10099**（10098 顺位，两机台账无冲突，备份 `ha-ports.registry.bak-20261220-preStage1`）；双机 `/etc/his-info-hub.env`、`/etc/his-console.env` 追加同值 `HIS_INFO_ADMIN_TOKEN`（备份 `.bak-20261220-preStage1`，双机哈希比对一致，值不外显）；两实例配置改好（备份 `.bak-20261220-preStage1`）+ `--check-config` 过（IH ok / HISC 27 资源 7 分组 0 问题）；两机代码发布 `e3ac48ab`（备份 `/home/kali/info-hub-hisc-backup-20261220-preStage1.tgz`；212 unit disabled 未重启）；重启 `his-info-hub` + `his-console` → health `1.4.0`；管理接口 401/401/200、绑定 `127.0.0.1:10099`、**开发机与 212 → 230:10099 实测均拒绝连接**；summary 真实数据（7 源 / 429 条 / 3 消费方 / 0 问题）；HB 四预设照常、门铃自动重连（`since=4401`）；`ih-verify.py` **41 项 ALL PASS**；审计 `info-hub.stage1-admin-deploy`。登录级七页巡检（浏览器进 HISC 点七页）留作使用方首查。

| # | 步骤（双机） | 说明 |
|---|---|---|
| 1 | **D-A 端口取号** | 在双机 `ha-ports.registry` 取一个未用端口号给 IH 管理接口（只绑 `127.0.0.1`），登记 `127.0.0.1|tcp|his-info-hub-admin|home-a`；**编号不进代码**，写进实例配置 |
| 2 | 凭据 | `/etc/his-info-hub.env` 与 `/etc/his-console.env` **双机**各追加 `HIS_INFO_ADMIN_TOKEN=<随机长串>`（600，改前备份 `.bak-20261220-preStage1`；两台同值） |
| 3 | IH 实例配置 | `instances/info-hub/config.json`（备份 `.bak-20261220-preStage1`）`server` 节增 `admin_port`（第 1 步取的号）与 `admin_audit_log: "run/admin-audit.log"`；`--check-config` 过 |
| 4 | HISC 实例配置 | `instances/his-console/config.json`（备份同上）`console` 节增 `ih_admin_base: "http://127.0.0.1:<admin端口>"`、`secret_envs` 增 `HIS_INFO_ADMIN_TOKEN`；**分组改名**：旧「接入」组拆为「插件与端口」+「凭据」（资源重归组，27 张卡一张不少）、旧「推送」组名改「通知出口」（对照仓内 `config.example.json`；四张 IH 卡暂留，R2.5 才删） |
| 5 | 发布代码 | `git archive HEAD info-hub his-console \| tar -x` → `py_compile` → 双机重启 `his-info-hub`、`his-console`（212 unit disabled，filesync 同步代码，不重启） |
| 6 | 验证 | `/health` `version=1.4.0`；管理接口本机 `200` / 无令牌 `401`；**从 212/230 以外地址连 `<admin端口>` 不通**；HISC 登录后七页有数据；`ih-verify.py` 全过；HB 三预设照常 |
| 7 | 审计 | `audit/deploy-audit.log` 记 `info-hub.stage1-admin-deploy`（含端口号与备份文件名） |

**回退**（任一侧独立）：IH 还原两份 `.bak-20261220-preStage1`（配置去掉 `admin_port` 即关闭管理监听，主服务不受影响）→ 重启；HISC 还原配置与 `static/` 旧版 → 重启。管理监听是纯新增，回退不影响查询/投递/fact。

### 11.8 IH `1.6.0→1.6.1`：信息源显示名称/别名可编辑（2026-12-21）

- **变更**：IH `info_hub.py` 配置白名单增 `sources.<id>.display_name`（≤40 字符单行，可选）；`admin.py`
  增 `PATCH /api/admin/sources/{id}`（写回 `instances/info-hub/config.json` 原子替换 + 白名单校验，
  立即更新内存；审计 `source.display_name.update` 记 from/to，失败也记）；`summary` / `config` / `items` /
  `timeline` / `consumers`（新增 `source_tokens`）带显示名称；`/api/info/sources` 带 `display_name`。
  HISC 接入页增「改名称」，取用/数据/流水/总览与旧 InfoHub 健康卡优先显示别名；新增转调
  `PATCH /api/ih/sources/<sid>`（审计 `ih.source.rename`）。
- **配置迁移**：`deploy/vip100/scripts/ih-migrate-config-1.6.1.py <生产 config> <输出>`（幂等，只补缺
  不覆盖已有别名；给七路源补默认中文名：飞书展览 / 飞书活动 / 摩天轮演出 / 飞书游戏 / 空气监测 /
  天气预报 / 日程待办）；先 `--check-config` 再替换。
- **步骤（230；212 由 filesync 同步代码与配置，不启动）**：备份 `info-hub/`、`his-console/`、
  `instances/info-hub/config.json` → `git archive HEAD info-hub his-console deploy/vip100/scripts | tar -x`
  → `py_compile` → 迁移配置并 `--check-config` → `restart his-info-hub` + `restart his-console` →
  验证 `/health` `1.6.1`、summary 七源带 display_name、管理接口 PATCH 生效并落盘 → 审计
  `info-hub.source-display-name-deploy`。
- **回退**：还原备份的 `info-hub/`、`his-console/` 与 `instances/info-hub/config.json` → 重启两服务；
  已改的 display_name 只是展示元数据，回退后回退到内部 ID，不影响数据/令牌/消费方。
- **执行记录（2026-12-21 14:2x，230 + 212）**：提交 `e37df04c`（IH `1.6.1`）；备份两机
  `ih-hisc-backup-20261221-preSourceAlias.tgz` + `instances/info-hub/config.json.bak-20261221-preSourceAlias`；
  两机发布 `info-hub/` + `his-console/` 并 `py_compile`；用 `ih-migrate-config-1.6.1.py` 迁移两机配置
  （七源补默认中文名，`--check-config` 过）；230 重启 `his-info-hub` + `his-console`（均 active，
  `his-dailystack-subscriber` 级联自愈 active），health `1.6.1`。**验证**：管理 summary 七源均带
  display_name（飞书展览/飞书活动/摩天轮演出/飞书游戏/空气监测/天气预报/日程待办）；管理接口
  `PATCH /api/admin/sources/expo_feishu` 改名→summary/config 即时变化→改回（落盘、审计
  `source.display_name.update` from/to 四条齐全）；HISC 侧经 `PATCH /api/ih/sources/expo_feishu`
  同链路成功（审计 `ih.source.rename`，HISC 静态页已含「改名称」与 `source_tokens`）；212 代码与
  配置同构（unit disabled 未启动）；`ih-verify.py` **ALL PASS**。回滚见上。



### 11.9 HISC 取用页令牌管理界面重做（2026-12-21）

- **变更**：`his-console/static/ih-users.js` 重写 + `style.css` 新增 `.tk-*` 样式；对齐 DailyStack
  令牌管理页：已签发令牌（消费方/信息源统一扁平列表、筛选、行内展开编辑、吊销）+ 生成新令牌
  （用途/备注、令牌给谁、主体、权限，明文一次 + 复制）+ 消费方与权限卡片总览。IH `admin.py`
  `/api/admin/consumers` 给消费方令牌补 `subject_type/subject_id/subject_display`（信息源令牌原有），
  前端统一按显示名称展示。
- **验证**：HISC 143 passed（不变）；headless Chrome 实测生产页：3 枚令牌列表/筛选、行内编辑保存
  无变化提示、信息源主体下拉七源中文名且权限锁只读、生成结果框默认隐藏、复制按钮在位；无新端口/
  无配置/无凭据变更。
- **执行记录（2026-12-21 15:4x，230 + 212）**：提交 `a179fdfb`；两机备份
  `ih-hisc-backup-20261221-preTokenUI.tgz`；两机发布 `info-hub/` + `his-console/`；230 重启
  `his-info-hub`（health `1.6.1`，`his-console` 静态页按请求读取未重启）；`/api/ih/consumers` 实测
  带 `subject_display` 与 `source_tokens`。回退：还原备份 tgz 对应文件 → 重启 `his-info-hub`。

### 11.10 流水「发出」补类别（IH `1.6.1→1.6.2`，2026-12-22）

- **变更**：`info-hub/admin.py` 流水 `channel=out` 行补 `notice_type`（按 id 前缀推断类别）；`info_hub.py` 版本 `1.6.2`；`his-console/static/ih-flow.js` 发出栏按类别分组并显示「发给 HomeBrief · 类别 共 N 张」、明细带类别。无配置 / 凭据 / 端口变更。
- **步骤**：两机备份 `info-hub/`、`his-console/` → 发布两机代码 → 230 重启 `his-info-hub`（`his-console` 静态页按请求读取不重启）→ 验证 `/health` `1.6.2`、管理 timeline 带 `notice_type`、HISC `/api/ih/timeline?channel=out` 带类别 → 审计。
- **回退**：还原备份的两机 `admin.py` / `info_hub.py` / `ih-flow.js` → 重启 `his-info-hub`。
- **执行记录（2026-12-22 12:55，230 + 212）**：提交 `c77631d8`（IH `1.6.2`）；两机备份 `ih-hisc-backup-20261222-125510-preFlowType.tgz`（212 为 `-125518-`）；两机发布 `info-hub/` + `his-console/` 并 `py_compile`；230 重启 `his-info-hub`（active，health `1.6.2`）；实测管理 timeline `channel=out` 首行 `expo-… → notice_type=展览`、HISC 静态页 `/static/ih-flow.js` 含类别逻辑；212 代码同构（unit disabled 未启动）；两机 VERSION `c77631d8`；审计 `info-hub.flow-notice-type-deploy`。

### 11.11 投递去重指纹带投递日（IH `1.6.2→1.6.3`，2026-12-23）

- **起因**：HISC 流水显示 08:00 活动速报 5 张「已去重（already_sent）」，但 HB 一张活动都没有。查生产账本：这 5 张内容指纹在 **12-18 08:36** 已 `sent`（channel=http），之后每天同内容同指纹永久命中账本跳过；HB 卡按 `ttl_s`（预售 1 天 / 两周内 3 天）到期消失，于是 12-23 屏端一张不剩。根因是相对 TTL 卡的指纹跨天不变、账本又没有投递日维度。
- **变更**：`info-hub/delivery.py` `compute_fingerprint(notice, day=None)` 末尾追加投递日；`publish_once` 取 `now_iso[:10]`（服务器 CST 日期）。同一内容**同一天内重跑仍去重**，**跨天允许重发续期**（HB 同 id 覆盖，不重复占卡位）。`info_hub.py` 版本 `1.6.3`；用例 `test_delivery_day_participates` + `test_publish_once_same_content_next_day_sends_again`。无配置 / 凭据 / 端口变更。
- **步骤**：两机备份 `info-hub/` → 发布两机 `info-hub/` → `py_compile` → 230 重启 `his-info-hub` → 验证 `/health` `1.6.3` → 手动触发 `his-culture-push.service` 观察 5 张 sent/http、HB `notices.json` 出现 5 张活动卡 → 再触发一次确认同日仍 `already_sent`。
- **回退**：还原两机备份包 `info-hub/` → 重启 `his-info-hub`（旧账本行保留，不影响回退后在旧指纹下的去重）。
- **执行记录（2026-12-23 14:0x，230 + 212）**：提交 `9cc23363`（IH `1.6.3`）；备份 `ih-backup-20261223-preDedupDay.tgz`（两机）；发布 `info-hub/` + `py_compile`；230 重启后 health `1.6.3`；手动触发活动速报 5 张全部 `sent / channel=http`，HB `notices.json` 即时出现 `culture-*` 5 张且存活；同日再触发 5 张 `already_sent`（幂等保留）；212 代码同构（unit disabled 未启动）；审计 `info-hub.delivery-day-dedup-deploy`。

### 11.12 推送优先级：今天开票 / 今天活动 / 今日折扣加大（2026-12-23）

- **变更**：`feishu/culture_push.py` 新增 `opens_today()`——`开票状态` 含「今天/今日/今晚/今早/当日 + 开票」的活动卡升 `level=red`、标题前缀 `🎟 今日开票 · `，并在板块上限截断前排到最前（`today/周末` 板块仍为 red；其余预售 yellow、两周内 info）。`motianlun/notifier.py` 新增 `detect_discount_drops()` / `build_drop_notices()`：对比上一份快照，同场折扣数字变小或最低价变低 → 额外推 red 单场卡 `motianlun:drop:<showId>`（最多 3 张，标题 `🔥 折扣加大 / 降价了 · <活动名>`，聚合卡仍 yellow）。两处白名单放行 `motianlun:drop:*`（网关 `delivery_gate.notice_ids` + IH `delivery.allowed_notice_ids`，两机实例配置 + 示例配置）。用例：`feishu/tests/test_culture_priority.py`、`motianlun/tests/test_discount_drops.py`。
- **步骤**：两机备份 `feishu/`、`motianlun/`、两份配置（`.bak-20261223-preDropPriority`）→ 先更新两机白名单（`--check-config` 过）→ 发布两机 `feishu/` + `motianlun/` → `py_compile` → 230 重启 `his-info-hub` + `his-feishu-gateway` → 干跑核对 level → 触发 `his-motianlun-notify.service` 验证真实投递。
- **回退**：还原备份包 `feishu-motianlun-backup-20261223-prePriority.tgz` 与两份 `.bak-20261223-preDropPriority` → 重启 `his-info-hub`、`his-feishu-gateway`。
- **执行记录（2026-12-23 14:1x，230 + 212）**：提交 `9a92f83e`；两机备份 `feishu-motianlun-backup-20261223-prePriority.tgz`；两机白名单已含 `motianlun:drop:*`、`--check-config` 通过；两机发布并 `py_compile`；230 重启 `his-info-hub`（health `1.6.3`）+ `his-feishu-gateway`；活动速报干跑 5 张（预售 yellow ×3 / 两周内 info ×2，当日无今天开票卡）；摩天轮干跑检出 3 场当日折扣/降价（WTCC26 网球超级杯 3.3→2.9 折、WTCC-PX 网球嘉年华 ¥120→¥119、舞蹈剧场《十面埋伏》5.0→4.2 折），触发 `his-motianlun-notify.service` 实推 digest + 3 张 red 卡全部 `sent / channel=http`，HB `notices.json` 出现 3 张 red 卡；同日重跑不会重复报（快照已更新为当前折扣）；212 代码同构（unit disabled 未启动）；审计 `notif.priority-deploy`。

### 回退步骤（任一层独立可回退；先停依赖再回退）

```bash
# 1) InfoHub 整体下掉
ssh linux230 'sudo systemctl disable --now his-info-hub && sudo rm -f /etc/systemd/system/his-info-hub.service && sudo systemctl daemon-reload'

# 2) HB：恢复旧 panel/app + README + VERSION，移除新 drop-in，重启
ssh linux230 'tar xzf /home/kali/hb-backup-20261217-preInfoFeed.tgz -C /home/kali/runspace/homebrief \
  && sudo rm -f /etc/systemd/system/homebrief-panel.service.d/40-info-hub.conf \
  && sudo systemctl daemon-reload && sudo systemctl restart homebrief-panel'

# 3) his-console：恢复配置/凭据/旧 registry，移除新 kind，重启
ssh linux230 'cp /home/kali/runspace/homeinfoserver/instances/his-console/config.json.bak-20261217-preInfoHub \
  /home/kali/runspace/homeinfoserver/instances/his-console/config.json \
  && sudo cp /etc/his-console.env.bak-20261217-preInfoHub /etc/his-console.env \
  && cp /home/kali/runspace/homeinfoserver/his-console/kinds/registry.py.bak-20261217-preInfoHub \
       /home/kali/runspace/homeinfoserver/his-console/kinds/registry.py \
  && rm -f /home/kali/runspace/homeinfoserver/his-console/kinds/info_hub.py \
  && sudo systemctl restart his-console'

# 4) 语音：恢复旧 .config.yaml，移除新插件与 token drop-in，重启（ASR 冷加载 ~20-60s）
ssh linux230 'cp /home/kali/runspace/voiceserver/xiaozhi-server/data/.config.yaml.bak-20261217-preInfoHub \
  /home/kali/runspace/voiceserver/xiaozhi-server/data/.config.yaml \
  && rm -f /home/kali/runspace/voiceserver/xiaozhi-server/plugins_func/functions/query_info.py \
  && sudo rm -f /etc/systemd/system/voiceserver.service.d/40-info-hub-token.conf \
  && sudo systemctl daemon-reload && sudo systemctl restart voiceserver'

# 5) 端口台账（如需同时撤销）
ssh linux230 'cp /home/kali/runspace/haServer/etc/ha-ports.registry.bak-20261217-preInfoHub /home/kali/runspace/haServer/etc/ha-ports.registry'
```

---

## 12. 待办写回（v3 现状：内化到 IH 10098；v2 的 10101 独立服务已下线）

> **当前链路（2026-12-21 下午，需求单 15 v3）**：HB kiosk「已办」→ HB panel:10060
> `POST /panel/todo/done` → **IH:10098 `POST /api/write/todo/done`（双重授权 + 审计 + 内化执行器
> `todo_write.py` 直接写 DS）** → DailyStack `updateRecord`。**无 10101、无新端口、无独立 service**。
> 写回**不进 schedule-view**（只读、不持 DS 凭据）。现网两机已切 v3：IH `1.6.0`、
> `write.routes.todo/done = {executor:"todo_done", ds_base_url, ds_token_env:"HIS_DAILYSTACK_WRITE_TOKEN",
> control_file, database_id, device_id}`；DS 写令牌在 `/etc/his-info-hub.env`（600 root，两机同值）；
> `HIS_TODO_WRITE_TOKEN` 作废并从两机 env 删除；10101 unit 停+删、registry 行删（备份
> `.bak-20261221-preTodoInternalize`）。验证：停 10101 后打假记录仍 `404 not_found`（链路不依赖 10101），
> 审计带 `outcome`，HB panel `20261221-cb0ab33` 链路完好。回滚 = 恢复备份的 config/env/unit/registry
> 并重启 IH（详见需求单 15 §〇之二）。
>
> 以下 v2 执行记录（10101 独立服务）保留作历史，当前态以上段为准。

### 12a. 历史：v2 独立服务方案（已下线，保留作回退参考）

> HB kiosk「已办」→ **IH 写闸门 `POST /api/write/todo/done`（双重授权 + 审计）** →
> `his-todo-write.service` → DailyStack `updateRecord`。
> 完整契约/回滚见 `docs/design/需求单/15-homebrief-待办写回闭环.md`（§〇 修订 v2 为历史）。

| 项 | 值（部署后） |
|---|---|
| 服务 | `his-todo-write.service`（`127.0.0.1:10101`，**IH 后端执行器**，不对消费方暴露） |
| 代码 | `/home/kali/runspace/homeinfoserver/dailystack-bridge/write_server.py` |
| 配置 | 与订阅器共用 `instances/his-dailystack/config.json`（追加写回键，不写令牌）；IH 侧 `instances/info-hub/config.json` 追加 `write` 节 + `hb.allow_write:["todo/done"]` |
| 凭据 | 执行器 `/etc/his-todo-write.env`（600 root:root）：`HIS_TODO_WRITE_TOKEN`（**IH↔执行器内部令牌，不给 HB**）+ `HIS_DAILYSTACK_WRITE_TOKEN`（DS 写令牌）；IH `/etc/his-info-hub.env` 追加同值 `HIS_TODO_WRITE_TOKEN` |
| HB 凭据 | `HB_HIS_TODO_DONE_URL` = IH 基址 + `/api/write/todo/done`；`HB_HIS_TODO_WRITE_TOKEN` = **IH 签发的 hb 写令牌**（管理接口签发，明文只出现一次） |
| 端口台账 | **待登记** `10101|tcp|his-todo-write|127.0.0.1|home-a`（两机同构，备份 `.bak-20261220-preTodoWrite`） |
| 审计 | 两份：IH `run/write-audit.log`（闸门）+ `instances/his-dailystack/run/write-audit.log`（id 级明细），禁 `/tmp` |
| HA | mode=ha，unit 双机 **disabled**，随 VIP 启停；`PartOf=his-dailystack-subscriber.service`；**执行器必须与 IH 同机调度**（都挂 VIP 组，registry 同组登记） |
| 同步 | 无新清单：代码与配置已被 `sync/his-dailystack.env` 覆盖；两机各放 unit + 受管 env（env 不随通道） |

**部署前置**：现役 `HIS_DAILYSTACK_TOKEN` 是只读令牌（`write:[]`），必须用 DS 入口密码换发带
`write:["kfcOwpte1qIqLkJaUI4Tnf"]` 的独立写令牌（见需求单 15 §五；用户已办）。本次**未部署、未登记
端口、未配 IH write 节**。

**回滚**：停 unit → 删 registry 10101 行（保留备份）→ HB 关「已办」→ **IH 侧直接吊销 hb 写令牌
（管理接口 DELETE，立刻 401）**，必要时 `/api/auth/devices/revoke` 吊销 DS 设备令牌（不影响订阅器）；
已写入的 `已完成` 不自动回退，DS 网页端手动改回。

**执行记录（2026-12-21 10:48–11:03，230 + 212；需求单 15 修订 v2 落地）**：
备份两机 `his-todowrite-backup-20261221-pre.tgz` + `/etc/his-info-hub.env` / `/etc/ha-ports.registry`
各 `.bak-20261221-preTodoWrite`；两机代码发布 `04092139`+`d120f475`（IH `1.5.0` 受控写闸门 +
HISC 取用页可写路由列）；IH 生产 config 追加 `write` 节（route `todo/done` → `127.0.0.1:10101`，
backend_token_env `HIS_TODO_WRITE_TOKEN`，审计 `run/write-audit.log`）+ `hb.allow_write:["todo/done"]`
（`--check-config` 过）；`/etc/his-info-hub.env` 追加内部令牌 `HIS_TODO_WRITE_TOKEN`（双机同值，哈希
比对一致）+ 新建 `/etc/his-todo-write.env`（600 root；**DS 写令牌 = 现役订阅令牌同值**——用户
2026-12-20 给现役 HIS 设备令牌（deviceId 736b78c7）加 write scope（含 DB_PLAN，kindLimits 限
todo），**未换独立令牌**，deviceId=HIS 可单独吊销）；两机 unit + drop-in
（`subscriber.service.d/40-wants-todo-write.conf`：console→subscriber→todo-write 启动链，stop/restart
经 PartOf 反传）+ `daemon-reload`，**双机 is-enabled=disabled**；ports registry 两机登记
`10101|tcp|his-todo-write|127.0.0.1|home-a`（备份）；230 `start his-todo-write`（127.0.0.1:10101
监听确认）+ `restart his-info-hub` → health `1.5.0`，212 不启动。冒烟（自造测试待办，完事即删）：
无令牌 401 / env 读令牌 401（写路径不认 env 身份）/ 非法 id 400（执行器透传）/ 正式写 200
`written`（rev 1→2，device `his-todo-writeback`）/ 幂等 200 `already_done` / 事件流
seq 227→228→229 / `pending_schedule` 读链 200；两份审计齐（IH 闸门侧 + 执行器 id 级）；首冒烟发现
`write.audit_log` 落进程 CWD（WorkingDirectory），`d120f475` 修复后迁回
`instances/info-hub/run/write-audit.log` 并复验落位。**hb 写令牌已签发**（库内 token_id=1，
`subject_id=hb, scope=write`，明文已线下交付）。**待办**：HB panel 切 IH（`HB_HIS_TODO_DONE_URL` 指
IH、`HB_HIS_TODO_WRITE_TOKEN` 用写令牌、panel 路径一行 `/api/todo/done`→`/api/write/todo/done`）；
HA 漂移演练（含 10101 随链拉起）留待用户确认后做。

**追加（2026-12-21 12:4x）**：IH `1.5.1` 令牌修改（`PATCH /api/admin/tokens/<id>`，label/scope 明文不变即时生效）+ HISC 取用页签发/吊销/编辑提前落地（提交 `82c42c2c`/`452ba3ca`），两机已发布重启（console→subscriber→todo-write 级联自愈实测 active；未登录签发/吊销/修改实测 401）。
