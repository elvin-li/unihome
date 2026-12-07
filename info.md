# UniHome — 全屋多生态本地统一控制

**本地优先、亚 5 毫秒响应、零外部三方库依赖**的全屋多生态 Home Assistant 集成。原生直连小米 / MIoT、格力、美的（含 VRF 线控）、大金、奥克斯 / 博联、涂鸦、绿米 Aqara、海尔 uSS 与中弘 VRF 中央空调；一个集成、一个原生侧边栏面板、一键局域网发现与控制。

Local-first, sub-5ms, zero-3P-library multi-ecosystem Home Assistant integration supporting Xiaomi / MIoT, Gree, Midea (incl. VRF wired panel), Daikin, AUX / Broadlink, Tuya Local, Aqara, Haier uSS, and ZhongHong VRF.

## 核心亮点 / Highlights

* **本地多路选优 + 中枢直连**：聚合 `xiaomihub`、已 Root 网关、米家中枢（支持 `<5 ms` 内存直连 / SSH 隧道）、`miio LAN` 与云端兜底，自动按实时 `p50` 延迟选优切换。
* **多品牌零三方库原生局域网直连**：内置**格力 (UDP 7000)**、**美的 V2/V3 & 171PNL01 VRF**、**大金 (HTTP/SkyFi)**、**奥克斯 / 博联 (UDP 80)**、**涂鸦本地 (TCP 6668 v3.1–v3.5)**、**绿米 Aqara (UDP 4321 whois)**、**海尔 uSS v2 (TCP 56800)** 与**中弘 VRF**，支持扫描发现、免密一键接入与 HA 已有 `localKey` 导入。
* **米家同款四合一弹窗**：支持设备控制、功能设置（直调未启用实体高级参数）、状态日志、通用改名与分区。
* **AI 控家与无感切换回滚**：内置自然语言控家与规则编译、小爱语音播报，以及兼容 6 大旧集成的 SHA-256 校验一键迁移/回滚助理。

安装后在「设置 -> 设备与服务 -> 添加集成」搜索 **UniHome** 即可开始。
After installation, go to **Settings -> Devices & services -> Add integration** and search for **UniHome**.
