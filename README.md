# UniHome — 全屋多生态本地统一控制 / Local Multi-Ecosystem Smart Home

[![Version](https://img.shields.io/github/v/release/elvin-li/unihome?style=flat-square&label=Release)](https://github.com/elvin-li/unihome/releases)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2026.9%2B-41BDF5?style=flat-square&logo=home-assistant)](https://www.home-assistant.io/)
[![License](https://img.shields.io/badge/License-Personal%20Non--Commercial-orange?style=flat-square)](LICENSE)

[![Open Marketplace Repository on My Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=elvin-li&repository=unihome&category=integration)
[![Add Integration to My Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=unihome)

[中文](#中文) | [English](#english)

> 下列界面截图均采自实际运行中的 Home Assistant 面板（`v0.1.41`），所有账号、IP、MAC、电表户号、供电单位与自定义接口地址均已做打码处理。
>
> All screenshots below are captured from a live Home Assistant `v0.1.41` panel with accounts, IPs, MACs, meter IDs, utility offices, and custom endpoints redacted.

![UniHome 设备控制面板 / Devices View](docs/ui/devices.png)

---

## 中文

**本地优先、亚 5 毫秒响应、零外部三方依赖**的全屋多生态 Home Assistant 集成。一个集成、一个原生侧边栏面板，统一本地直连 **15+ 原生生态与品牌**（小米 / MIoT、绿米 Aqara、格力含商用风管机线控双向回读、美的含 VRF `171PNL01` 线控、大金、奥克斯 / 博联、涂鸦本地、海尔 / 卡萨帝 uSS v2、博世 / 西门子 Home Connect、中弘 VRF 中央空调、TP-Link Kasa & Tapo、Shelly、Yeelight、WiZ、飞利浦 Philips Hue），提供 **零闲置损耗原画 WebRTC 视频直通（Aqara G2H 纯内存态 RTSP + 红外夜视补光开关且保留 HomeKit/HKSV、G2H Pro/G3、萤石/海康/大华 RTSP 预设、米家 P2P 猫眼/智能门锁云端唤醒点播与密码/2FA 授权、ONVIF/Tapo 免转码直通）** 与 **BLE Mesh 开关防连按重置自动自愈、新设备自动发现就近入房间、ESP32 代理小米 Mesh 1.0/2.0（含 SIG Light HSL 彩光）+ 多品牌被动蓝牙（青萍 / ATC / SwitchBot / BTHome）**，并零开销聚合 ESPHome 无感接管、Thread / Zigbee / Matter / HomeKit / BLE、国网 / 南网用电统计、内置 AI 控家与 SHA-256 无感迁移回滚能力。

### 目录

* [核心能力一览](#核心能力一览)
* [安装与一次扫码](#安装与一次扫码)
* [本地优先多链路与硬件中枢直连](#本地优先多链路与硬件中枢直连)
* [米家风格四合一弹窗与功能设置](#米家风格四合一弹窗与功能设置)
* [多生态零开销中心与大家电本地直连](#多生态零开销中心与大家电本地直连)
* [电网电费与能源面板直连](#电网电费与能源面板直连)
* [内置 AI 控家、规则编译与小爱语音](#内置-ai-控家规则编译与小爱语音)
* [无感切换助理与 SHA-256 一键回滚](#无感切换助理与-sha-256-一键回滚)
* [深色模式与移动端适配](#深色模式与移动端适配)
* [实测性能与体积指标](#实测性能与体积指标)
* [安全、文档与许可](#安全文档与许可)

### 核心能力一览

| 模块 | 核心特性 |
| --- | --- |
| **MIoT 多链路路由** | `xiaomihub`、双已 Root 多模网关（`local_standby` 自动热备不抢占）、双米家中枢本地 TLS/SSH 直连、`miio LAN` 与云端兜底动态按 `p50` 延迟选优，自动熔断与全链路休眠省电退避 |
| **硬件中枢快速直连** | 支持路由 SSH 内存转发或 SSH 隧道绕过外部 mTLS，实测本地中枢往返 **`~1–2 ms`**，不写入路由器闪存 |
| **米家同款弹窗与设置** | 单行紧凑设备卡片 + 四合一弹窗（**设备控制 / 功能设置 / 状态与日志 / 设备设置**），常用隐藏高级配置默认自动启用（零实体杂乱），内置全局「所有通断器自动开启灵动模式」一键开关 |
| **多品牌与暖通本地直连** | 零三方库原生实现 **格力 (UDP 7000 V1/V2 + 商用风管机双向同步)**、**美的 (V2/V3 + `171PNL01` VRF)**、**大金 (HTTP/SkyFi)**、**奥克斯 / 博联 (UDP 80)**、**涂鸦本地 (`TCP 6668` v3.1–v3.5)**、**海尔 uSS v2**、**博世 / 西门子 Home Connect (TLS-PSK/AES-CBC + 云端扩展合并)**、**中弘 VRF**、**绿米 Aqara (`whois`)**、**TP-Link Kasa & Tapo (`9999`/KLAP v2)**、**Shelly Gen1–Gen3**、**Yeelight**、**WiZ** 与 **Philips Hue (`CLIP v2 SSE`)** |
| **原画 WebRTC 视频与门锁猫眼** | 内置按需 60 秒休眠 `go2rtc` 调度与内置 WebSocket 信令回退（闲置 0 占用）：支持 **Aqara G2H** `/tmp/camera` 纯内存态 `:8554` 双码流 RTSP + `940nm` 红外夜视补光实体（零改写 Flash、保留 HomeKit 与 HKSV，支持 DTIM 休眠重测）、**G2H Pro / G3** 自动提取、**萤石 / 海康 / 大华** RTSP 预设（主/子码流 H.265 自动回退）、**米家 P2P 猫眼门锁**账号密码/2FA 授权与休眠唤醒重试、**ONVIF / RTSP / Tapo** 免 `ffmpeg` 原画直通 |
| **BLE Mesh 自愈、就近入房与彩光** | **BLE Mesh 开关/通断器连按重置自动自愈**（通过最强信号网关重配网绑定并自动恢复名称、房间、实体 ID 与灵动模式）、**新设备自动发现与按 RSSI 就近分配房间**；复用标准 ESPHome 蓝牙代理支持小米 Mesh 1.0/2.0（含 SIG Mesh Light HSL 16-bit 彩光与群组多播）与多品牌被动蓝牙 |
| **ESPHome 无感接管** | 零开销 ESPHome 节点与 OTA 管理；禁用官方 ESPHome 后可原样无 `_2` 冲突无缝接管实体 ID |
| **国网 / 南网用电统计** | 支持国家电网 95598 与南方电网多户号管理、阶梯与尖峰平谷分时电价、自动写入 HA 能源统计源 |
| **AI 控家与小爱语音** | 支持 OpenAI / Ollama / 兼容接口自然语言控家、规则编译为本地 HA 自动化，支持小爱音箱上下文播报 |
| **无感切换与一键回滚** | 自动匹配 6 大常见小米/网关集成，全量审计 `!include` 拆分 YAML 与看板引用，SHA-256 快照保护一键回滚 |

### 安装与一次扫码

#### Marketplace / HACS 安装（推荐）

已安装 **HACS** 或使用 **Home Assistant 2026.11+ 内置市场（Marketplace）** 时，可直接点击下方按钮一键跳转添加仓库：

[![Open Marketplace Repository on My Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=elvin-li&repository=unihome&category=integration)

1. 打开 Home Assistant 中的 **设置 -> 市场（Marketplace）** 或 **HACS** -> 右上角菜单 -> **自定义存储库**，添加 `https://github.com/elvin-li/unihome`，类别选择 **集成 (Integration)**。
2. 搜索 **UniHome** 并下载，重启 Home Assistant。
3. 进入 **设置 -> 设备与服务 -> 添加集成 -> 搜索 `UniHome`**（需要 Home Assistant 2026.9.0 或更高版本），或者直接点击下方按钮添加：

[![Add Integration to My Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=unihome)

> 手动安装：从 [GitHub Releases](https://github.com/elvin-li/unihome/releases) 下载 `unihome.zip`，解压至 `config/custom_components/unihome/` 后重启即可。

#### 一次扫码自动配置

1. 添加集成时选择运行模式（**云端 + 本地** 或 **仅本地**）。
2. 打开侧边栏 **UniHome -> 高级 -> 云账号**，确认服务器区域（默认 `cn`），用 **米家 App** 扫描二维码。
3. 设备列表、家庭与房间（自动同步 HA 区域）、`miio token`、蓝牙密钥与中枢证书全部自动获取；扫码不可用时可直接使用同页 OAuth 授权入口。

![扫码登录](docs/ui/cloud-qr.png)

### 本地优先多链路与硬件中枢直连

云端账号仅在首次同步设备与密钥时使用，日常控制按健康状态与实时 `p50` 延迟在全路径中择优并自动退避切换，同时根据导入筛选实时取消无关设备底层 MQTT 订阅。

| 优先级 | 链路标识 | 接入方式 | 运行位置 |
| --- | --- | --- | --- |
| 1 | `本地中枢服务`（`xiaomihub`） | 局域网本地备用中枢 / Link-TCP / BLE Mesh 2.0 | 本地（~1–2 ms） |
| 2 | `多模网关本地`（`gateway_root`） | 已 Root 网关 / 路由器内部 MQTT 与 Zigbee/BLE 转换（多台自动组 `local_standby` 热备） | 本地（<10 ms） |
| 3 | `米家中枢网关`（`central_mips`） | 中枢本地直连（内存转发 `/ SSH 隧道 / mTLS` 与双中枢热备） | 本地（~1–5 ms） |
| 4 | `局域网直连` / `多品牌暖通与大家电` | `miio` UDP、格力 / 美的 / 大金 / 奥克斯·博联 / 涂鸦 / 绿米 Aqara、海尔 uSS v2、Home Connect、中弘 VRF、TP-Link/Tapo、Shelly、Yeelight、WiZ、Hue | 本地局域网 |
| 5 | `米家云端推送` / `米家云端轮询` | `cloud_mqtt` 自动待命推送与 `cloud_http` 兜底请求 | 云端兜底 |

![链路健康总览](docs/ui/overview.png)

在「**高级 -> 网关与中枢**」页面中，具备路由器 SSH 权限的用户可一键开启 **硬件中枢快速直连**（纯内存转发 `<5 ms` 或免配置 SSH 隧道，不改写路由器闪存），绕过外部 mTLS 握手开销，同时支持无 SSH 手动填写中枢 IP。

![网关与中枢配置](docs/ui/hubs.png)

### 米家风格四合一弹窗与功能设置

设备列表页支持**全部 / 本地 / 云端 / 离线**筛选、房间与设备类型标签页，支持深色模式与中英文无缝切换，并提供「**配置**」弹窗自定义**默认显示家庭**（多家庭账号）、**灯组与单灯过滤**（全部 / 隐藏灯组内单灯 / 只显示灯组）、**隐藏开关类设备**及**自定义房间排序**（本地持久化）。点击任意设备卡片可打开四合一详情弹窗：

* **设备控制**：覆盖灯具场景/亮度/色温调节、空调/除湿机/热水器温控与模式、童锁与上下电默认状态、小爱语音交互与快捷控制。
* **功能设置**：即使对应配置实体尚未在 HA 中启用，仍可通过本地 MIoT RPC 直接读写提示音、指示灯、屏幕亮度、自定义动作与规格定制规则。
* **状态与日志 / 通用与网络**：实时查看传感器、故障告警、DID、型号链接与绑定路径，并支持行内改名与房间同步至 HA 注册表。

| 设备控制页 | 功能设置页 |
| :---: | :---: |
| ![设备控制弹窗](docs/ui/device-dialog.png) | ![功能设置页](docs/ui/device-settings.png) |

### 多生态零开销中心与大家电本地直连

「**多生态**」页采用零常驻开销架构——所有外部生态（Thread/OTBR、Zigbee ZHA/Z2M/deCONZ、Aqara 原生协议、Matter、HomeKit 本地控制、BLE/BTHome、安防摄像头流预览、ESPHome、大家电）均直接复用 HA 内存状态表，仅在手动点击「探测」时发起单次校验：

* **多品牌暖通与局域网直连**：零外部三方库原生实现**格力（`UDP 7000` V1/V2 + 商用风管机线控双向回读）**、**美的（`V2/V3` + `171PNL01` VRF 线控）**、**大金（`HTTP/SkyFi`）**、**奥克斯 / 博联（`UDP 80`）**、**涂鸦本地（`TCP 6668` v3.1–v3.5）**与**绿米 Aqara（`UDP 4321 whois`）**，支持一键扫描、免密直连与导入 Home Assistant 已有 `localKey`。
* **海尔 / 卡萨帝大家电本地直连（uSS v2）**：完整实现 `TCP 56800` uSS v2 双向加密协议（`0xEA60` 会话握手 + `MD5(localKey)` AES-128-CBC 加解密 + `EPP 0xFFFF` 位域编解码）、`UDP 7083 UDISCOVERY_UWT` 免密钥发现与 `gw.haier.net` 中国区 `devLocalkey` 拉取；被动推送优先，热态读取延迟低至 **`~100 ms`** 级（如 `LHPA200-1.0HU1` 空气能热水器全属性本地读写）。
* **中弘中央空调 VRF（`TCP/UDP`）**：局域网本地实时推送与多联机内机控制，往返 **`~1 ms`**，与海尔直连等平台并在「链路健康」页独立展示协议名称与延迟曲线。
* **博世 / 西门子大家电（Bosch / Siemens Home Connect EI v2）**：原生 `mDNS + TLS-PSK / AES-CBC` WebSocket 本地直连（兼容 SingleKey OAuth 一键弹窗与 Profile JSON/ZIP 离线导入），并自动合并 HA 官方 `home_connect` 云端备用链路与扩展实体（如加强烘干、卫生除菌、预约/远程启动），同型号多台家电严格按唯一标识隔离不串房串名。
* **智能照明与插座本地直连**：纯 Python 原生支持 **TP-Link Kasa & Tapo（`TCP 9999` + KLAP v2 电量）**、**Shelly Gen1–Gen3**、**Yeelight 局域网（`55443`）**、**WiZ 智能灯（`38899`）** 与 **飞利浦 Philips Hue Bridge（CLIP v2 SSE 实时推送 + 一键配对）**。
* **零闲置损耗原画 WebRTC 视频与门锁猫眼直通**：内置按需休眠 `go2rtc` 调度器（无人观看 60 秒自动休眠，闲置 0 占用）与内置 `aiohttp` WebSocket 信令回退，无需额外三方库即可秒开播：
  * **绿米 Aqara G2H**：通过非持久化 `/tmp/camera` 内存挂载无损启用 `:8554` 1080p/360p 双码流 RTSP 与零轮询 **940nm 红外夜视补光开关实体**，**零改写 Flash 分区、完整保留原生 HomeKit 与 HKSV**，支持 Wi-Fi DTIM 休眠探测容错；
  * **萤石 / 海康 / 大华 · G2H Pro / G3 · 米家 P2P 猫眼门锁 · ONVIF / RTSP / Tapo**：提供 **萤石 (EZVIZ) / 海康 / 大华** RTSP→WebRTC 一键预设（自动探测并在需要时回退子码流 H.265/H.264）、**G2H Pro / G3** `:8554` 原画流提取、**米家 P2P** 独立扫码长轮询与账号密码/二次验证直连（规避 70036 扫码风控）及休眠猫眼/门锁唤醒重试，以及停用保留实体 ID 与房间。
* **BLE Mesh 重置自愈、就近入房间与被动蓝牙**：支持 **BLE Mesh 开关/通断器连按恢复出厂设置后自动自愈**（监测未配网广播并调度信号最优小米网关通过 `miIO.miot_bind_device` 重配网回原账号，自动恢复设备名、房间、HA 实体 ID 与灵动开关模式）与 **新设备自动发现就近分配房间**；复用标准 ESPHome `bluetooth_proxy` 支持小米 Mesh 1.0/2.0（含 SIG Mesh `Light HSL` 16-bit 彩光与群组多播），原生解析 **青萍 Qingping、ATC1441 / PVVX、SwitchBot、BTHome v1/v2** 被动蓝牙广播。

![多生态零开销中心](docs/ui/ecosystems.png)

### 电网电费与能源面板直连

内置国家电网（95598）与南方电网（CSG，支持扫码与短信登录）账单同步器，适配多户号并列卡片与折叠式**电价与实体详情**（2 列尖/峰/平/谷分时电价、当前阶梯、余额与月末预估），并自动写入 Home Assistant 官方「能源」面板统计源。

![电网电费与能源统计](docs/ui/energy.png)

### 内置 AI 控家、规则编译与小爱语音

支持对接本地（如 Ollama / 本地 OpenAI 兼容服务端）或云端大模型：

* **自然语言即时控家**：预览执行计划、只读上下文裁剪，风险操作必须显式二次确认，支持随时一键急停。
* **规则编译为本地自动化**：将自然语言条件句编译为纯本地 Home Assistant 自动化规则，日常执行不消耗大模型 token。
* **小爱语音播报桥**：支持基于事件或 AI 回复定向播报到指定小爱音箱，兼容静音指令模式。

![AI 控家与语音播报](docs/ui/ai.png)

### 无感切换助理与 SHA-256 一键回滚

针对已接入 `xiaomi_home`、`xiaomi_miot`、`xiaomi_miio`、`xiaomi_ble`、`aqara_gateway` 或 `xiaomi_gateway3` 的现有环境，可在「**高级 -> 切换助理**」或离线 CLI `unihome migrate` 中安全迁移：

* 自动匹配现有 `entity_id` 并完整迁移区域、标签、别名、自定义名称、图标与显示选项；严格保护第三方集成实体不被误覆盖。
* 扫描 `!include` 拆分 YAML（`automations` / `scripts` / `scenes`）与 Lovelace 看板中的实体引用影响，支持先预演再执行。
* 每次迁移自动生成带 **SHA-256 校验**的注册表/配置快照，支持导出/导入备份并在任意时刻一键无损回滚。

![无感切换助理](docs/ui/migrate.png)

### 深色模式与移动端适配

面板严格沿用 Home Assistant CSS 主题变量与容器查询，桌面深色模式及手机端（如 Companion App `390px` 窄屏）均具备自适应卡片布局、安全区边距与平滑响应体验。

| 桌面深色 / 英文界面 | 移动端窄屏自适应 |
| :---: | :---: |
| ![深色英文界面](docs/ui/devices-dark-en.png) | ![移动端深色界面](docs/ui/mobile-dark.png) |

### 实测性能与体积指标

基于仓库内基准门禁 `python -m bench.gate`（`44` 项全过）及发布包实测数据：

* **冷启动导入与内存占用**：核心模块冷导入 `~31.4 ms`；`500` 台设备 / `2,500` 实体静默常驻内存（RSS）约 **`49.0 MB`**。
* **端到端扇出与页面渲染**：500 实体事件端到端 `p99` 延迟 **`~1.5 ms`**；前端首次渲染 `~12.6 ms`，HA 状态变更局部刷新 **`~0.6 ms`**。
* **精简包体**：前端核心脚本（`unihome-panel.js + i18n.js + mdi-icons.js`）`gzip -9` 仅 **`~52.6 KB（53,896 B）`**；内置 `15,185` 款 MIoT 机型词典（`miot_models.json.gz`，`77.0 KB`）与 Zigbee/BLE/Mesh 型号库（`xg3_devices.json.gz`，`39.2 KB`）；`v0.3.6` 完整发布包 `unihome.zip` 仅 **`~1.68 MB`（`1,761,438 B`）**。
* **全量测试覆盖**：**`4,484`** 项自动化单元与集成测试、`ruff` 静态检查、`hassfest` / `hacs` 校验与实时 HA 零阻塞告警校验。

### 安全、文档与许可

#### 安全原则

* **Root 操作显式确认**：绝不会后台自动 Root 网关，所有操作必须先生成演练计划并手动输入确认词才会执行。
* **零网络侵扰**：UniHome 不会在局域网广播 mDNS 伪装小米中枢，不抢占原生主中枢地位。
* **全链路凭据脱敏**：所有日志、诊断包与前端快照自动遮蔽 `token`、密码、`localKey` 与蓝牙 `bindkey`。

#### 更多文档

* [系统架构](docs/ARCHITECTURE.md) · [面板设计](docs/ui.md) · [性能优化记录](docs/perf.md)
* [与 XiaoMi/ha_xiaomi_home 对比](docs/VS_XIAOMI_HOME.md) · [功能对齐清单](docs/PARITY.md)
* [完整更新日志](CHANGELOG.md) · [问题反馈 Issues](https://github.com/elvin-li/unihome/issues)

#### 来源与许可

| 来源 / 参考项目 | UniHome 使用/借鉴部分 | 许可方式 |
| --- | --- | --- |
| [AlexxIT/XiaomiGateway3](https://github.com/AlexxIT/XiaomiGateway3) | Root 网关接入、Zigbee/BLE/Mesh 解码库 | MIT（部分源码位于 `third_party/xg3/`） |
| [al-one/hass-xiaomi-miot](https://github.com/al-one/hass-xiaomi-miot) | MIoT Spec 映射与自定义规则 | Apache-2.0（部分源码位于 `third_party/miot/`） |
| [XiaoMi/ha_xiaomi_home](https://github.com/XiaoMi/ha_xiaomi_home) | 云端 OAuth、云端 MQTT 与中枢本地链路协议规范 | 净室实现，未复制源码 |
| [enapt/haismart-local](https://github.com/enapt/haismart-local) / [heyuhang0/haier-local](https://github.com/heyuhang0/haier-local) | 海尔 uSS v2 / UDISCOVERY / `devLocalkey` 协议规范参考 | MIT 协议参考，净室重写于 `unihome/platforms/haier/` |
| [elvin-li/xiaomihub](https://github.com/elvin-li/xiaomihub) | 本地备用中枢与 BLE / Mesh 2.0 网关联动 | 自有 |

**许可协议**：本项目保留所有权利，仅限个人非商业使用，未经授权禁止复制、修改、再分发或商业使用（详见 [LICENSE](LICENSE)）；`third_party/` 目录下的第三方组件沿用其原开源许可。

---

## English

A **local-first, sub-5ms, zero third-party library** multi-ecosystem Home Assistant integration covering **15+ native brands & protocols**—**Xiaomi / MIoT**, **Aqara**, **Gree** (including bidirectional commercial ducted wired sync), **Midea** (including `171PNL01` VRF), **Daikin**, **AUX / Broadlink**, **Tuya Local**, **Haier / Casarte uSS v2**, **Bosch / Siemens Home Connect**, **ZhongHong VRF**, **TP-Link Kasa & Tapo**, **Shelly**, **Yeelight**, **WiZ**, and **Philips Hue**—plus **zero-idle-overhead lossless WebRTC video** (Aqara G2H RAM RTSP + 940 nm IR switch preserving HomeKit/HKSV, G2H Pro/G3, EZVIZ/Hikvision/Dahua RTSP presets, sleeping Xiaomi P2P cateye wakeup & password/2FA auth, ONVIF/Tapo zero-`ffmpeg` passthrough), **BLE Mesh factory-reset self-healing**, **auto-discovery with nearest-room hot-join**, **ESP32 BLE Mesh HSL color & multi-brand passive BLE**, **ESPHome** takeover, **SGCC / CSG grid energy**, **built-in AI control**, and **SHA-256 verified migration**.

### Table of Contents

* [Key Features](#key-features)
* [Installation and One-QR Setup](#installation-and-one-qr-setup)
* [Local-First Routing and Central Hub Fast-Link](#local-first-routing-and-central-hub-fast-link)
* [4-Tab Device Modal and Function Settings](#4-tab-device-modal-and-function-settings)
* [Multi-Ecosystem Hub and Local Appliances](#multi-ecosystem-hub-and-local-appliances)
* [Grid Energy and Native Energy Dashboard](#grid-energy-and-native-energy-dashboard)
* [Built-in AI Control, Rule Compilation, and XiaoAI Voice](#built-in-ai-control-rule-compilation-and-xiaoai-voice)
* [Zero-Hassle Migration and SHA-256 Rollback](#zero-hassle-migration-and-sha-256-rollback)
* [Dark Mode and Mobile Adaptation](#dark-mode-and-mobile-adaptation)
* [Verified Performance and Footprint](#verified-performance-and-footprint)
* [Safety, Documentation, and License](#safety-documentation-and-license)

### Key Features

| Area | Highlights |
| --- | --- |
| **Multi-Path MIoT Router** | Dynamically picks the lowest `p50` healthy route across `xiaomihub`, dual rooted gateways (`local_standby` hot failover), dual Xiaomi central hubs, `miio LAN`, and cloud standby with per-path circuit breakers & sleep-friendly polling backoff |
| **Sub-5ms Central Fast-Link** | Router SSH RAM relay (`<5 ms`) or zero-config SSH tunnel to bypass external mTLS without writing to router flash |
| **4-Tab Mi Home Device Modal** | Compact single-row cards opening a 4-tab dialog (**Control / Feature Settings / Status & Logs / Device Settings**), auto-enabling useful hidden vendor entities with zero clutter and global one-click switch Flex Mode |
| **Multi-Brand LAN & HVAC** | Zero-dependency native **Gree (`UDP 7000` V1/V2 + commercial ducted)**, **Midea (`V2/V3` + `171PNL01` VRF)**, **Daikin**, **AUX / Broadlink**, **Tuya Local (`TCP 6668` v3.1–v3.5)**, **Haier uSS v2**, **Bosch / Siemens Home Connect (TLS-PSK/AES-CBC + cloud merge)**, **ZhongHong VRF**, **Aqara**, **TP-Link Kasa/Tapo**, **Shelly**, **Yeelight**, **WiZ**, and **Philips Hue (`CLIP v2 SSE`)** |
| **Lossless WebRTC Video & Locks** | On-demand 60 s hibernating `go2rtc` + built-in WebSocket signaling fallback (`0` idle overhead): **Aqara G2H** `/tmp/camera` RAM `:8554` dual-stream RTSP + `940nm` IR LED entity preserving flash/HomeKit/HKSV & DTIM retry, **G2H Pro/G3**, **EZVIZ / Hikvision / Dahua** RTSP presets with H.265 sub-stream fallback, **Xiaomi P2P** password/2FA auth & sleeping cateye wakeup retries, **ONVIF / RTSP / Tapo** zero-`ffmpeg` passthrough |
| **BLE Mesh Self-Heal, Rooms & Color** | **Automatic factory-reset self-healing** for BLE Mesh switches/breakers (re-binds via strongest Xiaomi LAN gateway & restores name, room, entity IDs, and Flex Mode), **nearest-room auto-join** by RSSI, plus ESP32 proxy Xiaomi Mesh 1.0/2.0 (`Light HSL`) & multi-brand passive BLE |
| **ESPHome Seamless Takeover** | Zero-overhead ESPHome node/OTA management plus race-free entity ID handover (no `_2` suffixes when disabling official ESPHome) |
| **Grid Energy Dashboard** | Multi-account **SGCC 95598** & **CSG** billing/TOU tariff sync feeding Home Assistant's native Energy statistics |
| **Built-in AI & XiaoAI Bridge** | Natural-language control with explicit risk confirmation, deterministic local HA rule compilation, and contextual TTS via XiaoAI speakers |
| **Zero-Hassle Migration** | Matches devices/entities from 6 legacy Xiaomi/Aqara integrations, audits split YAML & dashboards, and creates SHA-256 snapshots for lossless rollback |

### Installation and One-QR Setup

#### Via Marketplace / HACS (Recommended)

With **HACS** or **Home Assistant 2026.11+ Marketplace**, open the repository with one click:

[![Open Marketplace Repository on My Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=elvin-li&repository=unihome&category=integration)

1. In Home Assistant **Settings -> Marketplace** or **HACS** -> top-right menu -> **Custom repositories**, add `https://github.com/elvin-li/unihome` as **Integration**.
2. Search **UniHome**, download it, and restart Home Assistant (Home Assistant 2026.9.0 or newer required).
3. Go to **Settings -> Devices & services -> Add integration -> UniHome**, or click the quick-add button below:

[![Add Integration to My Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=unihome)

> Manual install: extract `unihome.zip` from [GitHub Releases](https://github.com/elvin-li/unihome/releases) into `config/custom_components/unihome/` and restart HA.

#### One QR Code Scan

1. Choose **Cloud + Local** or **Local only** during config flow.
2. Open **UniHome -> Advanced -> Cloud account** in the sidebar, pick your region (default `cn`), and scan the QR code with the **Mi Home** app (OAuth URL fallback is also provided).
3. Devices, rooms (synced as HA areas), `miio` tokens, BLE bindkeys, and central hub certificates are imported automatically without manual token extraction.

![QR Login](docs/ui/cloud-qr.png)

### Local-First Routing and Central Hub Fast-Link

The cloud account is only required during onboarding and optional standby failover. Runtime control selects the fastest healthy local path automatically and unsubscribes excluded devices from upstream transports immediately.

| Priority | Path Label | Transport | Scope |
| --- | --- | --- | --- |
| 1 | `xiaomihub` | Local standby hub / Link-TCP / BLE Mesh 2.0 | Local (~1–2 ms) |
| 2 | `gateway_root` | Rooted Xiaomi gateway / router internal MQTT & Zigbee/BLE (`local_standby` hot standby) | Local (<10 ms) |
| 3 | `central_mips` | Xiaomi central hub local link (RAM relay / SSH tunnel / mTLS & dual-hub standby) | Local (~1–5 ms) |
| 4 | `miio_lan` / `multi-brand LAN & HVAC` | Batched `miio` UDP, Gree / Midea / Daikin / AUX·Broadlink / Tuya / Aqara, Haier uSS v2, Home Connect, ZhongHong VRF, TP-Link/Tapo, Shelly, Yeelight, WiZ, Hue | Local LAN |
| 5 | `cloud_mqtt` / `cloud_http` | Authenticated cloud push standby & HTTP fallback | Cloud fallback |

![Path Health Overview](docs/ui/overview.png)

Under **Advanced -> Hubs & Gateways**, users with router SSH access can switch between pure-RAM **LAN Direct (`<5 ms`)** and **SSH Tunneling** without touching router flash; manual central hub IP entry without SSH is also supported.

![Hubs & Central Fast-Link](docs/ui/hubs.png)

### 4-Tab Device Modal and Function Settings

The devices page supports **All / Local / Cloud / Offline** filters, room and category tabs, dark mode, seamless EN/ZH switching, and a **Config** modal for **Default Home** (multi-home accounts), **Light Group Display** (`All lights` / `Hide grouped lights` / `Light groups only`), **Hide Switches**, and **Custom Room Order** persisted locally in the browser. Clicking any device card opens a 4-tab modal:

* **Device Control**: Lighting scenes, brightness, and color temperature; AC, dehumidifier, and water heater modes; child locks and power-on defaults; XiaoAI voice interaction and quick toggles.
* **Function Settings**: Read and write buzzer, indicator LED, screen brightness, custom actions, and spec customization rules over local MIoT RPC even when optional HA configuration entities are disabled.
* **Status & Logs / General & Network**: Inspect live sensors, fault alerts, DID, model links, and active route paths, with inline renaming and area sync directly into Home Assistant registries.

| Device Control | Function Settings |
| :---: | :---: |
| ![Device Control Modal](docs/ui/device-dialog.png) | ![Function Settings Tab](docs/ui/device-settings.png) |

### Multi-Ecosystem Hub and Local Appliances

The **Ecosystems** hub reuses Home Assistant's in-memory registries with zero background polling overhead (on-demand probes only when triggered):

* **Multi-Brand HVAC & LAN Direct**: Zero-dependency native **Gree (`UDP 7000` V1/V2 + bidirectional commercial ducted panel sync)**, **Midea (`V2/V3` + `171PNL01` VRF)**, **Daikin (`HTTP/SkyFi`)**, **AUX / Broadlink (`UDP 80`)**, **Tuya Local (`TCP 6668` v3.1–v3.5)**, and **Aqara LAN (`UDP 4321 whois`)** with 1-click scan, passwordless pairing, and HA `localKey` import.
* **Haier / Casarte Local Direct (`uSS v2`)**: Implements `TCP 56800` uSS v2 bidirectional encryption (`0xEA60` handshake + `MD5(localKey)` AES-128-CBC + `EPP 0xFFFF` bitfield codecs), `UDP 7083 UDISCOVERY_UWT`, and China `gw.haier.net` `devLocalkey` retrieval with passive-first **`~100 ms`** warm reads (e.g. `LHPA200-1.0HU1` heat-pump water heaters).
* **ZhongHong VRF HVAC (`TCP/UDP`)**: Real-time LAN push and multi-split indoor unit control at **`~1 ms`** round-trip, rendered independently in Path Health.
* **Bosch / Siemens Home Connect (`EI v2`)**: Native `mDNS + TLS-PSK / AES-CBC` WebSocket local control (with SingleKey OAuth popup & Profile JSON/ZIP offline import) plus automatic HA `home_connect` cloud fallback & extra-entity merge (`extra_dry`, `hygiene_plus`, `intensiv_zone`, `remote_start`), keeping identical-model units cleanly isolated.
* **Smart Lighting & Plugs LAN Direct**: Pure-Python native **TP-Link Kasa & Tapo (`TCP 9999` + KLAP v2 power)**, **Shelly Gen1–Gen3**, **Yeelight LAN (`55443`)**, **WiZ (`38899`)**, and **Philips Hue Bridge (`CLIP v2 SSE`)**.
* **Zero-Idle-Overhead Lossless WebRTC Video**: On-demand `go2rtc` supervisor (auto-hibernates after `60 s` idle) with built-in `aiohttp` WebSocket signaling fallback when `go2rtc_client` is absent—supporting **Aqara G2H** non-persistent `/tmp/camera` RAM `:8554` dual-stream RTSP + zero-polling `940nm` IR night-vision switch (`HomeKit` & `HKSV` intact, with Wi-Fi DTIM probe retries), **EZVIZ / Hikvision / Dahua** RTSP→WebRTC presets with H.265 sub-stream fallback, **G2H Pro / G3**, **Xiaomi P2P** isolated QR long-poll / password+2FA auth and sleeping cateye/doorbell wakeup retries, and **ONVIF / RTSP / Tapo** zero-`ffmpeg` H.265/H.264 + PCMA/AAC passthrough.
* **BLE Mesh Self-Healing, Nearest-Room Auto-Join & Passive BLE**: Automatically detects accidentally factory-reset BLE Mesh switches/breakers (`0xFE95`/`0x1827`/`0x2B` beacons + 90 s LAN gateway scan), re-binds them via the strongest Xiaomi Mesh gateway (`miIO.miot_bind_device`), and restores names, HA areas, entity IDs, and Flex Mode; hot-joins new BLE/Mesh devices into the nearest room by proxy/gateway RSSI alongside ESP32 proxy Xiaomi Mesh 1.0/2.0 (`Light HSL` color & groups) and native Qingping / ATC1441 / PVVX / SwitchBot / BTHome v1–v2 decoding.

![Multi-Ecosystem Hub](docs/ui/ecosystems.png)

### Grid Energy and Native Energy Dashboard

Built-in **State Grid (SGCC 95598)** and **China Southern Power Grid (CSG, QR & SMS login)** bill sync supports side-by-side multi-account cards, collapsible **Tariff & Entity Details** (peak/flat/valley/spike TOU rates, current tier, balance, and month-end forecast), and feeds directly into Home Assistant's native **Energy** dashboard statistics.

![Grid Energy View](docs/ui/energy.png)

### Built-in AI Control, Rule Compilation, and XiaoAI Voice

Connect local (Ollama / OpenAI-compatible servers) or cloud LLMs:

* **Instant Natural-Language Control**: Execution plan preview, read-only context trimming, explicit confirmation for sensitive actions, and an instant emergency stop.
* **Deterministic Rule Compilation**: Compiles natural-language conditions into native local Home Assistant automations so daily triggers consume zero LLM tokens.
* **XiaoAI Voice Bridge**: Event-driven or AI-response announcements routed to target XiaoAI speakers, including silent-command mode.

![AI Control View](docs/ui/ai.png)

### Zero-Hassle Migration and SHA-256 Rollback

Migrating from `xiaomi_home`, `xiaomi_miot`, `xiaomi_miio`, `xiaomi_ble`, `aqara_gateway`, or `xiaomi_gateway3`? Open **Advanced -> Migrate** (or run offline `unihome migrate`):

* Automatically matches existing `entity_id`s and preserves areas, labels, aliases, custom names, icons, and display options while protecting unrelated third-party entities.
* Audits split `!include` YAML files (`automations` / `scripts` / `scenes`) and Lovelace dashboard references with a dry-run preview before execution.
* Generates **SHA-256 verified** registry and config snapshots on every run, with backup export/import and one-click lossless rollback.

![Migration Assistant](docs/ui/migrate.png)

### Dark Mode and Mobile Adaptation

The panel follows Home Assistant CSS theme variables and container queries out of the box, adapting cleanly across desktop dark mode and narrow mobile viewports (e.g., Companion App at `390px`) with safe-area padding:

| Desktop Dark (English) | Mobile Dark (`390px`) |
| :---: | :---: |
| ![Desktop Dark English](docs/ui/devices-dark-en.png) | ![Mobile Dark](docs/ui/mobile-dark.png) |

### Verified Performance and Footprint

Measured via `python -m bench.gate` (`44/44` gates passing) and verified against the release package:

* **Startup & Memory**: `startup.imports_ms ~31.4 ms`; `500` devices / `2,500` entities idle RSS **`~49.0 MB`**.
* **Latency & Rendering**: `500`-entity fanout `p99 ~1.5 ms`; panel first render `~12.6 ms`; incremental HA state update **`~0.6 ms`**.
* **Compact Bundle**: Core UI bundle (`unihome-panel.js + i18n.js + mdi-icons.js`) gzip-9 **`~52.6 KB` (`53,896 B`)**; bundled `15,185` MIoT model index (`miot_models.json.gz`, `77.0 KB`) and Zigbee/BLE/Mesh catalog (`xg3_devices.json.gz`, `39.2 KB`); `v0.3.6` full `unihome.zip` release package **`~1.68 MB` (`1,761,438 B`)**.
* **Comprehensive Test Coverage**: **`4,484`** automated unit and integration tests, `ruff` static analysis, `hassfest` / `hacs` validation, and zero-blocking-call HA runtime verification.

### Safety, Documentation, and License

#### Safety Principles

* **Explicit Confirmation for Rooting**: Device rooting never runs automatically; dry-run plans are shown first and require typing a confirmation word.
* **No Network Impersonation**: UniHome never broadcasts mDNS advertisements posing as a Xiaomi hub.
* **End-to-End Credential Redaction**: Logs, diagnostics bundles, and UI exports strip tokens, keys, passwords, and BLE bindkeys.

#### Documentation & References

* [Architecture](docs/ARCHITECTURE.md) · [Panel Spec](docs/ui.md) · [Performance](docs/perf.md) · [vs `ha_xiaomi_home`](docs/VS_XIAOMI_HOME.md) · [Feature Parity](docs/PARITY.md)
* [Changelog](CHANGELOG.md) · [Issue Tracker](https://github.com/elvin-li/unihome/issues)

#### Credits & License

| Upstream / Reference | Usage in UniHome | License |
| --- | --- | --- |
| [AlexxIT/XiaomiGateway3](https://github.com/AlexxIT/XiaomiGateway3) | Rooted gateway & Zigbee/BLE/Mesh converters | MIT (`third_party/xg3/`) |
| [al-one/hass-xiaomi-miot](https://github.com/al-one/hass-xiaomi-miot) | MIoT spec & customize mapping | Apache-2.0 (`third_party/miot/`) |
| [XiaoMi/ha_xiaomi_home](https://github.com/XiaoMi/ha_xiaomi_home) | Cloud OAuth/MQTT & central hub protocol specs | Clean-room; no code copied |
| [enapt/haismart-local](https://github.com/enapt/haismart-local) / [heyuhang0/haier-local](https://github.com/heyuhang0/haier-local) | Haier uSS v2 / UDISCOVERY / `devLocalkey` protocol specs | MIT protocol reference; clean-room in `unihome/platforms/haier/` |
| [elvin-li/xiaomihub](https://github.com/elvin-li/xiaomihub) | Local standby hub & BLE/Mesh 2.0 | Author's own |

**License**: All Rights Reserved — Personal Non-Commercial Use Only; unauthorized copying, modification, redistribution, or commercial use is prohibited (see [LICENSE](LICENSE)). Third-party files under `third_party/` keep their respective open-source licenses.
