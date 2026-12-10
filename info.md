# UniHome — 全屋多生态本地统一控制 / Local Multi-Ecosystem Smart Home

[中文](#中文) | [English](#english)

## 中文

**本地优先、亚 5 毫秒响应、零外部三方库依赖**的全屋多生态 Home Assistant 集成（需 Home Assistant 2026.9.0 及以上版本）。原生支持 **15+ 生态与品牌**：小米 / MIoT、绿米 Aqara、格力（含商用风管机线控双向回读）、美的（含 `171PNL01` VRF 线控）、大金、奥克斯 / 博联、涂鸦本地、海尔 / 卡萨帝 uSS v2、博世 / 西门子 Home Connect、中弘 VRF、TP-Link Kasa & Tapo、Shelly、Yeelight、WiZ 与飞利浦 Philips Hue（`CLIP v2 SSE`）；一个集成、一个原生侧边栏面板，支持一键局域网发现与控制。

### 核心亮点

* **本地多路选优与中枢直连**：聚合 `xiaomihub`、双已 Root 多模网关（`local_standby` 自动热备）、双米家中枢（支持 `<5 ms` 内存直连 / SSH 隧道）、`miio LAN` 与云端兜底，按实时 `p50` 延迟动态选优并自动故障转移。
* **BLE Mesh 重置自愈与就近入房间**：自动监测意外重置的 BLE Mesh 开关/通断器，通过信号最优小米 Mesh 网关自动重配网回原账户并恢复名称、房间、HA 实体 ID 与灵动开关模式；新发现 BLE/Mesh 设备自动按信号强度就近分配房间，复用 ESP32 代理支持小米 Mesh `Light HSL` 彩光与多品牌被动蓝牙。
* **零闲置损耗原画 WebRTC 视频与门锁猫眼**：内置按需 60 秒休眠 `go2rtc` 与内置 WebSocket 信令回退，支持 **Aqara G2H** 纯内存态 RTSP + `940nm` 红外夜视补光开关（保留 HomeKit/HKSV）、**G2H Pro / G3**、**萤石 / 海康 / 大华** RTSP 预设（含 H.265 子码流自动回退）、**米家 P2P 猫眼/门锁**云端唤醒点播及 **ONVIF / Tapo** 免 `ffmpeg` 直通。
* **多品牌暖通大家电与 AI / 能源 / 无感迁移**：原生支持 15+ 品牌局域网直连（含海尔 uSS v2 与 Bosch/Siemens LAN + 云端合并）、国网/南网用电统计、自然语言控家与本地规则编译、小爱语音播报，以及兼容 6 大旧集成的 SHA-256 快照一键迁移 / 回滚助理。

安装后前往「**设置 -> 设备与服务 -> 添加集成**」搜索 **UniHome** 即可开始（支持 Home Assistant 2026.9.0+）。

---

## English

A **local-first, sub-5ms, zero third-party library** multi-ecosystem Home Assistant integration (requires Home Assistant 2026.9.0 or newer). Covers **15+ native ecosystems and brands**: Xiaomi / MIoT, Aqara, Gree (bidirectional commercial ducted panels), Midea (`171PNL01` VRF), Daikin, AUX / Broadlink, Tuya Local, Haier / Casarte uSS v2, Bosch / Siemens Home Connect (LAN + HA cloud merge), ZhongHong VRF, TP-Link Kasa & Tapo, Shelly, Yeelight, WiZ, and Philips Hue (`CLIP v2 SSE`)—with one native sidebar panel and one-click LAN discovery.

### Highlights

* **Local-First Multi-Path Routing & Central Hub Fast-Link**: Combines `xiaomihub`, dual rooted gateways (`local_standby`), dual Xiaomi central hubs (`<5 ms` RAM relay / SSH tunnel), `miio LAN`, and cloud standby with live `p50`-latency routing and automatic failover.
* **BLE Mesh Reset Self-Healing & Nearest-Room Auto-Join**: Detects factory-reset BLE Mesh switches/breakers, re-binds them via the strongest Xiaomi LAN gateway, and restores names, HA areas, entity IDs, and Flex Mode; hot-joins new BLE/Mesh devices into the nearest room alongside ESP32 proxy Mesh `Light HSL` color & multi-brand passive BLE.
* **Zero-Idle-Overhead Lossless WebRTC Video**: On-demand 60 s hibernating `go2rtc` for Aqara G2H non-persistent RAM RTSP + `940nm` IR LED switch (preserving HomeKit/HKSV), G2H Pro/G3, EZVIZ/Hikvision/Dahua RTSP presets (H.265 sub-stream fallback), Xiaomi P2P sleeping cateyes/locks, and ONVIF/Tapo zero-`ffmpeg` passthrough.
* **4-Tab Mi Home Modal, Grid Energy, AI & SHA-256 Migration**: Direct local RPC control/settings, SGCC & CSG energy tariff sync, natural-language AI & deterministic local HA rule compilation, XiaoAI voice bridge, and SHA-256 snapshot migration/rollback from 6 legacy integrations.

After installation, go to **Settings -> Devices & services -> Add integration** and search for **UniHome** (requires Home Assistant 2026.9.0+).
