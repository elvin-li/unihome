# UniHome — Local Multi-Ecosystem Smart Home / 全屋多生态本地统一控制

[![Version](https://img.shields.io/github/v/release/elvin-li/unihome?style=flat-square&label=Release)](https://github.com/elvin-li/unihome/releases)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2026.9.0%2B-41BDF5?style=flat-square&logo=home-assistant)](https://www.home-assistant.io/)
[![License](https://img.shields.io/badge/License-Personal%20Non--Commercial-orange?style=flat-square)](LICENSE)

[![Open HACS Repository on My Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=elvin-li&repository=unihome&category=integration)
[![Add Integration to My Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=unihome)

[English](#english) · [简体中文](#中文) · [Install Guide](docs/INSTALL.md) · [Tutorials](docs/TUTORIAL.md) · [FAQ](docs/FAQ.md) · [Changelog](CHANGELOG.md)

> All screenshots below are rendered from the **UniHome** panel using sanitized demo data—**no real device DIDs, accounts, IPs, MACs, meter IDs, utility offices, bridge ports, or private endpoints are included**.
>
> 下列界面截图均基于 **UniHome** 前端面板与脱敏演示数据生成，**不含任何真实设备 DID、账号、IP、MAC、电表户号、供电单位、桥接端口或自定义接口地址**。

![UniHome Devices View / 设备控制面板](docs/ui/devices.png)

---

## English

**Local-first, far faster than official OEM apps & bridges** — a **sub-5ms, zero third-party library** multi-ecosystem Home Assistant integration powered by the pure-Rust **`unihome_core`** microkernel (`0.1–0.4 ms` protocol/routing overhead, `1.23 ms` in-process Rust `OmniSwitchboard` cross-bridge dispatch; requires Home Assistant 2026.9.0 or newer) covering **16+ native brands & protocols**—**Xiaomi / MIoT**, **Aqara**, **Gree** (including bidirectional commercial ducted wired sync), **Midea** (including `171PNL01` VRF), **Daikin**, **Panasonic** (China SmartApp + Overseas ECHONET Lite / TaiSEIA 101), **AUX / Broadlink**, **Tuya Local**, **Haier / Casarte uSS v2**, **Bosch / Siemens Home Connect**, **ZhongHong VRF**, **TP-Link Kasa & Tapo**, **Shelly**, **Yeelight**, **WiZ**, and **Philips Hue**—plus **SmartCore native Rust HomeKit Bridge takeover, pure-Rust Matter 1.3 Bridge & Gemini Home**, **zero-idle-overhead lossless WebRTC video**, **local light groups with Flex-switch sync**, **BLE Mesh self-healing & nearest-room auto-join**, **SGCC / CSG grid energy**, **built-in AI control**, and **SHA-256 verified migration**.

### Table of Contents

* [Architecture Overview](#architecture-overview)
* [Companion Ecosystem Projects](#companion-ecosystem-projects)
* [Key Features](#key-features)
* [Installation and One-QR Setup](#installation-and-one-qr-setup)
* [Local-First Routing and Central Hub Fast-Link](#local-first-routing-and-central-hub-fast-link)
* [4-Tab Device Modal and Function Settings](#4-tab-device-modal-and-function-settings)
* [Multi-Ecosystem Hub and Local Appliances](#multi-ecosystem-hub-and-local-appliances)
* [Grid Energy, AI Control & Zero-Hassle Migration](#grid-energy-ai-control--zero-hassle-migration)
* [Dark Mode, Mobile & Verified Performance](#dark-mode-mobile--verified-performance)
* [Quick FAQ (English)](#quick-faq-english)
* [Safety, Documentation, and License](#safety-documentation-and-license)

### Architecture Overview

![UniHome Architecture Overview](docs/architecture.svg)

### Companion Ecosystem Projects

| Project | Role | When to Choose |
| --- | --- | --- |
| **[UniHome](https://github.com/elvin-li/unihome)** *(this repo)* | Unified multi-ecosystem HA integration (16+ LAN brands, WebRTC, BLE Mesh, Energy, AI, Migration) | **Primary whole-home entry**: install this alone if you run HA `2026.9+` and want everything in one panel |
| **[XiaomiHub](https://github.com/elvin-li/xiaomihub)** | Single-binary Rust (`~14 MB` RAM) Xiaomi Central Hub standby, failover & local BLE/Mesh 2.0 gateway | Add high-availability central-hub failover, Geek UI auto-login, or frame-authenticated Link-TCP `:18089` acceleration for UniHome |
| **[ESPHome Xiaomi Mesh](https://github.com/elvin-li/esphome-xiaomi-mesh)** | Standalone Xiaomi BLE Mesh 1.0/2.0 & passive BLE bridge via stock ESP32 proxies | **Mesh-only / standalone Docker/HAOS/N1** deployments; unnecessary alongside UniHome |
| **[ESPHome Daikin BRY88AB151K](https://github.com/elvin-li/esphome-daikin-bry88ab151k)** | Solder-free wireless ESPHome firmware for Daikin BRY88AB151K air monitor | Low-cost CO₂ + PM2.5 + TVOC + T/H monitor acting as an Active BLE Proxy + `0x2A` Mesh TX node for UniHome |
| **[ZhongHong Local VRF](https://github.com/elvin-li/zhonghong-local)** | Zero-dependency `<1 ms` ZhongHong VRF AC integration (`UDP 43708` / `TCP 9999`) | **ZhongHong-only** setups without installing UniHome |
| **[BE6500 Panel](https://github.com/elvin-li/be6500-panel)** | OpenWrt `:7777` panel for Xiaomi BE6500/BE6500Pro (ShellCrash + `runc` hub unpack) | Manage ShellCrash, persist SSH, and save 50–70 MB RAM on your Xiaomi router before pairing with UniHome `<5 ms` LAN Direct |

### Key Features

| Area | Highlights |
| --- | --- |
| **Ultra-Fast Response & Phase-2 Lifeguard** | `0.1–0.4 ms` pure-Rust microkernel overhead, `<5 ms` local hub direct, `SmartCoreIoHub` native Rust I/O & HAOS memory slimming, `LINK-01` frame-authenticated Link-TCP, `10–20s` near-field mains outage detection (`2–6s` on control failure, `0ms` instant recovery), Plan A zero-wake Wi-Fi, 7-category multi-gateway offline authority, Linp/BLE push-only local links & button bridging |
| **Multi-Path MIoT Router** | Dynamically picks the lowest `p50` healthy route across `xiaomihub`, dual rooted gateways (`local_standby`), dual Xiaomi central hubs, `miio LAN`, and cloud standby with per-path circuit breakers |
| **Sub-5ms Central Fast-Link** | Router SSH RAM relay (`<5 ms`) or zero-config SSH tunnel to bypass external mTLS without touching router flash |
| **4-Tab Modal & Local Light Groups** | Compact cards with **Control / Feature Settings / Status & Logs / Device Settings** modal, multi-home `Home - Room` assignment & sorting, and local light groups featuring `sync_on_off` Flex-switch reconciliation & `hide_members` |
| **Multi-Brand LAN & HVAC** | Zero-dependency native **Gree**, **Midea (`171PNL01` VRF)**, **Daikin**, **Panasonic (SmartApp + Overseas ECHONET Lite / TaiSEIA 101)**, **AUX / Broadlink**, **Tuya Local**, **Haier uSS v2**, **Bosch / Siemens Home Connect (`EI v2` + cloud merge)**, **ZhongHong VRF**, **Aqara**, **TP-Link Kasa/Tapo**, **Shelly**, **Yeelight**, **WiZ**, and **Philips Hue (`CLIP v2 SSE`)** |
| **SmartCore Rust Bridges (HomeKit + Matter 1.3 + Gemini)** | In-process pure-Rust **HomeKit Bridge zero-re-pairing takeover (`smartcore-hap`)**, **Matter 1.3 Dynamic Bridge (`smartcore-matter`)** (no Node.js / `python-matter-server`, Multi-Admin up to 5 Fabrics + one-click `home-assistant-matter-hub` migrator), and **Gemini Home (`smartcore-gemini`)** synchronized via `OmniSwitchboard` with loop suppression |
| **Lossless WebRTC Video, Archive & Locks** | On-demand 60 s hibernating `go2rtc` (immune to Clash Verge Fake-IP / TUN) + WebSocket fallback: **Aqara G2H** RAM `:8554` RTSP + `940nm` IR switch + reboot auto-heal, **G2H Pro/G3**, **EZVIZ / Hikvision / Dahua**, **Xiaomi P2P** 2FA, wakeup retries & local event archive, and **ONVIF / Tapo** |
| **BLE Mesh Self-Heal, Rooms & Sync** | Automatic factory-reset self-healing for BLE Mesh switches/breakers, nearest-room auto-join by RSSI, Mi Home room & deleted-device sync, vacuum cloud map snapshots, plus ESP32 proxy Xiaomi Mesh 1.0/2.0 (`Light HSL`) & multi-brand passive BLE |
| **ESPHome Seamless Takeover** | Zero-overhead ESPHome node/YAML/OTA management plus race-free entity ID handover (no `_2` suffixes) |
| **Energy, AI & Migration** | Multi-account **SGCC 95598** & **CSG** billing sync, natural-language AI + deterministic HA rule compilation, XiaoAI voice bridge, and SHA-256 snapshot migration/rollback across 6 legacy integrations |

#### Native Vacuum Rooms and Maps

Compatible MIoT vacuums expose Home Assistant's native `vacuum.clean_area` action. UniHome discovers rooms on demand from the current device property or cloud map, binds each segment ID to its map/floor ID when the vacuum reports one, and rechecks the current map immediately before cleaning. A mapping saved for one floor therefore cannot start a same-numbered room on another floor. Models with a supported raster cloud map also expose an `image.*_map` entity as lossless PNG; map downloads reuse UniHome's authenticated cloud transport, signed-URL cache, request coalescing, and retry limits.

Capability detection is based on the loaded MIoT spec and customization fields rather than vacuum subclasses. Additional models can use `vacuum_room_property`, `vacuum_room_action`, `vacuum_room_clean_action`, `vacuum_map_id`, `vacuum_map_name`, and `vacuum_map_image` in UniHome customizations. UniHome advertises `CLEAN_AREA` only when both a current room source and a valid clean action exist.

### Installation and One-QR Setup

> Full instructions: **[docs/INSTALL.md](docs/INSTALL.md)** · Step-by-step guides: **[docs/TUTORIAL.md](docs/TUTORIAL.md)** · Complete FAQ: **[docs/FAQ.md](docs/FAQ.md)**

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
3. Devices, rooms (synced as HA areas), `miio` tokens, BLE bindkeys, and central hub certificates are imported automatically.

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

The devices page supports **All / Local / Cloud / Offline** filters, room and category tabs, dark mode, seamless EN/ZH switching, and a **Config** modal for **Default Home**, **Light Group Display**, **Hide Switches**, and **Custom Room Order (`Home - Room`)** persisted locally. Clicking any device card opens a 4-tab modal (**Device Control / Function Settings / Status & Logs / Device Settings**).

| Device Control | Function Settings |
| :---: | :---: |
| ![Device Control Modal](docs/ui/device-dialog.png) | ![Function Settings Tab](docs/ui/device-settings.png) |

### Multi-Ecosystem Hub and Local Appliances

The **Ecosystems** hub reuses Home Assistant's in-memory registries with zero background polling overhead (on-demand probes only when triggered): native **Gree / Midea / Daikin / AUX·Broadlink / Tuya Local / Aqara**, **Haier uSS v2**, **ZhongHong VRF**, **Bosch / Siemens Home Connect (`EI v2` + cloud merge)**, **TP-Link Kasa & Tapo / Shelly / Yeelight / WiZ / Philips Hue**, **Zero-Idle-Overhead Lossless WebRTC Video** (Aqara G2H RAM RTSP + `940nm` IR LED switch, EZVIZ/Hikvision/Dahua, G2H Pro/G3, Xiaomi P2P, ONVIF/Tapo), and **BLE Mesh Self-Healing, Nearest-Room Auto-Join & Passive BLE**.

![Multi-Ecosystem Hub](docs/ui/ecosystems.png)

The **Apple / Google / Matter Bridges** sub-tab provides **Multi-Ecosystem Smart Curator & Independent Room Systems**, using HA areas as the single source of truth while managing per-ecosystem room naming and entity filtering independently across HomeKit, Google·Gemini Home, and Matter Bridge.

![Multi-Ecosystem Smart Curator & Independent Room Systems](docs/ui/curator.png)

#### SmartCore Pure-Rust Bridges: Zero-Re-Pairing HomeKit & Matter 1.3 Takeover

The single zero-GIL `unihome_core` native module embeds three native gateway engines with zero external daemons, no Node.js, and no `python-matter-server`:

* **Native Rust HomeKit Bridge Takeover (`smartcore-hap`)**:
  * Pure-Rust HAP R2 accessory server (`SRP-6a`, `Ed25519`, `X25519`, ChaCha20-Poly1305 AEAD, TLV8, and 20 ms `EVENT/1.0` coalescing).
  * Dynamically resolves `hass.config.path(".storage", ...)` (`homekit.*`) or Homebridge `persist/`, clones the virtual MAC, Ed25519 keypair, `paired_clients`, and deterministic `aid`/`iid` table, disables the legacy Python `homekit` ConfigEntry, and binds the same port in place—**zero re-pairing in Apple Home, 100% rooms/scenes/automations preserved**, with SHA-256 backup and one-click rollback.
* **Native Rust Matter 1.3 Dynamic Bridge (`smartcore-matter`)**:
  * Runs standard Matter 1.3 Aggregator (`0x000E`) + Bridged Node (`0x0013`) directly on dual-stack IPv4/IPv6 UDP `:5540` with SPAKE2+ `PASE`, Sigma `CASE`, AES-128-CCM, **Multi-Admin up to 5 concurrent Fabrics** (scan once per ecosystem to join Google Home / Gemini for Home, Apple Home, etc.), SVG QR + 11-digit manual code + `MT:` Base38 payload.
  * Includes a built-in **`home-assistant-matter-hub` (HAMH) storage auto-scanner & one-click migrator** (imports bridge names and include/exclude domain/entity/area/label rules) plus UDP `:5540` conflict detection & takeover.
* **Gemini Home Semantic Hub & `OmniSwitchboard` (`smartcore-gemini`)**:
  * Maintains a compact room-device graph in Rust with `< 1 ms` local fast-intent bypass, `rustls` Gemini tool-calling, a native `SmartCore Gemini Home` HA `conversation` entity, and `origin_source_tag` loop suppression keeping Apple Home, Google Home, and HA in lockstep.

### Grid Energy, AI Control & Zero-Hassle Migration

* **Grid Energy Dashboard**: Multi-account **SGCC 95598** & **CSG** billing/TOU tariff sync feeding Home Assistant's native **Energy** statistics.
* **Built-in AI & XiaoAI Bridge**: Natural-language control with explicit confirmation, deterministic local HA rule compilation, and contextual TTS via XiaoAI speakers.
* **Zero-Hassle Migration**: Matches devices/entities from 6 legacy Xiaomi/Aqara integrations, audits split `!include` YAML & dashboards, and creates SHA-256 snapshots for lossless rollback.

| Grid Energy | AI Control | Migration Assistant |
| :---: | :---: | :---: |
| ![Grid Energy View](docs/ui/energy.png) | ![AI Control View](docs/ui/ai.png) | ![Migration Assistant](docs/ui/migrate.png) |

### Dark Mode, Mobile & Verified Performance

| Desktop Dark (English) | Mobile Dark (`390px`) |
| :---: | :---: |
| ![Desktop Dark English](docs/ui/devices-dark-en.png) | ![Mobile Dark](docs/ui/mobile-dark.png) |

Measured via `python -m bench.gate` (`44/44` gates passing) and verified against the release package:

* **Startup & Memory**: `startup.imports_ms ~31.4 ms`; `500` devices / `2,500` entities idle RSS **`~49.0 MB`**.
* **Latency & Rendering**: `500`-entity fanout `p99 ~1.5 ms`; panel first render `~12.6 ms`; incremental HA state update **`~0.6 ms`**.
* **SmartCore Bridges**: `150`-device HAP registration **`3.29 ms`**, Matter 1.3 registration **`18.76 ms`**, `OmniSwitchboard` dispatch **`1.23 ms`**; dual-bridge `150`-device incremental RSS **`+8.62 MB`**; Gemini context compression **`88.34%`** (**`89.21%`** measured on a live 537-device HA instance) with **`216.6 µs`** average fast-intent match.
* **Compact Bundles & Native Rust Core**: Feature-gated zero-GIL `unihome_core` `.abi3.so` (embedding `.rodata` catalogs, BLE Mesh, Crypto, Media, HAP, Matter, and Gemini) ships both per-architecture slim zips (`linux-x86_64-musl`, `linux-aarch64-musl`, `darwin-arm64`, etc.) and the universal HACS/Marketplace `unihome.zip`; **`414K+`** source lines across **`1,189`** files backed by **`5,655+`** automated tests, `ruff`, and `hassfest`/`hacs` validation.

### Quick FAQ (English)

<details>
<summary><strong>1. Can UniHome coexist with official <code>xiaomi_home</code> without MQTT client-ID collisions?</strong></summary>

Yes. UniHome derives its own dedicated per-install `mqtt_client_uuid` so both integrations do not kick each other off the Xiaomi cloud MQTT broker. Once verified, you can migrate seamlessly using **Advanced -> Migrate**.
</details>

<details>
<summary><strong>2. Do I need <code>esphome-xiaomi-mesh</code> or <code>zhonghong-local</code> if I already run UniHome?</strong></summary>

No. UniHome bundles both the ESPHome BLE Mesh proxy pool and the ZhongHong VRF LAN stack natively. Those companion repositories are only needed for standalone deployments without UniHome.
</details>

<details>
<summary><strong>3. Why did WebRTC spin forever when Clash Verge / TUN / Fake-IP is active?</strong></summary>

UniHome strips proxy env vars when launching `go2rtc`, filters out `198.18.0.0/15` Fake-IP and `utun*`/`tun*` ICE candidates, binds physical LAN IPv4 addresses, and retries cold-start timeouts transparently.
</details>

<details>
<summary><strong>4. How do I avoid duplicate rooms across multiple homes or assign Haier/LAN devices to a home?</strong></summary>

Use the **`Home - Room`** selector in Device Settings (and explicit Home assignment for multi-ecosystem devices), then set your **Default Home** and **`Home - Room`** sort order in the Devices toolbar **Config** modal.
</details>

### Safety, Documentation, and License

#### Safety Principles

* **Explicit Confirmation for Rooting**: Device rooting never runs automatically; dry-run plans are shown first and require typing a confirmation word.
* **No Network Impersonation**: UniHome never broadcasts mDNS advertisements posing as a Xiaomi hub.
* **End-to-End Credential Redaction**: Logs, diagnostics bundles, and UI exports strip tokens, keys, passwords, and BLE bindkeys.

#### Documentation & References

* [Installation Guide](docs/INSTALL.md) · [Tutorials](docs/TUTORIAL.md) · [FAQ](docs/FAQ.md)
* [Architecture](docs/ARCHITECTURE.md) · [Panel Spec](docs/ui.md) · [Performance](docs/perf.md) · [vs `ha_xiaomi_home`](docs/VS_XIAOMI_HOME.md) · [Feature Parity](docs/PARITY.md)
* [XiaoAI Bridge](docs/xiaoai-bridge.md) · [Standalone Daemon](unihome/daemon/README.md) · [Changelog](CHANGELOG.md) · [Issue Tracker](https://github.com/elvin-li/unihome/issues)

#### Credits & License

| Upstream / Reference | Usage in UniHome | License |
| --- | --- | --- |
| [AlexxIT/XiaomiGateway3](https://github.com/AlexxIT/XiaomiGateway3) | Rooted gateway & Zigbee/BLE/Mesh converters | MIT (`third_party/xg3/`) |
| [al-one/hass-xiaomi-miot](https://github.com/al-one/hass-xiaomi-miot) | MIoT spec & customize mapping | Apache-2.0 (`third_party/miot/`) |
| [XiaoMi/ha_xiaomi_home](https://github.com/XiaoMi/ha_xiaomi_home) | Cloud OAuth/MQTT & central hub protocol specs | Clean-room; no code copied |
| [enapt/haismart-local](https://github.com/enapt/haismart-local) / [heyuhang0/haier-local](https://github.com/heyuhang0/haier-local) | Haier uSS v2 / UDISCOVERY / `devLocalkey` protocol specs | MIT protocol reference; clean-room in `unihome/platforms/haier/` |
| [elvin-li/xiaomihub](https://github.com/elvin-li/xiaomihub) | Local standby hub & BLE/Mesh 2.0 | Author's own |

**License**: All Rights Reserved — Personal Non-Commercial Use Only; unauthorized copying, modification, redistribution, or commercial use is prohibited (see [LICENSE](LICENSE)). Third-party files under `third_party/` keep their respective open-source licenses.

---

## 中文

**本地优先、响应速度远超原厂 App 与官方桥接**——由纯 Rust 无 GIL `unihome_core` 微内核驱动（协议与路由开销仅 `0.1–0.4 ms`、亚 5ms 本地直连多路择优、HomeKit / Matter 1.3 同进程 `1.23 ms` 内存直通）、**零外部三方依赖**的全屋多生态 Home Assistant 集成（要求 Home Assistant 2026.9.0 及以上版本）。一个集成、一个原生侧边栏面板，统一本地直连 **16+ 原生生态与品牌**（小米 / MIoT、绿米 Aqara、格力含商用风管机线控双向回读、美的含 VRF `171PNL01` 线控、大金、松下国内/境外本地、奥克斯 / 博联、涂鸦本地、海尔 / 卡萨帝 uSS v2、博世 / 西门子 Home Connect、中弘 VRF 中央空调、TP-Link Kasa & Tapo、Shelly、Yeelight、WiZ、飞利浦 Philips Hue），内置 **SmartCore 纯 Rust 原生三合一网关（HomeKit Bridge 零重配无损接管 + 纯 Rust Matter 1.3 Bridge + Gemini Home 本地语义中枢）**、**零闲置损耗原画 WebRTC 视频直通**、**本地灯组与灵动防分叉同步**、**BLE Mesh 代理池与重置自愈**、**国网 / 南网能源统计**、**内置 AI 控家与小爱语音** 及 **SHA-256 无感迁移回滚**。

### 目录

* [架构总览](#架构总览)
* [关联项目与生态选型](#关联项目与生态选型)
* [核心能力一览](#核心能力一览)
* [快速安装与一次扫码](#快速安装与一次扫码)
* [本地优先多链路与硬件中枢直连](#本地优先多链路与硬件中枢直连)
* [米家风格四合一弹窗与功能设置](#米家风格四合一弹窗与功能设置)
* [多生态零开销中心与大家电本地直连](#多生态零开销中心与大家电本地直连)
* [电网电费与能源面板直连](#电网电费与能源面板直连)
* [内置 AI 控家、规则编译与小爱语音](#内置-ai-控家规则编译与小爱语音)
* [无感切换助理与 SHA-256 一键回滚](#无感切换助理与-sha-256-一键回滚)
* [深色模式与移动端适配](#深色模式与移动端适配)
* [实测性能与体积指标](#实测性能与体积指标)
* [高频问答精选（FAQ）](#高频问答精选faq)
* [安全、文档与许可](#安全文档与许可)

### 架构总览

![UniHome 系统架构总览](docs/architecture_zh.svg)

### 关联项目与生态选型

| 项目 | 定位与职责 | 适用场景与选型建议 |
| --- | --- | --- |
| **[UniHome](https://github.com/elvin-li/unihome)**（当前项目） | 全屋多生态本地统一 HA 集成（16+ 品牌直连 / WebRTC / BLE Mesh / 能源 / AI / 迁移） | **全屋主入口**：已有 HA `2026.9+` 且希望用一套统一面板管全屋设备与视频/能源/AI，装它即可 |
| **[XiaomiHub](https://github.com/elvin-li/xiaomihub)** | 单文件原生 Rust 小米中枢备网关、容灾接管与纯本地 BLE / Mesh 2.0 网关（~14 MB 内存，零 Python/`qemu-arm`） | 需给家里小米主中枢做容灾热备、开启极客版自动免密登录，或通过帧认证 Link-TCP `:18089` 为 UniHome 加速 |
| **[ESPHome Xiaomi Mesh](https://github.com/elvin-li/esphome-xiaomi-mesh)** | 用普通 ESP32 蓝牙代理或本机蓝牙，免小米网关接入小米 BLE Mesh 与被动蓝牙 | **只需轻量级蓝牙 Mesh 接入**（HACS / 独立 Docker / HAOS / N1 纯代理）；若已安装 UniHome 无需重复安装 |
| **[ESPHome Daikin BRY88AB151K](https://github.com/elvin-li/esphome-daikin-bry88ab151k)** | 大金空气质量检测仪全程免拆机无线直刷 ESPHome 预编译固件 | 低成本获取高精度 CO₂ + PM2.5 + TVOC + 温湿度，并顺便为 UniHome / HA 提供分布式蓝牙代理与 `0x2A` 发射能力 |
| **[ZhongHong Local VRF](https://github.com/elvin-li/zhonghong-local)** | 中弘中央空调 VRF `<1 ms` 零依赖 HA 集成（`UDP 43708` / `TCP 9999`） | **只需单独接入中弘中央空调**（B17 / `HAIF-Hi32`）；若已安装 UniHome 可直接在「多生态」内接入 |
| **[BE6500 Panel](https://github.com/elvin-li/be6500-panel)** | 小米 BE6500 / BE6500Pro OpenWrt `:7777` 统一管理面板 | 在路由器端全网页化管理 ShellCrash、固化 SSH 权限，并对内置小米中枢做 `runc` 拆包省 50–70 MB 内存（搭配 UniHome 开启 `<5 ms` 内存直连） |

### 核心能力一览

| 模块 | 核心特性 |
| --- | --- |
| **极速响应与 Phase-2 Lifeguard** | 纯 Rust 微内核自身开销仅 `0.1–0.4 ms`，硬件中枢直连 `<5 ms`；内置 `SmartCoreIoHub` 原生 Rust I/O 接管与 HAOS 瘦身体检、`LINK-01` 帧认证 Link-TCP；常电近场 `10–20s` 发现断电（控制异常 `2–6s` 确认、上电 `0ms` 秒恢复），Plan A Wi-Fi 零唤醒防误离线、7 类设备多网关离线权收敛，支持领普 Linp 与蓝牙纯推送本地链路识别及按键事件桥接 |
| **MIoT 多链路路由** | `xiaomihub`、双已 Root 多模网关（`local_standby` 自动热备不抢占）、双米家中枢本地 TLS/SSH 直连、`miio LAN` 与云端兜底动态按 `p50` 延迟选优，自动熔断与全链路休眠省电退避 |
| **硬件中枢快速直连** | 支持路由 SSH 内存转发或 SSH 隧道绕过外部 mTLS，实测本地中枢往返 **`~1–2 ms`**，不写入路由器闪存 |
| **米家同款弹窗与本地灯组** | 单行紧凑设备卡片 + 四合一弹窗（**设备控制 / 功能设置 / 状态与日志 / 设备设置**）；支持本地灯组、灵动防分叉 `sync_on_off` 同步、HA 仅暴露灯组 `hide_members` 及成员设置直达；支持多家庭默认展示、`家庭 - 房间` 归属与排序 |
| **多品牌与暖通本地直连** | 零三方库原生实现 **格力 (UDP 7000 V1/V2 + 商用风管机双向同步)**、**美的 (V2/V3 + `171PNL01` VRF)**、**大金 (HTTP/SkyFi)**、**松下 (国内 SmartApp / 境外 ECHONET Lite & TaiSEIA 101)**、**奥克斯 / 博联 (UDP 80)**、**涂鸦本地 (`TCP 6668` v3.1–v3.5)**、**海尔 uSS v2**、**博世 / 西门子 Home Connect (TLS-PSK/AES-CBC + 云端扩展合并)**、**中弘 VRF**、**绿米 Aqara (`whois`)**、**TP-Link Kasa & Tapo (`9999`/KLAP v2)**、**Shelly Gen1–Gen3**、**Yeelight**、**WiZ** 与 **Philips Hue (`CLIP v2 SSE`)** |
| **SmartCore 原生 Rust 桥接（HomeKit + Matter 1.3 + Gemini）** | 同一个 `unihome_core` `.abi3.so` 内原生实现 **HomeKit Bridge 无损接管（`smartcore-hap`）**、**纯 Rust Matter 1.3 Bridge（`smartcore-matter`，免 Node.js/`python-matter-server`，支持 Google Home / Apple Home 多生态并存与 HAMH 一键迁移）** 与 **Gemini Home 本地语义中枢（`smartcore-gemini`）**，通过 `OmniSwitchboard` 毫秒级防回环内存直通 |
| **原画 WebRTC 视频、录像归档与门锁猫眼** | 内置按需 60 秒休眠 `go2rtc`（免疫 Clash Verge Fake-IP / TUN）与 WebSocket 信令回退：支持 **Aqara G2H** `/tmp/camera` 纯内存态 `:8554` 双码流 RTSP + `940nm` 红外开关（零改写 Flash、保留 HomeKit/HKSV、支持断电自动重补）、**G2H Pro / G3**、**萤石 / 海康 / 大华** RTSP 预设、**米家 P2P 猫眼门锁** 2FA 唤醒点播与本地事件录像归档、**ONVIF / Tapo** 免 `ffmpeg` 直通 |
| **BLE Mesh 自愈、双向同步与彩光** | **BLE Mesh 开关/通断器连按重置自动自愈**（通过最强信号网关重配网绑定并自动恢复名称、房间、实体 ID 与灵动模式）、**新设备自动发现与按 RSSI 就近分配房间**、米家改房/删设备双向同步与扫地机云端地图快照；复用标准 ESPHome 蓝牙代理支持小米 Mesh 1.0/2.0（含 SIG Light HSL 彩光与群组多播）与多品牌被动蓝牙 |
| **ESPHome 无感接管** | 零开销 ESPHome 节点、YAML 在线编辑校验与 OTA 管理；禁用官方 ESPHome 后可原样无 `_2` 冲突无缝接管实体 ID |
| **国网 / 南网能源 · AI · 迁移** | 支持国家电网 95598 与南方电网（粤桂云贵琼）多户号阶梯/分时电价自动写入 HA 能源统计；内置 AI 控家、本地规则编译与小爱语音桥；兼容 6 大旧集成且支持 SHA-256 一键无损回滚 |

#### 扫地机原生房间清扫与地图

兼容的 MIoT 扫地机会直接提供 Home Assistant 原生 `vacuum.clean_area` 动作。UniHome 在用户打开区域映射时按需读取设备属性或当前云端地图；设备提供地图/楼层 ID 时，实体会把该 ID 编入房间段标识，并在真正发起清扫前重新读取当前地图。因此，即使不同楼层复用了相同房间编号，旧楼层映射也不会误启动另一层房间。支持栅格地图的型号还会提供无损 PNG `image.*_map` 实体；下载复用 UniHome 现有认证云传输、签名 URL 缓存、并发合并与退避限制。

能力检测依据当前加载的 MIoT 规格与定制字段，不依赖型号专用子类。新增型号可通过 UniHome 定制中的 `vacuum_room_property`、`vacuum_room_action`、`vacuum_room_clean_action`、`vacuum_map_id`、`vacuum_map_name` 与 `vacuum_map_image` 接入。只有同时存在可验证的房间来源与有效清扫动作时，UniHome 才会声明 `CLEAN_AREA`。

### 快速安装与一次扫码

> 需要完整分步部署、手动解包与卸载说明？请参阅 **[详细安装手册 docs/INSTALL.md](docs/INSTALL.md)**；完整功能操作指南请参阅 **[实战教程 docs/TUTORIAL.md](docs/TUTORIAL.md)**。

#### Marketplace / HACS 安装（推荐）

已安装 **HACS** 或使用 **Home Assistant 2026.11+ 内置市场（Marketplace）** 时，可直接点击下方按钮一键跳转添加仓库：

[![Open Marketplace Repository on My Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=elvin-li&repository=unihome&category=integration)

1. 打开 Home Assistant 中的 **设置 -> 市场（Marketplace）** 或 **HACS** -> 右上角菜单 -> **自定义存储库**，添加 `https://github.com/elvin-li/unihome`，类别选择 **集成 (Integration)**。
2. 搜索 **UniHome** 并下载，重启 Home Assistant。
3. 进入 **设置 -> 设备与服务 -> 添加集成 -> 搜索 `UniHome`**（需要 Home Assistant 2026.9.0 或更高版本），或者直接点击下方按钮添加：

[![Add Integration to My Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=unihome)

> 手动安装：从 [GitHub Releases](https://github.com/elvin-li/unihome/releases) 下载 `unihome.zip`，解压至 `config/custom_components/unihome/` 后重启即可（勿下载自动生成的 Source code zip）。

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
| 3 | `米家中枢网关`（`central_mips`） | 中枢本地直连（内存转发 / SSH 隧道 / mTLS 与双中枢热备） | 本地（~1–5 ms） |
| 4 | `局域网直连` / `多品牌暖通与大家电` | `miio` UDP、格力 / 美的 / 大金 / 奥克斯·博联 / 涂鸦 / 绿米 Aqara、海尔 uSS v2、Home Connect、中弘 VRF、TP-Link/Tapo、Shelly、Yeelight、WiZ、Hue | 本地局域网 |
| 5 | `米家云端推送` / `米家云端轮询` | `cloud_mqtt` 自动待命推送与 `cloud_http` 兜底请求 | 云端兜底 |

![链路健康总览](docs/ui/overview.png)

在「**高级 -> 网关与中枢**」页面中，具备路由器 SSH 权限的用户可一键开启 **硬件中枢快速直连**（纯内存转发 `<5 ms` 或免配置 SSH 隧道，不改写路由器闪存），绕过外部 mTLS 握手开销，同时支持无 SSH 手动填写中枢 IP。

![网关与中枢配置](docs/ui/hubs.png)

### 米家风格四合一弹窗与功能设置

设备列表页支持**全部 / 本地 / 云端 / 离线**筛选、房间与设备类型标签页，支持深色模式与中英文无缝切换，并提供「**配置**」弹窗自定义**默认显示家庭**（多家庭账号）、**灯组与单灯过滤**（全部 / 隐藏灯组内单灯 / 只显示灯组）、**隐藏开关类设备**及**自定义房间排序（家庭 - 房间）**（本地持久化）。点击任意设备卡片可打开四合一详情弹窗：

* **设备控制**：覆盖灯具场景/亮度/色温调节、本地灯组（支持灵动开关防分叉同步与直达成员设置）、空调/除湿机/热水器温控与模式、童锁与上下电默认状态、小爱语音交互与快捷控制。
* **功能设置**：即使对应配置实体尚未在 HA 中启用，仍可通过本地 MIoT RPC 直接读写提示音、指示灯、屏幕亮度、自定义动作与规格定制规则。
* **状态与日志 / 通用与网络**：实时查看传感器、故障告警、DID、型号链接与绑定路径，并支持行内改名与「家庭 - 所在房间」双向同步。

| 设备控制页 | 功能设置页 |
| :---: | :---: |
| ![设备控制弹窗](docs/ui/device-dialog.png) | ![功能设置页](docs/ui/device-settings.png) |

### 多生态零开销中心与大家电本地直连

「**多生态**」页采用零常驻开销架构——所有外部生态（Thread/OTBR、Zigbee ZHA/Z2M/deCONZ、Aqara 原生协议、Matter、HomeKit 本地控制、BLE/BTHome、安防摄像头流预览、ESPHome、大家电）均直接复用 HA 内存状态表，仅在手动点击「探测」时发起单次校验：

* **多品牌暖通与局域网直连**：零外部三方库原生实现**格力（`UDP 7000` V1/V2 + 商用风管机线控双向回读）**、**美的（`V2/V3` + `171PNL01` VRF 线控）**、**大金（`HTTP/SkyFi`）**、**奥克斯 / 博联（`UDP 80`）**、**涂鸦本地（`TCP 6668` v3.1–v3.5）**与**绿米 Aqara（`UDP 4321 whois`）**，支持一键扫描、免密直连与导入 Home Assistant 已有 `localKey`。
* **海尔 / 卡萨帝大家电本地直连（uSS v2）**：完整实现 `TCP 56800` uSS v2 双向加密协议、`UDP 7083 UDISCOVERY_UWT` 免密钥发现与 `gw.haier.net` 中国区 `devLocalkey` 拉取；被动推送优先，热态读取延迟低至 **`~100 ms`** 级，支持在设备设置中指定所属家庭与房间。
* **中弘中央空调 VRF（`TCP/UDP`）**：局域网本地实时推送与多联机内机控制，往返 **`~1 ms`**，与海尔直连等平台并在「链路健康」页独立展示协议名称与延迟曲线。
* **博世 / 西门子大家电（Bosch / Siemens Home Connect EI v2）**：原生 `mDNS + TLS-PSK / AES-CBC` WebSocket 本地直连（兼容 SingleKey OAuth 一键弹窗与 Profile JSON/ZIP 离线导入），并自动合并 HA 官方 `home_connect` 云端备用链路与扩展实体（如加强烘干、卫生除菌、预约/远程启动），同型号多台家电严格按唯一标识隔离不串房串名。
* **智能照明与插座本地直连**：纯 Python 原生支持 **TP-Link Kasa & Tapo（`TCP 9999` + KLAP v2 电量）**、**Shelly Gen1–Gen3**、**Yeelight 局域网（`55443`）**、**WiZ 智能灯（`38899`）** 与 **飞利浦 Philips Hue Bridge（CLIP v2 SSE 实时推送 + 一键配对）**。
* **零闲置损耗原画 WebRTC 视频与门锁猫眼直通**：内置按需休眠 `go2rtc` 调度器（无人观看 60 秒自动休眠，闲置 0 占用）与内置 `aiohttp` WebSocket 信令回退，无需额外三方库即可秒开播：
  * **绿米 Aqara G2H**：通过非持久化 `/tmp/camera` 内存挂载无损启用 `:8554` 1080p/360p 双码流 RTSP 与零轮询 **940nm 红外夜视补光开关实体**，**零改写 Flash 分区、完整保留原生 HomeKit 与 HKSV**，支持断电重启自动重补；
  * **萤石 / 海康 / 大华 · G2H Pro / G3 · 米家 P2P 猫眼门锁 · ONVIF / RTSP / Tapo**：提供 **萤石 / 海康 / 大华** RTSP→WebRTC 一键预设（H.265 自动回退子码流）、**G2H Pro / G3** `:8554` 原画流提取、**米家 P2P** 独立扫码与账号密码/二次验证直连及休眠唤醒重试。
* **BLE Mesh 重置自愈、就近入房间与被动蓝牙**：支持 **BLE Mesh 开关/通断器连按恢复出厂设置后自动自愈**（重配网回原账号并自动恢复设备名、房间、HA 实体 ID 与灵动开关模式）与 **新设备自动发现就近分配房间**；复用标准 ESPHome `bluetooth_proxy` 支持小米 Mesh 1.0/2.0（含 SIG Mesh `Light HSL` 彩光与群组多播），原生解析 **青萍 Qingping、ATC1441 / PVVX、SwitchBot、BTHome v1/v2** 被动蓝牙广播。

![多生态零开销中心](docs/ui/ecosystems.png)

同页「**Apple / Google / Matter 桥接**」内置 **多生态智能梳理与独立房间体系**，以 HA 区域为底座分别管理 Apple HomeKit、Google · Gemini Home 与 Matter Bridge 的房间命名与实体筛选策略，互不覆盖。

![多生态智能梳理与独立房间体系](docs/ui/curator.png)

#### SmartCore 纯 Rust 原生网关：HomeKit 与 Matter 1.3 Bridge 无损接管

UniHome 在同一个无 GIL Rust `unihome_core` 原生微内核中内聚了三大跨生态桥接引擎（零额外守护进程、免 Node.js、免 `python-matter-server`）：

* **HomeKit Bridge 原生 Rust 无损接管（`smartcore-hap`）**：
  * 纯 Rust 实现 HAP R2 服务端（`SRP-6a`、`Ed25519`、`X25519`、`ChaCha20-Poly1305` AEAD、TLV8、`EVENT/1.0` 20 ms 微批合包推送）。
  * 动态通过 `hass.config.path(".storage", ...)` 读取原有官方 `homekit.*` 或本地 Homebridge `persist/` 存档，原样克隆虚拟 MAC、Ed25519 密钥对、`paired_clients` 已配对信任列表及确定性 `aid`/`iid` 映射表，停用旧 Python `homekit` 条目并在原端口接管宣告——**苹果“家庭”零重配对，房间归属、场景与自动化 100% 保留**，并内置 SHA-256 备份与一键无损回滚。
* **Matter 1.3 Bridge 纯 Rust 原生接管（`smartcore-matter`）**：
  * 无需安装 Node.js 版 `home-assistant-matter-hub` 或外部容器，单内核直接在宿主机双栈 IPv4/IPv6 UDP `:5540` 运行标准 Matter 1.3 Aggregator（`0x000E`）与 Bridged Node（`0x0013`），完整支持 SPAKE2+ `PASE`、Sigma `CASE`、AES-128-CCM、**Multi-Admin 最多 5 个并发 Fabric 共存**（扫码一键同时接入 Google Home / Gemini for Home、Apple Home 等）、SVG 二维码 + 11 位数字码 + `MT:` Base38 配网载荷。
  * 内置 **`home-assistant-matter-hub`（HAMH）存档自动扫描与一键迁移**：自动发现并导入原 Bridge 名称及 `include`/`exclude` 过滤规则（Domain / Entity / Area / Label），并在绑定 `:5540` 前执行端口占用检测与一键接管提示。
* **Gemini Home 本地语义中枢与防回环矩阵（`smartcore-gemini` + `OmniSwitchboard`）**：
  * 在 Rust 内存内维护全屋紧凑空间-设备状态图，结合 `< 1 ms` 本地确定性意图快筛与 `rustls` 流式 Tool-Calling 客户端，注册为 HA 原生 `conversation` 实体（`SmartCore Gemini Home`）；借助 `origin_source_tag` 防回环标签让 Apple Home / Google Home / HA 三端状态毫秒级强一致且零回声震荡。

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

基于仓库内基准门禁 `python -m bench.gate`（`44` 项全过）、`benchmarks/omni_smartcore_results.json` 及发布包实测数据：

* **冷启动导入与内存占用**：核心模块冷导入 `~31.4 ms`；`500` 台设备 / `2,500` 实体静默常驻内存（RSS）约 **`49.0 MB`**。
* **端到端扇出与页面渲染**：500 实体事件端到端 `p99` 延迟 **`~1.5 ms`**；前端首次渲染 `~12.6 ms`，HA 状态变更局部刷新 **`~0.6 ms`**。
* **SmartCore 双桥实测**：150 设备 HAP 注册 **`3.29 ms`**、Matter 1.3 注册 **`18.76 ms`**、`OmniSwitchboard` 150 设备分发 **`1.23 ms`**；HAP + Matter 双桥 150 设备并发增量内存仅 **`+8.62 MB`**；Gemini Home 状态图压缩率 **`88.34%`**（真实 537 设备 HA 环境实测 **`89.21%`**），高频本地指令快筛平均 **`216.6 µs`**。
* **精简包体与原生微内核**：内置纯 Rust 无 GIL 原生微内核 `unihome_core`（按模块 Cargo Feature 裁剪，含 `.rodata` 只读规格索引 + BLE Mesh / Crypto / Media / HAP / Matter / Gemini 引擎），提供单架构精简 zip（`linux-x86_64-musl`、`linux-aarch64-musl`、`darwin-arm64` 等）及含全 6 架构 `.abi3.so` 的 HACS / 市场通用包 `unihome.zip`。
* **工程规模与全量测试**：**`41.4 万+`** 行源码（`1,189` 个文件）、**`5,655+`** 项自动化单元与集成测试、`ruff` 静态检查、`hassfest` / `hacs` 校验与实时 HA 零阻塞告警校验。

### 高频问答精选（FAQ）

> 更多问题与完整排错步骤（22 项实操 QA），请查阅 **[完整常见问题解答 docs/FAQ.md](docs/FAQ.md)**。

<details>
<summary><strong>1. 同时运行官方 <code>xiaomi_home</code> 和 UniHome 会云端互踢掉线吗？</strong></summary>

不会互踢。UniHome 会为当前安装生成独立的 `mqtt_client_uuid`，不会抢占 `xiaomi_home` 的云端 MQTT Client ID。待迁移验证稳定后，可使用「切换助理」无损停用旧集成以免 HA 中实体重复。
</details>

<details>
<summary><strong>2. 已经装了 UniHome，还需要单独装 <code>esphome-xiaomi-mesh</code> 或 <code>zhonghong-local</code> 吗？</strong></summary>

**不需要。** UniHome 已经原生内置了同源的 ESPHome BLE Mesh 代理池与中弘 VRF 直连引擎；仅当你不需要 UniHome、只想极简单独使用其中某一项功能时，才安装对应的专项仓库。
</details>

<details>
<summary><strong>3. 多家庭有同名房间（例如都有「客厅」）或者海尔等多生态设备分到「未归属」怎么办？</strong></summary>

在设备卡片 → **设备设置** 的 **「家庭 - 所在房间」** 中直接选择如 `家A - 客厅`（多生态设备亦可手动指定 **所属家庭**），即可同时同步家庭归属与 HA 区域；在设备页右上角 **「配置」** 弹窗中可设置 **默认显示家庭** 及按 `家庭 - 房间` 独立排序。
</details>

<details>
<summary><strong>4. 宿主机开启 Clash Verge / TUN / Fake-IP 后 WebRTC 视频黑屏或一直转圈？</strong></summary>

UniHome 已在调起 `go2rtc` 时自动剥离代理环境变量，并屏蔽 `198.18.0.0/15` Fake-IP 与 `utun*`/`tun*` 虚拟候选地址，仅绑定物理局域网网卡 IPv4 并支持冷启动自动重试。
</details>

<details>
<summary><strong>5. 广东 / 广西 / 云南 / 贵州 / 海南地区怎么查电费？提示 <code>cached bad password</code> 怎么办？</strong></summary>

上述五省区请在 **UniHome → 能源** 顶部切换至 **「南方电网 (CSG)」**（支持扫码/短信登录）。若国网遇到 `cached bad password`，升级至最新版后在能源页重新点击保存即可自动清除缓存并恢复同步。
</details>

<details>
<summary><strong>6. 米家灯组（如 <code>mijia.light.group3</code>）走多模网关本地调光没反应？灵动开关总把灯组按不同步？</strong></summary>

米家云端虚拟灯组会自动跳过无效的本地多模网关通道；如果希望本地毫秒级群控并防止墙壁灵动开关弹跳导致状态分叉，建议在 UniHome 设备页创建 **本地灯组** 并开启 **联合开关同步（`sync_on_off`）** 与 **在 HA 中隐藏成员实体（`hide_members`）**。
</details>

### 安全、文档与许可

#### 安全原则

* **Root 操作显式确认**：绝不会后台自动 Root 网关，所有操作必须先生成演练计划并手动输入确认词才会执行。
* **零网络侵扰**：UniHome 不会在局域网广播 mDNS 伪装小米中枢，不抢占原生主中枢地位。
* **全链路凭据脱敏**：所有日志、诊断包与前端快照自动遮蔽 `token`、密码、`localKey` 与蓝牙 `bindkey`。

#### 完整文档索引

| 文档 | 内容说明 |
| --- | --- |
| **[安装与部署手册](docs/INSTALL.md)** | HACS / Marketplace、Releases 手动解包、运行模式选择、5 项安装自检与完整卸载 |
| **[实战教程](docs/TUTORIAL.md)** | 多家庭管理、本地灯组同步、硬件中枢直连、BLE Mesh 自愈、多生态直连、WebRTC、能源、AI 与无感迁移 |
| **[常见问题 FAQ](docs/FAQ.md)** | 22+ 高频场景答疑与故障排查手册 |
| **[系统架构](docs/ARCHITECTURE.md)** | 分层设计、TransportRouter 契约与性能/安全边界 |
| **[面板设计](docs/ui.md)** · **[性能优化](docs/perf.md)** | 前端无构建架构、体积预算与性能基准 |
| **[对比 `ha_xiaomi_home`](docs/VS_XIAOMI_HOME.md)** · **[功能清单](docs/PARITY.md)** | 与官方集成逐项功能对比及对齐矩阵 |
| **[小爱语音桥](docs/xiaoai-bridge.md)** · **[独立守护进程](unihome/daemon/README.md)** | 小爱语音接管协议与脱离 HA 独立运行方案 |
| **[完整更新日志](CHANGELOG.md)** · **[问题反馈 Issues](https://github.com/elvin-li/unihome/issues)** | 版本迭代细节与故障报告入口 |

#### 来源与许可

| 来源 / 参考项目 | UniHome 使用/借鉴部分 | 许可方式 |
| --- | --- | --- |
| [AlexxIT/XiaomiGateway3](https://github.com/AlexxIT/XiaomiGateway3) | Root 网关接入、Zigbee/BLE/Mesh 解码库 | MIT（部分源码位于 `third_party/xg3/`） |
| [al-one/hass-xiaomi-miot](https://github.com/al-one/hass-xiaomi-miot) | MIoT Spec 映射与自定义规则 | Apache-2.0（部分源码位于 `third_party/miot/`） |
| [XiaoMi/ha_xiaomi_home](https://github.com/XiaoMi/ha_xiaomi_home) | 云端 OAuth、云端 MQTT 与中枢本地链路协议规范 | 净室实现，未复制源码 |
| [enapt/haismart-local](https://github.com/enapt/haismart-local) / [heyuhang0/haier-local](https://github.com/heyuhang0/haier-local) | 海尔 uSS v2 / UDISCOVERY / `devLocalkey` 协议规范参考 | MIT 协议参考，净室重写于 `unihome/platforms/haier/` |
| [elvin-li/xiaomihub](https://github.com/elvin-li/xiaomihub) | 本地备用中枢与 BLE / Mesh 2.0 网关联动 | 自有 |

**许可协议**：本项目保留所有权利，仅限个人非商业使用，未经授权禁止复制、修改、再分发或商业使用（详见 [LICENSE](LICENSE)）；`third_party/` 目录下的第三方组件沿用其原开源许可。
