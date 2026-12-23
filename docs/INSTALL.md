# UniHome 详细安装与部署手册 / Installation Guide

[中文](#中文安装指南) | [English](#english-installation-guide)

---

## 中文安装指南

### 1. 运行环境要求

| 检查项 | 要求说明 |
| --- | --- |
| **Home Assistant 版本** | **Home Assistant `2026.9.0` 或更高版本**（内置 Marketplace 一键入口支持 HA `2026.11+`） |
| **系统架构** | HAOS / Container / Core / Supervised 均可（不限 ARM64 / x86_64） |
| **外部三方依赖** | 核心运行时仅需 HA 内置自带的标准库与 `cryptography` / `aiohttp`（仓库 `manifest.json` 零额外 PyPI 强制安装；`unihome.zip` 发布包已内嵌核心库） |
| **配置条目限制** | 单配置条目（`single_config_entry: true`），所有家庭、账号与多品牌设备均在同一个 UniHome 面板内统一管理 |

> **提示**：如果你只是想在无蓝牙、无小米网关的场景下**单独**接入小米 BLE Mesh / 蓝牙传感器，可改用轻量的 [ESPHome Xiaomi Mesh](https://github.com/elvin-li/esphome-xiaomi-mesh)；如果你需要全屋多品牌直连、视频、电网、AI 控家与中枢多路路由，**安装 UniHome 一个集成即可**（UniHome 已原生内置同源 ESPHome BLE Mesh 代理池与多生态接入，无需同时安装两个同类 Mesh 集成）。

---

### 2. 安装方式选择

#### 方式一：HACS / Home Assistant `2026.11+` 内置市场（推荐，支持自动更新）

1. **一键跳转添加仓库**：点击下方按钮直接打开 Home Assistant 的自定义仓库对话框：

   [![Open Marketplace Repository on My Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=elvin-li&repository=unihome&category=integration)

2. **手动添加仓库**（若不使用跳转链接）：
   - 打开 Home Assistant **设置 → 市场（Marketplace）** 或 **HACS**。
   - 点击右上角 **`⋮` 菜单 → 自定义存储库（Custom repositories）**。
   - 仓库地址填入：`https://github.com/elvin-li/unihome`
   - 类别选择：**集成（Integration）**，点击添加。
3. 在列表搜索 **`UniHome`** 并下载最新版本（自动拉取精简打包的 `unihome.zip`）。
4. **重启 Home Assistant**，使自定义集成代码生效。

#### 方式二：GitHub Releases 手动安装（无 HACS 环境）

1. 前往 [GitHub Releases](https://github.com/elvin-li/unihome/releases) 下载最新版本的 **`unihome.zip`**（切勿直接下载 GitHub 自动生成的 `Source code (zip)`，发布包 `unihome.zip` 已完成 `_lib` 打包与体积压缩）。
2. 解压到 Home Assistant 配置目录下的 `custom_components/unihome/`：
   ```text
   config/
   └── custom_components/
       └── unihome/
           ├── __init__.py
           ├── manifest.json
           ├── config_flow.py
           ├── _lib/
           └── ...
   ```
   > **注意**：确保 `manifest.json` 直接位于 `config/custom_components/unihome/manifest.json`，不要多套一层文件夹。
3. **重启 Home Assistant**。

#### 方式三（可选）：独立后台守护进程 / Docker / HAOS Add-on

如果你需要在不依赖 Home Assistant Core 进程的情况下以独立守护进程（HTTP JSON API `:8099` + MQTT Discovery）运行 UniHome 核心，可参阅 [daemon/README.md](../unihome/daemon/README.md)。绝大多数家用推荐直接使用方式一或方式二的 HA 原生集成。

---

### 3. 首次添加与初始化向导

重启 Home Assistant 后：

1. 点击一键添加按钮，或手动进入 **设置 → 设备与服务 → 添加集成 → 搜索 `UniHome`**：

   [![Add Integration to My Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=unihome)

2. 在配置流选择运行模式：
   - **云端 + 本地（推荐）**：支持随后在面板内用米家 App 扫码一次同步设备、家庭、房间、`miio token`、蓝牙 `bindkey` 与中枢证书；日常控制依然**严格本地优先**，云端仅用于冷启动建表与兜底。
   - **仅本地（`Local only`）**：完全不连接小米云账号，适合只用 `xiaomihub`、局域网 `miIO`、多品牌暖通大家电（海尔/格力/美的/中弘/博西/TP-Link/Shelly/Hue 等）、ESPHome 或标准 SIG BLE Mesh 的纯内网环境。
   - 同页可选勾选 **启用 ESPHome 接管/发现（`enable_esphome`）**（默认开启）。
3. 提交后左侧边栏会出现 **`UniHome`** 原生面板图标。
4. 若选择了「云端 + 本地」，进入左侧边栏 **UniHome → 高级 → 云账号**：
   - 确认服务器区域（中国大陆保持默认 `cn`）；
   - 点击生成二维码，使用 **米家 App** 扫描授权（扫码若受限可点击同页 OAuth 授权链接完成登录）。

![扫码登录](ui/cloud-qr.png)

---

### 4. 安装后 5 项快速自检

1. **侧边栏面板可见**：点击左侧 `UniHome` 能正常加载「设备 / 链路健康 / 多生态 / 能源 / AI / 高级」标签页，无空白报错。
2. **房间与区域同步**：在「设备」页看到米家家庭与房间（多家庭环境请见 [实战教程](TUTORIAL.md)）。
3. **本地链路命中**：打开「链路健康」总览，确认本地中枢（`xiaomihub` / `central_mips` / `gateway_root` / `miio_lan`）处于就绪状态。
4. **多生态零开销**：打开「多生态」页可按需扫描/添加海尔、格力、美的、中弘、博西、摄像头 WebRTC 等，闲置不轮询。
5. **实体无警告**：检查 Home Assistant「设置 → 系统 → 日志」，确认无阻塞警告或迁移冲突。

---

### 5. 可选 `configuration.yaml` 高级覆盖（启动时读取，不写入 `.storage`）

UniHome 默认通过 UI 面板完成全部配置；如需为 **AI 目录预算** 或 **实验性功能开关** 设置只读 YAML 覆盖，可在 `configuration.yaml` 顶层添加可选的 `unihome:` 段（仅接受以下白名单键，未知键会被忽略或拒绝；启动时叠加到内存视图，**绝不会**写入 `entry.options` 或 `.storage`，移除某键后重启即回退到已保存值或默认值）：

```yaml
unihome:
  ai:
    catalog_max_devices: 60          # 默认 60（范围 1..500）
    catalog_max_chars: 24000         # 默认 24000（范围 256..1000000）
    catalog_max_chars_per_device: 0  # 默认 0 = 关闭（范围 0..64000）
    catalog_max_props_per_device: 16 # 默认 16（范围 1..128）
    catalog_sensors_first: false     # 默认 false；true = 传感器优先于控制属性
    plan_max_actions: 64             # 默认 64（范围 1..500）；单次 AI 计划允许的最大动作数
  features:
    primary_labels: false            # 默认 false
    fridge_card: false               # 默认 false
    ai_direct_label: false           # 默认 false；仅当同时给 HA 设备打上 ai_direct 标签时跳过风险确认（永不绕过门锁禁止解锁）
    feature_settings_as_config: false # 默认 false
```

---

### 6. 升级、备份与卸载

- **日常升级**：在 HACS / Marketplace 点击更新后重启 HA；手动安装只需用新版 `unihome.zip` 覆盖 `custom_components/unihome/` 后重启。所有已保存的账号凭据、设备名称、房间偏好与多生态配置保存在 HA `.storage` 与 ConfigEntry 中，升级不会丢失。
- **备份建议**：如正准备从 `xiaomi_home` / `xiaomi_miot` / `xiaomi_gateway3` 等旧集成迁移，务必先在 **UniHome → 高级 → 切换助理** 执行一次预演并保留自动生成的 **SHA-256 快照**。
- **完整卸载**：
  1. 若通过「切换助理」迁移过旧集成且需要还原，请先在迁移页点击「回滚」。
  2. 进入 **设置 → 设备与服务 → UniHome → 删除**。
  3. 在 HACS 移除仓库（或手动删除 `config/custom_components/unihome/` 目录）并重启 Home Assistant。

---

## English Installation Guide

### 1. Prerequisites

* **Home Assistant `2026.9.0` or newer** (HA `2026.11+` supports built-in Marketplace one-click links).
* **Zero extra PyPI installation** in the repository manifest (`requirements: []`); the release `unihome.zip` bundles `_lib/unihome` cleanly.
* **Single config entry**: All Xiaomi accounts, multi-home filters, BLE Mesh proxies, and 16+ LAN ecosystems live inside one unified sidebar panel.

### 2. Installation Options

#### Option A: HACS / HA Marketplace (Recommended)

1. Click [![Open Marketplace Repository on My Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=elvin-li&repository=unihome&category=integration), or manually add `https://github.com/elvin-li/unihome` as a **Custom Repository** (category: **Integration**) inside **Settings -> Marketplace** / **HACS**.
2. Search **UniHome**, download the latest release, and restart Home Assistant.

#### Option B: Manual Installation from Releases

1. Download **`unihome.zip`** from [GitHub Releases](https://github.com/elvin-li/unihome/releases).
2. Extract it into `config/custom_components/unihome/` so `manifest.json` sits directly inside `custom_components/unihome/manifest.json`.
3. Restart Home Assistant.

### 3. Initial Setup

1. Click [![Add Integration to My Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=unihome) or go to **Settings -> Devices & services -> Add integration -> UniHome**.
2. Select **Cloud + Local** (recommended) or **Local only**.
3. Open **UniHome -> Advanced -> Cloud account** in the sidebar, verify your region (`cn`, `de`, `i2`, `ru`, `sg`, `us`), and scan the QR code with the **Mi Home** app (or use the built-in OAuth fallback).

### 4. Optional `configuration.yaml` Advanced Overrides (Read at Startup Only)

UniHome is configured through the UI panel by default. Optionally, you may define a top-level `unihome:` block in `configuration.yaml` to override AI catalog budgets or opt-in feature flags. Only the allowlisted keys below are accepted; overrides are overlaid in memory at startup and are **never** written to `entry.options` or `.storage`. Removing a key and restarting falls back to the stored option or default value:

```yaml
unihome:
  ai:
    catalog_max_devices: 60           # default 60 (range 1..500)
    catalog_max_chars: 24000          # default 24000 (range 256..1000000)
    catalog_max_chars_per_device: 0   # default 0 = disabled (range 0..64000)
    catalog_max_props_per_device: 16  # default 16 (range 1..128)
    catalog_sensors_first: false      # default false; true = sensors before controls
    plan_max_actions: 64              # default 64 (range 1..500); maximum actions in one AI plan
  features:
    primary_labels: false             # default false
    fridge_card: false                # default false
    ai_direct_label: false            # default false; skips risk confirm ONLY when device also has HA label "ai_direct" (never bypasses lock-unlock prohibition)
    feature_settings_as_config: false # default false
```

### 5. Upgrade & Uninstall

* **Upgrade**: Update through HACS / Marketplace (or overwrite `custom_components/unihome/` with the new `unihome.zip`) and restart Home Assistant.
* **Uninstall**: Remove the UniHome entry under **Settings -> Devices & services**, uninstall from HACS (or remove `custom_components/unihome/`), and restart Home Assistant.
