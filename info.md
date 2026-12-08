# UniHome — 全屋多生态本地统一控制 / Local Multi-Ecosystem Smart Home

[中文](#中文) | [English](#english)

## 中文

**本地优先、亚 5 毫秒响应、零外部三方库依赖**的全屋多生态 Home Assistant 集成（需 Home Assistant 2026.9.0 及以上版本）。原生直连小米 / MIoT、格力（含商用风管机线控双向回读）、美的（含 `171PNL01` VRF 线控）、大金、奥克斯 / 博联、涂鸦本地、绿米 Aqara、海尔 uSS v2 与中弘 VRF 中央空调；一个集成、一个原生侧边栏面板，支持一键局域网发现与控制。

### 核心亮点

* **本地多路选优与中枢直连**：聚合 `xiaomihub`、已 Root 网关、米家中枢（支持 `<5 ms` 内存直连 / SSH 隧道）、`miio LAN` 与云端兜底，按实时 `p50` 延迟动态选优并自动故障转移。
* **多品牌零外部三方库原生局域网直连**：内置格力（`UDP 7000`）、美的（`V2/V3` & `171PNL01` VRF）、大金（`HTTP/SkyFi`）、奥克斯 / 博联（`UDP 80`）、涂鸦本地（`TCP 6668` v3.1–v3.5）、绿米 Aqara（`UDP 4321 whois`）、海尔 uSS v2（`TCP 56800`）与中弘 VRF，支持扫描发现、免密一键接入与 HA 已有 `localKey` 导入。
* **米家同款四合一弹窗**：单行紧凑卡片弹窗支持设备控制、功能设置（不启用 HA 实体也能直调高级参数）、状态与日志、通用改名与房间同步。
* **AI 控家与无感切换回滚**：内置自然语言控家与本地自动化规则编译、小爱语音播报，以及兼容 6 大旧集成的 SHA-256 快照一键迁移 / 回滚助理。

安装后前往「**设置 -> 设备与服务 -> 添加集成**」搜索 **UniHome** 即可开始（支持 Home Assistant 2026.9.0+）。

---

## English

A **local-first, sub-5ms, zero third-party library** multi-ecosystem Home Assistant integration (requires Home Assistant 2026.9.0 or newer). Supports native LAN direct connections for Xiaomi / MIoT, Gree (including bidirectional commercial ducted wired panels), Midea (including `171PNL01` VRF), Daikin, AUX / Broadlink, Tuya Local, Aqara, Haier uSS v2, and ZhongHong VRF—combining one integration, one native sidebar panel, and one-click LAN discovery and control.

### Highlights

* **Local-First Multi-Path Routing & Central Hub Fast-Link**: Combines `xiaomihub`, rooted gateways, Xiaomi central hubs (`<5 ms` RAM relay / SSH tunnel), `miio LAN`, and cloud standby with live `p50`-latency routing and automatic failover.
* **Zero-Dependency Native Multi-Brand LAN Direct**: Built-in Gree (`UDP 7000`), Midea (`V2/V3` & `171PNL01` VRF), Daikin (`HTTP/SkyFi`), AUX / Broadlink (`UDP 80`), Tuya Local (`TCP 6668` v3.1–v3.5), Aqara (`UDP 4321 whois`), Haier uSS v2 (`TCP 56800`), and ZhongHong VRF—supporting 1-click scan, passwordless setup, and importing existing HA `localKey`s.
* **4-Tab Mi Home Style Device Modal**: Compact cards open a 4-tab modal for Device Control, Function Settings (direct local RPC even for disabled HA entities), Status & Logs, and General naming / area sync.
* **Built-in AI Control & SHA-256 Safe Migration**: Natural-language home control, deterministic local HA rule compilation, XiaoAI voice announcements, and lossless migration/rollback from 6 legacy Xiaomi/Aqara integrations.

After installation, go to **Settings -> Devices & services -> Add integration** and search for **UniHome** (requires Home Assistant 2026.9.0+).
