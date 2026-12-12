// Lazy-loaded multi-protocol hub, ESPHome, appliances, Haier, cameras, and Matter/Google bridge view.
import {
  bannerHtml,
  busyCall,
  COMMON_STATE_ZH,
  copyText,
  detailsBox,
  detailsCss,
  dotPill,
  draftOr,
  esc as _esc,
  fieldHtml,
  fmtFloat,
  fmtIsoFinishTime,
  fmtOptionLabel,
  fmtScaledValUnit,
  fmtUnit,
  fmtUptime,
  hasValState,
  isZhLang,
  lazyDraft,
  loadingMarkup,
  NO_AUTO,
  openMoreInfo,
  opt,
  pickLocale,
  startHaWebRtc,
  stopAllHaWebRtc,
  stopHaWebRtc,
  swRow,
  syncHaWebRtcVideo,
} from "./view-utils.js";

const MB_DOMAINS = [
  "light", "switch", "climate", "cover", "fan", "lock", "sensor", "binary_sensor",
  "media_player", "vacuum", "humidifier", "valve", "button", "scene", "script",
];

const L = {
  zh: {
    zero_banner: "零常驻架构：所有外部协议复用 HA 内存注册表（零后台轮询 / 零额外常驻端口），关闭即零开销，仅点击「探测」时发起 2.5s 内单次校验。",
    tab_all: "全部生态",
    tab_protocols: "协议中心",
    tab_esphome: "ESPHome",
    tab_appliances: "大家电",
    tab_cameras: "安防摄像",
    tab_bridge: "Apple / Google / Matter 桥接",
    proto_title: "多协议零开销接入中心",
    proto_hint: "统一纳管 Thread / Zigbee / Aqara / Matter / HomeKit / BLE / 局域网开放协议，按需配置、即时生效、不重启 MIoT 主栈。",
    enabled_on: "已启用",
    enabled_off: "已关闭",
    ha_detected: "已接入 HA",
    proto_disabled_msg: "已关闭：零扫描、零聚合、零资源占用。",
    config_btn: "配置与按需探测",
    probe: "即时探测",
    save: "保存",
    refresh: "刷新",
    connect: "连接",
    disconnect: "断开",
    connected: "已连接",
    idle: "未连接",
    turn_on: "开启",
    turn_off: "关闭",
    power_on: "打开",
    power_off: "关闭",
    disabled_badge: "已关闭",
    entities: "项实体",
    devices: "台设备",
    more_devices: "展开其余设备",
    probe_ok: "连通正常",
    probe_fail: "未连通 / 未发现",
    hubs_discovered: "已发现网关",
    running: "运行中",
    esp_title: "ESPHome 节点管理",
    esp_hint: "保持长连接实时同步 280+ 实体（完全替代独立 ESPHome），支持在线 OTA 刷机与核心升级。",
    esp_enabled: "启用内置 ESPHome 节点管理（关闭后零连接/零占用，适合低配 ARM 盒子或独立 ESPHome 用户）",
    esp_disabled_hint: "内置 ESPHome 已关闭：UniHome 不建立任何 ESPHome 连接、不扫描 YAML、不调用 ESPHome CLI，适合低内存 ARM 盒子（N1 / 树莓派等）或继续使用独立 ESPHome。",
    esp_arm_hint: "提示：轻量长连接控制（aioesphomeapi）在 ARM 盒子上可低占用运行；但本机 OTA 固件编译较耗内存，1GB 以下 ARM 盒子建议仅做控制或关闭此项。",
    yaml_dir: "YAML 配置目录",
    yaml_ph: "例如配置文件夹下 esphome/config",
    idle_ttl: "休眠阈值(秒)",
    persistent: "保持持续连接（开启后替代独立 ESPHome）",
    ota_update: "OTA 升级",
    upgrade_core: "升级 ESPHome 核心",
    esp_scan: "扫描局域网 ESPHome 模块",
    esp_cand_title: "发现的 ESPHome 节点",
    esp_add_btn: "添加节点",
    esp_add_quick: "添加到 UniHome",
    esp_added: "已纳管",
    esp_remove: "移除",
    esp_ble_proxy: "蓝牙代理",
    esp_mesh_adv: "Mesh 0x2A",
    esp_add_title: "手动添加 ESPHome 节点（兼容无本地 YAML 的独立设备）",
    esp_yaml_title: "YAML 配置管理（轻量读写 / 模板新建 / 语法校验）",
    esp_yaml_refresh: "刷新列表",
    esp_yaml_new: "新建配置",
    esp_yaml_file: "文件名 (如 living-sensor.yaml)",
    esp_yaml_tpl: "配置模板",
    esp_yaml_create: "创建并编辑",
    esp_yaml_edit: "编辑",
    esp_yaml_validate: "校验配置",
    esp_yaml_close: "关闭编辑器",
    esp_yaml_none: "当前目录暂无 YAML 配置文件。",
    esp_yaml_secret: "密钥已保护",
    esp_yaml_inc: "公共模板",
    esp_yaml_valid_ok: "配置校验通过",
    esp_yaml_valid_fail: "配置校验失败",
    esp_upgrade_ok: "ESPHome 核心已就绪：",
    esp_refreshed: "已刷新 ESPHome 状态",
    no_esp: "未发现 ESPHome 节点，可在下方填写 YAML 目录或扫描/添加局域网模块。",
    appliances_title: "大家电生态（博世 / 三星 / 海尔）",
    app_sources_hint: "博世/西门子 (Home Connect) 与三星 (SmartThings) 采用官方 OAuth2 回调授权，请点击右侧按钮在 Home Assistant 中添加官方集成，添加后会自动汇总到此处；海尔/卡萨帝可直接在下方登录智家云端或配置本地直连。",
    app_hc_name: "博世 / 西门子 (Home Connect)",
    app_st_name: "三星 (SmartThings)",
    app_haier_name: "海尔 / 卡萨帝 (uHome)",
    app_hc_add: "添加 Home Connect",
    app_st_add: "添加 SmartThings",
    app_haier_desc: "下方直接登录或 UDP 扫描直连",
    app_ready: "已接入",
    app_via_ha: "通过 HA 添加",
    ble_title: "蓝牙生态（BTHome / Xiaomi BLE）",
    no_ble: "暂无外部蓝牙生态设备（支持 BTHome / Xiaomi BLE，UniHome 内部亦原生解码）。",
    haier_cloud_title: "海尔智家云账号（自动同步局域网与 localKey）",
    haier_logged_in: "已登录",
    haier_logged_out: "未登录",
    haier_user: "海尔账号（手机号 / 邮箱）",
    haier_pass: "密码（仅登录换取令牌，不落盘）",
    haier_rtok: "refresh_token（可选）",
    haier_atok: "access_token（可选）",
    haier_app_src: "客户端来源",
    haier_login: "登录并同步",
    haier_sync: "同步云端与密钥",
    haier_discover: "UDP 7083 局域网扫描",
    haier_logout: "退出登录",
    haier_disc_found: "局域网扫描结果",
    haier_apply: "填入表单",
    haier_lan_title: "海尔本地直连 (uHome TCP 56800)",
    haier_name: "设备名称（可选）",
    haier_host: "设备 IP",
    haier_port: "端口",
    haier_mac: "MAC / Device ID（可选）",
    haier_key: "AES 密钥（留空保留/明文）",
    haier_model: "型号",
    haier_probe: "本地探测",
    haier_save: "保存直连",
    haier_new: "新建设备",
    haier_edit: "编辑",
    haier_del: "删除",
    haier_ok: "探测成功",
    tab_lan_brands: "多品牌直连",
    lan_title: "多品牌局域网直连中心 (零云端 / 零三方依赖)",
    lan_hint: "内置格力、美的(含VRF线控)、大金、奥克斯/博联、涂鸦、博西家电、TP-Link、Shelly、Yeelight、WiZ 与 Philips Hue 局域网协议栈；支持主动扫描、免密设备一键直连、Hue 按键配对与 HA 密钥导入。",
    lan_scan: "扫描局域网",
    lan_connect_ready: "一键接入免密设备",
    lan_import_ha: "从 HA 导入密钥",
    lan_disc_title: "扫描发现与 HA 候选项",
    lan_cfg_title: "已配置设备",
    lan_form_title: "手动添加 / 探测设备",
    lan_brand: "品牌协议",
    lan_host: "设备 IP",
    lan_port: "端口",
    lan_name: "设备名称（可选）",
    lan_dev_id: "Device ID / CID（涂鸦/美的必填）",
    lan_mac: "MAC（可选）",
    lan_username: "用户名（Tapo/Shelly 可选）",
    lan_password: "密码（Tapo KLAP / Shelly 认证）",
    lan_token: "Token（美的 V3 可选）",
    lan_key: "Key / localKey（Hue/涂鸦/博西留空保留）",
    lan_hue_pair: "按桥接器按键配对",
    lan_hue_paired: "Hue 桥接器配对成功",
    lan_ver: "协议版本",
    lan_model: "型号（可选）",
    lan_add: "直连加入",
    lan_fill: "填入表单",
    lan_probe: "本地探测",
    lan_save: "保存直连",
    lan_new: "清空表单",
    lan_edit: "编辑",
    lan_del: "删除",
    lan_ready: "免密可直连",
    lan_need_key: "需补充密钥",
    lan_configured: "已配置",
    lan_ha_cred: "HA 含密钥可导入",
    lan_none: "尚未配置多品牌局域网设备，点击「扫描局域网」自动发现。",
    lan_online: "在线",
    lan_probe_ok: "探测成功",
    no_appliances: "暂无已接入大家电（支持 Home Connect / SmartThings / Haier）。",
    cameras_title: "安防摄像（WebRTC 无损直通 · G2H · G2H Pro · 猫眼 · ONVIF）",
    no_cameras: "暂无已接入摄像头实体（可通过下方零轮询引擎接入 G2H / G2H Pro / ONVIF / RTSP / 小米猫眼）。",
    cam_open: "打开原生播放器",
    cam_webrtc_play: "WebRTC 实况直通",
    cam_webrtc_stop: "停止推流",
    cam_subdevices: "关联网关子设备",
    vid_engine_idle: "按需引擎：空闲休眠中 (0 MB 内存 · 0 后台拉流)",
    vid_engine_live: "按需引擎：Unix Socket 直通中 · 无端口暴露 · 零视频转码",
    vid_hibernate: "立即休眠引擎",
    vid_sources_title: "无损直通源管理（Aqara G2H 纯内存 · G2H Pro · TP-Link / ONVIF · RTSP）",
    vid_g2h_badge: "Apple HomeKit 安全共存 · 纯内存 /tmp/out 免刷机",
    vid_g2h_enable: "激活内存 RTSP (:554)",
    vid_g2h_restore: "恢复原厂内存进程",
    vid_probe: "测试连通",
    vid_save_enable: "启用直通实体",
    vid_add_title: "手动添加 RTSP / 萤石 EZVIZ / TP-Link / ONVIF 摄像头",
    vid_ezviz_guide: "萤石局域网直通：在「萤石云视频 App → 设备设置 → 局域网实时预览」开启开关；用户名填 admin，密码为机身底部/App 内 6 位大写验证码；默认双码流 /Streaming/Channels/101 + 102 自动适配 H.265/H.264 无损 WebRTC。",
    vid_xm_title: "米家摄像头 / 智能猫眼 / 视频门锁 P2P 授权",
    vid_xm_hint: "采用独立视频会话密钥（与主账号 OAuth 及中枢证书完全隔离），点击播放才按需唤醒建连，待机零耗电。",
    vid_xm_ready: "小米视频 P2P 密钥已就绪",
    vid_xm_missing: "尚未绑定小米视频 P2P 授权（查看猫眼/米家摄像头实况需扫码一次）",
    vid_xm_qr: "生成米家扫码二维码",
    vid_xm_poll: "检查扫码状态",
    vid_xm_logout: "清除视频 P2P 授权",
    vid_scan: "扫描局域网摄像头",
    vid_pro_guide: "G2H Pro / G3 机身 8554 端口使用系统动态密钥（Aqara App 不显示该密码）；开启机身 Telnet (:23) 后点击播放即可自动读取密钥无损直通（零闪存修改、不影响苹果 HomeKit）。若为 G5 Pro 等在 App 内提供 RTSP 账号密码的机型，可直接填入下方。",
    vid_g2h_unrooted: "HomeKit 正常 · 未开启 Telnet Root（当前为原厂未解锁固件，无法写入内存 RTSP）",
    vid_g2h_ready_root: "Telnet Root 已就绪 · 可一键激活内存 RTSP (:554)",
    vid_pro_port_open: "8554 已就绪 · 开启 Telnet (:23) 可自动取密",
    vid_cfg_drawer: "接入与码流设置",
    vid_disable: "停用直通",
    media_play: "播放",
    media_pause: "暂停",
    hk_guide_title: "无损低延迟架构说明（HomeKit 安全共存）",
    hk_guide_steps: [
      "G2H（如 2.2.8）：仅在 tmpfs 内存中将闲置 miio_task 槽位切为 rtsp_task 并关闭红外闪烁检查，homekit_task、HKSV 与闪存固件完全保持原样。",
      "G2H Pro / G3：开机 Telnet 后只读获取系统动态 8554 LIVE555 RTSP 密钥（/1080p、/720p），无需填密码即可与苹果家庭无损共存；G5 Pro 等可直接填入 App 显示的账号密码。",
      "内建隔离 go2rtc (>= 1.9.15) 与原生 HA hass: WebRTC 通道按需休眠唤醒；智能猫眼 / 视频门锁空闲时 0 电池唤醒，仅点击「实况直通」时瞬间唤醒并直通，关闭即休眠。",
    ],
    mb_hint: "复用本地 HAMH / Matterbridge 或 HA 原生 Google Assistant，将 UniHome 及 HA 实体按 Matter 1.3 簇映射暴露给 Google Home / Apple Home / Alexa。",
    mb_enable: "启用 Matter / Google Home 桥接管理",
    mb_zero_hint: "已关闭：零定时任务、零外部请求、零内存占用；仍可先点击「自动探测本机 / HAOS 插件」检查本地服务。",
    mb_detect: "自动探测本机 / HAOS 插件",
    mb_detect_none: "未探测到可用的 HAMH / Matterbridge HTTP 服务。",
    mb_backend: "桥接后端",
    mb_url: "桥接服务地址",
    mb_token: "认证令牌（留空保留已存，绝不回显）",
    mb_token_saved: "已存令牌",
    mb_token_clear: "清除已存令牌",
    mb_name: "桥接名称",
    mb_port: "Matter 端口",
    mb_country: "国家代码",
    mb_passcode: "配对密码 (Passcode)",
    mb_disc: "识别码 (Discriminator)",
    mb_project: "Google GCP Project ID（可选）",
    mb_probe: "连接探测",
    mb_pair_title: "Matter 1.3 扫码配对与远端桥接实例",
    mb_manual_code: "11 位手动配对码",
    mb_qr_payload: "QR 载荷",
    mb_create: "创建桥接",
    mb_update: "更新过滤规则",
    mb_start: "启动",
    mb_stop: "停止",
    mb_restart: "重启",
    mb_delete: "删除",
    mb_commissioned: "已配对",
    mb_uncommissioned: "待配对",
    mb_filter_title: "15 域实体过滤与 Matter 簇实时预览",
    mb_filter_mode: "过滤模式",
    mb_mode_include: "仅包含所选 (Include)",
    mb_mode_exclude: "排除所选 (Exclude)",
    mb_mode_all: "全部支持域 (All)",
    mb_areas: "区域过滤（逗号分隔）",
    mb_labels: "标签过滤（逗号分隔）",
    mb_inc_ents: "强制包含实体 ID（逗号分隔）",
    mb_exc_ents: "强制排除实体 ID（逗号分隔）",
    mb_merge_comp: "自动合并同设备伴生传感器（温湿度 / 电量 / 功率）",
    mb_expose_unavail: "包含不可用 (unavailable) 实体",
    mb_preview: "预览 Matter 簇映射",
    mb_matched: "匹配实体",
    mb_endpoints: "Matter 端点",
    mb_merged: "合并伴生传感器",
    mb_native_title: "Home Assistant 原生集成状态",
    mb_ha_matter: "HA 原生 Matter",
    mb_ha_ga: "HA Google Assistant",
    mb_google_sync: "同步设备到 Google Home (request_sync)",
    mb_sync_ok: "已触发 Google Assistant 设备同步",
    mb_sync_unavail: "HA 未配置 google_assistant.request_sync 服务",
    mb_export_title: "配置导出（HAMH / Matterbridge / Google Assistant YAML）",
    mb_copy: "复制配置",
    mb_copied: "已复制",
    br_refresh: "刷新桥接概览",
    br_status_apple: "Apple Home",
    br_status_google: "Google Home",
    br_status_alexa: "Alexa",
    br_paired: "已配对",
    br_unpaired: "未配对",
    br_not_configured: "未配置",
    br_quick_title: "快速接入与 Matter 配对",
    br_quick_btn: "一键扫描并接入",
    br_quick_ok: "已完成扫描并连接 Matter 桥接",
    br_quick_fail: "未发现可用的 HAMH / Matterbridge 服务，请先安装或启动插件",
    br_t0bst4r_warn: "检测到已归档的 t0bst4r Matter Hub 插件，建议迁移至持续维护的 RiDDiX/home-assistant-matter-hub。",
    br_preset_lbl: "暴露预设",
    br_preset_google: "Google 安全设备",
    br_preset_non_hk: "排除 HomeKit 已有设备",
    br_preset_custom: "自定义",
    br_areas_lbl: "按房间快速筛选（HA 区域）",
    br_areas_empty: "暂无可点击区域，可在下方高级选项中手动输入。",
    br_live_qr: "实时桥接配对码",
    br_preview_qr: "本地草稿预览（尚未建桥）",
    br_overlap_warn: "跨桥接 Apple Home 重复磁贴提醒：以下实体同时出现在 HomeKit 与 Matter 桥接中，可能导致家庭 App 出现重复卡片。",
    br_expose_btn: "一键安全写入 HA 暴露列表",
    br_expose_ok: "已安全暴露实体：",
    br_expose_skip: "已跳过安全/诊断实体：",
    br_adv_summary: "高级桥接参数与配置导出",
    hk_card_title: "Apple Home / HomeKit 桥接",
    hk_card_hint: "查看 HomeKit Bridge 配对状态、150 配件上限、强制配件模式实体与一键配置清单。",
    hk_none: "未检测到 HA HomeKit Bridge 条目。",
    hk_acc_budget: "配件额度",
    hk_need_acc_mode: "建议独立配件模式 (Accessory Mode)",
    hk_acc_mode_ok: "已使用独立配件模式",
    hk_setup_sheet: "复制 Apple Home 房间配置清单",
    hk_sheet_copied: "已复制 Apple Home 房间配置清单",
    hk_reset_acc: "重置改名设备缓存",
    hk_reset_ok: "已发送 homekit.reset_accessory 重置指令",
    mp_card_title: "ESPHome 蓝牙 Mesh 代理池",
    mp_card_hint: "多节点 0x1828 GATT 代理漫游、0x2A 广播发送级联与 Voice PE 语音卫星节点状态。",
    mp_scan: "扫描代理节点",
    mp_sync_keys: "同步云端 Mesh 密钥",
    mp_rotate_addr: "轮换单播地址",
    mp_reconnect_gatt: "重连 GATT",
    mp_add_proxy: "添加代理",
    mp_remove: "移除",
    mp_test: "探测",
    mp_host_ph: "代理主机 IP / 域名",
    mp_name_ph: "节点名称（可选）",
    mp_psk_ph: "Noise PSK（可选）",
    mp_slots: "空闲槽位",
    mp_rssi: "RSSI",
    mp_bearer_gatt: "0x1828 GATT",
    mp_bearer_adv: "0x2A ADV-TX",
    mp_voice_pe: "assist_satellite",
    mp_none: "暂无已知 ESPHome BLE Mesh 代理节点，点击「扫描代理节点」或在下方手动添加。",
    mp_action_ok: "操作已执行",
    mp_verify_stats: "指令回执校验",
    mp_discover_join: "发现并加入新设备",
    mp_self_heal_btn: "自愈重置设备",
    mp_auto_join: "新蓝牙/Mesh 设备自动发现并加入（自动同步米家新设备并接入免密传感器）",
    mp_auto_room: "新增蓝牙/Mesh 设备自动就近分配房间（按代理/网关信号匹配最近房间）",
    mp_self_heal: "Mesh 通断器重置自动自愈（误重置后自动调度就近网关重连小米账户并恢复名称、房间与凌动模式）",
    mp_cand_title: "附近新发现 / 待配网蓝牙与 Mesh 设备",
    mp_cand_unprov: "待米家 App 初次配网后自动入房",
    mp_cand_reset: "疑似误重置 · 自动自愈中",
    mp_cand_enc: "已捕获新广播",
    mp_cand_plain: "免密广播",
    mp_heal_done: "已自动自愈恢复重置设备：",
    rb_title: "SSH 路由器蓝牙代理（与米家官方蓝牙网关共存）",
    rb_hint: "免刷机纯内存 PTY 旁路（零闪存写入）：保留路由器 miio_bt 官方蓝牙/Mesh 网关，同时实时镜像原始 BLE 广播用于重置自愈与就近入房。",
    rb_none: "尚未配置 SSH 路由器蓝牙代理。",
    rb_coexist: "共存 miio_bt",
    rb_probe: "探测",
    rb_save: "添加并启用",
    rb_restore: "恢复原厂",
    rb_user_ph: "SSH 用户",
    rb_pass_ph: "SSH 密码",
    rb_room_ph: "所在房间（可选）",
    rb_advs: "广播",
    rb_disabled: "已停用",
    rb_connecting: "连接中",
    press_btn: "执行",
    more_entities: "展开其余实体",
    hc_lan_title: "博西家电 (Home Connect) 局域网直连配对",
    hc_region: "账号区域",
    hc_oauth_start: "获取 SingleKey 登录链接",
    hc_oauth_open: "打开 SingleKey 登录页",
    hc_oauth_code: "回调 URL 或授权码 (code)",
    hc_oauth_submit: "完成授权并同步直连密钥",
    hc_oauth_ok: "Home Connect 授权同步成功",
    hc_import_lbl: "或导入 Home Connect Profile (.zip / .json)",
    hc_import_btn: "导入 Profile",
    hc_import_ok: "已导入 Profile 设备：",
    protos: {
      thread: { name: "Thread / OTBR", desc: "OpenThread 边界路由器与 Mesh 凭证协同（复用 HA Thread/OTBR 集成）。" },
      zigbee: { name: "Zigbee (ZHA / Z2M / deCONZ)", desc: "统一纳管 ZHA 协调器、Zigbee2MQTT 与 deCONZ 子设备。" },
      aqara: { name: "Aqara 原生协议", desc: "支持 Lumi LAN / 已 Root 网关回环 MQTT / aqara_gateway 零延迟接入。" },
      matter: { name: "Matter over Thread/Wi-Fi", desc: "聚合 HA Matter 设备并支持 Matter Server 端口按需连通校验。" },
      homekit: { name: "HomeKit 本地控制", desc: "纳管 HomeKit Controller 与桥接实体，零额外 HAP 连接开销。" },
      ble: { name: "蓝牙低功耗 (BTHome / BLE)", desc: "汇聚 BTHome / SwitchBot / Govee / Inkbird，UniHome 原生解析 MiBeacon。" },
      lan_iot: { name: "通用局域网 (MQTT / Hue / Shelly / Tuya)", desc: "零轮询汇聚 MQTT / Hue / Shelly / WLED / LocalTuya / KNX / Modbus。" },
    },
    fields: {
      otbr_url: "OTBR REST 地址",
      dataset_name: "Thread 网络名称（可选）",
      zigbee_backend: "偏好后端",
      zigbee_z2m_url: "Zigbee2MQTT 前端地址（可选）",
      zigbee_topic: "MQTT 根主题",
      aqara_mode: "启用模式",
      aqara_hosts: "网关 IP（逗号分隔）",
      aqara_password: "LAN 密码（留空保留已存）",
      matter_url: "Matter Server 地址（可选）",
      homekit_bridges: "包含 HomeKit 桥接端设备",
      lan_mqtt_host: "MQTT Broker 地址（可选）",
      lan_mqtt_port: "MQTT 端口",
      tri_auto: "自动（发现时启用）",
      tri_on: "强制开启",
      tri_off: "关闭（零占用）",
      z_auto: "自动识别",
    },
    metrics: {
      power: "功率", voltage: "电压", current: "电流",
      energy_today: "今日用电", energy_total: "累计用电",
      free_mem: "可用内存", mem_frag: "内存碎片", rssi: "信号", uptime: "运行", protection: "保护",
      co2: "CO₂", pm25: "PM2.5", tvoc: "TVOC", ch2o: "甲醛", temperature: "温度", humidity: "湿度", pm10: "PM10", aqi: "AQI",
    },
    loading: "加载中…",
  },
  en: {
    zero_banner: "Zero-overhead architecture: reuses HA registries with zero background polling, zero persistent sockets, and instant stack-free config saves. Probes only run on explicit click (<=2.5s).",
    tab_all: "All",
    tab_protocols: "Protocol Hub",
    tab_esphome: "ESPHome",
    tab_appliances: "Appliances",
    tab_cameras: "Cameras",
    tab_bridge: "Home Bridges",
    proto_title: "Multi-Protocol Zero-Overhead Hub",
    proto_hint: "Configure Thread, Zigbee, Aqara, Matter, HomeKit, BLE, and Local LAN protocols with zero idle overhead.",
    enabled_on: "Enabled",
    enabled_off: "Disabled",
    ha_detected: "Detected in HA",
    proto_disabled_msg: "Disabled: zero collection, zero probes, zero resource overhead.",
    config_btn: "Configure & Probe",
    probe: "Probe",
    save: "Save",
    refresh: "Refresh",
    connect: "Connect",
    disconnect: "Disconnect",
    connected: "Connected",
    idle: "Idle",
    turn_on: "Turn on",
    turn_off: "Turn off",
    power_on: "Turn On",
    power_off: "Turn Off",
    disabled_badge: "Disabled",
    entities: "entities",
    devices: "devices",
    more_devices: "More devices",
    probe_ok: "Reachable",
    probe_fail: "Unreachable / Not Found",
    hubs_discovered: "Discovered Hubs",
    running: "Active",
    esp_title: "ESPHome Manager",
    esp_hint: "Persistent ReconnectLogic sync (replaces standalone ESPHome) or idle sleep, plus OTA & core upgrades.",
    esp_enabled: "Enable built-in ESPHome manager (zero connections & zero overhead when off; ideal for low-RAM ARM boxes or standalone ESPHome)",
    esp_disabled_hint: "Built-in ESPHome is disabled: UniHome opens no ESPHome connections, skips YAML scans, and runs no ESPHome CLI. Recommended for low-RAM ARM boxes (RPi / N1) or standalone ESPHome.",
    esp_arm_hint: "Tip: persistent aioesphomeapi control is lightweight on ARM boxes, whereas local OTA firmware builds need 1-2 GB+ RAM; keep OTA for stronger hosts or toggle off.",
    yaml_dir: "YAML directory",
    yaml_ph: "Path to esphome YAML configs",
    idle_ttl: "Idle TTL (s)",
    persistent: "Keep persistent connections (replaces standalone ESPHome)",
    ota_update: "OTA Update",
    upgrade_core: "Upgrade Core",
    esp_scan: "Scan LAN ESPHome Modules",
    esp_cand_title: "Discovered ESPHome Nodes",
    esp_add_btn: "Add Node",
    esp_add_quick: "Add to UniHome",
    esp_added: "Managed",
    esp_remove: "Remove",
    esp_ble_proxy: "BLE Proxy",
    esp_mesh_adv: "Mesh 0x2A",
    esp_add_title: "Manually Add ESPHome Node (No Local YAML Required)",
    esp_yaml_title: "YAML Config Manager (Edit / Templates / Validate)",
    esp_yaml_refresh: "Reload List",
    esp_yaml_new: "New Config",
    esp_yaml_file: "Filename (e.g. living-sensor.yaml)",
    esp_yaml_tpl: "Template",
    esp_yaml_create: "Create & Edit",
    esp_yaml_edit: "Edit",
    esp_yaml_validate: "Validate",
    esp_yaml_close: "Close Editor",
    esp_yaml_none: "No YAML configuration files found in directory.",
    esp_yaml_secret: "Secrets Protected",
    esp_yaml_inc: "Include",
    esp_yaml_valid_ok: "YAML config is valid",
    esp_yaml_valid_fail: "YAML validation failed",
    esp_upgrade_ok: "ESPHome core ready: ",
    esp_refreshed: "ESPHome status refreshed",
    no_esp: "No ESPHome nodes found; set a YAML directory or scan/add LAN modules below.",
    appliances_title: "Appliances (Bosch / Samsung / Haier)",
    app_sources_hint: "Bosch/Siemens (Home Connect) and Samsung (SmartThings) use official OAuth2 callbacks via Home Assistant integrations—use the buttons below to add them and UniHome will unify them here automatically; Haier/Casarte signs in and connects directly below.",
    app_hc_name: "Bosch / Siemens (Home Connect)",
    app_st_name: "Samsung (SmartThings)",
    app_haier_name: "Haier / Casarte (uHome)",
    app_hc_add: "Add Home Connect",
    app_st_add: "Add SmartThings",
    app_haier_desc: "Sign in or scan LAN below",
    app_ready: "Connected",
    app_via_ha: "Setup via HA",
    ble_title: "Bluetooth Ecosystem (BTHome / Xiaomi BLE)",
    no_ble: "No external Bluetooth ecosystem devices (BTHome / Xiaomi BLE).",
    haier_cloud_title: "Haier SmartHome Cloud (Auto-sync LAN & localKey)",
    haier_logged_in: "Signed in",
    haier_logged_out: "Not signed in",
    haier_user: "Account (phone / email)",
    haier_pass: "Password (used for login only, never stored)",
    haier_rtok: "refresh_token (optional)",
    haier_atok: "access_token (optional)",
    haier_app_src: "App source",
    haier_login: "Sign in & Sync",
    haier_sync: "Sync Cloud & Keys",
    haier_discover: "UDP 7083 LAN Sweep",
    haier_logout: "Sign out",
    haier_disc_found: "LAN Sweep Results",
    haier_apply: "Apply",
    haier_lan_title: "Haier Local LAN (uHome TCP 56800)",
    haier_name: "Name (optional)",
    haier_host: "Device IP",
    haier_port: "Port",
    haier_mac: "MAC / Device ID (optional)",
    haier_key: "AES Key (blank keeps/plain)",
    haier_model: "Model",
    haier_probe: "Probe LAN",
    haier_save: "Save LAN",
    haier_new: "New",
    haier_edit: "Edit",
    haier_del: "Delete",
    haier_ok: "Reachable",
    tab_lan_brands: "Multi-Brand LAN",
    lan_title: "Multi-Brand LAN Direct Hub (Zero Cloud / Zero 3P Libs)",
    lan_hint: "Built-in local protocols for Gree, Midea (incl. VRF), Daikin, AUX/Broadlink, Tuya, Home Connect, TP-Link, Shelly, Yeelight, WiZ & Philips Hue; supports active LAN scan, 1-click zero-key connect, Hue link-button pair & HA credential import.",
    lan_scan: "Scan LAN",
    lan_connect_ready: "Connect Ready Devices",
    lan_import_ha: "Import HA Keys",
    lan_disc_title: "Discovered & HA Candidates",
    lan_cfg_title: "Configured LAN Devices",
    lan_form_title: "Add / Probe LAN Device",
    lan_brand: "Brand Protocol",
    lan_host: "Device IP",
    lan_port: "Port",
    lan_name: "Name (optional)",
    lan_dev_id: "Device ID (Tuya/Midea)",
    lan_mac: "MAC (optional)",
    lan_username: "Username (Tapo/Shelly opt.)",
    lan_password: "Password (Tapo KLAP / Shelly)",
    lan_token: "Token (Midea V3)",
    lan_key: "Key / localKey (blank keeps stored)",
    lan_hue_pair: "Pair Bridge (Press Button)",
    lan_hue_paired: "Hue Bridge paired",
    lan_ver: "Protocol Version",
    lan_model: "Model (optional)",
    lan_add: "Connect Now",
    lan_fill: "Use in Form",
    lan_probe: "Probe LAN",
    lan_save: "Save Device",
    lan_new: "Clear Form",
    lan_edit: "Edit",
    lan_del: "Delete",
    lan_ready: "Zero-key ready",
    lan_need_key: "Key required",
    lan_configured: "Configured",
    lan_ha_cred: "HA key importable",
    lan_none: "No multi-brand LAN devices configured yet. Click 'Scan LAN' to discover.",
    lan_online: "online",
    lan_probe_ok: "Reachable",
    no_appliances: "No appliances found yet (supports Home Connect / SmartThings / Haier).",
    cameras_title: "Cameras (WebRTC Lossless · G2H · G2H Pro · Cateye · ONVIF)",
    no_cameras: "No camera entities active yet. Enable G2H / G2H Pro / RTSP / Cateye below.",
    cam_open: "Open Native Player",
    cam_webrtc_play: "Live WebRTC",
    cam_webrtc_stop: "Stop Stream",
    cam_subdevices: "Gateway Sub-devices",
    vid_engine_idle: "On-demand engine: Hibernated (0 MB RAM · zero background polling)",
    vid_engine_live: "On-demand engine: Active over Unix socket · zero video transcode",
    vid_hibernate: "Hibernate Engine",
    vid_sources_title: "Lossless Direct Sources (G2H In-RAM · G2H Pro · TP-Link / ONVIF · RTSP)",
    vid_g2h_badge: "Apple HomeKit Safe · In-RAM /tmp/out (zero flash writes)",
    vid_g2h_enable: "Enable In-RAM RTSP (:554)",
    vid_g2h_restore: "Restore Stock RAM Binary",
    vid_probe: "Test Stream",
    vid_save_enable: "Enable Camera Entity",
    vid_add_title: "Add RTSP / EZVIZ / TP-Link / ONVIF Camera",
    vid_ezviz_guide: "EZVIZ LAN RTSP: enable Local Live View in EZVIZ App, use username admin and the 6-char verification code as password; /Streaming/Channels/101 + 102 adapts H.265/H.264 WebRTC.",
    vid_xm_title: "Xiaomi Cateye / Camera / Video Lock P2P Auth",
    vid_xm_hint: "Uses an isolated P2P video token store (never alters OAuth/central-hub certs) and wakes battery cateyes only while playing.",
    vid_xm_ready: "Xiaomi Video P2P Ready",
    vid_xm_missing: "Xiaomi Video P2P QR auth needed for live cateye/camera WebRTC",
    vid_xm_qr: "Start Mi Home QR Auth",
    vid_xm_poll: "Check QR Status",
    vid_xm_logout: "Clear Video P2P Auth",
    vid_scan: "Scan LAN Cameras",
    vid_pro_guide: "G2H Pro / G3 port 8554 uses a dynamic system key not shown in Aqara App; once Telnet (:23) is enabled, UniHome reads it read-only on play with zero HomeKit impact (or enter manual RTSP credentials for G5 Pro).",
    vid_g2h_unrooted: "HomeKit active · Telnet root closed (unlock Telnet first to enable RAM RTSP)",
    vid_g2h_ready_root: "Telnet Root ready · Click to activate RAM RTSP (:554)",
    vid_pro_port_open: "Port 8554 open · Enable Telnet (:23) for auto key",
    vid_cfg_drawer: "Connection & Stream Settings",
    vid_disable: "Disable",
    media_play: "Play",
    media_pause: "Pause",
    hk_guide_title: "Lossless Low-Latency Architecture (HomeKit Coexistence)",
    hk_guide_steps: [
      "G2H: patches only tmpfs RAM (/tmp/out/camera) to enable rtsp_task without IR-cut LED flicker, leaving SPI flash, HKSV, and homekit_task untouched.",
      "G2H Pro / G3: connects directly to the built-in :8554 LIVE555 RTSP server (/1080p, /720p) alongside Apple HomeKit.",
      "Isolated go2rtc (>= 1.9.15) + native HA hass: WebRTC pipeline hibernates at zero load; Xiaomi Cateye / Video Lock wakes on demand only while viewing live video.",
    ],
    mb_hint: "Connect HAMH / Matterbridge or native HA Google Assistant to expose UniHome & HA entities as Matter 1.3 endpoints.",
    mb_enable: "Enable Matter / Google Home Bridge",
    mb_zero_hint: "Disabled: zero timers, zero background network calls, zero overhead. You can still auto-detect local / HAOS add-on servers.",
    mb_detect: "Auto-detect Local / HAOS",
    mb_detect_none: "No reachable HAMH or Matterbridge endpoint detected.",
    mb_backend: "Backend",
    mb_url: "Bridge URL",
    mb_token: "Auth token (blank keeps saved, never echoed)",
    mb_token_saved: "Token saved",
    mb_token_clear: "Clear saved token",
    mb_name: "Bridge Name",
    mb_port: "Matter Port",
    mb_country: "Country Code",
    mb_passcode: "Passcode",
    mb_disc: "Discriminator",
    mb_project: "Google GCP Project ID (optional)",
    mb_probe: "Probe Bridge",
    mb_pair_title: "Matter 1.3 Commissioning & Remote Bridges",
    mb_manual_code: "11-digit Manual Code",
    mb_qr_payload: "QR Payload",
    mb_create: "Create Bridge",
    mb_update: "Update Filter",
    mb_start: "Start",
    mb_stop: "Stop",
    mb_restart: "Restart",
    mb_delete: "Delete",
    mb_commissioned: "Commissioned",
    mb_uncommissioned: "Uncommissioned",
    mb_filter_title: "15-Domain Entity Filter & Live Cluster Preview",
    mb_filter_mode: "Filter Mode",
    mb_mode_include: "Include matching",
    mb_mode_exclude: "Exclude matching",
    mb_mode_all: "All supported domains",
    mb_areas: "Areas (comma-separated)",
    mb_labels: "Labels (comma-separated)",
    mb_inc_ents: "Include entities (comma-separated)",
    mb_exc_ents: "Exclude entities (comma-separated)",
    mb_merge_comp: "Merge companion sensors (temp / humidity / battery / power)",
    mb_expose_unavail: "Include unavailable entities",
    mb_preview: "Preview Matter Clusters",
    mb_matched: "Matched",
    mb_endpoints: "Endpoints",
    mb_merged: "Merged Sensors",
    mb_native_title: "Native Home Assistant Integrations",
    mb_ha_matter: "HA Native Matter",
    mb_ha_ga: "HA Google Assistant",
    mb_google_sync: "Google Assistant Sync (request_sync)",
    mb_sync_ok: "Google Assistant sync triggered",
    mb_sync_unavail: "google_assistant.request_sync service is unavailable",
    mb_export_title: "Export Config (HAMH / Matterbridge / Google Assistant YAML)",
    mb_copy: "Copy",
    mb_copied: "Copied",
    br_refresh: "Refresh overview",
    br_status_apple: "Apple Home",
    br_status_google: "Google Home",
    br_status_alexa: "Alexa",
    br_paired: "Paired",
    br_unpaired: "Unpaired",
    br_not_configured: "Not configured",
    br_quick_title: "Quick Connect & Matter Pairing",
    br_quick_btn: "Quick Detect & Connect",
    br_quick_ok: "Detected and connected live Matter bridge",
    br_quick_fail: "No reachable HAMH / Matterbridge server detected",
    br_t0bst4r_warn: "Archived t0bst4r Matter Hub add-on detected — consider migrating to maintained RiDDiX/home-assistant-matter-hub.",
    br_preset_lbl: "Exposure preset",
    br_preset_google: "Google Safe",
    br_preset_non_hk: "Non-HomeKit",
    br_preset_custom: "Custom",
    br_areas_lbl: "HA Area filter chips",
    br_areas_empty: "No areas discovered yet; enter area IDs in advanced settings below.",
    br_live_qr: "Live Bridge Pairing",
    br_preview_qr: "Draft Preview (not commissioned)",
    br_overlap_warn: "Duplicate Apple Home tile warning: these entities appear in both HomeKit and Matter bridges.",
    br_expose_btn: "Apply safe HA exposure",
    br_expose_ok: "Exposed safely: ",
    br_expose_skip: "Skipped sensitive/diag: ",
    br_adv_summary: "Advanced bridge settings & export",
    hk_card_title: "Apple Home / HomeKit Bridges",
    hk_card_hint: "Inspect paired status, 150-accessory budget, Accessory Mode candidates, and room setup sheets.",
    hk_none: "No HomeKit Bridge entries found in Home Assistant.",
    hk_acc_budget: "Accessories",
    hk_need_acc_mode: "Needs Accessory Mode",
    hk_acc_mode_ok: "Accessory Mode active",
    hk_setup_sheet: "Copy Apple Home Room Sheet",
    hk_sheet_copied: "Apple Home room setup sheet copied",
    hk_reset_acc: "Reset renamed accessories",
    hk_reset_ok: "Triggered homekit.reset_accessory",
    mp_card_title: "ESPHome BLE Mesh Proxy Pool",
    mp_card_hint: "Multi-node 0x1828 GATT proxy roaming, 0x2A ADV-TX cascade, and Voice PE satellite status.",
    mp_scan: "Scan Proxies",
    mp_sync_keys: "Sync Mesh Keys",
    mp_rotate_addr: "Rotate Unicast Addr",
    mp_reconnect_gatt: "Reconnect GATT",
    mp_add_proxy: "Add Proxy",
    mp_remove: "Remove",
    mp_test: "Test",
    mp_host_ph: "Proxy host / IP",
    mp_name_ph: "Node name (optional)",
    mp_psk_ph: "Noise PSK (optional)",
    mp_slots: "Free slots",
    mp_rssi: "RSSI",
    mp_bearer_gatt: "0x1828 GATT",
    mp_bearer_adv: "0x2A ADV-TX",
    mp_voice_pe: "assist_satellite",
    mp_none: "No BLE Mesh proxies found yet. Click Scan Proxies or add one below.",
    mp_action_ok: "Action completed",
    mp_verify_stats: "Command ACK Verify",
    mp_discover_join: "Discover & Join New",
    mp_self_heal_btn: "Self-Heal Reset",
    mp_auto_join: "Auto-discover & join new BLE/Mesh devices (sync new Xiaomi devices & adopt plain sensors)",
    mp_auto_room: "Auto-assign nearest room for new BLE/Mesh devices (by proxy & gateway RSSI)",
    mp_self_heal: "Auto-heal reset BLE Mesh switches (re-provision via nearest gateway & restore name, room & flex mode)",
    mp_cand_title: "Nearby New / Unprovisioned BLE & Mesh Broadcasts",
    mp_cand_unprov: "Waiting for Mi Home pairing",
    mp_cand_reset: "Factory reset · auto-healing",
    mp_cand_enc: "New broadcast heard",
    mp_cand_plain: "Unencrypted broadcast",
    mp_heal_done: "Self-healed reset devices:",
    rb_title: "SSH Router BLE Proxies (Coexist Tap)",
    rb_hint: "RAM-only PTY tap (zero flash writes): keeps the router's official miio_bt Mesh gateway intact while mirroring raw BLE advertisements for reset self-heal & room matching.",
    rb_none: "No SSH router BLE proxies configured yet.",
    rb_coexist: "Coexist miio_bt",
    rb_probe: "Probe",
    rb_save: "Add & Enable",
    rb_restore: "Restore Stock",
    rb_user_ph: "SSH user",
    rb_pass_ph: "SSH password",
    rb_room_ph: "Room (optional)",
    rb_advs: "advs",
    rb_disabled: "Disabled",
    rb_connecting: "Connecting",
    press_btn: "Press",
    more_entities: "More entities",
    hc_lan_title: "Bosch / Siemens Home Connect LAN Pairing",
    hc_region: "Region",
    hc_oauth_start: "Get SingleKey Login URL",
    hc_oauth_open: "Open SingleKey Login",
    hc_oauth_code: "Callback URL or Code",
    hc_oauth_submit: "Complete OAuth & Sync LAN Keys",
    hc_oauth_ok: "Home Connect OAuth synced",
    hc_import_lbl: "Or import Home Connect Profile (.zip / .json)",
    hc_import_btn: "Import Profile",
    hc_import_ok: "Imported Profile devices:",
    protos: {
      thread: { name: "Thread / OTBR", desc: "OpenThread Border Router state and Mesh integration via HA Thread/OTBR." },
      zigbee: { name: "Zigbee (ZHA / Z2M / deCONZ)", desc: "Unified view & on-demand check for ZHA, Zigbee2MQTT, and deCONZ." },
      aqara: { name: "Aqara Native Hub", desc: "Zero-latency Lumi LAN, rooted gateway MQTT, and aqara_gateway integration." },
      matter: { name: "Matter over Thread/Wi-Fi", desc: "Aggregates HA Matter nodes with optional Matter Server reachability check." },
      homekit: { name: "HomeKit Local", desc: "Aggregates HomeKit Controller & bridge accessories without extra HAP sockets." },
      ble: { name: "BLE (BTHome / SwitchBot)", desc: "Collects BTHome, SwitchBot, Govee & Inkbird alongside native MiBeacon." },
      lan_iot: { name: "Local LAN (MQTT / Hue / Shelly)", desc: "Passive aggregation for MQTT, Hue, Shelly, WLED, LocalTuya, KNX & Modbus." },
    },
    fields: {
      otbr_url: "OTBR REST URL",
      dataset_name: "Thread Dataset Name (optional)",
      zigbee_backend: "Preferred Backend",
      zigbee_z2m_url: "Zigbee2MQTT Frontend URL (optional)",
      zigbee_topic: "MQTT Base Topic",
      aqara_mode: "Mode",
      aqara_hosts: "Hub IPs (comma separated)",
      aqara_password: "LAN Password (blank keeps saved)",
      matter_url: "Matter Server URL (optional)",
      homekit_bridges: "Include HomeKit bridge devices",
      lan_mqtt_host: "MQTT Broker Host (optional)",
      lan_mqtt_port: "MQTT Port",
      tri_auto: "Auto (on when detected)",
      tri_on: "Always On",
      tri_off: "Off (Zero Overhead)",
      z_auto: "Auto Detect",
    },
    metrics: {
      power: "Power", voltage: "Voltage", current: "Current",
      energy_today: "Today", energy_total: "Total",
      free_mem: "Free RAM", mem_frag: "Frag", rssi: "RSSI", uptime: "Uptime", protection: "Protection",
      co2: "CO₂", pm25: "PM2.5", tvoc: "TVOC", ch2o: "CH₂O", temperature: "Temp", humidity: "Humidity", pm10: "PM10", aqi: "AQI",
    },
    loading: "Loading…",
  },
};

const ECO_STATE_ZH = {
  ...COMMON_STATE_ZH,
  streaming: "推流中",
  recording: "录像中",
  buffering: "缓冲中",
  cached: "已缓存",
  normal: "正常",
  ok: "正常",
  "no faults": "正常",
  problem: "异常",
  error: "异常",
  detected: "检测到",
  clear: "正常",
  home: "在家",
  not_home: "离家",
};

const ECO_CSS = `
.eco-page{font-variant-numeric:tabular-nums;min-inline-size:0;max-inline-size:100%}
.eco-page .card,.eco-cam-card,.eco-node-card,.eco-page .banner,.eco-page .row,.eco-page .name,.eco-page .fg-fs,.eco-page .form-grid,.eco-page .field{min-inline-size:0;min-width:0;max-inline-size:100%}
.eco-page .fg-fs{inline-size:100%}
.eco-page .card,.eco-page .sub-card,.eco-page .btn,.eco-page .pill,.eco-page .chip{box-shadow:none}
.eco-page .card{background:var(--uh-s1);border:1px solid var(--uh-div)}
.eco-page .sub-card{background:var(--uh-s2);border:1px solid color-mix(in oklab,var(--uh-div) 72%,transparent)}
.eco-page .card:hover,.eco-page .btn:hover:not([disabled]){box-shadow:none;transform:none}
.eco-page .card:hover{border-color:color-mix(in oklab,var(--uh-pri) 38%,var(--uh-div))}
.eco-page .pill{border:1px solid var(--uh-div);max-inline-size:100%;overflow:hidden;text-overflow:ellipsis}
.eco-page .pill.ok .dot{box-shadow:none}
.eco-page .chip{border:1px solid var(--uh-div);background:var(--uh-s0);color:var(--uh-sec)}
.eco-page .chip.on{background:color-mix(in oklab,var(--uh-pri) 12%,var(--uh-s1));color:var(--uh-pri);border-color:color-mix(in oklab,var(--uh-pri) 42%,var(--uh-div))}
.eco-page .banner{border:1px solid var(--uh-div);align-items:flex-start}
.eco-page .banner.ok{border-color:color-mix(in oklab,var(--uh-ok) 28%,var(--uh-div))}
.eco-page .banner.err{border-color:color-mix(in oklab,var(--uh-err) 28%,var(--uh-div))}
.eco-page .banner.warn{border-color:color-mix(in oklab,var(--uh-warn) 28%,var(--uh-div))}
.eco-page .banner>div{flex:1 1 0%;min-width:0;overflow-wrap:anywhere;word-break:normal;line-height:1.45}
.eco-err-msg{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:3;line-clamp:3;overflow:hidden;min-width:0;max-inline-size:100%;overflow-wrap:anywhere;word-break:normal;line-height:1.45}
.eco-page .row .name{flex:1 1 180px;min-width:0}
.eco-page .proto-grid>.card{background:color-mix(in oklab,var(--uh-s2) 34%,var(--uh-s1));border:1px solid var(--uh-div);padding:16px 18px}
.eco-page .proto-grid>.card.is-off{opacity:.78;background:color-mix(in oklab,var(--uh-s2) 55%,var(--uh-s1))}
.eco-page .tog-row{display:flex;align-items:center;gap:10px;width:100%;max-inline-size:100%}
.eco-page .tog-row .sw{flex:0 0 40px;inline-size:40px;min-inline-size:40px;max-inline-size:40px;block-size:22px;margin:0}
.eco-page .tog-row>span{flex:1;min-inline-size:0;white-space:normal;word-break:break-word;line-height:1.4}
.eco-page a.btn{text-decoration:none}
.eco-page a.btn.pri{color:#fff}
.eco-page .kv-rows .kv{display:flex;align-items:center;justify-content:space-between;padding:8px 0;gap:10px;min-inline-size:0}
.eco-page .kv-rows .kv>span:first-child{flex:0 1 auto;min-inline-size:0;max-inline-size:48%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.eco-page .kv-rows .kv>span:last-child{flex:1 1 auto;min-inline-size:0;display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:nowrap;text-align:right}
.eco-page .kv-rows .kv>span:last-child>.num{min-inline-size:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.eco-page .kv-rows .kv select{flex:0 1 auto;min-inline-size:0;width:auto;max-inline-size:min(100%,196px);min-height:32px;padding:4px 10px;font-size:13px;overflow:hidden;text-overflow:ellipsis}
.eco-page .meta-line{gap:4px 10px;font-variant-numeric:tabular-nums}
.eco-page .gd{grid-template-columns:repeat(auto-fill,minmax(min(268px,100%),1fr))}
.eco-page .proto-grid{grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr));align-items:stretch;gap:14px}
.eco-page .proto-grid:has(details[open]){align-items:start}
.eco-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(260px,100%),1fr));gap:10px}
.eco-cam-grid{grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr));align-items:stretch;gap:14px}
.eco-cam-grid:has(details[open],video){align-items:start}
.eco-node-grid{grid-template-columns:repeat(auto-fit,minmax(min(300px,100%),1fr));align-items:stretch;gap:14px}
.eco-node-grid:has(details[open]){align-items:start}
.eco-proto-card,.eco-cam-card,.eco-node-card{display:flex;flex-direction:column;height:100%}
.eco-proto-card{gap:10px}
.eco-cam-card{gap:6px}
.eco-proto-card>h2,.eco-cam-card>h2,.eco-node-card>h2{flex-wrap:nowrap;gap:8px}
.eco-hd-title{flex:1 1 auto;min-inline-size:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.eco-hd-ctl{display:inline-flex;align-items:center;gap:6px;flex:none;margin-inline-start:auto}
.eco-proto-body{flex:1 1 auto;display:flex;flex-direction:column;gap:8px;min-inline-size:0}
.eco-proto-summary{padding:8px 10px;border-radius:10px;background:color-mix(in oklab,var(--uh-s2) 55%,transparent);border:1px solid var(--uh-div);display:flex;flex-direction:column;gap:6px}
.eco-card-bottom{margin-top:auto;display:flex;flex-direction:column;gap:8px;padding-top:4px}
.eco-card-bottom .card-foot,.eco-cam-card .card-foot,.eco-node-card .card-foot{margin-top:auto}
.eco-card-bottom .card-foot{margin-top:0}
.eco-node-card .card-foot{gap:6px;flex-wrap:wrap}
.eco-node-card .card-foot .btn.sm{padding:5px 9px;font-size:12.5px;gap:4px;min-height:30px;white-space:nowrap}
.eco-node-metrics{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px;margin:8px 0}
.eco-nm{display:flex;align-items:center;justify-content:space-between;gap:6px;padding:6px 10px;border-radius:9px;background:color-mix(in oklab,var(--uh-s2) 55%,transparent);border:1px solid color-mix(in oklab,var(--uh-div) 75%,transparent);font-size:12.5px;min-inline-size:0}
.eco-nm>span:first-child{color:var(--uh-sec);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-inline-size:0}
.eco-nm>.num{font-weight:600;white-space:nowrap;flex:none}
.cam-stat-chips{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 2px}
.cam-stat-chip{display:inline-flex;align-items:center;gap:5px;padding:4px 9px;border-radius:8px;background:color-mix(in oklab,var(--uh-s2) 60%,transparent);border:1px solid var(--uh-div);font-size:12px;min-inline-size:0}
.cam-stat-chip>span:first-child{color:var(--uh-sec)}
.cam-stat-chip>b{font-weight:600;font-variant-numeric:tabular-nums}
.cam-stream{display:grid;grid-template-columns:minmax(0,1fr);gap:4px;padding:8px 0;border-top:1px solid var(--uh-div)}
.cam-stream:first-child{border-top:0}
.cam-stream-top{display:flex;align-items:center;gap:8px;min-inline-size:0}
.cam-stream-name{flex:1;min-inline-size:0;font-size:13px;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cam-stream-id{display:block;min-inline-size:0;font-size:11.5px;color:var(--uh-sec);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mb-qr{display:flex;align-items:center;gap:16px;flex-wrap:wrap;padding:12px;border-radius:12px;background:color-mix(in oklab,var(--uh-s2) 38%,var(--uh-s1));border:1px solid var(--uh-div)}
.mb-qr-svg{width:136px;height:136px;padding:6px;border-radius:10px;background:#fff;border:1px solid var(--uh-div);flex:none;display:flex;align-items:center;justify-content:center}
.mb-qr-svg svg{width:100%;height:100%;display:block}
.eco-strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px;margin-bottom:12px}
.eco-strip-item{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 10px;border-radius:10px;background:var(--uh-s2);border:1px solid var(--uh-div);font-size:12.5px;min-inline-size:0}
.eco-meter{height:6px;border-radius:999px;background:var(--uh-s2);overflow:hidden;border:1px solid var(--uh-div);margin:6px 0}
.eco-meter>i{display:block;height:100%;background:var(--uh-pri);border-radius:999px}
.eco-meter.warn>i{background:var(--uh-warn)}
.eco-meter.err>i{background:var(--uh-err)}
.mb6{margin-bottom:6px}.mb8{margin-bottom:8px}.mb10{margin-bottom:10px}.mb12{margin-bottom:12px}.mt6{margin-top:6px}.mt8{margin-top:8px}.mt10{margin-top:10px}.mt12{margin-top:12px}.my6{margin:6px 0}.my8{margin:8px 0}.my10{margin:10px 0}.eco-note{margin:0 0 10px;font-size:13px}.eco-sub-hdr{font-weight:600;font-size:13px;margin-bottom:6px}.eco-sm{font-size:12px;margin:0 0 8px}
${detailsCss("eco-details")}
@media (max-width:640px){.eco-page .gd,.eco-cam-grid,.eco-node-grid,.eco-page .proto-grid,.eco-page .form-grid{grid-template-columns:minmax(0,1fr)}.eco-page .card>h2{flex-wrap:wrap;row-gap:6px}.eco-page .card:is(.eco-proto-card,.eco-cam-card,.eco-node-card)>h2{flex-wrap:nowrap}.eco-page .card>h2 .acts{width:100%;flex-wrap:wrap;justify-content:flex-start;gap:6px}.eco-page .row{flex-wrap:wrap;gap:8px}.eco-page .row .acts{width:100%;flex-wrap:wrap;justify-content:flex-start;gap:6px}.eco-page .btn,.eco-page .pill{white-space:nowrap}.eco-page code{overflow-wrap:anywhere}}
`;

const PROTO_ICONS = {
  thread: "access-point-network",
  zigbee: "hub",
  aqara: "router-wireless",
  matter: "devices",
  homekit: "home-automation",
  ble: "bluetooth",
  lan_iot: "lan-connect",
};

const PROTO_ORDER = ["thread", "zigbee", "aqara", "matter", "homekit", "ble", "lan_iot"];

const eb = (fn, label, { cls = "", ic = "", attrs = "", dis = false } = {}) =>
  `<button type="button" class="btn sm${cls ? ` ${cls}` : ""}" data-a="lazy" data-mod="ecosystems" data-fn="${fn}"${attrs ? ` ${attrs}` : ""}${dis ? " disabled" : ""}>${ic}${label}</button>`;
const bi = (esc, bind, val, { type = "", ph = "", cls = "", attrs = NO_AUTO, extra = "" } = {}) =>
  `<input${type ? ` type="${type}"` : ""} data-bind="lazy.ecosystems.${bind}" value="${esc(val)}"${ph ? ` placeholder="${esc(ph)}"` : ""}${cls ? ` class="${cls}"` : ""}${attrs ? ` ${attrs}` : ""}${extra}>`;
const bf = (esc, label, bind, val, o = {}) => fieldHtml(esc(label), bi(esc, bind, val, o), o.fCls || "");
const bs = (esc, label, bind, cur, pairs, { fCls = "", attrs = "" } = {}) =>
  fieldHtml(esc(label), `<select data-bind="lazy.ecosystems.${bind}"${attrs ? ` ${attrs}` : ""}>${pairs.map(([v, l]) => opt(v, l, cur === v, false, esc)).join("")}</select>`, fCls);
const subBox = (icon, open, sum, body, bind = "", style = "margin:6px 0 0") =>
  detailsBox("sub-card", bind, open, `${sum}<span class="sp"></span>${icon("chevron-down", 16, "chev")}`, body, style);
const ecoBox = (icon, ic, icSz, title, body, { bind = "", open = false, pill = "", style = "" } = {}) =>
  detailsBox("eco-details", bind, open, `${icon(ic, icSz)}<span>${title}</span>${pill}<span class="sp"></span>${icon("chevron-down", 16, "chev")}`, body, style);

function fsBlock(icon, iconName, titleHtml, bodyHtml, { extra = "", mt = 14, pt = 14, fs = 14, icSize = 16 } = {}) {
  return `<fieldset class="fg-fs" style="margin:${mt}px 0 0;padding-top:${pt}px;border-top:1px solid var(--uh-div)"><legend style="display:flex;align-items:center;gap:8px;width:100%;font-size:${fs}px;color:var(--primary-text-color)">${icon(iconName, icSize)}<span>${titleHtml}</span>${extra}</legend>${bodyHtml}</fieldset>`;
}

function loc(lang) {
  return pickLocale(L, lang);
}

export function fmtEcoState(val, isZh, extraLabels = null, stateLabel = "") {
  if (val == null) return "–";
  const s = String(val);
  const iso = fmtIsoFinishTime(s, isZh);
  if (iso) return iso;
  if (/^-?\d+\.\d{5,}$/.test(s.trim())) {
    const n = Number(s);
    if (Number.isFinite(n)) return String(fmtFloat(n));
  }
  const merged = stateLabel ? { ...(extraLabels || {}), [s.trim()]: stateLabel } : extraLabels;
  const optLbl = fmtOptionLabel(s, isZh, merged);
  if (optLbl && optLbl !== s.trim()) return optLbl;
  if (!isZh || !s) return s;
  const low = s.trim().toLowerCase();
  return ECO_STATE_ZH[low] || stateLabel || s;
}

function ecoPillCls(val) {
  const low = String(val ?? "").trim().toLowerCase();
  if (["online", "on", "streaming", "recording", "playing", "connected", "running", "active", "normal", "ok"].includes(low)) return "ok";
  if (["offline", "unavailable", "error", "problem", "disconnected"].includes(low)) return "err";
  if (["buffering", "opening", "closing", "returning"].includes(low)) return "warn";
  return "";
}

function renderEntityControl(e, s, esc, icon, isZh) {
  if (!e || !e.entity_id) return "";
  if (e.domain === "light" || e.domain === "switch") {
    const isOn = e.state === "on";
    const actLbl = isOn ? s.turn_off : s.turn_on;
    return `<button type="button" class="tog ${isOn ? "on" : ""}" aria-pressed="${isOn}" title="${esc(actLbl)}" aria-label="${esc(`${e.name || ""} ${actLbl}`.trim())}" data-a="lazy" data-mod="ecosystems" data-fn="ent_toggle" data-domain="${esc(e.domain)}" data-eid="${esc(e.entity_id)}" data-on="${isOn ? "1" : "0"}"></button>`;
  }
  if (e.domain === "button") {
    return `<button type="button" class="btn sm" data-a="lazy" data-mod="ecosystems" data-fn="ent_press" data-eid="${esc(e.entity_id)}">${icon("gesture-tap-button", 14)}${esc(s.press_btn)}</button>`;
  }
  if (e.domain === "select" && Array.isArray(e.options) && e.options.length) {
    return `<select aria-label="${esc(e.name || "")}" data-ch="eco_ctl" data-mode="sel_opt" data-eid="${esc(e.entity_id)}">${e.options.map((v) => opt(v, fmtEcoState(v, isZh, e.option_labels), String(v) === String(e.state), false, esc)).join("")}</select>`;
  }
  if (e.domain === "media_player") {
    const isPlaying = e.state === "playing";
    const svc = isPlaying ? "media_pause" : "media_play";
    return `<button type="button" class="btn sm ${isPlaying ? "pri" : ""}" data-a="lazy" data-mod="ecosystems" data-fn="ent_media" data-eid="${esc(e.entity_id)}" data-svc="${esc(svc)}">${icon(isPlaying ? "pause" : "play", 14)}${esc(isPlaying ? s.media_pause : s.media_play)}</button>`;
  }
  return "";
}

function renderMetaLine(parts) {
  const xs = parts.filter(Boolean);
  return xs.length ? `<div class="meta-line">${xs.map((p) => `<span>${p}</span>`).join("")}</div>` : "";
}

const _cleanEcoLabel = (name) => String(name || "").replace(/([\u4e00-\u9fff]{2,4})\1+/g, "$1");

function renderEntityRow(e, s, esc, icon, isZh) {
  const ctl = renderEntityControl(e, s, esc, icon, isZh);
  const unit = hasValState(e.state) ? fmtUnit(e.unit, isZh) : "";
  const hideState = e.domain === "button" || e.domain === "switch" || e.domain === "light" || (e.domain === "select" && Array.isArray(e.options) && e.options.length);
  const valSpan = hideState ? "" : `<span class="num">${esc(fmtEcoState(e.state, isZh, e.option_labels, e.state_label))}${unit ? ` ${esc(unit)}` : ""}</span>`;
  const cleanName = _cleanEcoLabel(e.name || "");
  return `<div class="kv"><span title="${esc(cleanName)}">${esc(cleanName || "–")}</span><span class="acts">${valSpan}${ctl}</span></div>`;
}

function renderHaCards(items, emptyMsg, iconName, s, { esc, icon, isZh }) {
  if (!items.length) return `<p class="muted" style="margin:6px 0">${esc(emptyMsg)}</p>`;
  return `<div class="grid gd">${items.map((d) => {
    const allEnts = Array.isArray(d.entities) ? d.entities : [];
    const headEnts = allEnts.slice(0, 8).map((e) => renderEntityRow(e, s, esc, icon, isZh)).join("");
    const tailEnts = allEnts.slice(8);
    const tailHtml = tailEnts.length
      ? subBox(icon, false, `<span>${esc(s.more_entities)} (${tailEnts.length})</span>`, `<div class="kv-rows">${tailEnts.map((e) => renderEntityRow(e, s, esc, icon, isZh)).join("")}</div>`)
      : "";
    const hero = d.hero || null;
    const heroLbl = (val, raw) => (val ? (isZh && /[\u4e00-\u9fff]/.test(String(val)) ? String(val) : fmtEcoState(raw || val, isZh)) : "");
    const heroState = hero ? heroLbl(hero.state, hero.state_raw) : "";
    const heroProg = hero ? heroLbl(hero.program, hero.program_raw) : "";
    const heroDoor = hero ? heroLbl(hero.door, hero.door_raw) : "";
    const heroPills = hero ? [
      heroState ? `<span class="pill ${["运行中", "running", "run"].includes(String(hero.state_raw || hero.state).toLowerCase()) ? "ok" : "pri"}">${esc(heroState)}</span>` : "",
      heroProg ? `<span class="pill">${esc(heroProg)}</span>` : "",
      hero.progress != null ? `<span class="pill num">${esc(hero.progress)}%</span>` : "",
      hero.finish_time ? `<span class="pill num">${esc(fmtIsoFinishTime(hero.finish_time, isZh) || hero.finish_time)}</span>` : "",
      heroDoor ? `<span class="pill">${esc(heroDoor)}</span>` : "",
    ].filter(Boolean).join("") : "";
    const heroBlock = heroPills ? `<div class="meta-line" style="margin:6px 0 4px">${heroPills}</div>${hero.progress != null ? `<div class="eco-meter"><i style="width:${Math.min(100, Math.max(0, Number(hero.progress) || 0))}%"></i></div>` : ""}` : "";
    const meta = renderMetaLine([
      d.manufacturer ? esc(d.manufacturer) : "",
      d.model ? `<code>${esc(d.model)}</code>` : "",
      d.entity_count ? `<span class="num">${esc(d.entity_count)} ${esc(s.entities)}</span>` : "",
    ]);
    return `<article class="card">
      <h2>${icon(iconName, 20)}<span>${esc(d.name || "–")}</span><span class="sp"></span><span class="pill pri">${esc(d.brand || d.domain || "–")}</span></h2>
      ${meta}
      ${heroBlock}
      ${headEnts ? `<div class="kv-rows">${headEnts}</div>` : ""}
      ${tailHtml}
    </article>`;
  }).join("")}</div>`;
}

function buildUnifiedCameras(data) {
  const vid = data.video || {};
  const sources = Array.isArray(vid.sources) ? vid.sources : [];
  const cams = Array.isArray(data.cameras) ? data.cameras : [];
  const matchedCamIds = new Set();

  const unified = sources.map((src) => {
    const srcMac = String(src.mac || "").trim().toUpperCase();
    const cam = cams.find((c) => {
      if (src.entity_id && c.entity_id === src.entity_id) return true;
      if (srcMac && c.mac && String(c.mac).trim().toUpperCase() === srcMac) return true;
      return false;
    }) || null;
    if (cam) matchedCamIds.add(cam.entity_id || cam.id);
    return { kind: "source", src, cam };
  });

  for (const cam of cams) {
    const cid = cam.entity_id || cam.id;
    if (!matchedCamIds.has(cid)) unified.push({ kind: "ha", src: null, cam });
  }

  const rank = (item) => {
    const eid = (item.src && item.src.entity_id) || (item.cam && item.cam.entity_id) || "";
    if (eid) return 0;
    if (item.src && (item.src.rtsp_open || item.src.telnet_open)) return 1;
    return 2;
  };
  unified.sort((a, b) => rank(a) - rank(b));
  return unified;
}

function renderUnifiedCameras(data, hd, busy, s, { esc, icon, isZh, rtcEid = "", rtcSt = "", rtcErr = "" }) {
  const vid = data.video || {};
  const eng = vid.engine || {};
  const xm = vid.xiaomi_auth || {};
  const engRunning = !!eng.running;
  const scanBusy = !!(busy && busy.has("vid:vid_scan"));
  const xmOpen = !!hd.vid_xm_open || !!hd.xm_qr_img;
  const addOpen = !!hd.vid_add_open;
  const items = buildUnifiedCameras(data);

  const toolbar = `<div class="mb12" style="display:flex;align-items:center;justify-content:space-between;padding:10px 12px;border-radius:12px;background:color-mix(in oklab,var(--uh-s0) 76%,var(--uh-s1));border:1px solid var(--uh-div);gap:10px;flex-wrap:wrap">
    <span style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      ${icon("lan-connect", 16)} <b>${esc(engRunning ? s.vid_engine_live : s.vid_engine_idle)}</b>
      ${engRunning ? `<span class="pill ok num">${esc(eng.active_sessions || 0)}</span>` : ""}
      <span class="pill ${xm.ready ? "ok" : "warn"}">${esc(xm.ready ? s.vid_xm_ready : (isZh ? "米家 P2P 待授权" : "Mi P2P Unpaired"))}</span>
    </span>
    <span class="acts">
      ${eb("vid_scan", esc(s.vid_scan), { cls: "pri", ic: scanBusy ? icon("refresh", 14, "spin") : icon("magnify", 14), dis: scanBusy })}
      ${eb("vid_toggle_xm", esc(xm.ready ? (isZh ? "米家 P2P 设置" : "Mi P2P") : (isZh ? "米家 P2P 扫码" : "Mi P2P QR")), { ic: icon("qrcode", 14) })}
      ${eb("vid_toggle_add", esc(isZh ? "添加 RTSP" : "Add RTSP"), { ic: icon("plus", 14) })}
      ${engRunning ? eb("vid_hibernate", esc(s.vid_hibernate), { ic: icon("stop", 14) }) : ""}
    </span>
  </div>`;

  const xmQrImg = hd.xm_qr_img || "";
  const xmLoginUrl = hd.xm_login_url || "";
  const xmErr = hd.xm_qr_err || "";
  const xmVerifyId = hd.xm_verify_id || "";
  const xmDrawer = xmOpen ? `<div class="sub-card mb12" style="padding:12px">
    <div class="kv">
      <span>${icon("qrcode", 15)} <b>${esc(s.vid_xm_title)}</b></span>
      <span class="pill ${xm.ready ? "ok" : "warn"}">${esc(xm.ready ? s.vid_xm_ready : (isZh ? "未授权" : "Unpaired"))}</span>
    </div>
    <p class="muted" style="font-size:12px;margin:4px 0 8px">${esc(xm.ready ? `${s.vid_xm_ready} · ${s.vid_xm_hint}` : `${s.vid_xm_missing}。${s.vid_xm_hint}`)}</p>
    ${xmErr ? bannerHtml(icon, "err", esc(xmErr), { style: "margin:0 0 8px", size: 15 }) : ""}
    <div class="acts">
      ${eb("vid_xm_qr", esc(s.vid_xm_qr), { cls: "pri", ic: icon("qrcode", 14) })}
      ${hd.xm_login_id ? eb("vid_xm_poll", esc(s.vid_xm_poll), { ic: icon("refresh", 14) }) : ""}
      ${xmLoginUrl ? `<a class="btn sm" href="${esc(xmLoginUrl)}" target="_blank" rel="noopener noreferrer">${icon("account-circle-outline", 14)}${esc(isZh ? "在当前浏览器打开确认链接" : "Open Login URL")}</a>` : ""}
      ${xm.source === "video_qr" ? eb("vid_xm_logout", esc(s.vid_xm_logout), { ic: icon("close", 14) }) : ""}
    </div>
    ${xmQrImg ? `<div class="mt10" style="display:flex;flex-wrap:wrap;gap:12px;align-items:center">
      <img src="${esc(xmQrImg)}" width="180" height="180" alt="Xiaomi Video QR" style="border-radius:10px;border:1px solid var(--uh-div);background:#fff">
      <div style="flex:1 1 220px;min-width:0">
        <div class="meta-line mb6"><span class="pill pri">${esc(isZh ? "自动检测扫码确认中…" : "Waiting for confirmation…")}</span>${hd.xm_expires_in ? `<span class="pill num">${esc(hd.xm_expires_in)}s</span>` : ""}</div>
        <p class="muted" style="font-size:12px;margin:0">${esc(isZh ? "提示：请使用「米家 App → 右上角 + → 扫一扫」扫码，扫码时手机暂关代理/VPN；若系统相机或微信扫码遇到 70036，可点左侧「在当前浏览器打开确认链接」或使用下方账号直连。" : "Tip: Scan inside the Mi Home app (+ -> Scan) without a VPN/proxy. If camera scan hits error 70036, open the login URL in this browser or sign in below.")}</p>
      </div>
    </div>` : ""}
    <div class="sub-card mt10" style="padding:10px">
      <div class="mb6" style="font-size:12.5px;font-weight:600">${esc(isZh ? "方式二：小米账号密码直连（规避 70036 扫码风控 · 密码仅直连小米官方换取视频令牌）" : "Direct Account Login (bypasses 70036 QR error; password is never stored)")}</div>
      <div class="form-grid">
        ${bf(esc, isZh ? "小米 ID / 手机号 / 邮箱" : "Xiaomi ID / Phone / Email", "vid_xm_user", hd.vid_xm_user || "", { attrs: 'autocomplete="username" spellcheck="false"' })}
        ${bf(esc, isZh ? "账号密码" : "Password", "vid_xm_pass", hd.vid_xm_pass || "", { type: "password", attrs: 'autocomplete="current-password"' })}
      </div>
      <div class="acts mt8">${eb("vid_xm_pwd_login", esc(isZh ? "账号直连授权" : "Sign In for P2P"), { ic: icon("account-circle-outline", 14) })}</div>
      ${xmVerifyId ? `<div class="mt8">
        ${bannerHtml(icon, "warn", esc(isZh ? `已发送安全验证码至 ${hd.xm_2fa_target || "绑定手机/邮箱"}` : `Verification code sent to ${hd.xm_2fa_target || "phone/email"}`), { style: "margin:0 0 8px", size: 15, ic: "shield-key-outline" })}
        <div class="acts">
          ${bi(esc, "vid_xm_2fa_code", hd.vid_xm_2fa_code || "", { ph: isZh ? "输入 6 位验证码" : "Verification code", attrs: 'style="max-width:180px" inputmode="numeric" autocomplete="one-time-code"' })}
          ${eb("vid_xm_verify_2fa", esc(isZh ? "提交验证码" : "Verify Code"), { cls: "pri", ic: icon("check", 14) })}
        </div>
      </div>` : ""}
    </div>
  </div>` : "";

  const presetKey = hd.vid_new_preset || "custom";
  const isEzPreset = presetKey === "ezviz";
  const addDrawer = addOpen ? `<div class="sub-card mb12" style="padding:12px">
    <div class="kv"><span>${icon("plus", 15)} <b>${esc(s.vid_add_title)}</b></span></div>
    <div class="form-grid mt8">
      ${bs(esc, isZh ? "品牌模板" : "Brand Preset", "vid_new_preset", presetKey, [["custom", isZh ? "通用 RTSP / ONVIF" : "Generic RTSP / ONVIF"], ["ezviz", isZh ? "萤石 EZVIZ / 海康威视" : "EZVIZ / Hikvision"], ["tplink", "TP-Link / Tapo"], ["dahua", isZh ? "大华 / 乐橙 Imou" : "Dahua / Imou"]], { attrs: 'data-a="lazy" data-mod="ecosystems" data-fn="vid_preset"' })}
      ${bf(esc, isZh ? "名称" : "Name", "vid_new_name", hd.vid_new_name || "", { ph: isZh ? "阳台摄像头" : "Balcony Cam", attrs: "" })}
      ${bf(esc, isZh ? "房间（可选）" : "Room", "vid_new_room", hd.vid_new_room || "", { ph: isZh ? "阳台" : "Balcony", attrs: "" })}
      ${bf(esc, isZh ? "IP 地址" : "Host IP", "vid_new_host", hd.vid_new_host || "", { ph: "10.0.0.50", attrs: `${NO_AUTO} inputmode="decimal"` })}
      ${bf(esc, isZh ? "端口" : "Port", "vid_new_port", hd.vid_new_port || 554, { type: "number", attrs: 'min="1" max="65535" inputmode="numeric"' })}
      ${bf(esc, isZh ? "流路径" : "Stream Path", "vid_new_path", hd.vid_new_path || "/stream1", { attrs: NO_AUTO })}
      ${bf(esc, isZh ? "用户名" : "Username", "vid_new_user", hd.vid_new_user || "", { ph: isEzPreset ? "admin" : "", attrs: NO_AUTO })}
      ${bf(esc, isZh ? (isEzPreset ? "验证码 / 密码" : "密码") : "Password", "vid_new_pass", hd.vid_new_pass || "", { type: "password", attrs: 'autocomplete="new-password"' })}
    </div>
    ${isEzPreset ? `<p class="muted mt8" style="font-size:12px;margin-bottom:0">${esc(s.vid_ezviz_guide)}</p>` : ""}
    <div class="acts mt8">${eb("vid_add_custom", esc(s.vid_save_enable), { cls: "pri", ic: icon("plus", 14) })}</div>
  </div>` : "";

  if (!items.length) {
    return `${toolbar}${xmDrawer}${addDrawer}<p class="muted" style="margin:6px 0">${esc(s.no_cameras)}</p>`;
  }

  const cardsHtml = items.map(({ src, cam }) => {
    const sid = src ? src.id : "";
    const isG2h = !!(src && src.kind === "g2h_ram");
    const isPro = !!(src && src.kind === "aqara_rtsp");
    const primaryEid = (src && src.entity_id) || (cam && cam.entity_id) || "";
    const streams = (cam && Array.isArray(cam.streams) && cam.streams.length)
      ? cam.streams
      : (cam && cam.entity_id ? [{ entity_id: cam.entity_id, name: cam.name || cam.entity_id, state: cam.state ?? "–", domain: "camera" }] : []);
    const playingStream = streams.find((st) => st.entity_id && st.entity_id === rtcEid) || null;
    const activeEid = playingStream ? playingStream.entity_id : ((primaryEid && rtcEid === primaryEid) ? primaryEid : "");
    const isPlaying = !!activeEid;
    const multiStream = streams.length > 1;
    const streamRows = multiStream ? streams.map((st) => {
      const sName = st.name || st.entity_id || "–";
      const stPlaying = !!(st.entity_id && st.entity_id === activeEid);
      return `<div class="cam-stream">
        <div class="cam-stream-top">
          <span class="cam-stream-name" title="${esc(sName)}">${esc(sName)}</span>
          <span class="pill ${ecoPillCls(st.state)}"><span class="dot" aria-hidden="true"></span>${esc(fmtEcoState(st.state, isZh))}</span>
          ${st.entity_id ? (stPlaying
            ? `<button type="button" class="btn sm err" data-a="lazy" data-mod="ecosystems" data-fn="vid_rtc_stop" data-eid="${esc(st.entity_id)}">${icon("stop", 14)}${esc(s.cam_webrtc_stop)}</button>`
            : `<button type="button" class="btn sm pri" data-a="lazy" data-mod="ecosystems" data-fn="vid_rtc_start" data-eid="${esc(st.entity_id)}">${icon("play", 14)}${esc(s.cam_webrtc_play)}</button>`) : ""}
        </div>
        ${st.entity_id ? `<code class="cam-stream-id" title="${esc(st.entity_id)}">${esc(st.entity_id)}</code>` : ""}
      </div>`;
    }).join("") : "";
    const camStatePill = (!multiStream && cam && cam.state && cam.state !== "–")
      ? `<span class="pill ${ecoPillCls(cam.state)}"><span class="dot" aria-hidden="true"></span>${esc(fmtEcoState(cam.state, isZh))}</span>`
      : "";
    const cardName = (cam && cam.name) || (src && src.name) || sid || "–";
    const roomName = (src && src.room) || "";
    const modelStr = (src && src.model) || (cam && cam.model) || "";
    const srcBrand = String((src && src.brand) || (cam && cam.brand) || "").trim();
    const isEz = srcBrand.toUpperCase() === "EZVIZ" || (src && String(src.id || "").startsWith("ezviz_"));
    const typeBadge = isG2h
      ? (isZh ? "G2H 内存直通" : "G2H In-RAM")
      : (isPro
        ? (isZh ? "G2H Pro 8554" : "G2H Pro 8554")
        : ((cam && cam.domain === "unihome")
          ? (isZh ? "米家零唤醒 P2P" : "Xiaomi P2P")
          : (isEz ? (isZh ? "萤石 EZVIZ" : "EZVIZ") : (srcBrand || "RTSP"))));

    let statusBadge = "";
    if (isPro && primaryEid && !src.has_password && src.telnet_open === false) {
      statusBadge = `<span class="pill warn"><span class="dot" aria-hidden="true"></span>${esc(s.vid_pro_port_open)}</span>`;
    } else if (isG2h && primaryEid && src.telnet_open === false && src.rtsp_open === false) {
      statusBadge = `<span class="pill"><span class="dot" aria-hidden="true"></span>${esc(isZh ? "未开启 Telnet Root · HomeKit 正常" : "Telnet Root Closed · HomeKit OK")}</span>`;
    } else if (primaryEid) {
      statusBadge = `<span class="pill ok"><span class="dot" aria-hidden="true"></span>${esc(isZh ? "WebRTC 无损就绪" : "WebRTC Ready")}</span>`;
    } else if (isPro && src.rtsp_open) {
      statusBadge = `<span class="pill warn"><span class="dot" aria-hidden="true"></span>${esc(s.vid_pro_port_open)}</span>`;
    } else if (isG2h && (src.telnet_open || src.rtsp_open)) {
      statusBadge = `<span class="pill pri"><span class="dot" aria-hidden="true"></span>${esc(s.vid_g2h_ready_root)}</span>`;
    } else if (isG2h) {
      statusBadge = `<span class="pill"><span class="dot" aria-hidden="true"></span>${esc(isZh ? "未开启 Telnet Root · HomeKit 正常" : "Telnet Root Closed · HomeKit OK")}</span>`;
    } else if (src) {
      statusBadge = `<span class="pill">${esc(isZh ? "待启用" : "Idle")}</span>`;
    }

    const meta = renderMetaLine([
      src && src.host ? `<code>${esc(src.host)}:${esc(src.port)}</code>` : "",
      modelStr ? `<code>${esc(modelStr)}</code>` : "",
      src && src.mac ? `<code>${esc(src.mac)}</code>` : "",
      (isG2h || isPro) ? esc(isZh ? "Apple HomeKit 共存" : "HomeKit Safe") : "",
    ]);

    if (isPlaying) syncHaWebRtcVideo(`eco:${activeEid}`, true);
    const rtcBadge = rtcSt === "live" ? "" : (rtcSt === "error" ? (rtcErr || "Error") : (isZh ? "WebRTC 连接中…" : "Connecting WebRTC…"));
    const liveBox = isPlaying
      ? `<div style="position:relative;border-radius:12px;overflow:hidden;border:1px solid var(--uh-div);background:#0b1220;aspect-ratio:16/9;margin:8px 0">
          <span class="pill" style="position:absolute;top:8px;inset-inline-start:8px;z-index:2;background:rgba(15,23,42,.76);color:#f8fafc;pointer-events:none${rtcBadge ? "" : ";display:none"}">${esc(rtcBadge)}</span>
          <video id="uh-eco-rtc-video" data-rtc-eid="${esc(activeEid)}" width="1280" height="720" autoplay playsinline muted controls preload="none" style="width:100%;height:100%;object-fit:cover;display:block"></video>
        </div>`
      : "";

    const nonCam = cam ? (cam.entities || []).filter((e) => e && e.domain !== "camera") : [];
    const _ctlDomains = new Set(["switch", "light", "button", "select", "media_player"]);
    const ctlEnts = nonCam.filter((e) => e.entity_id && _ctlDomains.has(e.domain));
    const statEnts = nonCam.filter((e) => !(e.entity_id && _ctlDomains.has(e.domain)));
    const inlineCtlHtml = ctlEnts.slice(0, 2).map((e) => renderEntityRow(e, s, esc, icon, isZh)).join("");
    const extraCtlEnts = ctlEnts.slice(2);
    const statRank = (e) => {
      const k = `${e.name || ""} ${e.key || ""}`;
      if (/电池|电量|battery/i.test(k)) return 0;
      if (/移动侦测|侦测|motion|occup|person/i.test(k)) return 1;
      if (/夜视|night|ir\b/i.test(k)) return 2;
      return 3;
    };
    const showDrawer = statEnts.length > 2 || extraCtlEnts.length > 0;
    const chipEnts = showDrawer
      ? [...statEnts].sort((a, b) => statRank(a) - statRank(b)).slice(0, 3)
      : statEnts;
    const statChipsHtml = chipEnts.length
      ? `<div class="cam-stat-chips">${chipEnts.map((e) => {
          const unit = hasValState(e.state) ? fmtUnit(e.unit, isZh) : "";
          const val = `${fmtEcoState(e.state, isZh, e.option_labels, e.state_label)}${unit ? ` ${unit}` : ""}`;
          return `<span class="cam-stat-chip"><span>${esc(_cleanEcoLabel(e.name || "–"))}</span><b>${esc(val)}</b></span>`;
        }).join("")}</div>`
      : "";
    const allExtra = showDrawer ? [...statEnts, ...extraCtlEnts] : [];
    const statDrawer = allExtra.length
      ? subBox(
          icon,
          false,
          `${icon("tune", 15)}<span>${esc(isZh ? "设备状态与参数" : "Status & Parameters")} (${allExtra.length})</span>`,
          `<div class="kv-rows">${allExtra.map((e) => renderEntityRow(e, s, esc, icon, isZh)).join("")}</div>`,
          `lazy.ecosystems.vid_stat_${esc(sid || cardName)}`,
          "margin:0",
        )
      : "";
    const subdevs = (cam && Array.isArray(cam.subdevices)) ? cam.subdevices : [];
    const subdevBlock = subdevs.length
      ? `<div class="sub-card" style="padding:8px 10px;margin:6px 0 0"><div class="kv"><b>${esc(s.cam_subdevices)}</b><span class="pill num">${subdevs.length}</span></div>${subdevs.map((sd) => `<div class="kv" style="margin-top:4px"><span>${esc(sd.name || sd.id || "–")}${sd.model ? ` <code>${esc(sd.model)}</code>` : ""}</span><span class="pill num">${esc(sd.entity_count ?? (sd.entities ? sd.entities.length : 0))}</span></div>`).join("")}</div>`
      : "";

    let cfgDrawer = "";
    if (src) {
      const kName = hd[`vid_name_${sid}`] !== undefined ? hd[`vid_name_${sid}`] : (src.name || "");
      const kRoom = hd[`vid_room_${sid}`] !== undefined ? hd[`vid_room_${sid}`] : (src.room || "");
      const kUser = hd[`vid_u_${sid}`] !== undefined ? hd[`vid_u_${sid}`] : (src.username || "");
      const kPass = hd[`vid_p_${sid}`] !== undefined ? hd[`vid_p_${sid}`] : "";
      const kPath = hd[`vid_path_${sid}`] !== undefined ? hd[`vid_path_${sid}`] : (src.path || (isG2h ? "/14" : (isPro ? "/1080p" : "/stream1")));
      const probeRes = hd[`vid_probe_${sid}`];
      const drawerBusy = !!(busy && busy.has(`vid:${sid}`));
      const autoOpen = (isPro && !src.enabled && !!src.rtsp_open) || !!hd[`vid_open_${sid}`] || !!probeRes;
      const pathSelect = isG2h
        ? `<label class="field"><span>${isZh ? "码流分辨率" : "Channel"}</span><select data-bind="lazy.ecosystems.vid_path_${esc(sid)}">${[["/14", "1080p/720p HD (/14)"], ["/15", "SD (/15)"]].map(([v, l]) => opt(v, l, kPath === v, false, esc)).join("")}</select></label>`
        : (isPro
          ? `<label class="field"><span>${isZh ? "码流分辨率" : "Stream"}</span><select data-bind="lazy.ecosystems.vid_path_${esc(sid)}">${[["/1080p", "1080p HD (/1080p)"], ["/720p", "720p (/720p)"], ["/360p", "360p (/360p)"]].map(([v, l]) => opt(v, l, kPath === v, false, esc)).join("")}</select></label>`
          : `<label class="field"><span>${isZh ? "RTSP 路径" : "RTSP Path"}</span><input ${isEz ? `list="uh-ez-paths-${esc(sid)}" ` : ""}data-bind="lazy.ecosystems.vid_path_${esc(sid)}" value="${esc(kPath)}" placeholder="${isEz ? "/Streaming/Channels/101" : "/stream1"}" spellcheck="false" autocorrect="off" autocapitalize="none">${isEz ? `<datalist id="uh-ez-paths-${esc(sid)}"><option value="/Streaming/Channels/101"></option><option value="/Streaming/Channels/102"></option><option value="/Streaming/Channels/201"></option><option value="/h264/ch1/main/av_stream"></option></datalist>` : ""}</label>`);
      const guideNote = isPro
        ? `<p class="muted" style="font-size:12px;margin:0 0 8px">${esc(s.vid_pro_guide)}</p>`
        : (isG2h && !src.telnet_open && !src.rtsp_open
          ? `<p class="muted" style="font-size:12px;margin:0 0 8px">${esc(s.vid_g2h_unrooted)}</p>`
          : (isEz ? `<p class="muted" style="font-size:12px;margin:0 0 8px">${esc(s.vid_ezviz_guide)}</p>` : ""));
      const g2hDisabled = isG2h && src.telnet_open === false && src.rtsp_open === false;
      const sa = `data-sid="${esc(sid)}"`;
      cfgDrawer = subBox(icon, autoOpen, `${icon("cog-outline", 15)}<span>${esc(s.vid_cfg_drawer)}</span>`, `
          ${guideNote}
          <div class="form-grid">
            ${bf(esc, isZh ? "显示名称" : "Name", `vid_name_${esc(sid)}`, kName, { attrs: 'autocomplete="off"' })}
            ${bf(esc, isZh ? "所在房间" : "Room", `vid_room_${esc(sid)}`, kRoom, { ph: isZh ? "客厅 / 主卧 / 厨房" : "Living Room", attrs: 'autocomplete="off"' })}
            ${pathSelect}
            ${!isG2h ? bf(esc, isZh ? "RTSP 用户名" : "RTSP User", `vid_u_${esc(sid)}`, kUser, { ph: isPro ? "Aqara App RTSP 账号" : "admin" }) + bf(esc, isZh ? "RTSP 密码（留空保留）" : "RTSP Password", `vid_p_${esc(sid)}`, kPass, { type: "password", ph: src.has_password ? "***" : "", attrs: 'autocomplete="new-password"' }) : ""}
          </div>
          <div class="acts mt8">
            ${isG2h
              ? `${eb("vid_g2h_enable", esc(s.vid_g2h_enable), { cls: "pri", ic: drawerBusy ? icon("refresh", 14, "spin") : icon("play", 14), attrs: sa, dis: drawerBusy || g2hDisabled })}
                 ${(src.enabled || src.rtsp_open) ? eb("vid_g2h_restore", esc(s.vid_g2h_restore), { ic: icon("refresh", 14), attrs: sa, dis: drawerBusy }) : ""}
                 ${src.enabled ? eb("vid_save_src", esc(s.save), { ic: icon("check", 14), attrs: sa, dis: drawerBusy }) : ""}`
              : `${eb("vid_probe_src", esc(s.vid_probe), { ic: icon("lan-connect", 14), attrs: sa, dis: drawerBusy })}
                 ${eb("vid_save_src", esc(src.enabled ? s.save : s.vid_save_enable), { cls: "pri", ic: icon("check", 14), attrs: sa, dis: drawerBusy })}
                 ${src.configured && src.enabled ? eb("vid_disable_src", esc(s.vid_disable), { cls: "danger-ghost", ic: icon("stop", 14), attrs: sa, dis: drawerBusy }) : ""}`}
          </div>
          ${probeRes ? `<p class="muted" style="font-size:12px;margin:6px 0 0">${probeRes.ok ? `✓ ${esc((probeRes.codecs || []).join(" / ") || "RTSP 200 OK")}` : `✕ ${esc(probeRes.auth_required ? (isZh ? "端口连通，需核对 RTSP 账号与密码 (401)" : "Auth required (401)") : (probeRes.error || "Unreachable"))}`}</p>` : ""}`,
        `lazy.ecosystems.vid_open_${esc(sid)}`,
      );
    }

    const camFootHtml = primaryEid ? `<div class="card-foot">
        ${isPlaying
          ? `<button type="button" class="btn sm err" data-a="lazy" data-mod="ecosystems" data-fn="vid_rtc_stop" data-eid="${esc(activeEid)}">${icon("stop", 14)}${esc(s.cam_webrtc_stop)}</button>`
          : (!multiStream ? `<button type="button" class="btn sm pri" data-a="lazy" data-mod="ecosystems" data-fn="vid_rtc_start" data-eid="${esc(primaryEid)}">${icon("play", 14)}${esc(s.cam_webrtc_play)}</button>` : "")}
        <button type="button" class="btn sm" data-a="lazy" data-mod="ecosystems" data-fn="open_entity" data-eid="${esc(primaryEid)}">${icon("camera-outline", 14)}${esc(s.cam_open)}</button>
      </div>` : "";
    const camBottomHtml = (cfgDrawer || statDrawer || camFootHtml)
      ? `<div class="eco-card-bottom">${statDrawer}${cfgDrawer}${camFootHtml}</div>`
      : "";
    return `<article class="card eco-cam-card">
      <h2>${icon("camera-outline", 20)}<span class="eco-hd-title" title="${esc(cardName)}">${esc(cardName)}</span><span class="eco-hd-ctl">${roomName ? `<span class="pill">${esc(roomName)}</span>` : ""}<span class="pill pri">${esc(typeBadge)}</span></span></h2>
      ${(statusBadge || camStatePill) ? `<div class="meta-line" style="margin-bottom:4px">${statusBadge}${camStatePill}</div>` : ""}
      ${meta}
      ${liveBox}
      ${streamRows ? `<div class="kv-rows">${streamRows}</div>` : ""}
      ${statChipsHtml}
      ${inlineCtlHtml ? `<div class="kv-rows">${inlineCtlHtml}</div>` : ""}
      ${subdevBlock}
      ${camBottomHtml}
    </article>`;
  }).join("");

  return `${toolbar}${xmDrawer}${addDrawer}<div class="grid eco-cam-grid">${cardsHtml}</div>`;
}

function protoFields(pid, cfg, hints, d, s, esc) {
  const fld = s.fields;
  const val = (k, fb) => draftOr(d, k, fb);
  switch (pid) {
    case "thread":
      return `<div class="form-grid">
        ${bf(esc, fld.otbr_url, "thread_otbr_url", val("thread_otbr_url", cfg.otbr_url || hints.otbr_url || ""), { fCls: "span2", ph: hints.otbr_url || "http://homeassistant.local:8081" })}
        ${bf(esc, fld.dataset_name, "thread_dataset", val("thread_dataset", cfg.dataset_name || ""), { fCls: "span2", ph: "MyThreadNetwork", attrs: 'autocomplete="off"' })}
      </div>`;
    case "zigbee":
      return `<div class="form-grid">
        ${bs(esc, fld.zigbee_backend, "zigbee_backend", val("zigbee_backend", cfg.backend || "auto"), [["auto", fld.z_auto], ["zha", "ZHA"], ["zigbee2mqtt", "Zigbee2MQTT"], ["deconz", "deCONZ"]])}
        ${bf(esc, fld.zigbee_topic, "zigbee_mqtt_topic", val("zigbee_mqtt_topic", cfg.mqtt_topic || "zigbee2mqtt"), { ph: "zigbee2mqtt" })}
        ${bf(esc, fld.zigbee_z2m_url, "zigbee_z2m_url", val("zigbee_z2m_url", cfg.z2m_url || ""), { fCls: "span2", ph: "http://10.0.0.10:8080" })}
      </div>`;
    case "aqara":
      return `<div class="form-grid">
        ${bs(esc, fld.aqara_mode, "aqara_enabled", val("aqara_enabled", cfg.enabled || "auto"), [["auto", fld.tri_auto], ["on", fld.tri_on], ["off", fld.tri_off]])}
        ${bf(esc, fld.aqara_password, "aqara_password", val("aqara_password", ""), { type: "password", ph: cfg.has_password ? "***" : "", attrs: 'autocomplete="new-password"' })}
        ${bf(esc, fld.aqara_hosts, "aqara_hosts", val("aqara_hosts", (cfg.hosts || []).join(", ")), { fCls: "span2", ph: "10.0.0.6, 10.0.0.7" })}
      </div>`;
    case "matter":
      return `<div class="form-grid">${bf(esc, fld.matter_url, "matter_server_url", val("matter_server_url", cfg.server_url || hints.server_url || ""), { fCls: "span2", ph: hints.server_url || "ws://10.0.0.10:5580/ws" })}</div>`;
    case "homekit":
      return swRow('data-bind="lazy.ecosystems.homekit_bridges"', d.homekit_bridges !== undefined ? !!d.homekit_bridges : (cfg.include_bridges !== false), fld.homekit_bridges, esc);
    case "lan_iot":
      return `<div class="form-grid">
        ${bf(esc, fld.lan_mqtt_host, "lan_mqtt_host", val("lan_mqtt_host", cfg.mqtt_host || hints.mqtt_host || ""), { ph: hints.mqtt_host || "10.0.0.10", attrs: `${NO_AUTO} inputmode="decimal"` })}
        ${bf(esc, fld.lan_mqtt_port, "lan_mqtt_port", val("lan_mqtt_port", cfg.mqtt_port || hints.mqtt_port || 1883), { type: "number", attrs: 'min="1" max="65535" inputmode="numeric"' })}
      </div>`;
    default:
      return "";
  }
}

function renderProtocolCard(pid, proto, s, { busy, draft, protoProbe, esc, icon, isZh }) {
  const tProto = (s.protos && s.protos[pid]) || { name: pid, desc: "" };
  const isOn = !!proto.enabled;
  const isBusy = busy && busy.has(`proto:${pid}`);
  const cfg = proto.config || {};
  const hints = proto.hints || {};
  const entries = proto.ha_entries || [];
  const devs = proto.devices || [];
  const hubs = proto.hubs || [];
  const count = proto.device_count || devs.length || hubs.length;
  const openKey = `open_${pid}`;
  const isOpen = !!(draft && draft[openKey]);
  const pr = protoProbe && protoProbe[pid];

  const devRow = (dv) => {
    const sub = [dv.brand || dv.domain, dv.model ? `<code>${esc(dv.model)}</code>` : ""].filter(Boolean).join(" · ");
    return `<div class="kv"><span>${esc(dv.name || "–")}${sub ? ` <small class="muted">(${sub})</small>` : ""}</span><span class="num muted">${dv.entity_count ? `${esc(dv.entity_count)} ${esc(s.entities)}` : "–"}</span></div>`;
  };

  const headList = devs.slice(0, 2).map(devRow).join("");
  const tailList = devs.slice(2);
  const hubPills = hubs.length
    ? `<div class="meta-line" style="margin-top:2px"><span>${esc(s.hubs_discovered)}:</span>${hubs.map((h) => `<span class="pill ${h.running ? "ok" : ""}"><span class="dot" aria-hidden="true"></span><code>${esc(h.host)}</code>${h.name ? ` · ${esc(h.name)}` : ""} (${esc(h.running ? s.running : s.idle)})</span>`).join("")}</div>`
    : "";
  const entryPills = entries.length
    ? `<div class="meta-line" style="margin-top:2px">${entries.slice(0, 4).map((e) => `<span class="pill">${esc(e.label || e.domain)}: ${esc(e.title)}</span>`).join("")}</div>`
    : "";

  const fieldsHtml = protoFields(pid, cfg, hints, draft || {}, s, esc);
  const pa = `data-proto="${esc(pid)}"`;
  const activeSummaryInner = isOn ? `${entryPills}${hubPills}${headList ? `<div class="kv-rows">${headList}</div>` : ""}${tailList.length ? subBox(icon, false, `<span>${esc(s.more_devices)} (${tailList.length})</span>`, `<div class="kv-rows">${tailList.map(devRow).join("")}</div>`, "", "margin:0") : ""}` : "";
  return `<article class="card eco-proto-card${isOn ? "" : " is-off"}">
    <h2>${icon(PROTO_ICONS[pid] || "hub", 20)}<span class="eco-hd-title" title="${esc(tProto.name)}">${esc(tProto.name)}</span>
      <span class="eco-hd-ctl">
        ${dotPill(esc(isOn ? (proto.ha_detected ? s.ha_detected : s.enabled_on) : s.enabled_off), isOn ? (proto.ha_detected ? "ok" : "pri") : "")}
        ${count ? `<span class="pill pri num">${esc(count)}</span>` : ""}
        <button type="button" class="tog ${isOn ? "on" : ""}" aria-pressed="${isOn}" data-a="lazy" data-mod="ecosystems" data-fn="proto_toggle" ${pa} data-next="${isOn ? "0" : "1"}" ${isBusy ? "disabled" : ""} title="${esc(isOn ? s.enabled_on : s.enabled_off)}"></button>
      </span>
    </h2>
    <div class="eco-proto-body">
      <p class="muted" style="margin:0;font-size:12.5px">${esc(isOn ? tProto.desc : s.proto_disabled_msg)}</p>
      ${activeSummaryInner ? `<div class="eco-proto-summary">${activeSummaryInner}</div>` : ""}
      ${pr ? bannerHtml(icon, pr.reachable ? "ok" : "err", `<b>${esc(pr.reachable ? s.probe_ok : s.probe_fail)}</b>${pr.reachable && pr.rtt_ms != null ? ` · <span class="num">${esc(pr.rtt_ms)} ${isZh ? "毫秒" : "ms"}</span>` : ""}${pr.detail ? ` · ${esc(pr.detail)}` : ""}${!pr.reachable && pr.error ? ` (${esc(pr.error)})` : ""}`, { style: "margin:2px 0 0", cls: pr.reachable ? "" : "eco-err-msg", title: !pr.reachable && pr.error ? esc(pr.error) : "" }) : ""}
    </div>
    <div class="eco-card-bottom">
      ${subBox(icon, isOpen, `${icon("shield-key-outline", 15)}<span>${esc(s.config_btn)}</span>`, `
          ${fieldsHtml}
          <div class="card-foot" style="margin-top:0;padding-top:8px">
            ${eb("proto_probe", esc(s.probe), { ic: isBusy ? icon("refresh", 14, "spin") : icon("magnify", 15), attrs: pa, dis: isBusy || !isOn })}
            ${fieldsHtml ? eb("proto_save", esc(s.save), { cls: "pri", ic: icon("check", 15), attrs: pa, dis: isBusy }) : ""}
          </div>`, `lazy.ecosystems.${openKey}`, "margin:0")}
    </div>
  </article>`;
}

const LAN_BRAND_META = {
  gree: { zh: "格力 (UDP 7000)", en: "Gree (UDP 7000)", port: 7000 },
  midea: { zh: "美的 / VRF (6444)", en: "Midea / VRF (6444)", port: 6444 },
  daikin: { zh: "大金 (HTTP)", en: "Daikin (HTTP)", port: 80 },
  broadlink: { zh: "奥克斯 / 博联 (UDP 80)", en: "AUX / Broadlink (UDP 80)", port: 80 },
  tuya: { zh: "涂鸦本地 (TCP 6668)", en: "Tuya Local (TCP 6668)", port: 6668 },
  homeconnect: { zh: "博西家电 (Home Connect LAN)", en: "Home Connect LAN (Bosch/Siemens)", port: 443 },
  tplink: { zh: "TP-Link Kasa / Tapo (9999)", en: "TP-Link Kasa / Tapo (9999)", port: 9999 },
  shelly: { zh: "Shelly Gen1/2/3 (HTTP)", en: "Shelly Gen1/2/3 (HTTP)", port: 80 },
  yeelight: { zh: "Yeelight Wi-Fi (TCP 55443)", en: "Yeelight Wi-Fi (TCP 55443)", port: 55443 },
  wiz: { zh: "WiZ 智能照明 (UDP 38899)", en: "WiZ Lighting (UDP 38899)", port: 38899 },
  hue: { zh: "Philips Hue Bridge (CLIP v2)", en: "Philips Hue Bridge (CLIP v2)", port: 443 },
};
const LAN_BRAND_ORDER = [
  "gree", "midea", "daikin", "broadlink", "tuya", "homeconnect",
  "tplink", "shelly", "yeelight", "wiz", "hue",
];

function renderLanBrandsCard(data, hd, busy, s, esc, icon, isZh) {
  const lb = data.lan_brands || {};
  const brands = lb.brands || {};
  const scanRes = hd.lan_scan || null;
  const rawDiscovered = (scanRes && Array.isArray(scanRes.discovered)) ? scanRes.discovered : (Array.isArray(lb.discovered) ? lb.discovered : []);
  const discovered = rawDiscovered.filter((dv) => dv && !dv.configured && LAN_BRAND_ORDER.includes(dv.brand));
  const rawHints = Array.isArray(lb.ha_hints) ? lb.ha_hints : [];
  const hints = rawHints.filter((h) => h && !h.configured && (LAN_BRAND_ORDER.includes(h.brand) || h.brand === "haier"));
  const lbBusy = busy && busy.has("lan_brands");
  const curBrand = LAN_BRAND_ORDER.includes(hd.lb_brand) ? hd.lb_brand : "gree";
  const defPort = (LAN_BRAND_META[curBrand] && LAN_BRAND_META[curBrand].port) || 7000;
  const lbHost = draftOr(hd, "lb_host");
  const lbFields = [
    [s.lan_host, "lb_host", lbHost, { ph: "10.0.0.20", attrs: `${NO_AUTO} inputmode="decimal"` }],
    [s.lan_port, "lb_port", draftOr(hd, "lb_port", defPort), { type: "number", attrs: 'min="1" max="65535" inputmode="numeric"' }],
    [s.lan_name, "lb_name", draftOr(hd, "lb_name"), { attrs: 'autocomplete="off"' }],
    [s.lan_dev_id, "lb_dev_id", draftOr(hd, "lb_dev_id"), {}],
    [s.lan_mac, "lb_mac", draftOr(hd, "lb_mac"), {}],
    [s.lan_ver, "lb_ver", draftOr(hd, "lb_ver", curBrand === "tuya" ? "3.3" : ""), { ph: "3.3 / 2" }],
    [s.lan_model, "lb_model", draftOr(hd, "lb_model"), {}],
    [s.lan_token, "lb_token", draftOr(hd, "lb_token"), { type: "password", attrs: 'autocomplete="new-password"' }],
    [s.lan_key, "lb_key", draftOr(hd, "lb_key"), { type: "password", attrs: 'autocomplete="new-password"' }],
  ];
  if (curBrand === "tplink" || curBrand === "shelly") {
    lbFields.push([s.lan_username, "lb_user", draftOr(hd, "lb_user"), {}], [s.lan_password, "lb_pass", draftOr(hd, "lb_pass"), { type: "password", attrs: 'autocomplete="new-password"' }]);
  }
  const probeRes = hd.lan_probe || null;

  const activeBrandTiles = [];
  let idleBrandCnt = 0;
  for (const b of LAN_BRAND_ORDER) {
    const info = brands[b] || {};
    const cnt = Array.isArray(info.devices) ? info.devices.length : 0;
    const onl = info.online_count || 0;
    if (cnt > 0) {
      const lbl = isZh ? LAN_BRAND_META[b].zh : LAN_BRAND_META[b].en;
      activeBrandTiles.push(`<div class="eco-strip-item"><span>${esc(lbl)}</span><span class="pill ${onl > 0 ? "ok" : "pri"}">${esc(cnt)}${onl > 0 ? ` · ${esc(onl)} ${esc(s.lan_online)}` : ""}</span></div>`);
    } else idleBrandCnt++;
  }
  const brandPills = activeBrandTiles.length
    ? `<div class="eco-strip">${activeBrandTiles.join("")}${idleBrandCnt ? `<div class="eco-strip-item"><span class="muted">${esc(isZh ? `+ ${idleBrandCnt} 个待添加支持品牌` : `+ ${idleBrandCnt} more supported`)}</span></div>` : ""}</div>`
    : `<div class="meta-line mb10"><span class="pill">${esc(isZh ? `支持 ${LAN_BRAND_ORDER.length} 个主流局域网直连品牌（按需下方添加）` : `${LAN_BRAND_ORDER.length} LAN brands supported`)}</span></div>`;

  const configuredRows = LAN_BRAND_ORDER.flatMap((b) => {
    const info = brands[b] || {};
    const bLbl = isZh ? LAN_BRAND_META[b].zh : LAN_BRAND_META[b].en;
    return (info.devices || []).map((dv) => {
      const ba = `data-brand="${esc(b)}" data-host="${esc(dv.host)}" data-devid="${esc(dv.device_id || "")}"`;
      return `<div class="row">
      <div class="name"><b>${esc(dv.name || dv.model || dv.host)}</b><small><span class="pill">${esc(bLbl)}</span> <code>${esc(dv.host)}:${esc(dv.port ?? defPort)}</code>${dv.device_id ? ` · <code>${esc(dv.device_id)}</code>` : ""}${dv.has_local_key || dv.has_key || dv.has_token ? ` <span class="pill ok">${icon("lock", 12)} ${esc(isZh ? "已配密钥" : "Keyed")}</span>` : ""}</small></div>
      <div class="acts">
        ${eb("lan_edit", esc(s.lan_edit), { attrs: ba })}
        ${eb("lan_probe", esc(s.lan_probe), { attrs: `${ba} data-port="${esc(dv.port ?? defPort)}"`, dis: lbBusy })}
        ${eb("lan_delete", esc(s.lan_del), { cls: "danger-ghost", attrs: ba, dis: lbBusy })}
      </div>
    </div>`;
    });
  }).join("");

  const discList = discovered.length || hints.length ? fsBlock(icon, "magnify", `${esc(s.lan_disc_title)} (${discovered.length || hints.length})`, `
    ${discovered.map((dv) => {
      const da = `data-brand="${esc(dv.brand)}" data-host="${esc(dv.host)}" data-port="${esc(dv.port || "")}" data-name="${esc(dv.name || "")}" data-devid="${esc(dv.device_id || "")}"`;
      const daFull = `${da} data-mac="${esc(dv.mac || "")}" data-model="${esc(dv.model || "")}" data-ver="${esc(dv.version || "")}"`;
      return `<div class="row">
      <div class="name"><b>${esc(dv.name || dv.model || dv.host)}</b><small><span class="pill">${esc(dv.brand)}</span> <code>${esc(dv.host)}:${esc(dv.port ?? "")}</code>${dv.device_id ? ` · <code>${esc(dv.device_id)}</code>` : ""}${dv.configured ? ` · <span class="pill ok">${esc(s.lan_configured)}</span>` : (dv.ready_zero_key ? ` · <span class="pill pri">${esc(s.lan_ready)}</span>` : ` · <span class="pill warn">${esc(s.lan_need_key)}</span>`)}${dv.ha_has_credentials ? ` · <span class="pill">${esc(s.lan_ha_cred)}</span>` : ""}</small></div>
      <div class="acts">
        ${LAN_BRAND_ORDER.includes(dv.brand) && dv.ready_zero_key && !dv.configured ? eb("lan_add_ready", esc(s.lan_add), { cls: "pri", attrs: daFull, dis: lbBusy }) : ""}
        ${dv.brand === "hue" && !dv.configured ? eb("lan_hue_pair", esc(s.lan_hue_pair), { cls: "pri", ic: icon("key-variant", 14), attrs: `${da} data-port="${esc(dv.port || 443)}"`, dis: lbBusy }) : ""}
        ${LAN_BRAND_ORDER.includes(dv.brand) ? eb("lan_pick_disc", esc(s.lan_fill), { attrs: daFull }) : ""}
      </div>
    </div>`;
    }).join("")}
    ${!discovered.length && hints.map((h) => `<div class="row">
      <div class="name"><b>${esc(h.name || h.title || h.host)}</b><small><span class="pill">${esc(h.brand)}</span> <code>${esc(h.host)}</code>${h.has_credentials ? ` · <span class="pill ok">${esc(s.lan_ha_cred)}</span>` : ""}</small></div>
    </div>`).join("")}`, { mt: 12, pt: 12, fs: 13.5, icSize: 15 }) : "";

  return `<article class="card">
    <h2>${icon("lan-connect", 20)}<span>${esc(s.lan_title)}</span><span class="sp"></span>
      <span class="pill ${lb.total_configured ? "pri" : ""} num">${esc(lb.total_configured || 0)} ${esc(s.devices)}</span>
    </h2>
    <p class="muted eco-note">${esc(s.lan_hint)}</p>
    ${brandPills}
    <div class="acts mb10">
      ${eb("lan_scan", esc(s.lan_scan), { cls: "pri", ic: lbBusy ? icon("refresh", 14, "spin") : icon("magnify", 15), dis: lbBusy })}
      ${eb("lan_connect_ready", esc(s.lan_connect_ready), { ic: icon("flash", 15), dis: lbBusy })}
      ${eb("lan_import_ha", esc(s.lan_import_ha), { ic: icon("home-import-outline", 15), dis: lbBusy })}
    </div>
    ${discList}
    ${fsBlock(icon, "devices", `${esc(s.lan_cfg_title)} (${lb.total_configured || 0})`, configuredRows || `<p class="muted" style="margin:0;font-size:12.5px">${esc(s.lan_none)}</p>`, { mt: 12, pt: 12, fs: 13.5, icSize: 15 })}
    ${ecoBox(icon, "plus", 15, esc(s.lan_form_title), `
        <div class="form-grid my10">
          ${bs(esc, s.lan_brand, "lb_brand", curBrand, LAN_BRAND_ORDER.map((b) => [b, isZh ? LAN_BRAND_META[b].zh : LAN_BRAND_META[b].en]))}
          ${lbFields.map(([l, k, v, o]) => bf(esc, l, k, v, o)).join("")}
        </div>
        ${curBrand === "homeconnect" ? `<p class="muted" style="margin:0 0 10px;font-size:12px">${esc(isZh ? "提示：首次授权登录或导入 .zip 配置文件可在下方「大家电生态 → 博西家电本地直连」完成，已导入设备统一在此管理。" : "Tip: Complete OAuth authorization or .zip profile import under Appliances → Home Connect LAN; configured devices are managed here.")}</p>` : ""}
        ${probeRes ? bannerHtml(icon, probeRes.ok ? "ok" : "err", `<b>${esc(probeRes.ok ? s.lan_probe_ok : s.probe_fail)}</b> (${esc(probeRes.brand || curBrand)})`, { style: "margin:0 0 10px", cls: probeRes.ok ? "" : "eco-err-msg" }) : ""}
        <div class="card-foot">
          ${curBrand === "hue" ? eb("lan_hue_pair", esc(s.lan_hue_pair), { cls: "pri", ic: icon("key-variant", 15), dis: lbBusy || !lbHost }) : ""}
          ${eb("lan_probe", esc(s.lan_probe), { ic: lbBusy ? icon("refresh", 14, "spin") : icon("magnify", 15), dis: lbBusy || !lbHost })}
          ${eb("lan_save", esc(s.lan_save), { cls: "pri", ic: icon("check", 15), dis: lbBusy || !lbHost })}
          ${eb("lan_new", esc(s.lan_new))}
        </div>`, { bind: "lazy.ecosystems.lb_open", open: draftOr(hd, "lb_open", !!lbHost) })}
  </article>`;
}

function renderHaierSection(data, hd, haierProbe, busy, s, esc, icon) {
  const haierAcct = data.haier_account || {};
  const haierList = Array.isArray(data.haier_lan) ? data.haier_lan : [];
  const editing = (hd.h_edit_host && haierList.find((x) => x.host === hd.h_edit_host)) || haierList[0] || {};
  const hHost = draftOr(hd, "h_host", editing.host || "");
  const hBusy = busy && busy.has("haier_lan");
  const hcBusy = busy && busy.has("haier_cloud");
  const normDid = (v) => String(v || "").replace(/[:\-]/g, "").trim().toLowerCase();
  const hHostSet = new Set(haierList.map((x) => String(x.host || "").trim().toLowerCase()).filter(Boolean));
  const hMacSet = new Set(haierList.map((x) => normDid(x.mac)).filter(Boolean));
  const disc = (Array.isArray(hd.haier_disc) ? hd.haier_disc : []).filter((dv) => {
    const h = String(dv && dv.host || "").trim().toLowerCase();
    const m = normDid(dv && (dv.device_id || dv.mac));
    return !(h && hHostSet.has(h)) && !(m && hMacSet.has(m));
  });
  const loggedIn = !!haierAcct.logged_in;

  const haierFormBody = `<div class="form-grid mb10">
      ${bf(esc, s.haier_user, "haier_user", hd.haier_user || "", { ph: "138..." })}
      ${bf(esc, s.haier_pass, "haier_pass", hd.haier_pass || "", { type: "password", attrs: 'autocomplete="new-password"' })}
      ${bf(esc, s.haier_rtok, "haier_rtok", hd.haier_rtok || "", { type: "password", attrs: 'autocomplete="off"' })}
      ${bf(esc, s.haier_atok, "haier_atok", hd.haier_atok || "", { type: "password", attrs: 'autocomplete="off"' })}
      ${bs(esc, s.haier_app_src, "haier_app_src", hd.haier_app_src || haierAcct.app_source || "app", [["app", "Haier App"], ["haier", "Haier"]])}
    </div>
    <div class="acts mb8">
      ${eb("haier_login", esc(s.haier_login), { cls: "pri", ic: hcBusy ? icon("refresh", 14, "spin") : icon("check", 15), dis: hcBusy })}
      ${eb("haier_sync", esc(s.haier_sync), { ic: icon("refresh", 14, hcBusy ? "spin" : ""), dis: hcBusy })}
      ${eb("haier_discover", esc(s.haier_discover), { ic: icon("magnify", 15), dis: hcBusy })}
      ${loggedIn ? eb("haier_logout", esc(s.haier_logout), { cls: "danger-ghost", dis: hcBusy }) : ""}
    </div>
    ${disc.length ? `<div class="sub-card mt6"><div class="sub-card-body"><b style="font-size:12.5px">${esc(s.haier_disc_found)} (${disc.length})</b>${disc.map((dv) => `<div class="row"><div class="name"><b><code>${esc(dv.host)}:${esc(dv.port ?? 56800)}</code></b><small><code>${esc(dv.device_id || "–")}</code>${dv.protocol_tag ? ` · ${esc(dv.protocol_tag)}` : ""}</small></div>${eb("haier_pick_disc", esc(s.haier_apply), { attrs: `data-host="${esc(dv.host || "")}" data-port="${esc(dv.port || 56800)}" data-mac="${esc(dv.device_id || "")}"` })}</div>`).join("")}</div></div>` : ""}`;
  const haierFold = detailsBox(
    "eco-details",
    "lazy.ecosystems.haier_cloud_open",
    hd.haier_cloud_open !== undefined ? !!hd.haier_cloud_open : (loggedIn || !!hd.haier_user || !!disc.length),
    `${icon("cloud-check-outline", 16)}<span>${esc(s.haier_cloud_title)}</span><span class="sp"></span>${dotPill(esc(loggedIn ? (haierAcct.account_hint || s.haier_logged_in) : s.haier_logged_out), loggedIn ? "ok" : "")}${icon("chevron-down", 16, "chev")}`,
    haierFormBody,
  );
  const cloudSec = `<div class="mt12">${haierFold}</div>`;

  const multiRows = haierList.length ? `<div class="mb10">${haierList.map((dv) => `<div class="row">
    <div class="name"><b>${esc(dv.name || dv.model || dv.host)}</b><small><code>${esc(dv.host)}:${esc(dv.port ?? 56800)}</code> · <code>${esc(dv.model || "–")}</code>${dv.mac ? ` · <code>${esc(dv.mac)}</code>` : ""}${dv.has_key ? " · 🔐" : ""}</small></div>
    <div class="acts">
      ${eb("haier_edit", esc(s.haier_edit), { attrs: `data-host="${esc(dv.host)}"` })}
      ${eb("haier_probe", esc(s.haier_probe), { attrs: `data-host="${esc(dv.host)}" data-port="${esc(dv.port ?? 56800)}" data-mac="${esc(dv.mac || "")}" data-model="${esc(dv.model || "LHPA200-1.0HU1")}"`, dis: hBusy })}
      ${eb("haier_delete", esc(s.haier_del), { cls: "danger-ghost", attrs: `data-host="${esc(dv.host)}"`, dis: hBusy })}
    </div>
  </div>`).join("")}</div>` : "";

  const hFields = [
    [s.haier_host, "h_host", hHost, { ph: "10.0.0.8", attrs: `${NO_AUTO} inputmode="decimal"` }],
    [s.haier_port, "h_port", draftOr(hd, "h_port", editing.port || 56800), { type: "number", attrs: 'min="1" max="65535" inputmode="numeric"' }],
    [s.haier_name, "h_name", draftOr(hd, "h_name", editing.name || ""), { attrs: 'autocomplete="off"' }],
    [s.haier_model, "h_model", draftOr(hd, "h_model", editing.model || "LHPA200-1.0HU1"), { ph: "LHPA200-1.0HU1" }],
    [s.haier_mac, "h_mac", draftOr(hd, "h_mac", editing.mac || ""), { ph: "001122334455" }],
    [s.haier_key, "h_key", draftOr(hd, "h_key"), { type: "password", attrs: 'autocomplete="new-password"' }],
  ];
  const lanSec = fsBlock(icon, "lan-connect", esc(s.haier_lan_title), `
    ${multiRows}
    <div class="form-grid mb10">${hFields.map(([l, k, v, o]) => bf(esc, l, k, v, o)).join("")}</div>
    ${haierProbe ? bannerHtml(icon, haierProbe.reachable ? "ok" : "err", haierProbe.reachable ? `${esc(s.haier_ok)}: <code>${esc(haierProbe.model || "–")}</code>` : esc(haierProbe.error || s.probe_fail), { style: "margin:0 0 10px", cls: haierProbe.reachable ? "" : "eco-err-msg", title: haierProbe.reachable ? "" : esc(haierProbe.error || s.probe_fail) }) : ""}
    <div class="card-foot">
      ${eb("haier_probe", esc(s.haier_probe), { ic: hBusy ? icon("refresh", 14, "spin") : icon("magnify", 15), dis: hBusy || !hHost })}
      ${eb("haier_save", esc(s.haier_save), { cls: "pri", ic: icon("check", 15), dis: hBusy || !hHost })}
      ${eb("haier_new", esc(s.haier_new), { ic: icon("plus", 14) })}
    </div>`, {
    extra: `<span class="sp"></span>${haierList.length ? `<span class="pill pri num">${haierList.length}</span>` : ""}`,
    mt: 16, pt: 14, fs: 14,
  });

  return cloudSec + lanSec;
}

function mbCurrentFilter(cfg, d) {
  const flt = (cfg && cfg.filter) || {};
  const domains = Array.isArray(d.mb_domains) ? d.mb_domains : (Array.isArray(flt.domains) ? flt.domains : ["light", "switch", "climate", "cover", "fan", "lock"]);
  const splitCsv = (v, fb) => (v !== undefined ? String(v).split(",").map((x) => x.trim()).filter(Boolean) : (Array.isArray(fb) ? fb : []));
  return {
    mode: d.mb_mode !== undefined ? d.mb_mode : (flt.mode || "include"),
    domains,
    areas: splitCsv(d.mb_areas, flt.areas),
    labels: splitCsv(d.mb_labels, flt.labels),
    include_entities: splitCsv(d.mb_inc_ents, flt.include_entities),
    exclude_entities: splitCsv(d.mb_exc_ents, flt.exclude_entities),
    merge_companion_sensors: d.mb_merge_comp !== undefined ? !!d.mb_merge_comp : (flt.merge_companion_sensors !== false),
    expose_unavailable: d.mb_expose_unavail !== undefined ? !!d.mb_expose_unavail : !!flt.expose_unavailable,
  };
}

function collectAvailableAreas(data, d, ov) {
  const raw = (ov && ov.matter_bridge && ov.matter_bridge.summary && ov.matter_bridge.summary.available_areas)
    || (data.matter_bridge && data.matter_bridge.summary && data.matter_bridge.summary.available_areas)
    || (data.matter_bridge && data.matter_bridge.available_areas)
    || data.available_areas
    || (d.hk_sheet && d.hk_sheet.rooms)
    || [];
  const out = [];
  const seen = new Set();
  for (const item of Array.isArray(raw) ? raw : []) {
    const id = typeof item === "string" ? item.trim() : String(item && (item.area_id || item.id || item.name) || "").trim();
    const name = typeof item === "string" ? item.trim() : String(item && (item.area_name || item.name || item.area_id || item.id) || id).trim();
    if (!id || seen.has(id)) continue;
    seen.add(id);
    out.push({ id, name });
  }
  return out;
}

function renderHomeKitCard(ov, d, busy, s, esc, icon) {
  const hk = (ov && ov.homekit) || {};
  const bridges = Array.isArray(hk.bridges) ? hk.bridges : [];
  const hkBusy = busy && busy.has("homekit_action");
  const sheet = d.hk_sheet || null;
  const resetRes = d.hk_reset_res || null;

  const rows = bridges.length ? bridges.map((b) => {
    const accCount = Number(b.accessory_count || 0);
    const pct = Math.min(100, Math.round((accCount / 150) * 100));
    const meterCls = accCount >= 150 ? "err" : (accCount >= 120 ? "warn" : "");
    const needAcc = Array.isArray(b.needs_accessory_mode) ? b.needs_accessory_mode : [];
    const isAccMode = String(b.mode || "bridge").toLowerCase() === "accessory";
    const eids = Array.isArray(b.entity_ids) ? b.entity_ids : [];
    return `<div class="sub-card" style="margin-top:8px"><div class="sub-card-body">
      <div class="row">
        <div class="name">
          <b>${esc(b.title || b.entry_id || "HomeKit")}</b>
          <small><code>:${esc(b.port ?? 21063)}</code> · ${esc(b.mode || "bridge")} · <span class="num">${esc(accCount)} / 150</span> ${esc(s.hk_acc_budget)}</small>
        </div>
        <span class="pill ${b.paired ? "ok" : "warn"}"><span class="dot" aria-hidden="true"></span>${esc(b.paired ? s.br_paired : s.br_unpaired)}</span>
      </div>
      <div class="eco-meter ${meterCls}" aria-label="${esc(s.hk_acc_budget)} ${esc(accCount)} / 150"><i style="width:${pct}%"></i></div>
      ${!b.paired && (b.xhm_uri || b.pincode) ? `<div class="meta-line" style="margin:4px 0">
        ${b.pincode ? `<span>PIN: <code>${esc(b.pincode)}</code></span>` : ""}
        ${b.xhm_uri ? `<span>URI: <code>${esc(b.xhm_uri)}</code></span>` : ""}
      </div>` : ""}
      ${isAccMode
        ? `<div class="banner ok" style="margin:6px 0">${icon("check", 16)}<div><b>${esc(s.hk_acc_mode_ok)}</b></div></div>`
        : (needAcc.length ? bannerHtml(icon, "warn", `<b>${esc(s.hk_need_acc_mode)} (${needAcc.length}):</b> <code>${esc(needAcc.slice(0, 6).join(", "))}${needAcc.length > 6 ? "…" : ""}</code>`, { style: "margin:6px 0" }) : "")}
      <div class="acts mt6">
        ${eb("hk_setup_sheet", esc(s.hk_setup_sheet), { ic: icon("text-box-outline", 14), attrs: `data-entry="${esc(b.entry_id || "")}"`, dis: hkBusy })}
        ${eb("hk_reset_accessory", `${esc(s.hk_reset_acc)} (<code>homekit.reset_accessory</code>)`, { ic: icon("refresh", 14, hkBusy ? "spin" : ""), attrs: `data-entry="${esc(b.entry_id || "")}"`, dis: hkBusy || !eids.length })}
      </div>
    </div></div>`;
  }).join("") : `<p class="muted my6">${esc(s.hk_none)}</p>`;

  const sheetHtml = sheet && Array.isArray(sheet.rooms) && sheet.rooms.length ? ecoBox(icon, "text-box-outline", 15, `${esc(s.hk_setup_sheet)} (${esc(sheet.total_entities ?? 0)})`,
    sheet.rooms.map((rm) => `<div class="kv"><span><b>${esc(rm.area_name || rm.area_id || "Unassigned")}</b></span><span class="num muted">${esc((rm.entities || []).length)} ${esc(s.entities)}</span></div>`).join(""),
    { bind: "lazy.ecosystems.hk_sheet_open", open: d.hk_sheet_open !== false }) : "";

  return `<article class="card mt">
    <h2>${icon("home-automation", 20)}<span>${esc(s.hk_card_title)}</span><span class="sp"></span>
      <span class="pill pri num">${esc(bridges.length)}</span>
    </h2>
    <p class="muted mb8" style="margin-top:0;font-size:13px">${esc(s.hk_card_hint)}</p>
    ${rows}
    ${resetRes ? bannerHtml(icon, resetRes.ok ? "ok" : "err", esc(resetRes.ok ? `${s.hk_reset_ok} (${(resetRes.entity_ids || []).length})` : (resetRes.error || s.probe_fail)), { style: "margin:8px 0 0" }) : ""}
    ${sheetHtml}
  </article>`;
}

function renderMeshPoolCard(data, d, busy, s, esc, icon) {
  const pool = data.mesh_pool || {};
  const mpBusy = busy && busy.has("mesh_pool");
  const proxies = Array.isArray(d.mesh_proxies) ? d.mesh_proxies : (Array.isArray(pool.proxies) ? pool.proxies : []);
  const activeProxy = String(pool.active_proxy || "");
  const testRes = d.mesh_test || null;
  const actionRes = d.mesh_res || null;

  const proxyRows = proxies.length ? proxies.map((raw) => {
    const p = typeof raw === "string" ? { proxy_id: raw, node_id: raw, name: raw } : (raw || {});
    const pid = String(p.proxy_id || p.node_id || p.host || "");
    const label = String(p.name || p.friendly_name || pid || "–");
    const isActive = !!(activeProxy && (activeProxy === pid || activeProxy === p.node_id || activeProxy === p.host));
    const isVoicePe = !!(p.assist_satellite || p.kind_hint === "esphome" || /voice|satellite|pe\b/i.test(`${label} ${pid}`));
    const freeSlots = p.connections_free ?? p.free_slots;
    const gattOk = isActive || (p.connected && (freeSlots == null || freeSlots > 0));
    const hasAdvTx = !!p.supports_adv_tx;
    const rssi = p.rssi ?? p.wifi_rssi;
    const isZhRole = s.connected === "已连接";
    const rolePill = p.role === "primary"
      ? `<span class="pill ok">${isZhRole ? "主节点" : "Primary"}</span>`
      : (p.role === "secondary"
        ? `<span class="pill pri">${isZhRole ? "备节点" : "Secondary"}</span>`
        : (p.role === "follower"
          ? `<span class="pill pri">${isZhRole ? "协作备节点" : "Backup"}</span>`
          : (p.role === "standby"
            ? `<span class="pill">${isZhRole ? "待命" : "Standby"}</span>`
            : "")));
    return `<div class="row">
      <div class="name">
        <b>${esc(label)}</b>
        ${rolePill}
        ${isVoicePe ? ` <span class="pill pri">${esc(s.mp_voice_pe)}</span>` : ""}
        <span class="pill ${gattOk ? "ok" : ""}">${esc(s.mp_bearer_gatt)}</span>
        ${hasAdvTx ? `<span class="pill ok">${esc(s.mp_bearer_adv)}</span>` : ""}
        <small>${p.host ? `<code>${esc(p.host)}:${esc(p.port ?? 6053)}</code>` : `<code>${esc(pid)}</code>`}${rssi != null ? ` · ${esc(s.mp_rssi)} <span class="num">${esc(rssi)} dBm</span>` : ""}${freeSlots != null ? ` · ${esc(s.mp_slots)} <span class="num">${esc(freeSlots)}</span>` : ""}${p.ema_ack_ms != null ? ` · <span class="num">${esc(p.ema_ack_ms)} ms</span>` : ""}${p.assigned_devices > 0 ? ` · <span class="num">${esc(p.assigned_devices)} ${esc(s.devices)}</span>` : ""}</small>
      </div>
      <div class="acts">
        ${eb("mp_test", esc(s.mp_test), { ic: icon("magnify", 14), attrs: `data-pid="${esc(pid)}" data-host="${esc(p.host || "")}" data-port="${esc(p.port ?? 6053)}"`, dis: mpBusy })}
        ${eb("mp_remove", esc(s.mp_remove), { cls: "danger-ghost", attrs: `data-pid="${esc(pid)}" data-host="${esc(p.host || "")}"`, dis: mpBusy })}
      </div>
    </div>`;
  }).join("") : `<p class="muted my6">${esc(s.mp_none)}</p>`;

  const vst = pool.command_verify_stats || null;
  const gattCnt = Array.isArray(pool.gatt_sessions) ? pool.gatt_sessions.length : 0;
  const epoch = pool.cluster?.epoch || 0;
  const vstLine = vst ? `<div class="meta-line mb8"><span>${esc(s.mp_verify_stats)}:</span><span class="pill num">✓ ${esc(vst.confirmed ?? 0)}</span><span class="pill num">↻ ${esc(vst.retries ?? 0)}</span><span class="pill num">+${esc(vst.recovered ?? 0)}</span><span class="pill num">GET ${esc(vst.queries ?? 0)}</span>${vst.mismatches ? `<span class="pill warn num">! ${esc(vst.mismatches)}</span>` : ""}${pool.avg_ack_ms != null ? `<span class="pill num">ACK ${esc(pool.avg_ack_ms)} ms</span>` : ""}${gattCnt > 1 ? `<span class="pill ok num">GATT ×${esc(gattCnt)}</span>` : ""}${epoch > 0 ? `<span class="pill num">E${esc(epoch)}</span>` : ""}</div>` : "";
  const autoJoin = d.mp_auto_join !== undefined ? !!d.mp_auto_join : (pool.auto_discover_join !== false);
  const autoRoom = d.mp_auto_room !== undefined ? !!d.mp_auto_room : (pool.auto_assign_room !== false);
  const selfHeal = d.mp_self_heal !== undefined ? !!d.mp_self_heal : (pool.ble_mesh_reset_self_heal !== false);
  const joinRes = d.mesh_join_res || null;
  const healRes = d.mesh_heal_res || null;
  const healHist = Array.isArray(healRes?.history) ? healRes.history : (Array.isArray(pool.ble_self_heal_history) ? pool.ble_self_heal_history : []);
  const pendingManual = Array.isArray(healRes?.pending_manual) ? healRes.pending_manual : (Array.isArray(pool.ble_self_heal_pending) ? pool.ble_self_heal_pending : []);
  const cands = Array.isArray(d.mesh_cands) ? d.mesh_cands : (Array.isArray(pool.discovered_candidates) ? pool.discovered_candidates : []);
  const candBlock = cands.length ? `<div class="sub-card mb10"><div class="sub-card-body">
    <div class="eco-sub-hdr">${esc(s.mp_cand_title)} (${esc(cands.length)})</div>
    ${cands.slice(0, 12).map((c) => {
      const badge = c.factory_reset ? s.mp_cand_reset : (c.unprovisioned ? s.mp_cand_unprov : (c.encrypted ? s.mp_cand_enc : s.mp_cand_plain));
      return `<div class="row"><div class="name"><b>${esc(c.name || c.model || (c.pdid ? `PDID ${c.pdid}` : c.mac))}</b><span class="pill ${c.factory_reset || c.unprovisioned ? "warn" : "pri"}">${esc(badge)}</span>${c.predicted_room ? `<span class="pill ok">${esc(c.predicted_room)}</span>` : ""}<small><code>${esc(c.mac)}</code>${c.best_proxy ? ` · ${esc(c.best_proxy)}` : ""}${c.rssi != null ? ` · <span class="num">${esc(c.rssi)} dBm</span>` : ""}</small></div></div>`;
    }).join("")}
  </div></div>` : "";
  const healBanner = healHist.length
    ? bannerHtml(icon, "ok", `<b>${esc(s.mp_heal_done)} ${esc(healHist.length)}</b> · ${esc(healHist.slice(0, 2).map((h) => `${h.name || h.mac}${h.room ? ` (${h.room})` : ""}`).join("、"))}`, { style: "margin:0 0 8px" })
    : "";
  const mpActs = [
    ["mp_discover_join", s.mp_discover_join, "bluetooth", "pri"],
    ["mp_self_heal", s.mp_self_heal_btn, "refresh"],
    ["mp_scan", s.mp_scan, "magnify"],
    ["mp_sync_keys", s.mp_sync_keys, "shield-key-outline"],
    ["mp_rotate_addr", s.mp_rotate_addr, "swap-horizontal"],
    ["mp_reconnect_gatt", s.mp_reconnect_gatt, "lan-connect"],
  ];
  return `<article class="card mt">
    <h2>${icon("bluetooth", 20)}<span>${esc(s.mp_card_title)}</span><span class="sp"></span>
      ${dotPill(`${esc(pool.connected ? s.connected : s.idle)} (${esc(proxies.length || pool.proxy_count || 0)})`, pool.connected ? "ok" : "")}
    </h2>
    <p class="muted mb8" style="margin-top:0;font-size:13px">${esc(s.mp_card_hint)}</p>
    <div class="mb10" style="display:grid;gap:6px">
      ${[["mp_toggle_auto_join", autoJoin, s.mp_auto_join], ["mp_toggle_auto_room", autoRoom, s.mp_auto_room], ["mp_toggle_self_heal", selfHeal, s.mp_self_heal]].map(([f, v, l]) => swRow(`data-ch="lazy" data-mod="ecosystems" data-fn="${f}"`, v, l, esc)).join("")}
    </div>
    ${vstLine}
    <div class="acts mb10">
      ${mpActs.map(([f, l, ic, cls]) => eb(f, esc(l), { cls: cls || "", ic: mpBusy && cls !== undefined || mpBusy && (f === "mp_self_heal" || f === "mp_scan") ? icon("refresh", 14, "spin") : icon(ic, 14), dis: mpBusy })).join("")}
    </div>
    ${joinRes ? bannerHtml(icon, "ok", esc(`${s.mp_action_ok}: +${joinRes.joined_count ?? 0} ${s.devices} · ${joinRes.assigned_rooms ?? 0} ${s.mp_auto_room.split("（")[0]}`), { style: "margin:0 0 8px" }) : ""}
    ${healRes && !healHist.length ? bannerHtml(icon, "", esc(`${s.mp_self_heal_btn}: ${healRes.healed_count ?? 0} / ${healRes.scanned_unprovisioned ?? 0}`), { style: "margin:0 0 8px" }) : ""}
    ${pendingManual.length ? bannerHtml(icon, "warn", esc(`${pendingManual.map((x) => x.name || x.mac).join("、")} (Mesh 1.0)`), { style: "margin:0 0 8px" }) : ""}
    ${healBanner}${candBlock}
    ${pool.last_gatt_error ? bannerHtml(icon, "warn", esc(pool.last_gatt_error), { style: "margin:0 0 8px", cls: "eco-err-msg" }) : ""}
    ${testRes ? bannerHtml(icon, testRes.reachable ? "ok" : "err", `<b>${esc(testRes.reachable ? s.probe_ok : s.probe_fail)}</b>${testRes.host ? ` <code>${esc(testRes.host)}:${esc(testRes.port ?? 6053)}</code>` : ""}${testRes.reachable && testRes.rtt_ms != null ? ` · <span class="num">${esc(testRes.rtt_ms)} ms</span>` : ""}`, { style: "margin:0 0 8px" }) : ""}
    ${actionRes ? bannerHtml(icon, "ok", `${esc(s.mp_action_ok)}: <code>${esc(actionRes.label || "ok")}</code>`, { style: "margin:0 0 8px" }) : ""}
    ${proxyRows}
    <div class="form-grid mt10">
      ${bf(esc, s.mp_host_ph, "mp_host", d.mp_host || "", { ph: "10.0.0.50", attrs: `${NO_AUTO} inputmode="decimal"` })}
      ${bf(esc, s.haier_port, "mp_port", draftOr(d, "mp_port", 6053), { type: "number", attrs: 'min="1" max="65535" inputmode="numeric"' })}
      ${bf(esc, s.mp_name_ph, "mp_name", d.mp_name || "", { attrs: 'autocomplete="off"' })}
      ${bf(esc, s.mp_psk_ph, "mp_psk", d.mp_psk || "", { type: "password", attrs: 'autocomplete="new-password"' })}
    </div>
    <div class="card-foot mt8">${eb("mp_add", esc(s.mp_add_proxy), { cls: "pri", ic: icon("plus", 14), dis: mpBusy })}</div>
    ${renderRouterBleSubSection(pool, d, mpBusy, s, esc, icon)}
  </article>`;
}

function renderRouterBleSubSection(pool, d, mpBusy, s, esc, icon) {
  const rbList = Array.isArray(d.router_ble_proxies)
    ? d.router_ble_proxies
    : (Array.isArray(pool.router_ble_proxies) ? pool.router_ble_proxies : []);
  const rbProbe = d.rb_probe_res || null;
  const rowsHtml = rbList.length ? rbList.map((r) => {
    const pid = String(r.proxy_id || r.host || "");
    const label = String(r.name || pid || "–");
    const statusCls = !r.enabled ? "" : (r.connected ? "ok" : "warn");
    const statusTxt = !r.enabled ? s.rb_disabled : (r.connected ? s.connected : s.rb_connecting);
    const ctlOn = r.control_enabled !== false;
    return `<div class="row">
      <div class="name">
        <b>${esc(label)}</b>
        ${r.room ? `<span class="pill pri">${esc(r.room)}</span>` : ""}
        <span class="pill ${statusCls}">${esc(statusTxt)}</span>
        <span class="pill ok">${esc(s.rb_coexist)}${r.miio_bt_pid ? ` #${esc(r.miio_bt_pid)}` : ""}</span>
        <span class="pill ${ctlOn ? "pri" : ""}">RPC ${esc(ctlOn ? "✓" : "–")}</span>
        <small><code>${esc(r.user || "root")}@${esc(r.host || "")}:${esc(r.port ?? 22)}</code>${r.adv_count ? ` · <span class="num">${esc(r.adv_count)} ${esc(s.rb_advs)}</span>` : ""}${r.last_rssi != null ? ` · <span class="num">${esc(r.last_rssi)} dBm</span>` : ""}${r.last_error ? ` · <span class="err">${esc(r.last_error)}</span>` : ""}</small>
      </div>
      <div class="acts">
        ${eb("rb_test", esc(s.rb_probe), { ic: icon("magnify", 14), attrs: `data-pid="${esc(pid)}" data-host="${esc(r.host || "")}" data-port="${esc(r.port ?? 22)}" data-user="${esc(r.user || "root")}"`, dis: mpBusy })}
        ${eb("rb_restore", esc(s.rb_restore), { attrs: `data-pid="${esc(pid)}" data-host="${esc(r.host || "")}"`, dis: mpBusy })}
        ${eb("rb_remove", esc(s.mp_remove), { cls: "danger-ghost", attrs: `data-pid="${esc(pid)}" data-host="${esc(r.host || "")}"`, dis: mpBusy })}
      </div>
    </div>`;
  }).join("") : `<p class="muted my6">${esc(s.rb_none)}</p>`;

  const probeBanner = rbProbe ? bannerHtml(
    icon,
    rbProbe.ok ? "ok" : "err",
    rbProbe.ok
      ? `<b>${esc(s.probe_ok)}</b> <code>${esc(rbProbe.host || "")}</code>${rbProbe.model ? ` · ${esc(rbProbe.model)}` : ""}${rbProbe.tty_device ? ` · <code>${esc(rbProbe.tty_device)}</code>` : ""}${rbProbe.miio_bt_pid ? ` · miio_bt #${esc(rbProbe.miio_bt_pid)}` : ""}${rbProbe.miio_rpc_ok ? " · RPC :54322 ✓" : ""}`
      : `<b>${esc(s.probe_fail)}</b> ${esc(rbProbe.error || "")}`,
    { style: "margin:0 0 8px" },
  ) : "";

  return `<div class="sub-card mt12"><div class="sub-card-body">
    <div class="eco-sub-hdr">${icon("router-wireless", 15)} <span>${esc(s.rb_title)}</span></div>
    <p class="muted my6" style="font-size:12px">${esc(s.rb_hint)}</p>
    ${probeBanner}
    ${rowsHtml}
    ${detailsBox(
      "eco-details",
      "lazy.ecosystems.rb_add_open",
      d.rb_add_open !== undefined ? !!d.rb_add_open : (!rbList.length || !!d.rb_host || !!rbProbe),
      `${icon("plus", 15)}<span>${esc(s.rb_save)}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}`,
      `<div class="form-grid mt8">
      ${bf(esc, s.mp_host_ph, "rb_host", d.rb_host || "", { ph: "10.0.0.2", attrs: `${NO_AUTO} inputmode="decimal"` })}
      ${bf(esc, s.haier_port, "rb_port", draftOr(d, "rb_port", 22), { type: "number", attrs: 'min="1" max="65535" inputmode="numeric"' })}
      ${bf(esc, s.rb_user_ph, "rb_user", draftOr(d, "rb_user", "root"), { attrs: NO_AUTO })}
      ${bf(esc, s.rb_pass_ph, "rb_pass", d.rb_pass || "", { type: "password", attrs: 'autocomplete="new-password"' })}
      ${bf(esc, s.mp_name_ph, "rb_name", d.rb_name || "", { attrs: 'autocomplete="off"' })}
      ${bf(esc, s.rb_room_ph, "rb_room", d.rb_room || "", { attrs: 'autocomplete="off"' })}
    </div>
    <div class="card-foot mt8">
      ${eb("rb_probe", esc(s.rb_probe), { ic: icon("magnify", 14), dis: mpBusy })}
      ${eb("rb_save", esc(s.rb_save), { cls: "pri", ic: icon("plus", 14), dis: mpBusy })}
    </div>`,
    )}
  </div></div>`;
}

function renderBridgeCard(data, d, busy, s, esc, icon, tab) {
  const mb = data.matter_bridge || {};
  const cfg = mb.config || {};
  const pairing = mb.pairing || {};
  const native = mb.native_ha || {};
  const enabled = !!cfg.enabled;
  const mbBusy = busy && (busy.has("matter_bridge") || busy.has("bridge_overview") || busy.has("expose_apply"));
  const spin = mbBusy ? icon("refresh", 14, "spin") : "";
  const ov = d.bridge_overview || data.bridges_summary || {};
  const hkOv = ov.homekit || {};
  const hkBridges = Array.isArray(hkOv.bridges) ? hkOv.bridges : [];
  const expOv = ov.exposure || {};
  const overlaps = Array.isArray(d.bridge_overview && d.bridge_overview.overlaps)
    ? d.bridge_overview.overlaps
    : (Array.isArray(ov.overlaps) ? ov.overlaps : []);
  const overlapCount = overlaps.length || Number(ov.overlap_count || 0);

  const detectRes = d.mb_detect || null;
  const addons = (detectRes && Array.isArray(detectRes.supervisor_addons)) ? detectRes.supervisor_addons : [];
  const hasArchivedT0bst4r = addons.some((ad) => ad && ad.fork_warning === "archived_t0bst4r");
  const detectHtml = detectRes ? (() => {
    const servers = Array.isArray(detectRes.servers) ? detectRes.servers : [];
    if (!servers.length && !addons.length) return bannerHtml(icon, "", esc(s.mb_detect_none), { style: "margin:8px 0" });
    return `<div class="sub-card my8"><div class="sub-card-body">
      ${servers.map((sv) => `<div class="row">
        <div class="name"><b><code>${esc(sv.url)}</code></b><small>${esc(sv.backend || "auto")}${sv.version ? ` · v${esc(sv.version)}` : ""}${sv.reachable ? ` · <span class="num">${esc(sv.latency_ms ?? 0)} ms</span> · ${esc(sv.bridge_count ?? 0)} bridges` : (sv.error ? ` · ${esc(sv.error)}` : "")}</small></div>
        <span class="pill ${sv.reachable ? "ok" : ""}">${esc(sv.reachable ? s.probe_ok : s.probe_fail)}</span>
        ${eb("mb_apply_url", esc(s.haier_apply), { attrs: `data-url="${esc(sv.url)}" data-backend="${esc(sv.backend || "auto")}"` })}
      </div>`).join("")}
      ${addons.map((ad) => `<div class="row">
        <div class="name"><b>${esc(ad.name || ad.slug)}</b><small><code>${esc(ad.slug)}</code> · ${esc(ad.state || "–")}${ad.fork_warning === "archived_t0bst4r" ? ` · <span class="err">archived t0bst4r</span>` : ""}</small></div>
        ${(ad.candidate_urls || [])[0] ? eb("mb_apply_url", esc(s.haier_apply), { attrs: `data-url="${esc(ad.candidate_urls[0])}" data-backend="auto"` }) : ""}
      </div>`).join("")}
    </div></div>`;
  })() : "";

  const backend = draftOr(d, "mb_backend", cfg.backend || "auto");
  const baseUrl = draftOr(d, "mb_base_url", cfg.base_url || "http://127.0.0.1:8482");
  const bridgeName = draftOr(d, "mb_bridge_name", cfg.bridge_name || "UniHome Google Bridge");
  const bridgePort = draftOr(d, "mb_bridge_port", cfg.bridge_port || 5540);
  const countryCode = draftOr(d, "mb_country_code", cfg.country_code || "CN");
  const passcode = draftOr(d, "mb_passcode", cfg.passcode || 20202021);
  const discriminator = draftOr(d, "mb_discriminator", cfg.discriminator || 3840);
  const projectId = draftOr(d, "mb_project_id", cfg.project_id || "");

  const flt = mbCurrentFilter(cfg, d);
  const domSet = new Set(flt.domains);
  const areaSet = new Set(flt.areas);
  const csv = (xs) => (Array.isArray(xs) ? xs.join(", ") : "");

  const probeData = d.mb_probe || null;
  const probeInfo = probeData && probeData.probe ? probeData.probe : null;
  const bridges = (probeInfo && Array.isArray(probeInfo.bridges) ? probeInfo.bridges : d.mb_bridges) || [];
  const quickRes = d.mb_quick || null;
  const liveBridge = bridges.find((b) => b && b.commissioning && (b.commissioning.qr_svg || b.commissioning.manual_code_formatted))
    || (quickRes && quickRes.bridge && quickRes.bridge.commissioning ? quickRes.bridge : null);
  const liveComm = (liveBridge && liveBridge.commissioning) || (quickRes && quickRes.commissioning) || {};
  const liveQrRaw = String(liveComm.qr_svg || (quickRes && quickRes.qr_svg) || "");
  const liveManual = String(liveComm.manual_code_formatted || (quickRes && quickRes.manual_code_formatted) || "");
  const livePayload = String(liveComm.qr_payload || liveComm.qrPairingCode || "");
  const hasLiveQr = liveQrRaw.trim().startsWith("<svg") || !!liveManual;
  const staticQrRaw = String(pairing.qr_svg || "");
  const activeQrRaw = hasLiveQr ? liveQrRaw : staticQrRaw;
  const safeQrSvg = activeQrRaw.trim().startsWith("<svg") ? activeQrRaw : "";
  const activeManual = hasLiveQr ? liveManual : String(pairing.manual_code_formatted || "");
  const activePayload = hasLiveQr ? livePayload : String(pairing.qr_payload || "");

  const preset = d.mb_preset || "google_safe";
  const areas = collectAvailableAreas(data, d, ov);
  const pv = d.mb_preview || null;
  const expApplyRes = d.br_expose_res || null;

  const statusStrip = `<div class="eco-strip">
    ${[
      [s.br_status_apple, hkOv.paired, hkBridges.length ? `${hkOv.paired || 0}/${hkBridges.length} · ${hkOv.total_accessories || 0}/150` : s.br_not_configured],
      [s.br_status_google, enabled || native.google_assistant?.configured || expOv.cloud?.logged_in, enabled ? s.enabled_on : (expOv.cloud?.logged_in || native.google_assistant?.configured ? s.ha_detected : s.enabled_off)],
      [s.br_status_alexa, expOv.alexa?.configured || expOv.cloud?.logged_in, expOv.alexa?.configured || expOv.cloud?.logged_in ? s.enabled_on : s.br_not_configured],
    ].map(([lbl, ok, txt]) => `<div class="eco-strip-item"><span>${esc(lbl)}</span><span class="pill ${ok ? "ok" : ""}">${esc(txt)}</span></div>`).join("")}
  </div>`;

  const qrBox = (activePayload || activeManual || safeQrSvg) ? `<div class="mb-qr my10">
    ${safeQrSvg ? `<div class="mb-qr-svg">${safeQrSvg}</div>` : ""}
    <div class="kv-rows" style="flex:1;min-inline-size:200px">
      <div class="kv"><span>${esc(s.mb_pair_title)}</span><span class="pill ${hasLiveQr ? "ok" : ""}">${esc(hasLiveQr ? s.br_live_qr : s.br_preview_qr)}</span></div>
      ${activeManual ? `<div class="kv"><span>${esc(s.mb_manual_code)}</span><span><code class="num" style="font-size:15px;font-weight:700">${esc(activeManual)}</code></span></div>` : ""}
      ${activePayload ? `<div class="kv"><span>${esc(s.mb_qr_payload)}</span><span><code>${esc(activePayload)}</code></span></div>` : ""}
    </div>
  </div>` : "";

  const overlapBanner = overlapCount > 0 ? bannerHtml(icon, "warn", `<b>${esc(s.br_overlap_warn)} (${esc(overlapCount)})</b>${overlaps.length ? `<div style="margin-top:4px;font-size:12px"><code>${esc(overlaps.slice(0, 6).map((x) => x.entity_id || x.name).join(", "))}${overlaps.length > 6 ? "…" : ""}</code></div>` : ""}`, { style: "margin:10px 0" }) : "";

  const commHtml = enabled ? fsBlock(icon, "qrcode", esc(s.mb_pair_title), `
    ${probeInfo ? bannerHtml(icon, probeInfo.reachable ? "ok" : "err", `<b>${esc(probeInfo.reachable ? s.probe_ok : s.probe_fail)}</b>${probeInfo.backend ? ` · <code>${esc(probeInfo.backend)}</code>` : ""}${probeInfo.version ? ` v${esc(probeInfo.version)}` : ""}${probeInfo.latency_ms != null ? ` · <span class="num">${esc(probeInfo.latency_ms)} ms</span>` : ""}${probeInfo.error ? ` · ${esc(probeInfo.error)}` : ""}`, { style: "margin:0 0 10px", cls: probeInfo.reachable ? "" : "eco-err-msg", title: probeInfo.error ? esc(probeInfo.error) : "" }) : ""}
    ${bridges.map((b) => {
      const bSt = b.status || "running";
      const bComm = b.commissioning || {};
      const ba = `data-bid="${esc(b.id)}"`;
      return `<div class="row">
        <div class="name"><b>${esc(b.name || b.id)}</b><small><code>${esc(b.id)}</code> · :${esc(b.port ?? 5540)} · ${esc(b.device_count ?? 0)} ${esc(s.devices)} · ${esc(b.commissioned ? `${s.mb_commissioned} (${b.fabric_count ?? 1})` : s.mb_uncommissioned)}${bComm.manual_code_formatted ? ` · <code>${esc(bComm.manual_code_formatted)}</code>` : ""}</small></div>
        <div class="acts">
          <span class="pill ${bSt === "running" ? "ok" : ""}">${esc(bSt)}</span>
          ${eb("mb_update", esc(s.mb_update), { attrs: ba, dis: mbBusy })}
          ${eb("mb_control", esc(bSt === "running" ? s.mb_stop : s.mb_start), { attrs: `${ba} data-bact="${bSt === "running" ? "stop" : "start"}"`, dis: mbBusy })}
          ${eb("mb_control", esc(s.mb_restart), { attrs: `${ba} data-bact="restart"`, dis: mbBusy })}
          ${eb("mb_delete", esc(s.mb_delete), { cls: "danger-ghost", attrs: ba, dis: mbBusy })}
        </div>
      </div>`;
    }).join("")}`, {
    extra: `<span class="sp"></span>${eb("mb_create", esc(s.mb_create), { ic: icon("plus", 14), dis: mbBusy })}`,
  }) : "";

  const filterHtml = fsBlock(icon, "tune", esc(s.mb_filter_title), `
    <div class="chips mb10">${MB_DOMAINS.map((dom) => `<button type="button" class="chip ${domSet.has(dom) ? "on" : ""}" aria-pressed="${domSet.has(dom)}" data-a="lazy" data-mod="ecosystems" data-fn="mb_dom" data-dom="${esc(dom)}">${esc(dom)}</button>`).join("")}</div>
    <div class="form-grid mb10">
      ${bs(esc, s.mb_filter_mode, "mb_mode", flt.mode, [["include", s.mb_mode_include], ["exclude", s.mb_mode_exclude], ["all", s.mb_mode_all]])}
      ${bf(esc, s.mb_areas, "mb_areas", draftOr(d, "mb_areas", csv(flt.areas)), { ph: "living_room, bedroom" })}
      ${bf(esc, s.mb_labels, "mb_labels", draftOr(d, "mb_labels", csv(flt.labels)))}
      ${bf(esc, s.mb_inc_ents, "mb_inc_ents", draftOr(d, "mb_inc_ents", csv(flt.include_entities)), { ph: "light.living" })}
      ${bf(esc, s.mb_exc_ents, "mb_exc_ents", draftOr(d, "mb_exc_ents", csv(flt.exclude_entities)), { fCls: "span2" })}
    </div>
    <div class="mb10" style="display:grid;gap:6px">
      ${swRow('data-bind="lazy.ecosystems.mb_merge_comp"', flt.merge_companion_sensors, s.mb_merge_comp, esc)}
      ${swRow('data-bind="lazy.ecosystems.mb_expose_unavail"', flt.expose_unavailable, s.mb_expose_unavail, esc)}
    </div>`);

  const mNat = native.matter || {};
  const gNat = native.google_assistant || {};
  const syncRes = d.mb_sync_res || null;
  const nativeHtml = fsBlock(icon, "home-automation", esc(s.mb_native_title), `
    <div class="kv-rows">
      <div class="kv"><span>${esc(s.mb_ha_matter)}</span><span class="pill ${mNat.configured ? "ok" : ""}">${esc(mNat.configured ? `${s.enabled_on} (${mNat.device_count ?? 0})` : s.enabled_off)}</span></div>
      <div class="kv"><span>${esc(s.mb_ha_ga)}</span><span class="pill ${gNat.configured ? "ok" : ""}">${esc(gNat.configured ? s.enabled_on : s.enabled_off)}</span></div>
    </div>
    <div class="acts mt8">${eb("mb_google_sync", esc(s.mb_google_sync), { ic: icon("refresh", 14, mbBusy ? "spin" : ""), dis: mbBusy })}</div>
    ${syncRes ? bannerHtml(icon, syncRes.ok ? "ok" : "warn", esc(syncRes.ok ? s.mb_sync_ok : (syncRes.error || (syncRes.reason === "service_unavailable" ? s.mb_sync_unavail : s.probe_fail))), { style: "margin:8px 0 0" }) : ""}`);

  const exp = d.mb_export || null;
  const expText = exp ? (exp.format === "yaml" ? (exp.yaml || "") : JSON.stringify(exp.config || {}, null, 2)) : "";
  const exportHtml = fsBlock(icon, "text-box-outline", esc(s.mb_export_title), `
    <div class="acts mb8">
      ${[["hamh", "HAMH JSON"], ["matterbridge", "Matterbridge JSON"], ["google_assistant", "Google Assistant YAML"]].map(([tg, lbl]) => eb("mb_export", lbl, { attrs: `data-target="${tg}"`, dis: mbBusy })).join("")}
      ${expText ? eb("mb_copy_export", esc(s.mb_copy), { cls: "pri" }) : ""}
    </div>
    ${expText ? `<pre>${esc(expText)}</pre>` : ""}`);

  const advFields = [
    [s.mb_url, "mb_base_url", baseUrl, { ph: "http://127.0.0.1:8482" }],
    [`${s.mb_token}${cfg.has_auth_token ? ` <span class="pill ok">${esc(s.mb_token_saved)}</span>` : ""}`, "mb_auth_token", d.mb_auth_token || "", { type: "password", attrs: 'autocomplete="new-password"', rawLbl: true }],
    [s.mb_name, "mb_bridge_name", bridgeName, { attrs: 'autocomplete="off"' }],
    [s.mb_port, "mb_bridge_port", bridgePort, { type: "number", attrs: 'min="1024" max="65535" inputmode="numeric"' }],
    [s.mb_country, "mb_country_code", countryCode, { attrs: `maxlength="2" ${NO_AUTO}` }],
    [s.mb_passcode, "mb_passcode", passcode, { type: "number", attrs: 'inputmode="numeric"' }],
    [s.mb_disc, "mb_discriminator", discriminator, { type: "number", attrs: 'min="0" max="4095" inputmode="numeric"' }],
    [s.mb_project, "mb_project_id", projectId, { fCls: "span2", ph: "my-gcp-project-id" }],
  ];
  const advDetails = ecoBox(icon, "tune", 16, esc(s.br_adv_summary), `
      ${swRow('data-ch="lazy" data-mod="ecosystems" data-fn="mb_toggle"', enabled, s.mb_enable, esc)}
      ${!enabled ? bannerHtml(icon, "", esc(s.mb_zero_hint), { style: "margin:10px 0 0" }) : ""}
      <div class="form-grid" style="margin-top:12px">
        ${bs(esc, s.mb_backend, "mb_backend", backend, [["auto", "Auto"], ["hamh", "HAMH"], ["matterbridge", "Matterbridge"]])}
        ${advFields.map(([l, k, v, o]) => fieldHtml(o.rawLbl ? l : esc(l), bi(esc, k, v, o), o.fCls || "")).join("")}
      </div>
      ${cfg.has_auth_token ? `<div class="mt8">${swRow('data-bind="lazy.ecosystems.mb_clear_token"', !!d.mb_clear_token, s.mb_token_clear, esc)}</div>` : ""}
      <div class="card-foot mt10">
        ${eb("mb_probe", esc(s.mb_probe), { ic: spin || icon("magnify", 15), dis: mbBusy })}
        ${eb("mb_save", esc(s.save), { cls: "pri", ic: icon("check", 15), dis: mbBusy })}
      </div>
      ${commHtml}${filterHtml}${nativeHtml}${exportHtml}`, { bind: "lazy.ecosystems.mb_adv", open: draftOr(d, "mb_adv", preset === "custom") });

  const quickConnectCard = `<article class="card ${tab ? "" : "mt"}">
    <h2>${icon("hub", 20)}<span>${esc(s.br_quick_title)}</span><span class="sp"></span>
      ${dotPill(esc(enabled ? s.enabled_on : s.enabled_off), enabled ? "ok" : "")}
      ${eb("br_overview", esc(s.br_refresh), { ic: icon("refresh", 14, mbBusy ? "spin" : ""), dis: mbBusy })}
    </h2>
    <p class="muted eco-note">${esc(s.mb_hint)}</p>
    ${statusStrip}
    <div class="acts mb10">
      <button type="button" class="btn pri" data-a="lazy" data-mod="ecosystems" data-fn="mb_quick_setup" ${mbBusy ? "disabled" : ""}>${spin || icon("flash", 15)}${esc(s.br_quick_btn)}</button>
      ${eb("mb_detect", esc(s.mb_detect), { ic: icon("magnify", 15), dis: mbBusy })}
      ${eb("mb_preview", esc(s.mb_preview), { ic: icon("tune", 15), dis: mbBusy })}
      ${eb("br_expose_apply", esc(s.br_expose_btn), { ic: icon("check", 15), dis: mbBusy })}
    </div>
    ${hasArchivedT0bst4r ? bannerHtml(icon, "warn", esc(s.br_t0bst4r_warn), { style: "margin:8px 0" }) : ""}
    ${quickRes && !quickRes.ok ? bannerHtml(icon, "err", `${esc(s.br_quick_fail)}${quickRes.error ? ` (<code>${esc(quickRes.error)}</code>)` : ""}`, { style: "margin:8px 0" }) : ""}
    ${detectHtml}
    <div class="my8">
      <div class="muted mb6" style="font-size:12px">${esc(s.br_preset_lbl)}</div>
      <div class="chips">${[["google_safe", s.br_preset_google], ["non_homekit", s.br_preset_non_hk], ["custom", s.br_preset_custom]].map(([k, lbl]) => `<button type="button" class="chip ${preset === k ? "on" : ""}" aria-pressed="${preset === k}" data-a="lazy" data-mod="ecosystems" data-fn="mb_preset" data-preset="${esc(k)}">${esc(lbl)}</button>`).join("")}</div>
    </div>
    <div class="my8">
      <div class="muted mb6" style="font-size:12px">${esc(s.br_areas_lbl)}</div>
      ${areas.length ? `<div class="chips">${areas.map((a) => `<button type="button" class="chip ${areaSet.has(a.id) ? "on" : ""}" aria-pressed="${areaSet.has(a.id)}" data-a="lazy" data-mod="ecosystems" data-fn="mb_area_chip" data-area="${esc(a.id)}">${esc(a.name)}</button>`).join("")}</div>` : `<p class="muted" style="margin:0;font-size:12px">${esc(s.br_areas_empty)}</p>`}
    </div>
    ${qrBox}${overlapBanner}
    ${expApplyRes ? bannerHtml(icon, expApplyRes.ok ? "ok" : "warn", esc(expApplyRes.ok ? `${s.br_expose_ok}${expApplyRes.counts?.exposed ?? 0} · ${s.br_expose_skip}${expApplyRes.counts?.skipped ?? 0}` : (expApplyRes.reason || s.probe_fail)), { style: "margin:8px 0" }) : ""}
    ${pv ? `<div class="sub-card my8"><div class="sub-card-body">
      <div class="meta-line"><span class="pill ok num">${esc(s.mb_matched)}: ${esc(pv.matched_count ?? 0)}</span><span class="pill pri num">${esc(s.mb_endpoints)}: ${esc(pv.endpoint_count ?? 0)}</span><span class="pill num">${esc(s.mb_merged)}: ${esc(pv.merged_count ?? 0)}</span></div>
      ${(pv.endpoints || []).slice(0, 20).map((ep) => `<div class="row"><div class="name"><b>${esc(ep.name || ep.entity_id)}</b><small><code>${esc(ep.entity_id)}</code> · <code>${esc(ep.device_type_hex || "")} ${esc(ep.device_type_name || "")}</code></small></div><span class="pill">${esc((ep.clusters || []).join(", "))}</span></div>`).join("")}
    </div></div>` : ""}
    ${advDetails}
  </article>`;

  return `${quickConnectCard}${renderHomeKitCard(ov, d, busy, s, esc, icon)}${renderMeshPoolCard(data, d, busy, s, esc, icon)}`;
}

export function renderEcosystems({ data, busy, esc = _esc, icon, lang, espDraft, draft, haierProbe, protoProbe, ecoTab }) {
  const s = loc(lang);
  const isZh = isZhLang(lang);
  if (!data) {
    return loadingMarkup(icon, s.loading, esc);
  }
  const hd = draft || {};
  const counts = data.counts || {};
  const protos = data.protocols || {};
  const hasProtos = Object.keys(protos).length > 0;
  const tab = ecoTab || "";
  const show = (k) => !tab || tab === k;
  const protoTotal = (counts.thread || 0) + (counts.zigbee || 0) + (counts.aqara || 0) + (counts.matter || 0) + (counts.homekit || 0) + (counts.ble || 0) + (counts.lan_iot || 0);

  const tabBtn = (val, label, cnt) => `<button type="button" class="chip ${tab === val ? "on" : ""}" aria-pressed="${tab === val}" data-a="lazy" data-mod="ecosystems" data-fn="eco_tab" data-tab="${esc(val)}">${esc(label)}${cnt != null ? ` <span class="num">${esc(cnt)}</span>` : ""}</button>`;

  const lanBrandsCard = show("lan_brands") ? renderLanBrandsCard(data, hd, busy, s, esc, icon, isZh) : "";

  const protoCards = show("protocols") && hasProtos ? `
<article class="card">
  <h2>${icon("hub", 20)}<span>${esc(s.proto_title)}</span><span class="sp"></span><span class="pill pri num">${esc(protoTotal)} ${esc(s.devices)}</span></h2>
  <p class="muted" style="margin:0 0 12px;font-size:13px">${esc(s.proto_hint)}</p>
  <div class="grid g2 proto-grid">${PROTO_ORDER.filter((pid) => protos[pid]).map((pid) => renderProtocolCard(pid, protos[pid], s, { busy, draft: hd, protoProbe, esc, icon, isZh })).join("")}</div>
</article>` : "";

  const espCard = show("esphome") ? (() => {
    const esp = data.esphome || { enabled: true, yaml_dir: "", idle_ttl_s: 120, persistent: true, versions: {}, nodes: [] };
    const nodes = esp.nodes || [];
    const vers = esp.versions || {};
    const enabled = espDraft && espDraft.enabled !== undefined ? !!espDraft.enabled : (esp.enabled !== undefined ? !!esp.enabled : true);
    const yamlDir = espDraft && espDraft.yaml_dir !== undefined ? espDraft.yaml_dir : (esp.yaml_dir || "");
    const idleTtl = espDraft && espDraft.idle_ttl_s !== undefined ? espDraft.idle_ttl_s : (esp.idle_ttl_s || 120);
    const persistent = espDraft && espDraft.persistent !== undefined ? !!espDraft.persistent : (esp.persistent !== undefined ? !!esp.persistent : true);
    const coreBusy = busy && busy.has("esp_core");
    const nodeCards = enabled ? (nodes.length ? `<div class="grid eco-node-grid">${nodes.map((n) => {
      const isBusy = busy && busy.has(`esp:${n.node_id}`);
      const metricItems = Object.entries(n.metrics || {}).map(([k, m]) => {
        const label = s.metrics[k] || (m && m.name) || k;
        const raw = m && m.value !== undefined ? m.value : null;
        const rawUnit = (m && m.unit) || "";
        const scaled = hasValState(raw) ? fmtScaledValUnit(raw, rawUnit, { key: k, name: label, unit: rawUnit }, isZh) : null;
        const unit = scaled ? scaled.unit : (hasValState(raw) ? fmtUnit(rawUnit, isZh) : "");
        const val = k === "uptime" ? fmtUptime(raw, isZh) : `${raw == null || raw === "" ? "–" : (scaled ? scaled.val : fmtEcoState(raw, isZh))}${unit ? ` ${unit}` : ""}`;
        return { label, val };
      });
      if (!metricItems.length && (n.ha_entities || []).length) {
        for (const e of n.ha_entities.slice(0, 6)) {
          const scaled = hasValState(e.state) ? fmtScaledValUnit(e.state, e.unit, e, isZh) : null;
          const unit = scaled ? scaled.unit : (hasValState(e.state) ? fmtUnit(e.unit, isZh) : "");
          const val = `${scaled ? scaled.val : fmtEcoState(e.state, isZh)}${unit ? ` ${unit}` : ""}`;
          metricItems.push({ label: e.name || "–", val });
        }
      }
      const swList = n.switches || [];
      const sws = swList.map((sw) => {
        const actLbl = sw.state ? s.power_off : s.power_on;
        const shortName = String(sw.name || "").replace(/^[A-Z]\d+[a-z]?\.\s*/, "").trim();
        const btnLbl = swList.length > 1 && shortName ? `${shortName}·${actLbl}` : actLbl;
        return `<button type="button" class="btn sm ${sw.state ? "pri" : ""}" title="${esc(sw.name || "")}" data-a="lazy" data-mod="ecosystems" data-fn="esp_switch" data-node="${esc(n.node_id)}" data-ent="${esc(sw.name)}" data-next="${sw.state ? "0" : "1"}" ${isBusy ? "disabled" : ""}>${icon("power-socket-eu", 15)}${esc(btnLbl)}</button>`;
      }).join("");
      const roleSpec = n.mesh_role === "primary"
        ? { cls: "pri", lbl: isZh ? "主代理" : "Primary Proxy" }
        : (n.mesh_role === "secondary"
          ? { cls: "ok", lbl: isZh ? "备代理" : "Secondary Proxy" }
          : (n.mesh_role === "follower"
            ? { cls: "ok", lbl: isZh ? "备代理 · 协作" : "Backup Proxy" }
            : ((n.mesh_role === "standby" && n.connected) ? { cls: "", lbl: isZh ? "待命代理" : "Standby Proxy" } : null)));
      const meta = renderMetaLine([
        n.host ? `<code>${esc(n.host)}${n.port != null ? `:${esc(n.port)}` : ""}</code>` : "",
        n.esphome_version ? `<span class="num">v${esc(n.esphome_version)}</span>` : "",
        n.ble_proxy_capable ? `<span class="pill ok">${esc(s.esp_ble_proxy)}${n.ble_slots_free != null ? ` ${esc(n.ble_slots_free)}` : ""}</span>` : "",
        (n.ble_proxy_capable && roleSpec) ? `<span class="pill ${roleSpec.cls}">${esc(roleSpec.lbl)}</span>` : "",
        n.supports_mesh_service ? `<span class="pill ok">${esc(s.esp_mesh_adv)}</span>` : "",
        n.project ? esc(n.project) : "",
        n.ha_entity_count ? `<span class="num">${esc(n.ha_entity_count)} ${esc(s.entities)}</span>` : "",
      ]);
      const rows = metricItems.length >= 4
        ? `<div class="eco-node-metrics">${metricItems.map(({ label, val }) => `<div class="eco-nm"><span title="${esc(label)}">${esc(label)}</span><span class="num" title="${esc(val)}">${esc(val)}</span></div>`).join("")}</div>`
        : (metricItems.length
          ? `<div class="kv-rows">${metricItems.map(({ label, val }) => `<div class="kv"><span title="${esc(label)}">${esc(label)}</span><span class="num" title="${esc(val)}">${esc(val)}</span></div>`).join("")}</div>`
          : "");
      const nodeTitle = n.friendly_name || n.name || "–";
      return `<article class="card eco-node-card">
        <h2>${icon(n.ble_proxy_capable ? "access-point-network" : "power-socket-eu", 20)}<span class="eco-hd-title" title="${esc(nodeTitle)}">${esc(nodeTitle)}</span><span class="eco-hd-ctl"><span class="pill ${n.connected ? "ok" : ""}"><span class="dot" aria-hidden="true"></span>${esc(n.connected ? s.connected : s.idle)}</span></span></h2>
        ${meta}
        ${n.last_error ? bannerHtml(icon, "err", esc(n.last_error), { style: "margin:6px 0 8px", cls: "eco-err-msg", title: esc(n.last_error) }) : ""}
        ${rows}
        <div class="card-foot">
          ${eb(n.connected ? "esp_disconnect" : "esp_connect", esc(n.connected ? s.disconnect : s.connect), { cls: n.connected ? "" : "pri", ic: n.connected ? icon("lan-disconnect", 14) : (isBusy ? icon("refresh", 14, "spin") : icon("lan-connect", 14)), attrs: `data-node="${esc(n.node_id)}"`, dis: isBusy })}
          ${sws}
          ${n.yaml_path ? eb("esp_ota_update", esc(s.ota_update), { attrs: `data-node="${esc(n.node_id)}"`, dis: isBusy }) : ""}
          ${n.removable ? eb("esp_remove_node", esc(s.esp_remove), { cls: "danger-ghost", ic: icon("delete-outline", 14), attrs: `data-node="${esc(n.node_id)}" data-host="${esc(n.host || "")}"`, dis: isBusy }) : ""}
        </div>
      </article>`;
    }).join("")}</div>` : `<p class="muted">${esc(s.no_esp)}</p>`) : "";
    const scanCands = Array.isArray(hd.esp_scan_cands) ? hd.esp_scan_cands : null;
    const scanPanel = enabled ? ecoBox(icon, "plus", 15, esc(s.esp_add_title), `
        <div class="acts my8">${eb("esp_scan_nodes", esc(s.esp_scan), { cls: "pri", ic: coreBusy ? icon("refresh", 14, "spin") : icon("magnify", 14), dis: coreBusy })}</div>
        ${scanCands ? (scanCands.length ? `<div class="sub-card mb10"><div class="sub-card-body">
          <div class="eco-sub-hdr">${esc(s.esp_cand_title)} (${esc(scanCands.length)})</div>
          ${scanCands.map((c) => `<div class="row"><div class="name"><b>${esc(c.name || c.node_id || c.host)}</b>${c.ble_proxy_capable ? `<span class="pill ok">${esc(s.esp_ble_proxy)}</span>` : ""}${c.supports_mesh_service ? `<span class="pill ok">${esc(s.esp_mesh_adv)}</span>` : ""}<small><code>${esc(c.host)}:${esc(c.port ?? 6053)}</code>${c.mac ? ` · <code>${esc(c.mac)}</code>` : ""}${c.project ? ` · ${esc(c.project)}` : ""}</small></div>${c.already_added ? `<span class="pill ok">${esc(s.esp_added)}</span>` : eb("esp_add_cand", esc(s.esp_add_quick), { cls: "pri", ic: icon("plus", 14), attrs: `data-host="${esc(c.host)}" data-port="${esc(c.port ?? 6053)}" data-nid="${esc(c.node_id || "")}" data-name="${esc(c.name || "")}" data-mac="${esc(c.mac || "")}"` })}</div>`).join("")}
        </div></div>` : bannerHtml(icon, "", esc(s.probe_fail), { style: "margin-bottom:10px" })) : ""}
        <div class="form-grid">
          ${bf(esc, s.mp_host_ph, "esp_add_host", hd.esp_add_host || "", { ph: "10.0.0.60", attrs: `${NO_AUTO} inputmode="decimal"` })}
          ${bf(esc, s.haier_port, "esp_add_port", draftOr(hd, "esp_add_port", 6053), { type: "number", attrs: 'min="1" max="65535" inputmode="numeric"' })}
          ${bf(esc, s.mp_name_ph, "esp_add_name", hd.esp_add_name || "", { attrs: 'autocomplete="off"' })}
          ${bf(esc, s.mp_psk_ph, "esp_add_psk", hd.esp_add_psk || "", { type: "password", attrs: 'autocomplete="new-password"' })}
        </div>
        <div class="card-foot mt8">${eb("esp_add_node", esc(s.esp_add_btn), { cls: "pri", ic: icon("plus", 14), dis: coreBusy })}</div>`,
      { bind: "lazy.ecosystems.esp_add_open", open: !!(hd.esp_add_open || scanCands), style: "margin:12px 0" }) : "";
    const yamlFiles = Array.isArray(hd.esp_yaml_files) ? hd.esp_yaml_files : null;
    const yamlCur = String(hd.esp_yaml_file || "").trim();
    const yamlBusy = !!(busy && busy.has("esp_yaml"));
    const yamlV = hd.esp_yaml_val || null;
    const yamlTpls = isZh
      ? [["esp32_ble_mesh", "ESP32 蓝牙 Mesh 代理"], ["esp32_sensor", "ESP32 传感器"], ["esp8266_switch", "ESP8266 开关"]]
      : [["esp32_ble_mesh", "ESP32 BLE Mesh Proxy"], ["esp32_sensor", "ESP32 Sensor"], ["esp8266_switch", "ESP8266 Switch"]];
    const yamlPanel = enabled && yamlDir ? ecoBox(icon, "text-box-outline", 15, esc(s.esp_yaml_title), `
        <div class="acts my8">
          ${eb("esp_yaml_list", esc(s.esp_yaml_refresh), { cls: "pri", ic: icon("refresh", 14, yamlBusy ? "spin" : ""), dis: yamlBusy })}
        </div>
        <div class="form-grid mb8">
          ${bf(esc, s.esp_yaml_file, "esp_yaml_new_name", hd.esp_yaml_new_name || "", { ph: "living-sensor.yaml", attrs: NO_AUTO })}
          ${bs(esc, s.esp_yaml_tpl, "esp_yaml_tpl", draftOr(hd, "esp_yaml_tpl", "esp32_ble_mesh"), yamlTpls)}
        </div>
        <div class="acts mb8">
          ${eb("esp_yaml_create", esc(s.esp_yaml_create), { cls: "pri", ic: icon("plus", 14), dis: yamlBusy })}
        </div>
        ${hd.esp_yaml_err ? bannerHtml(icon, "err", esc(hd.esp_yaml_err), { style: "margin:0 0 8px" }) : ""}
        ${yamlFiles ? (yamlFiles.length ? `<div class="sub-card mb10"><div class="sub-card-body">
          ${yamlFiles.map((f) => `<div class="row"><div class="name"><b><code>${esc(f.filename)}</code></b>
            ${f.is_secret ? `<span class="pill warn">${esc(s.esp_yaml_secret)}</span>` : ""}
            ${f.is_include ? `<span class="pill">${esc(s.esp_yaml_inc)}</span>` : ""}
            ${f.has_ble_proxy ? `<span class="pill ok">${esc(s.esp_ble_proxy)}</span>` : ""}
            ${f.has_mesh_adv ? `<span class="pill ok">${esc(s.esp_mesh_adv)}</span>` : ""}
            <small>${f.friendly_name ? `${esc(f.friendly_name)} · ` : ""}${f.host ? `<code>${esc(f.host)}</code> · ` : ""}<span class="num">${esc(f.size ?? 0)} B</span></small></div>
            <span class="acts">
              ${!f.is_secret ? eb("esp_yaml_open", esc(s.esp_yaml_edit), { ic: icon("tune", 14), attrs: `data-file="${esc(f.filename)}"`, dis: yamlBusy }) : ""}
              ${!f.is_secret && !f.is_include ? eb("esp_yaml_validate", esc(s.esp_yaml_validate), { ic: icon("check", 14), attrs: `data-file="${esc(f.filename)}"`, dis: yamlBusy }) : ""}
              ${!f.is_secret && !f.is_include ? eb("esp_yaml_delete", "", { cls: "danger-ghost", ic: icon("delete-outline", 14), attrs: `data-file="${esc(f.filename)}"`, dis: yamlBusy }) : ""}
            </span></div>`).join("")}
        </div></div>` : `<p class="muted" style="margin:6px 0;font-size:12px">${esc(s.esp_yaml_none)}</p>`) : ""}
        ${yamlCur ? `<div class="sub-card"><div class="sub-card-body">
          <div class="eco-sub-hdr" style="display:flex;align-items:center;gap:8px"><code>${esc(yamlCur)}</code><span class="sp"></span>
            ${eb("esp_yaml_save", esc(s.save), { cls: "pri", ic: icon("check", 14), dis: yamlBusy })}
            ${eb("esp_yaml_validate", esc(s.esp_yaml_validate), { ic: icon("tune", 14), attrs: `data-file="${esc(yamlCur)}"`, dis: yamlBusy })}
            ${eb("esp_yaml_close", esc(s.esp_yaml_close), { dis: yamlBusy })}
          </div>
          <label class="field span2"><textarea class="mono" rows="16" spellcheck="false" data-bind="lazy.ecosystems.esp_yaml_content" style="width:100%;font-size:12px;line-height:1.45">${esc(hd.esp_yaml_content || "")}</textarea></label>
        </div></div>` : ""}
        ${yamlV ? bannerHtml(icon, yamlV.ok ? "ok" : "err", `${esc(yamlV.ok ? s.esp_yaml_valid_ok : (yamlV.error || s.esp_yaml_valid_fail))}${yamlV.output ? `<pre style="margin:6px 0 0;max-height:180px;overflow:auto">${esc(yamlV.output)}</pre>` : ""}`, { style: "margin-top:8px" }) : ""}`,
      { bind: "lazy.ecosystems.esp_yaml_open", open: !!(hd.esp_yaml_open || yamlFiles || yamlCur), style: "margin:12px 0" }) : "";
    const refreshBusy = !!(busy && busy.has("esp_refresh"));
    const upRes = hd.esp_upgrade_res || null;
    const upBanner = upRes ? bannerHtml(icon, upRes.ok ? "ok" : "err", esc(upRes.msg || ""), { style: "margin:0 0 12px" }) : "";
    return `
<article class="card ${tab ? "" : "mt"}">
  <h2>${icon("power-socket-eu", 20)}<span>${esc(s.esp_title)}</span>
    ${enabled
      ? `<span class="pill pri num">${counts.esphome_connected || 0} / ${counts.esphome || 0}</span>`
      : dotPill(esc(s.disabled_badge), "warn")}
    ${enabled && vers.cli_version ? `<span class="pill num">CLI ${esc(vers.cli_version)}</span>` : ""}
    ${enabled && vers.api_version ? `<span class="pill num">API ${esc(vers.api_version)}</span>` : ""}
    <span class="sp"></span>
    <span class="acts">
      ${enabled ? eb("esp_upgrade_core", esc(s.upgrade_core), { ic: coreBusy ? icon("refresh", 14, "spin") : "", dis: coreBusy }) : ""}
      ${eb("esp_refresh", esc(s.refresh), { ic: icon("refresh", 15, refreshBusy ? "spin" : ""), dis: refreshBusy })}
    </span>
  </h2>
  <p class="muted mb12" style="margin-top:0;font-size:13px">${esc(s.esp_hint)}</p>
  <div class="form-grid mb12">
    <div class="field span2">${swRow('data-bind="esp.enabled"', enabled, s.esp_enabled, esc)}</div>
    ${enabled ? `
    ${fieldHtml(esc(s.yaml_dir), `<input data-bind="esp.yaml_dir" value="${esc(yamlDir)}" placeholder="${esc(s.yaml_ph)}" ${NO_AUTO}>`)}
    ${fieldHtml(esc(s.idle_ttl), `<input type="number" data-bind="esp.idle_ttl_s" value="${esc(idleTtl)}" min="10" max="3600" inputmode="numeric">`)}
    <div class="field span2">${swRow('data-bind="esp.persistent"', persistent, s.persistent, esc)}</div>` : ""}
  </div>
  ${enabled ? `<p class="muted mb12" style="margin-top:0;font-size:12px">${esc(s.esp_arm_hint)}</p>` : `<p class="muted mb12" style="margin-top:0;font-size:13px">${esc(s.esp_disabled_hint)}</p>`}
  ${upBanner}
  <div class="card-foot" style="margin-bottom:${enabled ? "14px" : "0"}">
    <button type="button" class="btn sm pri" data-a="esp_save">${icon("check", 15)}${esc(s.save)}</button>
  </div>
  ${scanPanel}
  ${yamlPanel}
  ${nodeCards}
</article>${tab === "esphome" ? renderMeshPoolCard(data, hd, busy, s, esc, icon) : ""}`;
  })() : "";

  const appCard = show("appliances") ? (() => {
    const appSources = data.appliance_sources || {};
    const hcSrc = appSources.home_connect || {};
    const stSrc = appSources.smartthings || {};
    const haierSrc = appSources.haier || {};
    const haierCount = Number(haierSrc.count || (data.haier_lan || []).length || 0);
    const hcLanCnt = ((data.lan_brands?.brands?.homeconnect?.devices) || []).length;
    const srcPill = (src, count) => src.configured
      ? `<span class="pill ok num">${esc(s.app_ready)}${count ? ` (${count})` : ""}</span>`
      : `<span class="pill">${esc(s.app_via_ha)}</span>`;
    const appSourcesRow = `${bannerHtml(icon, "", esc(s.app_sources_hint), { style: "margin-bottom:10px" })}
    <div class="eco-grid mb12">
      <div class="sub-card" style="padding:10px 12px;display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <b>${esc(s.app_hc_name)}</b>${hcLanCnt > 0 ? `<span class="pill ok num">${esc(isZh ? `LAN 直连 (${hcLanCnt})` : `LAN Direct (${hcLanCnt})`)}</span>` : ""}${srcPill(hcSrc, hcSrc.count || 0)}<span class="sp"></span>
        <a class="btn sm" href="/config/integrations/dashboard/add?domain=home_connect" target="_top" rel="noopener noreferrer">${icon("plus", 14)}${esc(s.app_hc_add)}</a>
      </div>
      <div class="sub-card" style="padding:10px 12px;display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <b>${esc(s.app_st_name)}</b>${srcPill(stSrc, stSrc.count || 0)}<span class="sp"></span>
        <a class="btn sm" href="/config/integrations/dashboard/add?domain=smartthings" target="_top" rel="noopener noreferrer">${icon("plus", 14)}${esc(s.app_st_add)}</a>
      </div>
      <div class="sub-card" style="padding:10px 12px;display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <b>${esc(s.app_haier_name)}</b>${srcPill(haierSrc, haierCount)}<span class="sp"></span>
        <span class="muted" style="font-size:12px">${esc(s.app_haier_desc)}</span>
      </div>
    </div>`;

    const hcBusy = busy && busy.has("hc_lan");
    const hcOauthUrl = hd.hc_oauth_url || "";
    const hcRes = hd.hc_res || null;
    const hcLanSec = ecoBox(icon, "lan-connect", 15, esc(s.hc_lan_title), `
        <div class="form-grid my10">
          ${bs(esc, s.hc_region, "hc_region", hd.hc_region || "cn", [["cn", "中国大陆 (api.home-connect.cn)"], ["eu", "Europe (EU)"], ["na", "North America (NA)"]])}
          ${bf(esc, s.hc_oauth_code, "hc_oauth_code", hd.hc_oauth_code || "", { fCls: "span2", ph: "hcauth://auth/prod?code=...", attrs: 'autocomplete="off"' })}
        </div>
        <div class="acts mb8">
          ${eb("hc_oauth_start", esc(s.hc_oauth_start), { ic: icon("lan-connect", 14), dis: hcBusy })}
          ${hcOauthUrl ? `<a class="btn sm pri" href="${esc(hcOauthUrl)}" target="_blank" rel="noopener noreferrer">${esc(s.hc_oauth_open)} ↗</a>` : ""}
          ${eb("hc_oauth_submit", esc(s.hc_oauth_submit), { cls: "pri", ic: icon("check", 14), dis: hcBusy || !hd.hc_oauth_code })}
        </div>
        <div class="form-grid mt8">
          ${fieldHtml(esc(s.hc_import_lbl), `<textarea rows="2" data-bind="lazy.ecosystems.hc_profile_raw" placeholder="{ ... } 或 Base64 .zip" spellcheck="false">${esc(hd.hc_profile_raw || "")}</textarea>`, "span2")}
        </div>
        <div class="acts mt8">
          ${eb("hc_import_profile", esc(s.hc_import_btn), { ic: icon("home-import-outline", 14), dis: hcBusy })}
          ${eb("eco_tab", `${esc(isZh ? "查看已配置的局域网直连设备" : "Manage Configured LAN Devices")}${hcLanCnt > 0 ? ` (${hcLanCnt})` : ""}`, { ic: icon("lan-connect", 14), attrs: 'data-tab="lan_brands"' })}
        </div>
        ${hcRes ? bannerHtml(icon, hcRes.ok ? "ok" : "err", `${esc(hcRes.msg || (hcRes.ok ? s.hc_oauth_ok : s.probe_fail))}${hcRes.ok && hcOauthUrl ? ` <a href="${esc(hcOauthUrl)}" target="_blank" rel="noopener noreferrer" style="text-decoration:underline;font-weight:600;margin-inline-start:6px">${esc(s.hc_oauth_open)} ↗</a>` : ""}`, { style: "margin-top:8px" }) : ""}`,
      { bind: "lazy.ecosystems.hc_open", open: !!hd.hc_open, pill: hcLanCnt > 0 ? `<span class="pill ok num">${hcLanCnt}</span>` : "", style: "margin-top:12px" });

    return `
<article class="card mt">
  <h2>${icon("home-automation", 20)}<span>${esc(s.appliances_title)}</span><span class="sp"></span><span class="pill pri num">${(data.appliances || []).length}</span></h2>
  ${appSourcesRow}
  ${renderHaCards(data.appliances || [], s.no_appliances, "home-automation", s, { esc, icon, isZh })}
  ${hcLanSec}
  ${renderHaierSection(data, hd, haierProbe, busy, s, esc, icon)}
</article>`;
  })() : "";

  const camCard = show("cameras") ? (() => {
    const hkGuide = subBox(icon, false, `${icon("information-outline", 16)}<span>${esc(s.hk_guide_title)}</span>`, `<ul style="margin:0;padding-inline-start:18px;font-size:12.5px;display:grid;gap:6px">${(s.hk_guide_steps || []).map((step) => `<li>${esc(step)}</li>`).join("")}</ul>`, "", "margin-top:12px");
    const unified = buildUnifiedCameras(data);
    const camGrid = renderUnifiedCameras(data, hd, busy, s, { esc, icon, isZh, rtcEid: hd.eco_rtc_eid || "", rtcSt: hd.eco_rtc_st || "", rtcErr: hd.eco_rtc_err || "" });
    return `
<article class="card mt">
  <h2>${icon("camera-outline", 20)}<span>${esc(s.cameras_title)}</span><span class="sp"></span><span class="pill pri num">${unified.length}</span></h2>
  ${camGrid}
  ${hkGuide}
</article>${!hasProtos && (data.ble || []).length ? `
<article class="card mt">
  <h2>${icon("bluetooth", 20)}<span>${esc(s.ble_title)}</span><span class="sp"></span><span class="pill pri num">${data.ble.length}</span></h2>
  ${renderHaCards(data.ble, s.no_ble, "bluetooth", s, { esc, icon, isZh })}
</article>` : ""}`;
  })() : "";

  const bridgeCard = show("bridge") ? renderBridgeCard(data, hd, busy, s, esc, icon, tab) : "";

  return `<style>${ECO_CSS}</style><div class="eco-page">${bannerHtml(icon, "", esc(s.zero_banner), { size: undefined })}
<div class="chips rooms">${tabBtn("", s.tab_all, null)}${tabBtn("lan_brands", s.tab_lan_brands, counts.lan_brands || 0)}${hasProtos ? tabBtn("protocols", s.tab_protocols, protoTotal) : ""}${tabBtn("esphome", s.tab_esphome, counts.esphome || 0)}${tabBtn("appliances", s.tab_appliances, counts.appliances || 0)}${tabBtn("cameras", s.tab_cameras, Math.max(counts.cameras || 0, buildUnifiedCameras(data).length))}${tabBtn("bridge", s.tab_bridge, null)}</div>
${lanBrandsCard}
${protoCards}
${espCard}
${appCard}
${camCard}
${bridgeCard}</div>`;
}

function collectProtoConfig(pid, panel) {
  const s = panel._s;
  const d = (s.lazyDraft && s.lazyDraft.ecosystems) || {};
  const proto = (s.eco && s.eco.protocols && s.eco.protocols[pid]) || {};
  const cfg = proto.config || {};
  const hints = proto.hints || {};
  const g = (k, fb = "") => draftOr(d, k, fb);
  const tr = (k, fb = "") => String(g(k, fb)).trim();
  switch (pid) {
    case "thread": return { otbr_url: tr("thread_otbr_url", cfg.otbr_url || hints.otbr_url), dataset_name: tr("thread_dataset", cfg.dataset_name) };
    case "zigbee": return { backend: g("zigbee_backend", cfg.backend || "auto"), z2m_url: tr("zigbee_z2m_url", cfg.z2m_url), mqtt_topic: tr("zigbee_mqtt_topic", cfg.mqtt_topic || "zigbee2mqtt") };
    case "aqara": return { enabled: g("aqara_enabled", cfg.enabled || "auto"), hosts: tr("aqara_hosts", (cfg.hosts || []).join(", ")), lan_password: g("aqara_password"), keep_password: !(d.aqara_password && d.aqara_password.length) };
    case "matter": return { server_url: tr("matter_server_url", cfg.server_url || hints.server_url) };
    case "homekit": return { include_bridges: d.homekit_bridges !== undefined ? !!d.homekit_bridges : (cfg.include_bridges !== false) };
    case "lan_iot": return { mqtt_host: tr("lan_mqtt_host", cfg.mqtt_host || hints.mqtt_host), mqtt_port: parseInt(g("lan_mqtt_port", cfg.mqtt_port || hints.mqtt_port), 10) || 1883 };
    default: return {};
  }
}

function _updateEntityState(s, eid, nextState) {
  for (const list of [s.eco && s.eco.appliances, s.eco && s.eco.ble, s.eco && s.eco.cameras]) {
    for (const item of list || []) {
      for (const ent of item.entities || []) {
        if (ent && ent.entity_id === eid) ent.state = nextState;
      }
    }
  }
}

export async function handleAction({ fn, el, ds, panel, WS }) {
  const s = panel._s;
  const d = lazyDraft(panel, "ecosystems");
  const eco = (s.eco = s.eco || {});
  const locStr = loc(panel._effLang && panel._effLang());
  const ecoWs = (protocol, action, extra) => panel._ws(WS.ECOSYSTEM_ACTION, { protocol, action, ...extra });
  const espWs = (action, extra) => panel._ws(WS.ESPHOME_ACTION, { action, ...extra });

  if (fn === "eco_tab") {
    const nextTab = (ds && ds.tab) || "";
    const prevTab = s.ecoTab || "";
    if (nextTab !== prevTab) {
      const keep = (k) => !nextTab || nextTab === k;
      if (!keep("bridge") && !keep("esphome")) {
        for (const k of [
          "mesh_proxies", "mesh_test", "mesh_res", "mp_psk", "mesh_join_res", "mesh_heal_res", "mesh_cands",
          "router_ble_proxies", "rb_probe_res", "rb_pass",
        ]) delete d[k];
      }
      if (!keep("bridge")) {
        for (const k of [
          "mb_probe", "mb_quick", "mb_preview", "mb_export", "mb_detect",
          "mb_bridges", "bridge_overview", "hk_sheet", "mb_sync_res",
          "br_expose_res", "hk_reset_res", "mb_auth_token",
        ]) delete d[k];
      }
      if (!keep("lan_brands")) {
        for (const k of ["lan_scan", "lan_probe", "lb_token", "lb_key", "lb_pass"]) delete d[k];
      }
      if (!keep("appliances")) {
        for (const k of [
          "hc_profile_raw", "hc_oauth_code", "hc_oauth_url", "hc_state", "hc_res",
          "haier_disc", "haier_pass", "haier_rtok", "haier_atok", "h_key",
        ]) delete d[k];
        s.haierProbe = null;
      }
      if (!keep("cameras")) {
        stopAllHaWebRtc("eco:");
        delete d.eco_rtc_eid; delete d.eco_rtc_st; delete d.eco_rtc_err;
      }
      if (!keep("protocols")) {
        delete d.aqara_password;
        s.protoProbe = {};
      }
      s.ecoTab = nextTab;
    }
    return panel._render();
  }
  if (fn === "open_entity") {
    const eid = (ds && ds.eid) || (el && el.dataset && el.dataset.eid) || "";
    if (d.eco_rtc_eid && eid.startsWith("camera.")) {
      stopAllHaWebRtc("eco:");
      d.eco_rtc_eid = "";
      d.eco_rtc_st = "";
      d.eco_rtc_err = "";
      panel._render();
    }
    return openMoreInfo(panel, eid);
  }
  if (fn === "vid_rtc_start") {
    const eid = (ds && ds.eid) || "";
    if (!eid) return;
    stopAllHaWebRtc("eco:");
    d.eco_rtc_eid = eid;
    d.eco_rtc_st = "connecting";
    d.eco_rtc_err = "";
    panel._render();
    startHaWebRtc(
      panel,
      eid,
      () => panel.shadowRoot?.querySelector?.("#uh-eco-rtc-video"),
      (stName, errMsg) => {
        if (d.eco_rtc_eid !== eid) return;
        d.eco_rtc_st = stName;
        d.eco_rtc_err = errMsg || "";
        const curVid = panel.shadowRoot?.querySelector?.("#uh-eco-rtc-video");
        const pill = curVid?.parentElement?.querySelector?.(".pill");
        if (pill) {
          const zh = isZhLang(panel._effLang?.());
          const txt = stName === "live" ? "" : (stName === "error" ? (errMsg || "Error") : (zh ? "WebRTC 连接中…" : "Connecting WebRTC…"));
          pill.textContent = txt;
          pill.hidden = !txt;
          if (pill.style) pill.style.display = txt ? "" : "none";
        }
      },
      `eco:${eid}`,
    );
    return;
  }
  if (fn === "vid_rtc_stop") {
    const eid = (ds && ds.eid) || d.eco_rtc_eid || "";
    stopHaWebRtc(`eco:${eid}`);
    d.eco_rtc_eid = ""; d.eco_rtc_st = ""; d.eco_rtc_err = "";
    return panel._render();
  }
  if (fn === "vid_toggle_xm") {
    d.vid_xm_open = !d.vid_xm_open;
    return panel._render();
  }
  if (fn === "vid_toggle_add") {
    d.vid_add_open = !d.vid_add_open;
    return panel._render();
  }
  if (fn === "vid_preset") {
    const p = (el && el.value) || d.vid_new_preset || "custom";
    const map = {
      ezviz: [554, "/Streaming/Channels/101", "admin", "EZVIZ"],
      tplink: [554, "/stream1", "", "TP-Link"],
      dahua: [554, "/cam/realmonitor?channel=1&subtype=0", "admin", "Dahua"],
      custom: [554, "/stream1", "", "RTSP"],
    };
    const [port, path, user, brand] = map[p] || map.custom;
    d.vid_new_preset = p; d.vid_new_port = port; d.vid_new_path = path; d.vid_new_user = user; d.vid_new_brand = brand;
    return panel._render();
  }
  const stopXmQrPoll = () => {
    if (panel._xmQrTimer) {
      clearInterval(panel._xmQrTimer);
      panel._xmQrTimer = null;
    }
  };
  const startXmQrPoll = () => {
    stopXmQrPoll();
    panel._xmQrTimer = setInterval(async () => {
      if (!panel.isConnected || !d.xm_login_id || panel._xmQrPolling) {
        if (!d.xm_login_id || !panel.isConnected) stopXmQrPoll();
        return;
      }
      panel._xmQrPolling = true;
      try {
        const pr = await ecoWs("video", "xm_qr_poll", { config: { login_id: d.xm_login_id } });
        if (pr && pr.video) eco.video = pr.video;
        if (pr && pr.status === "pending") {
          if (pr.expires_in) d.xm_expires_in = pr.expires_in;
          panel._render(1);
        } else if (pr && pr.status === "confirmed") {
          stopXmQrPoll();
          delete d.xm_qr_img; delete d.xm_login_id; delete d.xm_login_url; delete d.xm_qr_err; delete d.xm_expires_in;
          panel._toast(panel.t.saved);
          panel._render(1);
        } else if (pr && (pr.status === "expired" || pr.status === "error" || pr.ok === false)) {
          stopXmQrPoll();
          delete d.xm_qr_img; delete d.xm_login_id; delete d.xm_login_url; delete d.xm_expires_in;
          d.xm_qr_err = pr.error || (panel._zh ? "二维码已过期，请重新生成" : "QR code expired");
          panel._render(1);
        }
      } catch {
        // Retry on next tick unless session expires
      } finally {
        panel._xmQrPolling = false;
      }
    }, 2500);
  };
  if (fn === "vid_scan" || fn === "vid_hibernate" || fn === "vid_xm_qr" || fn === "vid_xm_poll" || fn === "vid_xm_pwd_login" || fn === "vid_xm_verify_2fa" || fn === "vid_xm_logout" || fn === "vid_g2h_enable" || fn === "vid_g2h_restore" || fn === "vid_probe_src" || fn === "vid_save_src" || fn === "vid_disable_src" || fn === "vid_add_custom") {
    const sid = (ds && ds.sid) || "";
    const srcList = (eco.video && Array.isArray(eco.video.sources)) ? eco.video.sources : [];
    const curSrc = srcList.find((x) => x.id === sid) || {};
    return busyCall(panel, `vid:${sid || fn}`, async () => {
      let act = "hibernate";
      let cfg = {};
      if (fn === "vid_scan") {
        act = "scan";
      } else if (fn === "vid_xm_qr") {
        act = "xm_qr_start";
      } else if (fn === "vid_xm_poll") {
        act = "xm_qr_poll";
        cfg = { login_id: d.xm_login_id || "" };
      } else if (fn === "vid_xm_pwd_login") {
        act = "xm_pwd_login";
        cfg = { username: (d.vid_xm_user || "").trim(), password: d.vid_xm_pass || "" };
      } else if (fn === "vid_xm_verify_2fa") {
        act = "xm_verify_2fa";
        cfg = { verify_id: d.xm_verify_id || "", code: (d.vid_xm_2fa_code || "").trim() };
      } else if (fn === "vid_xm_logout") {
        act = "xm_logout";
        stopXmQrPoll();
      } else if (fn === "vid_g2h_enable" || fn === "vid_g2h_restore") {
        act = fn === "vid_g2h_enable" ? "g2h_enable" : "g2h_restore";
        cfg = {
          id: sid,
          host: curSrc.host,
          path: d[`vid_path_${sid}`] || curSrc.path || "/14",
          name: (d[`vid_name_${sid}`] !== undefined ? d[`vid_name_${sid}`] : (curSrc.name || "")).trim(),
          room: (d[`vid_room_${sid}`] !== undefined ? d[`vid_room_${sid}`] : (curSrc.room || "")).trim(),
        };
      } else if (fn === "vid_disable_src") {
        act = "save_source";
        cfg = { ...curSrc, id: sid, keep_password: true, enabled: false };
      } else if (fn === "vid_probe_src" || fn === "vid_save_src") {
        act = fn === "vid_probe_src" ? "probe_source" : "save_source";
        cfg = {
          ...curSrc,
          id: sid,
          name: (d[`vid_name_${sid}`] !== undefined ? d[`vid_name_${sid}`] : (curSrc.name || "")).trim() || curSrc.name || sid,
          room: (d[`vid_room_${sid}`] !== undefined ? d[`vid_room_${sid}`] : (curSrc.room || "")).trim(),
          path: d[`vid_path_${sid}`] !== undefined ? d[`vid_path_${sid}`] : curSrc.path,
          username: d[`vid_u_${sid}`] !== undefined ? d[`vid_u_${sid}`] : (curSrc.username || ""),
          password: d[`vid_p_${sid}`] || "",
          keep_password: !d[`vid_p_${sid}`],
          enabled: true,
        };
      } else if (fn === "vid_add_custom") {
        act = "save_source";
        cfg = {
          kind: "rtsp",
          brand: d.vid_new_brand || "RTSP",
          name: (d.vid_new_name || "").trim() || (d.vid_new_host || "").trim(),
          room: (d.vid_new_room || "").trim(),
          host: (d.vid_new_host || "").trim(),
          port: parseInt(d.vid_new_port, 10) || 554,
          path: (d.vid_new_path || "/stream1").trim(),
          username: (d.vid_new_user || "").trim(),
          password: d.vid_new_pass || "",
          enabled: true,
        };
      }
      const clearXmQr = (all = false) => {
        stopXmQrPoll();
        for (const k of ["xm_qr_img", "xm_login_id", "xm_login_url", "xm_expires_in", ...(all ? ["xm_qr_err", "xm_verify_id", "xm_2fa_target", "vid_xm_2fa_code"] : [])]) delete d[k];
      };
      const r = await ecoWs("video", act, { config: cfg });
      if (r && r.video) eco.video = r.video;
      if (fn === "vid_xm_qr" && r) {
        delete d.xm_qr_err;
        d.xm_qr_img = r.qr || ""; d.xm_login_id = r.login_id || ""; d.xm_login_url = r.login_url || ""; d.xm_expires_in = r.expires_in || 240;
        if (d.xm_login_id) startXmQrPoll();
      } else if (fn === "vid_xm_poll" && r) {
        if (r.status === "confirmed") { clearXmQr(true); panel._toast(panel.t.saved); }
        else if (r.status === "expired" || r.status === "error" || r.ok === false) { clearXmQr(); d.xm_qr_err = r.error || (panel._zh ? "二维码已过期，请重新生成" : "QR code expired"); }
        else if (r.expires_in) d.xm_expires_in = r.expires_in;
      } else if (fn === "vid_xm_pwd_login" && r) {
        delete d.vid_xm_pass;
        if (r.status === "confirmed") { clearXmQr(true); panel._toast(panel.t.saved); }
        else if (r.status === "2fa_required") { delete d.xm_qr_err; d.xm_verify_id = r.verify_id || ""; d.xm_2fa_target = r.target || ""; d.vid_xm_2fa_code = ""; }
        else if (r.ok === false) d.xm_qr_err = r.error || (panel._zh ? "登录失败" : "Login failed");
      } else if (fn === "vid_xm_verify_2fa" && r) {
        if (r.status === "confirmed") { clearXmQr(true); panel._toast(panel.t.saved); }
        else { if (r.status === "expired") delete d.xm_verify_id; d.xm_qr_err = r.error || (panel._zh ? "验证码错误" : "Verification failed"); }
      } else if (fn === "vid_xm_logout") {
        clearXmQr(true);
        panel._toast(panel.t.saved);
      } else if (fn === "vid_probe_src") {
        d[`vid_probe_${sid}`] = r;
      } else if (fn === "vid_save_src" || fn === "vid_disable_src" || fn === "vid_g2h_enable" || fn === "vid_add_custom") {
        delete d[`vid_p_${sid}`]; delete d.vid_new_pass;
        if (fn === "vid_add_custom") d.vid_add_open = false;
        panel._toast(panel.t.saved);
        panel._invalidateDevs?.();
      } else if (r && r.ok) {
        panel._toast(panel.t.saved);
      }
    });
  }
  if (fn === "ent_toggle" || fn === "ent_media" || fn === "ent_press") {
    const eid = (ds && ds.eid) || (el && el.dataset && el.dataset.eid) || "";
    if (!eid || !panel._hass || typeof panel._hass.callService !== "function") return;
    return busyCall(panel, `ent:${eid}`, async () => {
      if (fn === "ent_toggle") {
        const dom = (ds && ds.domain) || (el && el.dataset && el.dataset.domain) || (eid.includes(".") ? eid.split(".", 1)[0] : "");
        if (!dom) return;
        const isOn = ((ds && ds.on) || (el && el.dataset && el.dataset.on)) === "1";
        await panel._hass.callService(dom, isOn ? "turn_off" : "turn_on", { entity_id: eid });
        _updateEntityState(s, eid, isOn ? "off" : "on");
      } else if (fn === "ent_press") {
        await panel._hass.callService("button", "press", { entity_id: eid });
        panel._toast(panel.t.sent || locStr.press_btn);
      } else {
        const svc = (ds && ds.svc) || (el && el.dataset && el.dataset.svc) || "media_play_pause";
        await panel._hass.callService("media_player", svc, { entity_id: eid });
        _updateEntityState(s, eid, svc === "media_pause" ? "paused" : "playing");
      }
    });
  }
  if (fn === "hc_oauth_start") {
    let popup = null;
    try { if (typeof globalThis.open === "function") popup = globalThis.open("about:blank", "_blank"); } catch (_) {}
    return busyCall(panel, "hc_lan", async () => {
      try {
        const r = await ecoWs("lan_brands", "hc_oauth_start", { config: { region: d.hc_region || "cn" } });
        const authUrl = (r && (r.authorize_url || r.url)) || "";
        if (authUrl) {
          d.hc_oauth_url = authUrl;
          d.hc_state = r.state || "";
          d.hc_open = true;
          if (popup && !popup.closed) {
            try { popup.opener = null; } catch (_) {}
            try { popup.location.replace(authUrl); } catch (_) {}
          }
          const isZh = isZhLang((typeof panel._effLang === "function" ? panel._effLang() : "") || "");
          d.hc_res = {
            ok: true,
            msg: isZh
              ? "已打开 SingleKey 登录页；登录后浏览器跳转至 hcauth://auth/prod?code=...（提示无法打开属正常），请复制该完整回调链接粘贴到上方"
              : "SingleKey login opened; after login redirects to hcauth://auth/prod?code=..., paste that full callback URL above",
          };
        } else {
          try { if (popup && !popup.closed) popup.close(); } catch (_) {}
          d.hc_res = { ok: false, msg: (r && r.error) || locStr.probe_fail };
        }
      } catch (err) {
        try { if (popup && !popup.closed) popup.close(); } catch (_) {}
        throw err;
      }
    });
  }
  if (fn === "hc_oauth_submit") {
    return busyCall(panel, "hc_lan", async () => {
      const r = await ecoWs("lan_brands", "hc_oauth_submit", {
        config: {
          region: d.hc_region || "cn",
          state: d.hc_state || "",
          code_or_url: String(d.hc_oauth_code || "").trim(),
        },
      });
      if (r && r.lan_brands) eco.lan_brands = r.lan_brands;
      const cnt = (r && Array.isArray(r.devices) ? r.devices.length : 0);
      d.hc_res = r && r.ok !== false
        ? { ok: true, msg: `${locStr.hc_oauth_ok} (${cnt})` }
        : { ok: false, msg: (r && r.error) || locStr.probe_fail };
      if (r && r.ok !== false) { delete d.hc_oauth_code; delete d.hc_state; delete d.hc_oauth_url; panel._toast(panel.t.saved); }
    });
  }
  if (fn === "hc_import_profile") {
    return busyCall(panel, "hc_lan", async () => {
      const r = await ecoWs("lan_brands", "hc_import_profile", {
        config: { content: String(d.hc_profile_raw || "").trim() },
      });
      if (r && r.lan_brands) eco.lan_brands = r.lan_brands;
      const cnt = r && Array.isArray(r.devices) ? r.devices.length : 0;
      d.hc_res = r && r.ok !== false
        ? { ok: true, msg: `${locStr.hc_import_ok} ${cnt}` }
        : { ok: false, msg: (r && r.error) || locStr.probe_fail };
      if (r && r.ok !== false) { delete d.hc_profile_raw; panel._toast(panel.t.saved); }
    });
  }
  if (fn === "esp_refresh") {
    return busyCall(panel, "esp_refresh", async () => {
      const enabled = s.eco && s.eco.esphome && s.eco.esphome.enabled !== false;
      const r = enabled
        ? await espWs("refresh")
        : await panel._ws(WS.ECOSYSTEMS);
      if (r && r.payload) s.eco = r.payload;
      else if (r && r.esphome) s.eco = r;
      panel._toast(locStr.esp_refreshed);
    });
  }
  if (fn === "esp_upgrade_core") {
    return busyCall(panel, "esp_core", async () => {
      try {
        const r = await espWs("upgrade_core");
        if (r && r.payload) s.eco = r.payload;
        const bef = r && r.result && r.result.before && r.result.before.cli_version;
        const aft = r && r.result && r.result.after && r.result.after.cli_version;
        d.esp_upgrade_res = { ok: true, msg: `${locStr.esp_upgrade_ok}${bef ? `${bef} -> ` : ""}${aft || ""}` };
        panel._toast(panel.t.saved);
      } catch (err) {
        d.esp_upgrade_res = { ok: false, msg: String((err && err.message) || err || locStr.probe_fail) };
      }
    });
  }
  if (
    fn === "esp_yaml_list"
    || fn === "esp_yaml_open"
    || fn === "esp_yaml_create"
    || fn === "esp_yaml_save"
    || fn === "esp_yaml_validate"
    || fn === "esp_yaml_delete"
  ) {
    return busyCall(panel, "esp_yaml", async () => {
      delete d.esp_yaml_err;
      const applyYamlRes = (r, onOk) => {
        if (r && r.ok !== false) {
          onOk?.(r);
          if (Array.isArray(r.files)) d.esp_yaml_files = r.files;
          if (r.payload) s.eco = r.payload;
          panel._invalidateDevs?.();
          panel._toast(panel.t.saved);
        } else {
          d.esp_yaml_err = (r && r.error) || locStr.probe_fail;
        }
      };
      if (fn === "esp_yaml_list") {
        const r = await espWs("yaml_list");
        d.esp_yaml_files = (r && Array.isArray(r.files)) ? r.files : [];
        return;
      }
      if (fn === "esp_yaml_open") {
        const file = String((ds && ds.file) || "").trim();
        if (!file) return;
        const r = await espWs("yaml_read", { filename: file });
        if (r && r.ok !== false) {
          d.esp_yaml_file = r.filename || file;
          d.esp_yaml_content = String(r.content || "");
          delete d.esp_yaml_val;
        } else {
          d.esp_yaml_err = (r && r.error) || locStr.probe_fail;
        }
        return;
      }
      if (fn === "esp_yaml_create") {
        let file = String(d.esp_yaml_new_name || "").trim();
        if (!file) return;
        if (!file.endsWith(".yaml") && !file.endsWith(".yml")) file += ".yaml";
        applyYamlRes(
          await espWs("yaml_save", { filename: file, template: d.esp_yaml_tpl || "esp32_ble_mesh", create_only: true }),
          (r) => { d.esp_yaml_file = r.filename || file; d.esp_yaml_content = String(r.content || ""); d.esp_yaml_new_name = ""; },
        );
        return;
      }
      if (fn === "esp_yaml_save") {
        const file = String(d.esp_yaml_file || "").trim();
        if (!file) return;
        applyYamlRes(await espWs("yaml_save", { filename: file, content: String(d.esp_yaml_content || "") }));
        return;
      }
      if (fn === "esp_yaml_validate") {
        const file = String((ds && ds.file) || d.esp_yaml_file || "").trim();
        if (!file) return;
        d.esp_yaml_val = (await espWs("yaml_validate", { filename: file })) || { ok: false, error: locStr.probe_fail };
        return;
      }
      if (fn === "esp_yaml_delete") {
        const file = String((ds && ds.file) || "").trim();
        if (!file) return;
        applyYamlRes(
          await espWs("yaml_delete", { filename: file }),
          () => { if (d.esp_yaml_file === file) { delete d.esp_yaml_file; delete d.esp_yaml_content; } },
        );
      }
    });
  }
  if (fn === "esp_yaml_close") {
    delete d.esp_yaml_file;
    delete d.esp_yaml_content;
    delete d.esp_yaml_val;
    return;
  }
  if (fn === "esp_scan_nodes" || fn === "esp_add_node" || fn === "esp_add_cand" || fn === "esp_remove_node") {
    return busyCall(panel, "esp_core", async () => {
      if (fn === "esp_scan_nodes") {
        const r = await espWs("scan_nodes");
        d.esp_scan_cands = (r && Array.isArray(r.candidates)) ? r.candidates : [];
        return;
      }
      if (fn === "esp_remove_node") {
        const r = await espWs("remove_node", { node_id: (ds && ds.node) || "", host: (ds && ds.host) || "" });
        if (r && r.payload) s.eco = r.payload;
        delete d.esp_scan_cands;
        panel._invalidateDevs?.();
        panel._toast(panel.t.saved);
        return;
      }
      const host = fn === "esp_add_cand" ? String((ds && ds.host) || "").trim() : String(d.esp_add_host || "").trim();
      if (!host) return;
      const port = fn === "esp_add_cand" ? (parseInt((ds && ds.port) || 6053, 10) || 6053) : (parseInt(d.esp_add_port !== undefined ? d.esp_add_port : 6053, 10) || 6053);
      const args = { host, port };
      if (fn === "esp_add_cand") {
        if (ds.nid) args.node_id = ds.nid;
        if (ds.name) args.friendly_name = ds.name;
        if (ds.mac) args.mac = ds.mac;
      } else {
        if (String(d.esp_add_name || "").trim()) args.friendly_name = String(d.esp_add_name).trim();
        if (String(d.esp_add_psk || "").trim()) args.noise_psk = String(d.esp_add_psk).trim();
      }
      const r = await espWs("add_node", args);
      if (r && r.payload) s.eco = r.payload;
      if (fn === "esp_add_node") {
        d.esp_add_host = ""; d.esp_add_name = ""; d.esp_add_psk = "";
      }
      delete d.esp_scan_cands;
      panel._invalidateDevs?.();
      panel._toast(panel.t.saved);
    });
  }
  if (fn === "esp_connect" || fn === "esp_disconnect" || fn === "esp_switch" || fn === "esp_ota_update") {
    const id = ds && ds.node;
    if (!id) return;
    return busyCall(panel, `esp:${id}`, async () => {
      const args = { node_id: id };
      if (fn === "esp_switch") {
        args.entity = ds.ent;
        args.state = ds.next === "1";
      }
      const r = await espWs(fn.slice(4), args);
      const list = s.eco && s.eco.esphome && s.eco.esphome.nodes;
      if (r && r.node && Array.isArray(list)) {
        const i = list.findIndex((n) => n.node_id === id);
        if (i >= 0) list[i] = { ...list[i], ...r.node };
        if (s.eco.counts) s.eco.counts.esphome_connected = list.filter((n) => n.connected).length;
      }
      if (fn === "esp_ota_update") panel._toast(panel.t.saved);
    });
  }
  if (fn === "proto_toggle" || fn === "proto_save" || fn === "proto_probe") {
    const pid = (ds && ds.proto) || (el && el.dataset && el.dataset.proto) || "";
    if (!pid) return;
    return busyCall(panel, `proto:${pid}`, async () => {
      if (fn === "proto_toggle") {
        const nextOn = ds.next === "1";
        const enabledVal = pid === "aqara" ? (nextOn ? "auto" : "off") : nextOn;
        if (pid === "aqara") d.aqara_enabled = enabledVal;
        const res = await ecoWs(pid, "toggle", {
          enabled: enabledVal,
          config: collectProtoConfig(pid, panel),
        });
        if (res) s.eco = res;
        panel._toast(panel.t.saved);
      } else if (fn === "proto_save") {
        const cfg = collectProtoConfig(pid, panel);
        const extra = { config: cfg };
        if (pid === "aqara" && cfg.enabled !== undefined) extra.enabled = cfg.enabled;
        const res = await ecoWs(pid, "save", extra);
        if (res) {
          s.eco = res;
          if (pid === "aqara") delete d.aqara_password;
        }
        panel._toast(panel.t.saved);
      } else if (fn === "proto_probe") {
        const cfg = collectProtoConfig(pid, panel);
        const res = await ecoWs(pid, "probe", { config: cfg });
        (s.protoProbe = s.protoProbe || {})[pid] = res;
      }
    });
  }

  // Bridge Overview / Exposure / HomeKit / Mesh Pool actions
  if (fn === "br_overview") {
    return busyCall(panel, "bridge_overview", async () => {
      const cmd = (WS && WS.BRIDGE_OVERVIEW) || "unihome/bridge_overview";
      const ov = await panel._ws(cmd);
      d.bridge_overview = ov;
      if (ov && ov.matter_bridge) (s.eco = s.eco || {}).matter_bridge = ov.matter_bridge;
    });
  }
  if (fn === "br_expose_apply") {
    return busyCall(panel, "expose_apply", async () => {
      const cmd = (WS && WS.EXPOSE_APPLY) || "unihome/expose_apply";
      d.br_expose_res = await panel._ws(cmd, { preset: "unihome_primary_safe" });
      if (d.br_expose_res && d.br_expose_res.ok) panel._toast(`${locStr.br_expose_ok}${d.br_expose_res.counts?.exposed ?? 0}`);
    });
  }
  if (fn === "hk_setup_sheet" || fn === "hk_reset_accessory") {
    const entryId = (ds && ds.entry) || "";
    const ov = d.bridge_overview || eco.bridges_summary || {};
    const hkBridges = (ov.homekit && Array.isArray(ov.homekit.bridges)) ? ov.homekit.bridges : [];
    const targetBr = hkBridges.find((b) => b.entry_id === entryId) || hkBridges[0] || {};
    return busyCall(panel, "homekit_action", async () => {
      const cmd = (WS && WS.HOMEKIT_ACTION) || "unihome/homekit_action";
      if (fn === "hk_setup_sheet") {
        const res = await panel._ws(cmd, { action: "setup_sheet", ...(entryId ? { entry_id: entryId } : {}) });
        d.hk_sheet = res;
        if (res && Array.isArray(res.rooms)) {
          const lines = res.rooms.map((r) => `## ${r.area_name || r.area_id || "Unassigned"}\n${(r.entities || []).map((e) => `- ${e.name} (${e.entity_id})${e.needs_accessory_mode ? " [Accessory Mode]" : ""}`).join("\n")}`);
          await copyText(lines.join("\n\n"), panel, locStr.hk_sheet_copied);
        }
      } else {
        const entityIds = Array.isArray(targetBr.entity_ids) ? targetBr.entity_ids : [];
        if (!entityIds.length) return;
        const res = await panel._ws(cmd, { action: "reset_accessory", ...(entryId ? { entry_id: entryId } : {}), entity_ids: entityIds });
        d.hk_reset_res = res;
        if (res && res.ok) panel._toast(locStr.hk_reset_ok);
      }
    });
  }
  if (fn.startsWith("mp_")) {
    return busyCall(panel, "mesh_pool", async () => {
      if (fn === "mp_scan") {
        const r = await espWs("scan_proxies");
        if (r && Array.isArray(r.proxies)) d.mesh_proxies = r.proxies;
        d.mesh_res = { label: "scan_proxies" };
      } else if (fn === "mp_add") {
        const host = String(d.mp_host || "").trim();
        if (!host) return;
        const port = parseInt(d.mp_port !== undefined ? d.mp_port : 6053, 10) || 6053;
        const payload = { host, port };
        if (String(d.mp_name || "").trim()) payload.name = String(d.mp_name).trim();
        if (String(d.mp_psk || "").trim()) payload.noise_psk = String(d.mp_psk).trim();
        const r = await espWs("add_proxy", payload);
        if (r && Array.isArray(r.proxies)) d.mesh_proxies = r.proxies;
        d.mp_host = ""; d.mp_name = ""; d.mp_psk = "";
        panel._toast(panel.t.saved);
      } else if (fn === "mp_remove") {
        const r = await espWs("remove_proxy", { proxy_id: ds.pid || "", host: ds.host || "" });
        if (r && Array.isArray(r.proxies)) d.mesh_proxies = r.proxies;
        panel._toast(panel.t.saved);
      } else if (fn === "mp_test") {
        d.mesh_test = await espWs("test_proxy", { proxy_id: ds.pid || "", host: ds.host || "", port: parseInt(ds.port || 6053, 10) || 6053 });
      } else if (fn === "mp_sync_keys" || fn === "mp_rotate_addr" || fn === "mp_reconnect_gatt") {
        const act = `mesh_${fn.slice(3)}`;
        await espWs(act);
        d.mesh_res = { label: act };
        panel._toast(locStr.mp_action_ok);
      } else if (fn === "mp_discover_join" || fn === "mp_self_heal") {
        const isJoin = fn === "mp_discover_join";
        const r = await espWs(isJoin ? "ble_discover_join" : "ble_self_heal");
        if (isJoin) {
          d.mesh_join_res = r;
          if (r && Array.isArray(r.candidates)) d.mesh_cands = r.candidates;
        } else {
          d.mesh_heal_res = r;
          if (eco.mesh_pool && Array.isArray(r?.history)) eco.mesh_pool.ble_self_heal_history = r.history;
        }
        if (r && (r.joined_count > 0 || r.healed_count > 0) && typeof panel._rf === "function") await panel._rf(panel._initSeq);
        panel._toast(locStr.mp_action_ok);
      } else if (fn === "mp_toggle_auto_join" || fn === "mp_toggle_auto_room" || fn === "mp_toggle_self_heal") {
        const [optKey, dKey, pKey] = {
          mp_toggle_auto_join: ["ble_auto_discover_join", "mp_auto_join", "auto_discover_join"],
          mp_toggle_auto_room: ["auto_assign_ble_mesh_room", "mp_auto_room", "auto_assign_room"],
          mp_toggle_self_heal: ["ble_mesh_reset_self_heal", "mp_self_heal", "ble_mesh_reset_self_heal"],
        }[fn];
        const val = !!(el && el.checked);
        const res = await panel._ws(WS.SETTINGS_SET, { options: { [optKey]: val } });
        if (res && res.options) s.settings = res.options;
        d[dKey] = val;
        if (eco.mesh_pool) eco.mesh_pool[pKey] = val;
        panel._toast(panel.t.saved);
      }
    });
  }

  if (fn.startsWith("rb_")) {
    return busyCall(panel, "mesh_pool", async () => {
      const applyRows = (r) => {
        if (r && Array.isArray(r.router_ble_proxies)) {
          d.router_ble_proxies = r.router_ble_proxies;
          if (eco.mesh_pool) eco.mesh_pool.router_ble_proxies = r.router_ble_proxies;
          s.routerBleProxies = r.router_ble_proxies;
          (s.status ||= {}).router_ble_proxies = r.router_ble_proxies;
        }
      };
      if (fn === "rb_probe" || fn === "rb_test") {
        const host = fn === "rb_test" ? String(ds.host || "") : String(d.rb_host || "").trim();
        if (!host) return;
        const port = parseInt(fn === "rb_test" ? (ds.port || 22) : (d.rb_port ?? 22), 10) || 22;
        const payload = {
          host,
          port,
          user: fn === "rb_test" ? String(ds.user || "root") : String(d.rb_user || "root").trim(),
        };
        if (fn === "rb_test" && ds.pid) payload.proxy_id = ds.pid;
        if (fn === "rb_probe" && d.rb_pass) payload.password = String(d.rb_pass);
        d.rb_probe_res = await espWs("probe_router_ble", payload);
      } else if (fn === "rb_save") {
        const host = String(d.rb_host || "").trim();
        if (!host) return;
        const port = parseInt(d.rb_port !== undefined ? d.rb_port : 22, 10) || 22;
        const payload = {
          host,
          port,
          user: String(d.rb_user || "root").trim() || "root",
          enabled: true,
          control_enabled: true,
        };
        if (d.rb_pass) payload.password = String(d.rb_pass);
        if (String(d.rb_name || "").trim()) payload.name = String(d.rb_name).trim();
        if (String(d.rb_room || "").trim()) payload.room = String(d.rb_room).trim();
        const r = await espWs("save_router_ble", payload);
        applyRows(r);
        d.rb_host = ""; d.rb_pass = ""; d.rb_name = ""; d.rb_room = ""; d.rb_probe_res = null;
        panel._toast(panel.t.saved);
      } else if (fn === "rb_remove") {
        const r = await espWs("remove_router_ble", { proxy_id: ds.pid || "", host: ds.host || "" });
        applyRows(r);
        panel._toast(panel.t.saved);
      } else if (fn === "rb_restore") {
        const r = await espWs("restore_router_ble", { proxy_id: ds.pid || "", host: ds.host || "" });
        applyRows(r);
        panel._toast(locStr.mp_action_ok);
      }
    });
  }

  // Matter / Google Home bridge actions
  if (fn.startsWith("mb_")) {
    const cfg = (eco.matter_bridge && eco.matter_bridge.config) || {};
    if (fn === "mb_apply_url") {
      d.mb_base_url = ds.url || "";
      if (ds.backend && ds.backend !== "auto") d.mb_backend = ds.backend;
      return panel._render();
    }
    if (fn === "mb_preset") {
      const nextPreset = (ds && ds.preset) || "google_safe";
      d.mb_preset = nextPreset;
      if (nextPreset === "google_safe") {
        d.mb_domains = ["light", "switch", "climate", "cover", "fan"];
      } else if (nextPreset === "non_homekit") {
        const ov = d.bridge_overview || eco.bridges_summary || {};
        const hkBridges = (ov.homekit && Array.isArray(ov.homekit.bridges)) ? ov.homekit.bridges : [];
        const hkEids = [...new Set(hkBridges.flatMap((b) => Array.isArray(b.entity_ids) ? b.entity_ids : []))];
        d.mb_exc_ents = hkEids.join(", ");
      } else if (nextPreset === "custom") {
        d.mb_adv = true;
      }
      return panel._render();
    }
    if (fn === "mb_area_chip") {
      const aid = String((ds && ds.area) || "").trim();
      if (!aid) return;
      const flt = mbCurrentFilter(cfg, d);
      const set = new Set(flt.areas);
      if (set.has(aid)) set.delete(aid);
      else set.add(aid);
      d.mb_areas = [...set].join(", ");
      return panel._render();
    }
    if (fn === "mb_dom") {
      const flt = mbCurrentFilter(cfg, d);
      const set = new Set(flt.domains);
      if (ds.dom) {
        if (set.has(ds.dom)) set.delete(ds.dom);
        else set.add(ds.dom);
      }
      d.mb_domains = [...set];
      return panel._render();
    }
    if (fn === "mb_copy_export") {
      const exp = d.mb_export;
      if (exp) {
        const txt = exp.format === "yaml" ? (exp.yaml || "") : JSON.stringify(exp.config || {}, null, 2);
        await copyText(txt, panel, locStr.mb_copied);
      }
      return;
    }
    return busyCall(panel, "matter_bridge", async () => {
      if (fn === "mb_quick_setup") {
        const flt = mbCurrentFilter(cfg, d);
        const uiPreset = d.mb_preset || "google_safe";
        const reqPreset = uiPreset === "custom" ? "all_safe" : (uiPreset === "non_homekit" ? "google_safe" : uiPreset);
        const r = await ecoWs("matter_bridge", "quick_setup", { preset: reqPreset, areas: flt.areas });
        d.mb_quick = r;
        if (r && r.detected) d.mb_detect = r.detected;
        if (r && r.summary) (s.eco = s.eco || {}).matter_bridge = r.summary;
        if (r && r.ok) {
          if (uiPreset === "non_homekit" && flt.exclude_entities.length) {
            await ecoWs("matter_bridge", "save", { config: { filter: { ...flt, domains: ["light", "switch", "climate", "cover", "fan"] } } });
          }
          try {
            const ov = await panel._ws((WS && WS.BRIDGE_OVERVIEW) || "unihome/bridge_overview");
            if (ov) d.bridge_overview = ov;
          } catch {}
          panel._toast(locStr.br_quick_ok);
        }
      } else if (fn === "mb_toggle") {
        const nextEn = el && typeof el.checked === "boolean" ? el.checked : !cfg.enabled;
        const r = await ecoWs("matter_bridge", "toggle", { enabled: nextEn });
        if (r) s.eco = r;
        panel._toast(panel.t.saved);
      } else if (fn === "mb_detect") {
        d.mb_detect = await ecoWs("matter_bridge", "detect");
      } else if (fn === "mb_save") {
        const patch = {
          backend: d.mb_backend !== undefined ? d.mb_backend : (cfg.backend || "auto"),
          base_url: String(d.mb_base_url !== undefined ? d.mb_base_url : (cfg.base_url || "http://127.0.0.1:8482")).trim(),
          bridge_name: String(d.mb_bridge_name !== undefined ? d.mb_bridge_name : (cfg.bridge_name || "UniHome Google Bridge")).trim(),
          bridge_port: parseInt(d.mb_bridge_port !== undefined ? d.mb_bridge_port : (cfg.bridge_port || 5540), 10) || 5540,
          country_code: String(d.mb_country_code !== undefined ? d.mb_country_code : (cfg.country_code || "CN")).trim().toUpperCase(),
          passcode: parseInt(d.mb_passcode !== undefined ? d.mb_passcode : (cfg.passcode || 20202021), 10) || 20202021,
          discriminator: parseInt(d.mb_discriminator !== undefined ? d.mb_discriminator : (cfg.discriminator ?? 3840), 10),
          project_id: String(d.mb_project_id !== undefined ? d.mb_project_id : (cfg.project_id || "")).trim(),
          filter: mbCurrentFilter(cfg, d),
        };
        if (d.mb_clear_token) patch.clear_auth_token = true;
        else if (d.mb_auth_token) patch.auth_token = d.mb_auth_token;
        const r = await ecoWs("matter_bridge", "save", { config: patch });
        if (r) s.eco = r;
        delete d.mb_auth_token;
        delete d.mb_clear_token;
        panel._toast(panel.t.saved);
      } else if (fn === "mb_probe") {
        const r = await ecoWs("matter_bridge", "probe");
        d.mb_probe = r;
        if (r && r.summary) (s.eco = s.eco || {}).matter_bridge = r.summary;
      } else if (fn === "mb_create" || fn === "mb_update" || fn === "mb_delete" || fn === "mb_control") {
        const act = fn === "mb_create" ? "create" : fn === "mb_update" ? "update" : fn === "mb_delete" ? "delete" : "control";
        const extra = {};
        if (ds.bid) extra.bridge_id = ds.bid;
        if (act === "control") extra.bridge_action = ds.bact || "restart";
        const r = await ecoWs("matter_bridge", act, extra);
        if (r && r.probe) d.mb_probe = { ...(d.mb_probe || {}), probe: r.probe };
        panel._toast(panel.t.saved);
      } else if (fn === "mb_preview") {
        d.mb_preview = await ecoWs("matter_bridge", "preview", { config: { filter: mbCurrentFilter(cfg, d) } });
      } else if (fn === "mb_google_sync") {
        d.mb_sync_res = await ecoWs("matter_bridge", "google_sync");
      } else if (fn === "mb_export") {
        d.mb_export = await ecoWs("matter_bridge", "export", { target: ds.target || "hamh" });
      }
    });
  }

  // Multi-brand LAN Direct Hub actions
  if (fn === "lan_scan" || fn === "lan_connect_ready" || fn === "lan_import_ha") {
    return busyCall(panel, "lan_brands", async () => {
      const act = fn.slice(4);
      const r = await ecoWs("lan_brands", act);
      if (r) {
        if (r.scan) {
          d.lan_scan = {
            ...r.scan,
            discovered: Array.isArray(r.scan.discovered)
              ? r.scan.discovered.filter((x) => x && !x.configured && LAN_BRAND_ORDER.includes(x.brand))
              : [],
          };
        }
        if (r.lan_brands) {
          eco.lan_brands = r.lan_brands;
          if (act !== "scan") delete d.lan_scan;
        }
        if (act !== "scan") panel._toast(panel.t.saved);
      }
    });
  }
  if (fn === "lan_new") {
    for (const k of ["lb_host", "lb_port", "lb_name", "lb_dev_id", "lb_mac", "lb_token", "lb_key", "lb_user", "lb_pass", "lb_ver", "lb_model", "lan_probe"]) delete d[k];
    d.lb_open = true;
    return panel._render();
  }
  const syncLanScan = (r, b, host) => {
    if (!d.lan_scan) return;
    if (r && Array.isArray(r.lan_brands?.discovered)) d.lan_scan = { ...d.lan_scan, discovered: r.lan_brands.discovered };
    else if (Array.isArray(d.lan_scan.discovered)) {
      const hit = d.lan_scan.discovered.find((x) => x.brand === b && x.host === host);
      if (hit) hit.configured = true;
    }
  };
  const fillLanDraft = (b, src, devKey) => {
    d.lb_brand = b;
    d.lb_host = src.host || "";
    d.lb_port = src.port || ((LAN_BRAND_META[b] && LAN_BRAND_META[b].port) || 7000);
    d.lb_name = src.name || "";
    d.lb_dev_id = src[devKey] || "";
    d.lb_mac = src.mac || "";
    d.lb_model = src.model || "";
    d.lb_ver = src.ver || src.version || "";
    d.lb_user = src.username || "";
    d.lb_token = d.lb_key = d.lb_pass = "";
    d.lb_open = true;
    return panel._render();
  };
  if (fn === "lan_hue_pair") {
    const host = String((ds && ds.host) || d.lb_host || "").trim();
    if (!host) return;
    return busyCall(panel, "lan_brands", async () => {
      const cfg = {
        host,
        port: parseInt((ds && ds.port) || d.lb_port || 443, 10),
        name: String((ds && ds.name) || d.lb_name || "").trim(),
        bridge_id: String((ds && ds.devid) || d.lb_dev_id || "").trim(),
      };
      const r = await ecoWs("lan_brands", "hue_pair", { brand: "hue", config: cfg });
      d.lan_probe = r ? { ...r, brand: "hue" } : null;
      if (r && r.lan_brands) {
        eco.lan_brands = r.lan_brands;
        syncLanScan(r, "hue", host);
        panel._toast(s.lan_hue_paired);
      }
    });
  }
  if (fn === "lan_pick_disc") return fillLanDraft(ds.brand || "gree", ds, "devid");
  if (fn === "lan_edit") {
    const b = ds.brand || "gree";
    const list = (eco.lan_brands && eco.lan_brands.brands && eco.lan_brands.brands[b] && eco.lan_brands.brands[b].devices) || [];
    const hit = list.find((x) => x.host === ds.host && (!ds.devid || x.device_id === ds.devid)) || list.find((x) => x.host === ds.host);
    return hit ? fillLanDraft(b, hit, "device_id") : undefined;
  }
  if (fn === "lan_add_ready") {
    const b = ds.brand || "gree";
    return busyCall(panel, "lan_brands", async () => {
      const cfg = {
        brand: b, host: ds.host || "", port: parseInt(ds.port || ((LAN_BRAND_META[b] && LAN_BRAND_META[b].port) || 7000), 10),
        name: ds.name || "", device_id: ds.devid || "", mac: ds.mac || "", model: ds.model || "", version: ds.ver || "",
      };
      const r = await ecoWs("lan_brands", "save", { brand: b, config: cfg });
      if (r && r.lan_brands) eco.lan_brands = r.lan_brands;
      syncLanScan(r, b, cfg.host);
      panel._toast(panel.t.saved);
    });
  }
  if (fn === "lan_delete") {
    return busyCall(panel, "lan_brands", async () => {
      const r = await ecoWs("lan_brands", "delete", { brand: ds.brand || "", config: { host: ds.host || "", device_id: ds.devid || "" } });
      if (r && r.lan_brands) eco.lan_brands = r.lan_brands;
      delete d.lan_scan;
      panel._toast(panel.t.saved);
    });
  }
  if (fn === "lan_probe" || fn === "lan_save") {
    const b = (ds && ds.brand) || d.lb_brand || "gree";
    const host = String((ds && ds.host) || d.lb_host || "").trim();
    if (!host) return;
    return busyCall(panel, "lan_brands", async () => {
      const cfg = {
        brand: b, host, port: parseInt((ds && ds.port) || d.lb_port || ((LAN_BRAND_META[b] && LAN_BRAND_META[b].port) || 7000), 10),
        name: String(d.lb_name || "").trim(), device_id: String((ds && ds.devid) || d.lb_dev_id || "").trim(),
        mac: String(d.lb_mac || "").trim(), model: String(d.lb_model || "").trim(), version: String(d.lb_ver || "").trim(),
      };
      if (!(ds && ds.host)) {
        if (d.lb_token) cfg.token = d.lb_token;
        if (d.lb_user) cfg.username = d.lb_user;
        if (d.lb_pass) cfg.password = d.lb_pass;
        if (b === "tuya" && d.lb_key) cfg.local_key = d.lb_key;
        else if (d.lb_key) cfg.key = d.lb_key;
      }
      const act = fn === "lan_probe" ? "probe" : "save";
      const r = await ecoWs("lan_brands", act, { brand: b, config: cfg });
      if (act === "probe") {
        d.lan_probe = r && !r.brand ? { ...r, brand: b } : r;
        if (ds && ds.host) d.lb_open = true;
      } else if (r && r.lan_brands) {
        eco.lan_brands = r.lan_brands;
        syncLanScan(r, b, host);
        delete d.lb_key; delete d.lb_token; delete d.lb_pass;
        panel._toast(panel.t.saved);
      }
    });
  }

  // Haier cloud account & discovery actions
  if (fn === "haier_pick_disc") {
    d.h_host = ds.host || "";
    d.h_port = ds.port || 56800;
    d.h_mac = ds.mac || "";
    d.h_edit_host = ds.host || "";
    return panel._render();
  }
  if (fn === "haier_login" || fn === "haier_sync" || fn === "haier_discover" || fn === "haier_logout") {
    return busyCall(panel, "haier_cloud", async () => {
      const act = fn.slice(6);
      const req = { action: act };
      if (act === "login") {
        req.username = (d.haier_user || "").trim();
        req.password = d.haier_pass || "";
        req.refresh_token = (d.haier_rtok || "").trim();
        req.access_token = (d.haier_atok || "").trim();
        req.app_source = d.haier_app_src || "app";
      }
      const r = await panel._ws(WS.HAIER_PROBE, req);
      if (r) {
        if (r.haier_account) eco.haier_account = r.haier_account;
        if (Array.isArray(r.haier_lan)) eco.haier_lan = r.haier_lan;
        if (Array.isArray(r.discovered)) d.haier_disc = r.discovered;
        if (act === "login" || act === "logout") {
          delete d.haier_pass;
          delete d.haier_rtok;
          delete d.haier_atok;
          if (act === "logout") {
            delete d.haier_disc;
            delete d.h_key;
            s.haierProbe = null;
          }
        }
        if (act !== "discover") panel._toast(panel.t.saved);
      }
    });
  }

  // Haier LAN multi-device CRUD & probe
  const haierList = Array.isArray(eco.haier_lan) ? eco.haier_lan : [];
  if (fn === "haier_new") {
    d.h_edit_host = "";
    d.h_host = "";
    d.h_port = 56800;
    d.h_mac = "";
    d.h_key = "";
    d.h_model = "LHPA200-1.0HU1";
    d.h_name = "";
    s.haierProbe = null;
    return panel._render();
  }
  if (fn === "haier_edit") {
    const hit = haierList.find((x) => x.host === ds.host);
    if (!hit) return;
    d.h_edit_host = hit.host;
    d.h_host = hit.host;
    d.h_port = hit.port || 56800;
    d.h_mac = hit.mac || "";
    d.h_model = hit.model || "LHPA200-1.0HU1";
    d.h_name = hit.name || "";
    d.h_key = "";
    return panel._render();
  }
  if (fn === "haier_delete") {
    const delHost = ds && ds.host;
    if (!delHost) return;
    return busyCall(panel, "haier_lan", async () => {
      const r = await panel._ws(WS.HAIER_SAVE, { delete_host: delHost });
      if (r && Array.isArray(r.haier_lan)) eco.haier_lan = r.haier_lan;
      if (d.h_host === delHost) {
        delete d.h_host; delete d.h_edit_host; delete d.h_mac; delete d.h_key; delete d.h_name;
      }
      panel._toast(panel.t.saved);
    });
  }

  const saved = (d.h_edit_host && haierList.find((x) => x.host === d.h_edit_host)) || haierList[0] || {};
  const host = (ds && ds.host) ? String(ds.host).trim() : (d.h_host !== undefined ? d.h_host : (saved.host || "")).trim();
  const payload = {
    host,
    port: (ds && ds.port ? parseInt(ds.port, 10) : parseInt(d.h_port !== undefined ? d.h_port : saved.port, 10)) || 56800,
    mac: (ds && ds.mac !== undefined ? ds.mac : (d.h_mac !== undefined ? d.h_mac : (saved.mac || ""))).trim(),
    key: ds && ds.host ? "" : (d.h_key !== undefined ? d.h_key : ""),
    model: (ds && ds.model ? ds.model : (d.h_model !== undefined ? d.h_model : (saved.model || "LHPA200-1.0HU1"))).trim(),
  };
  if (!host) return;
  return busyCall(panel, "haier_lan", async () => {
    if (fn === "haier_probe") {
      s.haierProbe = await panel._ws(WS.HAIER_PROBE, payload);
    } else if (fn === "haier_save") {
      const name = (d.h_name !== undefined ? d.h_name : (saved.name || "")).trim();
      const saveReq = { ...payload, enabled: true, keep_key: !payload.key && !!saved.has_key };
      if (name) saveReq.name = name;
      const r = await panel._ws(WS.HAIER_SAVE, saveReq);
      if (r && r.haier_lan && s.eco) s.eco.haier_lan = r.haier_lan;
      delete d.h_key;
      panel._toast(panel.t.saved);
    }
  });
}

export async function handleChange({ el, ds, panel }) {
  if (!ds || ds.mode !== "sel_opt" || !ds.eid || !panel._hass || typeof panel._hass.callService !== "function") return;
  await panel._hass.callService("select", "select_option", { entity_id: ds.eid, option: el.value });
  _updateEntityState(panel._s || {}, ds.eid, el.value);
  return panel._render();
}
