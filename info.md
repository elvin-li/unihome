# UniHome

**本地优先、亚 5 毫秒响应**的小米 / MIoT 与多生态全屋智能 Home Assistant 集成。一个集成、一个原生侧边栏面板、一次扫码完成配置。

Local-first, sub-5ms Home Assistant integration for Xiaomi / MIoT and multi-ecosystem smart homes. One integration, one sidebar panel, one QR scan to set up.

## 核心亮点 / Highlights

* **本地多路选优 + 中枢直连**：聚合 `xiaomihub`、已 Root 网关、米家中枢（支持 `<5 ms` 内存直连 / SSH 隧道）、`miio LAN` 与云端兜底，自动按实时 `p50` 延迟选优切换。
* **多生态零开销 & 大家电直连**：内置海尔 uSS v2（`TCP 56800`）、中弘 VRF 中央空调、ESPHome 无冲突实体接管，以及 Thread / Zigbee / Aqara / Matter / HomeKit / BLE / 国网与南网电费统计。
* **米家同款四合一弹窗**：支持设备控制、功能设置（直调未启用实体高级参数）、状态日志、通用改名与分区。
* **AI 控家与无感切换回滚**：内置自然语言控家与规则编译、小爱语音播报，以及兼容 6 大旧集成的 SHA-256 校验一键迁移/回滚助理。

安装后在「设置 -> 设备与服务 -> 添加集成」搜索 **UniHome** 即可开始。
After installation, go to **Settings -> Devices & services -> Add integration** and search for **UniHome**.
