# UniHome

本地优先、低延迟的小米 / MIoT 智能家居集成。一个集成、一个侧边栏页面、一次扫码完成设置。

Local-first, low-latency Xiaomi / MIoT control for Home Assistant. One integration, one sidebar panel, one QR scan to set up.

## 特点 / Highlights

* **本地优先 / Local first**: 命令走最快且健康的路径,失败时自动切换。 Each command takes the fastest healthy path and falls back by itself.
* **一次扫码 / One QR scan**: 用米家 App 扫码登录,设备和房间自动导入。 Scan with the Mi Home app; devices and rooms are imported.
* **一个面板 / One panel**: 房间 -> 设备卡片,每张卡片显示走的是「本地」还是「云端」。 Rooms and device cards, each with a "local" or "cloud" badge.
* **不会自动改设备 / Never touches devices on its own**: 刷机类操作先展示计划,输入确认词后才执行。 Root plans are shown first and run only after you type the confirm word.

安装后在「设置 -> 设备与服务 -> 添加集成」里搜索 UniHome。
After install, add it under Settings -> Devices & services -> Add integration -> UniHome.
