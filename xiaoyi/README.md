# xiaoyi — 小蚁运动相机独立能力服务

> 简称 `xiaoyi`；纪律入口 = 本 README「开发纪律」节；根约束冲突时取更严者。



拍照 / 录像 / 直播三能力的独立服务，跑在 **pi30** 上，与 HB / HIS 解耦——双方（及任何局域网设备、AI agent）按同一套 REST + MCP 接口消费。

- 部署机：`pi30`（Pi 4B 台架，`ssh pi30`），运行目录 `/home/kali/camera-service/`
- 本目录 = 源码 + 设备资料 + 调查档案的**版本管理真值**；Pi 上是运行态副本，改源码后 scp 同步并 `sudo systemctl restart camera-api`

## 架构

```
小蚁相机（AP 模式·常驻）            Pi (pi30)
  热点 12345687YDXJ_2312195    ──▶  wlan1 (USB 网卡, NM profile "camera-ap" 自动连接)
  RTSP rtsp://192.168.42.1/live      ├─ mediamtx.service  :8554/:8888/:8889 流转发
  (H264 640x480 预览档, 默认常开)    └─ camera-api.service :8100  REST + MCP
                                       media/ 按日期归档产物
HB / HIS / LAN 设备 / AI agent ──▶ http://192.168.5.30:8100
```

## 接口（REST :8100）

| 端点 | 能力 |
|---|---|
| `GET /health` | 相机 RTSP 可达性 / 转流状态 / 录像中 / 磁盘余量 |
| `POST /snapshot` | 拍照 → JPEG + 元数据 |
| `POST /record/start?duration=60` | 录像（MP4·H264 直通；缺省录到手动停） |
| `POST /record/stop` · `GET /record/status` | 停止 / 状态 |
| `GET /media` · `GET /media/{day}/{file}` | 列表 / 下载 |
| `GET /live/urls` | 直播地址（RTSP/HLS/WebRTC/播放页） |
| `GET /live/view` | **网页播放页（浏览器直接开）** |

## MCP（streamable HTTP）

`http://192.168.5.30:8100/mcp` — tools: `camera_health` / `camera_snapshot` /
`camera_record_start` / `camera_record_stop` / `camera_list_media` / `camera_live_urls`

直播 HLS 播放器直接开：`http://192.168.5.30:8888/cam/index.m3u8`（延迟 2–6s）

## 相机身份与配置卡（改配置的唯一通道）

- MAC `04:e6:76:23:48:03`；AP `12345687YDXJ_2312195`（WPA2 `12345687`）；固定 IP `192.168.42.1`
- 固件 **1.5.12**（YDXJv22，2026-12-16 刷入）；`auto_power_off=off`——常供电即常在线
- **配置注入**：TF 卡 `MISC/wifi.conf`（KEY=VALUE 格式），开机被相机消费进 `/pref/wifi.conf` 后**该文件从卡上删除**（备份留 `TMP.CONF`）
  - 改 WiFi：`WIFI_MODE=sta` + `ESSID=` + `PASSWORD=`（⚠实测本机 STA 关联必败，见下）
  - 还原 AP：`WIFI_MODE=ap` + `AP_SSID=12345687YDXJ_2312195` + `AP_PUBLIC=NO` + `AP_PASSWD=12345687` + IP 段字段（2026-12-17 实测有效，现役配置）
- 卡拔出后不影响已消费的配置（`/pref` 持久）；改配置才需要插卡

## 已证死路线（勿重蹈）

- **STA 模式**：三次实验（WPA2 主网 / WPA2 短密访客网 / 手写 wpa_supplicant.conf 后门）全部静默失败，路由器从不见 MAC——根因 = 固件 `load.sh` 全模式硬编码 AP 固件 blob（`bcm4330_firmware_without_supplicant.bin`），无 STA blob，驱动层死。要走 STA 必须固件手术（解 UBI rootfs → 补 blob/修脚本 → 重打包 → SD `firmware.bin` 或 USB BST 刷入）
- **web CGI 控制**：`CMD=SESSION_START` 新旧固件恒 500（参数名四种 + JSON POST 全试过）、`TAKE_PHOTO` 恒 -4——远程控制拍摄不可用；控制 = 物理快门键，取素材 = RTSP 流 + `/DCIM/` 浏览
- **App 扫码配网**：依赖 STA，同样死路；App 输入框限密码长度（20+ 位密码进不去）
- **内核日志观测**：`MISC/BCM4330_DEBUG/do_debug` 钩子依赖驱动已加载，永不触发 = 观测盲区

## 目录

```
service/     pi-camera-service 源码（camera_api.py / mediamtx.yml / systemd 单元）
firmware_….gzip   固件 1.5.12（md5=7e8e041637469cb4eec159501231fe4d，文件名即 md5）
sportscamera.apk  小蚁 App v3.9.3（相机协议在 7878/8787 boss SDK）
.tmp/        调查档案：固件解包/bootloader 切片/证据账本(hb-invest)/抓帧/adb 截图
```

⚠ `.tmp/` 与两个大二进制（固件 17.7MB / APK 46MB）入库与否自定；`camera-api.py` 的 LAN_IP_HINT 硬编码 `192.168.5.30`（Pi 换 IP 需同步改）。

## 开发纪律

- **真值分工**：本目录 = 源码 + 文档真值；Pi 上 `/home/kali/camera-service/` = 运行态。改服务先改 `service/` → scp 到 Pi 对应文件 → `sudo systemctl restart camera-api`（mediamtx 同理）。
- **已证死路线勿重试**（细节见上「已证死路线」节）：STA 模式（固件驱动层缺陷）、web CGI `SESSION_START`/`TAKE_PHOTO`（恒 500/-4）、App 扫码配网。要走 STA 必须先立项「固件手术」（解 UBI rootfs → 补 STA blob/修 load.sh → 重打包刷机），单独立项勿顺手做。
- **相机配置只走配置卡**：TF 卡 `MISC/wifi.conf` 注入、消费即删、备份留 `TMP.CONF`；现役卡 = AP 还原配置。**不要**试图用 App / web CGI 改相机配置。
- **相机身份不变式**：MAC `04:e6:76:23:48:03` / AP `12345687YDXJ_2312195` / WPA2 `12345687` / 相机 IP `192.168.42.1`。变更须回填本 README 与 AGENTS.md 条目。
- **接口变更**：REST 端点 / MCP tools 增删必须同步本 README 接口表与 tools 清单；`LAN_IP_HINT` 硬编码 `192.168.5.30`，Pi 换 IP 三处同改（NM 连接、本 README、`camera_api.py`）。
- **大文件不入库**：固件 gzip / APK / `.tmp/` 已 gitignore。固件 1.5.12 可从 OSS 重下（公开 URL，无凭据）：`https://action-firmware-sg.oss-ap-southeast-1.aliyuncs.com/1504172432840_fw.bin.gzip`（同 md5 校验）。
- **上线部署（待办）**：现跑 pi30 台架 = 事实生产（kiosk 同机）。正式化按 HIS 生产规范补：部署件进 `deploy/`、端口登记台账、监控告警；⚠ 相机服务绑定 pi30 硬件（USB 网卡 + 相机 AP 近场），**HA 双机漂移不适用**，走单机 + 健康告警模式。

## 历史

2026-12-16/17 从「HB 摄像头改造」立项：固件静态分析（无安全启动）→ 刷 1.5.12 → App 扫码/STA 路线逐一证死 → 2026-12-17 转 AP+Pi 桥接架构，RTSP 直拉打通，封装成本服务；2026-12-18 从 HB 仓库迁入 HIS。
