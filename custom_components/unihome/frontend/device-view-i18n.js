// Device view locale dictionaries, AQ evaluators, and state/mode formatters.
import { areClipUrlsFresh, bumpClipCacheVersion, COMMON_STATE_ZH, copyText, ensureStyle, esc as _esc, fieldHtml, fmtBytes, fmtClipBytes, fmtClipDuration, fmtClipEventType, fmtClipTime, fmtEventTime, fmtFloat, fmtIsoFinishTime, fmtLocalFullTime, fmtMs, fmtOptionLabel, fmtRelTime, fmtScaledValUnit, fmtStep, fmtUnit, fmtUptime, getClipCacheVersion, haFormatState, hasValState, isClipUrlFresh, isIsoTimestamp, isZhLang, lazyDraft, openCameraArchive, openMoreInfo, opt, pickLocale, rangeSlider, safeClipUrl, safeImgSrc, safeNum, setHaWebRtcMuted, sliderPct, startHaWebRtc, stopAllHaWebRtc, stopHaWebRtc, syncHaWebRtcVideo } from "./view-utils.js";

export const L = {
  zh: {
    tab_control: "设备控制",
    tab_settings: "功能设置",
    tab_sensors: "状态与日志",
    tab_link: "设备设置",
    close: "关闭",
    fav: "设为常用",
    online: "在线",
    offline: "离线",
    room_none: "未分配房间",
    power_on: "已开启",
    power_off: "已关闭",
    brightness: "亮度",
    color_temp: "色温",
    warm: "暖光",
    neutral: "自然",
    cool: "冷白",
    sc_day: "明亮日光",
    sc_warm: "温馨暖光",
    sc_read: "专注阅读",
    sc_night: "柔和夜灯",
    rgb_color: "彩光氛围",
    effect: "动态灯效",
    hvac_mode: "运行模式",
    target_temp: "目标温度",
    current_temp: "室内温度",
    water_temp: "当前水温",
    fan_mode: "风速档位",
    swing_mode: "扫风方向",
    hswing_mode: "左右扫风",
    preset_mode: "模式预设",
    position: "开合度",
    tilt: "叶片角度",
    open: "打开",
    stop: "暂停",
    close_cover: "关闭",
    fan_speed: "风速",
    oscillate: "自动摇头",
    direction: "风向",
    dir_forward: "正转",
    dir_reverse: "反转",
    humidity: "目标湿度",
    op_mode: "工作模式",
    dehumidifier: "除湿机",
    all_on: "全开",
    all_off: "全关",
    resn_slot: "预约",
    cam_stream: "原生详情",
    cam_webrtc_play: "实况直通 (WebRTC)",
    cam_webrtc_stop: "停止推流",
    cam_webrtc_connecting: "正在唤醒并建立 P2P/WebRTC 直通…",
    cam_webrtc_idle: "待机零占用（点击播放才唤醒建连）",
    cam_mute: "静音",
    cam_unmute: "开启声音",
    lock_cam_title: "门前关联猫眼/摄像头",
    lock_cam_bind: "关联门口摄像头",
    lock_cam_none: "不关联（或按同房间自动匹配）",
    cam_refresh: "刷新抓拍",
    cam_snap: "抓拍",
    cam_sleep: "休眠",
    cam_motion: "移动侦测",
    cam_ir: "红外夜视补光",
    cam_ptz: "云台控制",
    alarm_disarm: "撤防",
    alarm_home: "在家布防",
    alarm_away: "离家布防",
    alarm_night: "夜间布防",
    alarm_code: "安全码",
    alarm_disarmed: "已撤防",
    alarm_armed: "已布防",
    alarm_triggered: "告警触发",
    read_only: "只读",
    door_contact: "门磁",
    recent_unlock: "最近开锁",
    mp_prev: "上一曲",
    mp_next: "下一曲",
    mp_mute: "静音",
    mp_power: "电源",
    start: "开始清扫",
    pause: "暂停",
    locate: "寻找扫地机",
    dock: "返回回充",
    lock: "立即上锁",
    unlock: "远程解锁",
    locked: "门锁已安全上锁",
    unlocked: "门锁已开启",
    volume: "音量",
    play_pause: "播放/暂停",
    press: "执行",
    apply: "应用",
    speaker_title: "小爱语音与指令工坊",
    speaker_text: "输入播报内容或米家指令（如：打开客厅灯、播报天气）",
    speaker_play: "语音播报",
    speaker_exec: "静默指令",
    speaker_wake: "唤醒对话",
    speaker_silent: "静默回复",
    speaker_send: "发送指令",
    speaker_ok: "已发送到小爱音箱",
    speaker_copy_yaml: "复制 HA 仪表盘 YAML",
    speaker_yaml_copied: "已复制小爱播报 YAML（零后台开销原生方案）",
    other_ctl: "更多控制项",
    sched_title: "定时与预约",
    no_controls: "该设备为传感/联动设备，请查看「状态与日志」或「功能设置」。",
    paddles_hint: "轻触开关按键即可切换通断",
    cfg_title: "功能设置",
    cfg_hint: "设备业务功能、场景模式、延时预约与显示微调。",
    cfg_empty: "该设备暂无可调节的功能设置项。",
    dev_cfg_title: "硬件与设备设置",
    dev_cfg_hint: "通电默认状态、指示灯、童锁、按键模式、提示音、校准复位与系统维护。",
    miot_direct: "本地直连",
    enable_ent: "启用实体",
    enabled_ok: "已在家庭中枢中启用该实体",
    ha_more: "历史与实体详情",
    ha_hub: "家庭中枢",
    hidden_disabled: "已折叠未启用的扩展项",
    hidden_feat_disabled: "未启用的功能设置项",
    hidden_dev_disabled: "未启用的设备设置项",
    hidden_noise_disabled: "底层厂商调试项（非必要）",
    hidden_sens_disabled: "未启用的状态与诊断项",
    hidden_ctl_disabled: "未启用的控制项",
    disp_title: "显示与传感器微调",
    disp_bool: "开/关",
    disp_text: "文本描述",
    disp_both: "双实体",
    disp_dead_zone: "死区阈值",
    disp_reverse: "反转方向",
    disp_temp_sensor: "当前室温来源",
    disp_temp_self: "跟随设备自身（默认）",
    disp_temp_hint: "可绑定任意 HA 温度传感器作为空调当前室温；外部传感器不可用时自动回退。",
    tools_title: "规格与型号定制",
    spec_refresh: "刷新设备规格",
    customizes_btn: "型号定制规则",
    raw_title: "开发者：MIoT 原始属性与动作调试",
    raw_read: "读取",
    raw_write: "写入",
    raw_action: "调用动作",
    raw_siid: "服务 SIID",
    raw_piid: "属性 PIID / 动作 AIID",
    raw_val: "值或 JSON 参数（如 true、50 或 [1,\"hi\"]）",
    sens_empty: "暂无传感器或状态日志。",
    diag_title: "设备诊断数据",
    general_title: "通用设置（名称与位置）",
    dev_name: "设备名称",
    dev_room: "所在房间（位置管理）",
    dev_home: "所属家庭",
    home_auto: "自动（按房间匹配）",
    home_ambig_hint: "该房间存在于多个家庭，请选择所属家庭以移出「未归属」",
    save_general: "保存名称与房间",
    gen_saved: "已保存设备名称与房间位置",
    children_title: "下挂子设备",
    parent_gw: "所属上级网关",
    route_title: "本地/云端链路拓扑",
    path_select: "路由策略（自动选路 / 手动固定）",
    path_auto: "智能自动（本地低延迟优先）",
    path_cur: "当前主用",
    fallbacks: "降级备用",
    circuit_open: "熔断保护",
    info_title: "设备信息",
    did: "设备编号 (DID)",
    model: "设备型号",
    home: "所属家庭",
    urn: "规格标识 (URN)",
    fw: "固件版本",
    protocol: "接入协议",
    ip: "局域网地址",
    mac: "物理地址",
    bindkey: "蓝牙密钥",
    key_set: "已就绪",
    key_missing: "缺失（点击配置）",
    latency: "响应延迟",
    copy: "复制",
    copy_summary: "复制诊断摘要",
    ext_temp_badge: "外置室温",
    copied: "已复制",
    saved: "已生效",
    sent: "指令已下发",
    spec: "MIoT 规格",
    ms: "毫秒",
    lg_member_set: "设置",
    lg_member_set_tip: "打开该成员设备的完整设置",
    lg_member_missing: "未找到该成员对应的可访问设备，可能已移除或无权限",
    lg_member_unavail_tag: "设备不存在或无权限",
    lg_return_group: "返回原灯组",
    lg_return_editor: "返回灯组管理",
    lg_return_missing: "原灯组已不存在或无权限访问",
    lg_selected_other: "已选成员（当前筛选外或未在候选列表）",
    cur_state_title: "当前开关与运行状态",
    log_title: "状态变更日志",
    log_empty_24h: "近 24 小时暂无状态变更记录",
    log_empty_7d: "近 7 天暂无状态变更记录",
    log_refresh: "刷新日志",
    log_more: "展开更多",
    log_less: "收起",
    changed_at: "变更于",
  },
  en: {
    tab_control: "Control",
    tab_settings: "Feature Settings",
    tab_sensors: "Status & Logs",
    tab_link: "Device Settings",
    close: "Close",
    fav: "Favorite",
    online: "Online",
    offline: "Offline",
    room_none: "Unassigned",
    power_on: "On",
    power_off: "Off",
    brightness: "Brightness",
    color_temp: "Color Temp",
    warm: "Warm",
    neutral: "Neutral",
    cool: "Cool",
    sc_day: "Daylight",
    sc_warm: "Cozy",
    sc_read: "Reading",
    sc_night: "Night",
    rgb_color: "Color Mood",
    effect: "Effect",
    hvac_mode: "Mode",
    target_temp: "Target",
    current_temp: "Indoor",
    water_temp: "Water Temp",
    fan_mode: "Fan",
    swing_mode: "Swing",
    hswing_mode: "Horiz. Swing",
    preset_mode: "Preset",
    position: "Open Position",
    tilt: "Tilt",
    open: "Open",
    stop: "Pause",
    close_cover: "Close",
    fan_speed: "Fan Speed",
    oscillate: "Oscillate",
    direction: "Direction",
    dir_forward: "Forward",
    dir_reverse: "Reverse",
    humidity: "Target Humidity",
    op_mode: "Mode",
    dehumidifier: "Dehumidifier",
    all_on: "All On",
    all_off: "All Off",
    resn_slot: "Schedule",
    cam_stream: "Native Player",
    cam_webrtc_play: "Live WebRTC",
    cam_webrtc_stop: "Stop Stream",
    cam_webrtc_connecting: "Waking device & connecting WebRTC…",
    cam_webrtc_idle: "Zero idle overhead (connects on play)",
    cam_mute: "Mute",
    cam_unmute: "Unmute",
    lock_cam_title: "Paired Doorway Camera",
    lock_cam_bind: "Paired Camera",
    lock_cam_none: "None (auto-match room)",
    cam_refresh: "Refresh Snapshot",
    cam_snap: "Snapshot",
    cam_sleep: "Sleep",
    cam_motion: "Motion",
    cam_ir: "IR Night Light",
    cam_ptz: "PTZ",
    alarm_disarm: "Disarm",
    alarm_home: "Arm Home",
    alarm_away: "Arm Away",
    alarm_night: "Arm Night",
    alarm_code: "Code",
    alarm_disarmed: "Disarmed",
    alarm_armed: "Armed",
    alarm_triggered: "Triggered",
    read_only: "Read-only",
    door_contact: "Door",
    recent_unlock: "Last Unlock",
    mp_prev: "Previous",
    mp_next: "Next",
    mp_mute: "Mute",
    mp_power: "Power",
    start: "Clean",
    pause: "Pause",
    locate: "Locate",
    dock: "Dock",
    lock: "Lock",
    unlock: "Unlock",
    locked: "Locked securely",
    unlocked: "Unlocked",
    volume: "Volume",
    play_pause: "Play / Pause",
    press: "Trigger",
    apply: "Apply",
    speaker_title: "XiaoAI Voice & Command",
    speaker_text: "Speak text or run command (e.g. turn on living room light)",
    speaker_play: "Speak (TTS)",
    speaker_exec: "Silent Cmd",
    speaker_wake: "Wake Up",
    speaker_silent: "Silent reply",
    speaker_send: "Send",
    speaker_ok: "Sent to XiaoAI speaker",
    speaker_copy_yaml: "Copy HA Dashboard YAML",
    speaker_yaml_copied: "Copied XiaoAI TTS YAML (native zero-polling setup)",
    other_ctl: "Additional Controls",
    sched_title: "Schedules",
    no_controls: "Sensor or automation device. View Status & Logs or Settings.",
    paddles_hint: "Tap a switch paddle to toggle",
    cfg_title: "Function Settings",
    cfg_hint: "Feature modes, schedules, automation tuning, and display options.",
    cfg_empty: "No configurable function settings on this device.",
    dev_cfg_title: "Hardware & Device Settings",
    dev_cfg_hint: "Power-on state, LED indicator, child lock, switch mode, buzzer, calibration, and maintenance.",
    miot_direct: "MIoT Direct",
    enable_ent: "Enable in HA",
    enabled_ok: "Entity enabled in Home Assistant",
    ha_more: "HA History & Entity Details",
    ha_hub: "Home Assistant",
    hidden_disabled: "Disabled extended entities",
    hidden_feat_disabled: "Disabled feature settings",
    hidden_dev_disabled: "Disabled device settings",
    hidden_noise_disabled: "Low-level vendor debug items",
    hidden_sens_disabled: "Disabled status & diagnostics",
    hidden_ctl_disabled: "Disabled controls",
    disp_title: "Display & Sensor Tuning",
    disp_bool: "On/Off",
    disp_text: "Text label",
    disp_both: "Both",
    disp_dead_zone: "Dead zone",
    disp_reverse: "Reverse direction",
    disp_temp_sensor: "Room temperature sensor",
    disp_temp_self: "Device built-in (default)",
    disp_temp_hint: "Bind any HA temperature sensor for current temperature; falls back automatically if unavailable.",
    tools_title: "Spec & Model Customizes",
    spec_refresh: "Refresh MIoT Spec",
    customizes_btn: "Model Customizes",
    raw_title: "Developer: MIoT Raw Property / Action Debug",
    raw_read: "Get",
    raw_write: "Set",
    raw_action: "Call Action",
    raw_siid: "SIID",
    raw_piid: "PIID / AIID",
    raw_val: "Value or JSON params (e.g. true, 50, [1,\"hi\"])",
    sens_empty: "No sensors or status logs.",
    diag_title: "Diagnostics",
    general_title: "General (Name & Room)",
    dev_name: "Device Name",
    dev_room: "Room / Area",
    dev_home: "Home",
    home_auto: "Auto (match room)",
    home_ambig_hint: "Room exists in multiple homes; select a home to move out of Unassigned",
    save_general: "Save Name & Room",
    gen_saved: "Saved device name & room",
    children_title: "Child Devices",
    parent_gw: "Parent Gateway",
    route_title: "Routing Topology",
    path_select: "Path Policy (Auto / Pin)",
    path_auto: "Auto (lowest latency local path)",
    path_cur: "Active",
    fallbacks: "Fallbacks",
    circuit_open: "Circuit Open",
    info_title: "Device Info",
    did: "Device ID (DID)",
    model: "Model",
    home: "Home",
    urn: "MIoT URN",
    fw: "Firmware",
    protocol: "Protocol",
    ip: "LAN IP",
    mac: "MAC Address",
    bindkey: "BLE Bindkey",
    key_set: "Ready",
    key_missing: "Missing (configure)",
    latency: "Latency",
    copy: "Copy",
    copy_summary: "Copy summary",
    ext_temp_badge: "External sensor",
    copied: "Copied",
    saved: "Applied",
    sent: "Command sent",
    spec: "Spec",
    ms: "ms",
    lg_member_set: "Settings",
    lg_member_set_tip: "Open full device settings for this member",
    lg_member_missing: "Member device not found or not accessible",
    lg_member_unavail_tag: "Not found / No access",
    lg_return_group: "Back to Light Group",
    lg_return_editor: "Back to Group Manager",
    lg_return_missing: "Original light group no longer exists or is inaccessible",
    lg_selected_other: "Selected members (outside current filter or candidate list)",
    cur_state_title: "Current Switch & Operating State",
    log_title: "Activity Log",
    log_empty_24h: "No state changes in the last 24h",
    log_empty_7d: "No state changes in the last 7 days",
    log_refresh: "Refresh logs",
    log_more: "Show more",
    log_less: "Show less",
    changed_at: "Changed",
  },
};

export const HVAC_ZH={off:"关闭",cool:"制冷",heat:"制热",dry:"除湿",fan_only:"送风",fan:"送风",auto:"自动",heat_cool:"冷暖"};
export const FAN_ZH={auto:"自动",breeze:"微风",low:"低风","medium low":"中低",medium_low:"中低","medium-low":"中低",medium:"中风",mid:"中风",middle:"中风","medium high":"中高",medium_high:"中高","medium-high":"中高",high:"高风",basic:"标准","full speed":"强力",full_speed:"强力",quiet:"静音",silent:"静音",mute:"静音",turbo:"强力",strong:"强力",boost:"强力",full:"强力",sleep:"睡眠",natural:"自然风",gentle:"柔风",soft:"柔风",diffuse:"柔风"};
export const PRESET_ZH={none:"常规",normal:"常规",standard:"标准",smart:"智能","clothes drying":"干衣",clothes_drying:"干衣",continuous:"连续",eco:"节能",away:"离家",boost:"强力",turbo:"强力",comfort:"舒适",home:"在家",sleep:"睡眠",activity:"活动",quiet:"静音",silent:"静音",auto:"自动",baby:"母婴",health:"健康","wind free":"无风感","anti direct":"防直吹",heater:"电辅热"};
export const SWING_ZH={on:"开启",off:"关闭",vertical:"上下扫风",horizontal:"左右扫风",both:"立体扫风",auto:"自动扫风",all:"全向扫风",none:"定风"};
export const CONN_ZH={conn_mesh:"蓝牙 Mesh 网关",conn_ble:"蓝牙直连 (BLE)",conn_zigbee:"Zigbee 网关",conn_wifi:"Wi-Fi 局域网",conn_zhonghong:"中弘中央空调网关",mesh:"蓝牙 Mesh",ble:"蓝牙 (BLE)",zigbee:"Zigbee",wifi:"Wi-Fi",lan:"局域网直连",cloud:"米家云端",zhonghong:"中弘中央空调网关",haier:"海尔本地直连",home_connect:"Home Connect 云端",homeconnect:"博西局域网",aqara:"绿米局域网",esphome:"ESPHome 本地直连",matter:"Matter",thread:"Thread",light_group:"本地联动灯组",ha_entity:"HA 现有实体"};
export const ENT_ZH={switch:"开关","switch status":"电源开关",light:"照明开关","indicator light":"指示灯","physical controls locked":"童锁","child lock":"童锁","power-on state":"上电默认状态","default power-on state":"上电默认状态",firmware:"固件版本",battery:"电量","battery level":"电池电量",temperature:"温度","indoor temperature":"室内温度","target temperature":"目标温度","relative humidity":"相对湿度",humidity:"湿度",illumination:"光照度",illuminance:"光照度","motion detection":"人体移动","occupancy status":"存在状态","no motion duration":"无人持续时间",fault:"设备故障","device fault":"设备故障","air conditioner fault":"空调故障","air conditioner":"空调","working time":"运行时长","filter life level":"滤芯剩余寿命","fan level":"风速档位",mode:"运行模式","delay off":"延时关闭","flex switch":"凌动模式","wireless switch":"转无线开关","normal switch":"普通开关","inching switch":"点动开关","turn off indicator light":"关闭指示灯","night light":"夜灯开关","night light switch":"夜灯开关","color temperature":"色温",brightness:"亮度",volume:"音量",mute:"静音",smoke:"烟雾告警",gas:"燃气告警","water leak":"漏水检测",moisture:"浸水状态",door:"门磁状态",lock:"门锁状态",conductivity:"土壤电导率",formaldehyde:"甲醛浓度","idle time":"无人时长",power:"电源",remote:"遥控器",motion:"人体移动",led:"指示灯",sleep:"睡眠状态",supply:"供电","has someone duration":"有人持续时长","no one duration":"无人持续时长","customized property":"自定义属性","door open":"门状态","pause program":"暂停程序","resume program":"继续程序","start program":"启动程序","stop program":"停止程序","remaining time":"剩余时间","program progress":"程序进度","silence on demand":"按需静音",pair:"配对"};
export const STATE_ZH={...COMMON_STATE_ZH,"no faults":"无故障","no fault":"无故障",detected:"检测到",clear:"未检测到",occupied:"有人",unoccupied:"无人",breeze:"微风",low:"低","medium low":"中低",medium_low:"中低",medium:"中","medium high":"中高",medium_high:"中高",high:"高",quiet:"静音",silent:"静音",strong:"强力",turbo:"强力",boost:"强力",eco:"节能",comfort:"舒适",standard:"标准",sleep:"睡眠",natural:"自然风",warm:"暖光",cool:"冷光",daylight:"日光",default:"默认",remember:"断电记忆","power off":"默认关闭","power on":"默认开启","always on":"常亮","always off":"常灭","normal switch":"普通开关","wireless switch":"无线开关","flex switch":"凌动开关","inching switch":"点动开关",leak:"漏水告警",overheat:"过热告警",enabled:"已启用",disabled:"已禁用",false:"关闭",true:"开启","not charging":"未充电","authorized always":"始终允许","authorized when in use":"使用时允许",...HVAC_ZH};
export const EVENT_TYPE_ZH={click:"单击",single:"单击",single_click:"单击",press:"按压",short_press:"短按",double:"双击",double_click:"双击",double_press:"双击",hold:"长按",long_press:"长按",long_click:"长按",long_click_press:"长按",ring:"响铃",doorbell:"门铃",motion:"移动触发",detected:"检测到",cleared:"已恢复",opened:"已打开",closed:"已关闭",rotate:"旋转",shake:"摇一摇",flip:"翻转",locked:"已上锁",unlocked:"已解锁",alarm:"告警"};
export const RAW_ENT_DOMAIN_ZH={light:"照明开关",switch:"电源开关",water_heater:"热水器",humidifier:"除湿/加湿",climate:"空调",camera:"摄像头",vacuum:"扫地机",media_player:"播放器",fan:"风扇",cover:"窗帘",lock:"门锁",remote:"遥控器"};
export const YEELIGHT_SCENE_ZH={"bright-adjust":"亮度调节","bright-scene":"亮度情景","color-scene":"色彩情景","ct-adjust":"色温调节","ct-scene":"色温情景","delay-off":"延时关灯","delay-scene":"延时情景","smart-switch":"灵动开关",toggle:"开关切换"};
export function connLabel(proto, isZh) {
  if (!proto) return "–";
  return isZh ? (CONN_ZH[String(proto).toLowerCase()] || CONN_ZH[proto] || String(proto)) : String(proto);
}
export function fmtEventType(et, isZh) {
  const s = String(et ?? "").trim();
  if (!s) return "";
  if (!isZh) return s.replace(/[_-]+/g, " ");
  const k = s.toLowerCase().replace(/[-\s]+/g, "_");
  return EVENT_TYPE_ZH[k] || EVENT_TYPE_ZH[s.toLowerCase()] || fmtState(s, isZh);
}
export function stripDevPrefix(raw, devName) {
  const dn = String(devName || "").trim();
  if (!dn || !raw) return raw;
  const dnLow = dn.toLowerCase();
  if (raw.toLowerCase().startsWith(dnLow)) {
    const rest = raw.slice(dn.length).replace(/^[\s\-·_:：]+/, "").trim();
    if (rest) return rest;
  }
  const m = raw.match(/^([^\s\-·_:：]{2,12})[\s\-·_:：]+(.+)$/);
  if (m && dnLow.endsWith(m[1].toLowerCase())) return m[2].trim();
  return raw;
}
export function cleanEntName(e, isZh, devName) {
  let raw = String((e && (e.name || e.key)) || "").trim();
  if (!raw) return raw;
  const rawDomM = raw.match(/^(light|switch|water_heater|humidifier|climate|camera|vacuum|media_player|fan|cover|lock|remote)\.[a-z0-9_]+$/);
  if (rawDomM && isZh) return RAW_ENT_DOMAIN_ZH[rawDomM[1]] || raw;
  if (devName) raw = stripDevPrefix(raw, devName);
  if (!isZh) return raw;
  raw = raw.replace(/^[A-Z]\d+[a-z]?\.\s*/, "").replace(/^洗碗机\s+(?=[A-Za-z])/u, "")
    .replace(/^dishwasher\s+/i, "洗碗机").replace(/^washer\s+/i, "洗衣机").replace(/^dryer\s+/i, "烘干机").replace(/^oven\s+/i, "烤箱")
    .replace(/节目完成时间/g, "程序完成时间").replace(/节目进度/g, "程序进度").replace(/^相对开始$/g, "预约延时启动");
  const mBit = raw.match(/^(.{2,24}?)\s*[（(](?:bitmask|位掩码|极客版|geek\b|0\s*[:：]|default\b|默认|bit\s*\d+|byte\s*\[?\d+|字节\s*\[?\d+)[^）)]*[）)]/i);
  if (mBit) raw = mBit[1].trim();
  const stripped = raw.replace(/\s*[-:：]\s*(?:字节\s*\[?\d+|byte\s*\[?\d+|bit\s*\d+).*$/i, "")
    .replace(/\s+(?:字节\s*\[\d+\]|byte\s*\[\d+\]|bit\s*\d+\s*[-:：]|\d+\s*[:：]\S+\s+\d+\s*[:：]).*$/i, "")
    .replace(/(?:：按照bit.*|：同上.*|：0：无人.*|，累计\d+小时.*|，水泵暂停\d+分钟.*|，0表示关闭.*|-0恢复默认.*|\s+0-1分钟\s+1-3分钟.*|\s*1:电量低于.*|：?\s*0:普通状态.*)$/i, "").trim();
  if (stripped) raw = stripped;
  const svcClean = raw.replace(/^(?:BLE专用开关传感器|BLE专用自定义服务|自定义灯光内容|自定义水泵内容|自定义喂食器内容|自定义勿扰模式内容|自定义鱼缸内容|自定义服务|自定义功能|自定义设置|推送&自动化|默认状态|功能\s*\d*|自定义|标准|扩展功能|设置(?=.{3,}))[\s·_:：-]*/u, "").trim();
  if (svcClean && svcClean.length >= 2) raw = svcClean;
  raw = raw.replace(/遥控cmd\b/gi, "遥控指令").replace(/食谱id\b/gi, "食谱 ID")
    .replace(/PPC复合滤芯\s+\d+滤芯剩余寿命/g, "PPC复合滤芯剩余寿命").replace(/RO反渗透滤芯\s+\d+滤芯剩余寿命/g, "RO反渗透滤芯剩余寿命");
  const low = raw.toLowerCase();
  if (e?.platform === "binary_sensor" && low === "light") return "光照状态";
  if (ENT_ZH[low]) return ENT_ZH[low];
  if (/^yeelight-scene\s+/i.test(raw)) {
    const tail = raw.slice(15).trim();
    return YEELIGHT_SCENE_ZH[tail.toLowerCase()] || tail;
  }
  return /^ceiling fan\b/i.test(raw) ? raw.replace(/^ceiling fan\b/i, "吸顶风扇") : raw;
}
export function fmtState(val, isZh, extraLabels = null, panel = null, eid = "") {
  let s = String(val ?? "");
  const n = Number(s);
  if (!isNaN(n) && s !== "" && s.includes(".") && Math.abs(n) >= 0.01 && Math.abs(n - Math.round(n * 1000) / 1000) < 2e-5) {
    s = String(Math.round(n * 1000) / 1000);
  }
  if (!isZh || !s) return fmtIsoFinishTime(s, false) || fmtOptionLabel(s, false) || s;
  const isoFinish = fmtIsoFinishTime(s, true);
  if (isoFinish) return isoFinish;
  const low = s.trim().toLowerCase();
  if (STATE_ZH[low]) return STATE_ZH[low];
  const optLbl = fmtOptionLabel(s, true, extraLabels);
  if (optLbl && optLbl !== s.trim() && /[\u4e00-\u9fff]/.test(optLbl)) return optLbl;
  const haLbl = panel && eid && !(s.trim() !== "" && !isNaN(Number(s))) ? haFormatState(panel, eid, s) : "";
  return haLbl || (optLbl && optLbl !== s.trim() ? optLbl : s);
}
export const _normModeKey = (s) => s.trim().toLowerCase().replace(/[_-]+/g, " ").replace(/\s+/g, " ");
export const fmtHvacMode = (val, isZh) => {
  const s = String(val ?? "");
  return isZh && s ? (HVAC_ZH[s.trim().toLowerCase()] || fmtState(s, isZh)) : s;
};
export function fmtFanMode(val, isZh, panel = null, eid = "") {
  const s = String(val ?? "");
  if (!isZh || !s) return s;
  const low = s.trim().toLowerCase(), norm = _normModeKey(s);
  const m = FAN_ZH[low] || FAN_ZH[norm] || norm.match(/^level\s*(\d+)$/i);
  return typeof m === "string" ? m : m ? `${m[1]} 档` : fmtState(s, isZh, null, panel, eid);
}
export function fmtPresetMode(val, isZh, panel = null, eid = "") {
  const s = String(val ?? "");
  if (!isZh || !s) return s;
  const norm = _normModeKey(s);
  return PRESET_ZH[norm] || FAN_ZH[norm] || fmtState(s, isZh, null, panel, eid);
}
export function fmtSwingMode(val, isZh, panel = null, eid = "") {
  const s = String(val ?? "");
  return isZh && s ? (SWING_ZH[_normModeKey(s)] || fmtState(s, isZh, null, panel, eid)) : s;
}
export function fmtWhStatus(val, isZh) {
  const s = String(val ?? "").trim();
  if (!s) return "";
  const k = s.toLowerCase().replace(/[_-]+/g, " ");
  if (/^(heat|heating|加热)$/.test(k)) return isZh ? "加热中" : "Heating";
  if (/^(keep|keep warm|insulation|warm|保温)$/.test(k)) return isZh ? "保温中" : "Keep Warm";
  if (/^(closed|off|关闭|关机)$/.test(k)) return isZh ? "已关闭" : "Off";
  if (/^(reservation|appointment|预约)$/.test(k)) return isZh ? "预约中" : "Scheduled";
  if (k === "preheating") return isZh ? "预热中" : "Preheating";
  if (k === "sterilizing") return isZh ? "抑菌中" : "Sterilizing";
  return fmtState(s, isZh);
}
export function fmtWhMode(val, isZh) {
  const s = String(val ?? "").trim();
  if (!s) return "";
  const k = s.toLowerCase().replace(/[_-]+/g, " ");
  const zhMap = {
    off: "关闭", on: "开启", normal: "普通", eco: "节能", smart: "智能",
    heat: "速热", fast_heat: "速热", "fast heat": "速热", performance: "强力", high_demand: "强力",
    "high demand": "强力", vacation: "度假", electric: "电加热",
    heat_pump: "热泵（普通）", "heat pump": "热泵（普通）",
    dual_heat: "双源速热", "dual heat": "双源速热",
    dual_heater: "双源速热", "dual heater": "双源速热",
    gas: "燃气",
  };
  const enMap = {
    normal: "Normal",
    heat_pump: "Heat Pump", "heat pump": "Heat Pump",
    dual_heat: "Dual Heat", "dual heat": "Dual Heat",
    dual_heater: "Dual Heat", "dual heater": "Dual Heat",
  };
  if (isZh) return zhMap[k] || zhMap[s.toLowerCase()] || fmtState(s, isZh);
  if (enMap[k] || enMap[s.toLowerCase()]) return enMap[k] || enMap[s.toLowerCase()];
  if (/^[a-z0-9_ -]+$/.test(s)) return k.replace(/\b[a-z]/g, (c) => c.toUpperCase());
  return fmtState(s, isZh);
}
export function isFaultEnt(e) {
  if (!e) return false;
  const txt = `${e.key || ""} ${e.name || ""} ${e.device_class || ""}`.toLowerCase();
  return /\bfault\b|故障|error_code|fault_code/.test(txt);
}
export const isHealthyFaultVal = (rawVal) => {
  const raw = String(rawVal ?? "").trim();
  const num = Number(raw);
  return raw === "0" || (!isNaN(num) && num === 0) || /^(no\s*faults?|none|normal|ok|clear|无故障|正常)$/i.test(raw);
};
export function isDiagNoiseEnt(se, val) {
  if (!se) return false;
  if (se.entity_category === "diagnostic" || se.entity_category === "config") return true;
  if (/work[_-]?time|working[_-]?time|on[_-]?count|switch[_-]?count|turn[_-]?on[_-]?count|power[_-]?on[_-]?times|boot[_-]?count|cycle[_-]?count|remote[_-]?list|mac[_-]?list|bound[_-]?remote|已工作时间|工作时长|工作时间|运行时长|开灯次数|开关次数|开机次数|遥控器列表|蓝牙遥控器/i.test(`${se.name || ""} ${se.key || ""}`)) return true;
  return typeof val === "string" && /^[0-9a-f]{2}(?::[0-9a-f]{2}){5}(?:\s*[,;]\s*[0-9a-f]{2}(?::[0-9a-f]{2}){5})*$/i.test(val.trim());
}
export const COUNTDOWN_RE = /delay[_-]?(?:remain|left|off)?[_-]?time|countdown|remain(?:ing)?[_-]?time|延时剩余|剩余延时|倒计时|延时关/i;
export function isIdleCountdownEnt(se, val) {
  if (!se || !COUNTDOWN_RE.test(`${se.name || ""} ${se.key || ""}`)) return false;
  const n = Number(val);
  return val != null && val !== "" && !isNaN(n) && n <= 0;
}
export function renderFaultPill(rawVal, isZh, esc = _esc) {
  const raw = String(rawVal ?? "").trim();
  if (!raw || raw === "unknown" || raw === "unavailable") return "";
  const num = Number(raw);
  if (isHealthyFaultVal(raw)) {
    if (isZh) return `<span class="pill ok" title="无故障"><span class="dot" aria-hidden="true"></span>正常</span>`;
    const enTxt = raw === "0" || num === 0 ? "Normal" : raw;
    return `<span class="pill ok"><span class="dot" aria-hidden="true"></span>${esc(enTxt)}</span>`;
  }
  if (!isNaN(num) && num > 0) {
    return `<span class="pill warn"><span class="dot" aria-hidden="true"></span>${isZh ? `故障 (${esc(raw)})` : `Fault (${esc(raw)})`}</span>`;
  }
  return `<span class="pill warn"><span class="dot" aria-hidden="true"></span>${esc(fmtState(raw, isZh))}</span>`;
}
export const LIGHT_SCENES = [
  ["day", "sc_day", 100, 5700, "brightness-6"],
  ["warm", "sc_warm", 75, 3000, "lightbulb"],
  ["read", "sc_read", 90, 4500, "text-box-outline"],
  ["night", "sc_night", 10, 2700, "lightbulb-outline"],
];
export const RGB_SWATCHES = [
  [255, 200, 128],
  [255, 138, 76],
  [255, 102, 148],
  [168, 118, 255],
  [72, 168, 255],
  [56, 217, 169],
  [255, 255, 255],
];

export const ACTIVE_ST = new Set(["on", "open", "opening", "cleaning", "heat", "cool", "auto", "dry", "fan_only", "unlocked", "playing"]);

export const loc = (lang) => pickLocale(L, lang);
const _COLLATORS = {};
export const _coll = (isZh) => (_COLLATORS[isZh ? 1 : 0] ||= new Intl.Collator(isZh ? "zh-CN" : "en"));

export const _AQ_KIND_RE = [
  ["co2", /\bco2\b|carbon_dioxide|二氧化碳/i],
  ["pm25", /pm2[._]?5|pm25/i],
  ["pm1", /pm1(?:[._]?0)?(?!\d)/i],
  ["pm10", /pm10/i],
  ["tvoc", /\btvoc\b|volatile_organic/i],
  ["temp", /temperature|\btemp\b|温度/i],
  ["hum", /humidity|\bhum\b|湿度/i],
];
export const _aqKind = (e) => {
  if (!e || (e.platform !== "sensor" && e.platform !== "binary_sensor")) return "";
  if (e.entity_category === "diagnostic" || e.entity_category === "config") return "";
  const dc = String(e.device_class || "").trim().toLowerCase();
  if (dc === "temperature") return "temp";
  if (dc === "humidity") return "hum";
  if (dc === "battery" || dc === "battery_charging" || dc === "signal_strength") return "";
  // Do not include entity_id here: it contains the device name, which can mention
  // "temperature" on a battery row (e.g. temperature_and_humidity_monitor_*).
  const txt = `${dc} ${e.key || ""} ${e.name || ""}`;
  if (/threshold|offset|interval|adaptive|model|型号|阈值|补偿|间隔|eco2/i.test(txt)) return "";
  for (const [k, rx] of _AQ_KIND_RE) if (rx.test(txt)) return k;
  return "";
};

export function isAirQualityMonitor(dev, sensEnts) {
  if (dev && dev.category === "air_monitor") return true;
  if (dev && /bry88ab151k|air[_.\s-]?(?:monitor|sensor)|空气检测/i.test(`${dev.model || ""} ${dev.name || ""}`)) return true;
  const seen = new Set();
  for (const e of sensEnts || []) {
    const k = _aqKind(e);
    if (k && ["co2", "pm25", "pm1", "pm10", "tvoc"].includes(k)) seen.add(k);
  }
  return seen.size >= 2;
}

export const _AQ_T_COLORS = ["#10b981", "#0ea5e9", "#f59e0b", "#ef4444"];
export const _AQ_SPECS = {
  co2: { ic: "smoke-detector", zh: "CO₂", en: "CO₂", unit: "ppm", cuts: [800, 1000, 1500, 2200], advZh: "建议开窗通风", advEn: "Ventilate room" },
  pm25: { ic: "air-humidifier", zh: "PM2.5", en: "PM2.5", unit: "µg/m³", cuts: [15, 35, 75, 115], advZh: "建议开启空气净化", advEn: "Run air purifier" },
  pm1: { ic: "air-humidifier", zh: "PM1.0", en: "PM1.0", unit: "µg/m³", cuts: [10, 25, 50, 80], advZh: "注意细颗粒物", advEn: "Fine particulates" },
  pm10: { ic: "fan", zh: "PM10", en: "PM10", unit: "µg/m³", cuts: [45, 75, 150, 220], advZh: "注意吸入颗粒物", advEn: "Coarse dust high" },
  tvoc: { ic: "flash", zh: "TVOC", en: "TVOC", unit: "ppb", cuts: [150, 300, 600, 1000], advZh: "建议通风换气", advEn: "Increase airflow" },
};

export function _isTempF(u) {
  const low = String(u || "").toLowerCase().trim();
  return low.includes("°f") || low.includes("℉") || low === "f";
}

export function _toCelsius(val, u) {
  if (val == null || val === "" || isNaN(Number(val))) return null;
  const n = Number(val);
  return _isTempF(u) ? ((n - 32) * 5) / 9 : n;
}

export function _aqEvalMetric(kind, rawNum, unitStr, customThr, isZh) {
  const lbls = isZh ? ["优", "良", "偏高", "超标"] : ["Good", "Fair", "High", "Poor"];
  if (kind === "temp") {
    const t = _toCelsius(rawNum, unitStr);
    let tier = 0, stLbl = isZh ? "舒适" : "Comfy";
    if (t == null) { tier = 0; stLbl = isZh ? "暂无数据" : "No Data"; }
    else if (t < 12 || t > 32) { tier = 3; stLbl = isZh ? (t < 12 ? "过冷" : "过热") : (t < 12 ? "Cold" : "Hot"); }
    else if (t < 18) { tier = 1; stLbl = isZh ? "偏凉" : "Cool"; }
    else if (t > 26) { tier = 2; stLbl = isZh ? "偏热" : "Warm"; }
    const pos = t == null ? 50 : Math.max(0, Math.min(100, ((t - 8) / 30) * 100));
    return { tier, lbl: stLbl, color: tier === 0 ? "#10b981" : (tier === 1 ? "#38bdf8" : _AQ_T_COLORS[tier]), pos, env: true, isPollutant: false };
  }
  if (kind === "hum") {
    const h = rawNum;
    let tier = 0, stLbl = isZh ? "舒适" : "Comfy";
    if (h < 25 || h > 75) { tier = 2; stLbl = isZh ? (h < 25 ? "过干" : "过潮") : (h < 25 ? "Dry" : "Humid"); }
    else if (h < 40) { tier = 1; stLbl = isZh ? "偏干" : "Dry"; }
    else if (h > 60) { tier = 1; stLbl = isZh ? "偏潮" : "Damp"; }
    return { tier, lbl: stLbl, color: tier === 0 ? "#10b981" : (tier === 1 ? "#38bdf8" : "#f59e0b"), pos: Math.max(0, Math.min(100, h)), env: true, isPollutant: false };
  }
  const sp = _AQ_SPECS[kind];
  let normVal = rawNum;
  const uLow = String(unitStr || "").toLowerCase().replace(/\s+/g, "");
  if (kind === "tvoc") {
    if (uLow.includes("mg/m")) normVal = rawNum * 434.8;
    else if (uLow.includes("g/m") && !uLow.includes("mg")) normVal = rawNum / 2.3;
  }
  const [c0, c1, c2, cMax] = sp.cuts;
  let tier = normVal <= c0 ? 0 : (normVal <= c1 ? 1 : (normVal <= c2 ? 2 : 3));
  if (customThr != null && !isNaN(customThr) && customThr > 0 && rawNum > customThr && tier < 2) tier = 2;
  const pos = tier === 0 ? (normVal / Math.max(1, c0)) * 28
    : tier === 1 ? 28 + ((normVal - c0) / Math.max(1, c1 - c0)) * 27
    : tier === 2 ? 55 + ((normVal - c1) / Math.max(1, c2 - c1)) * 25
    : 80 + Math.min(20, ((normVal - c2) / Math.max(1, cMax - c2)) * 20);
  return { tier, lbl: lbls[tier], color: _AQ_T_COLORS[tier], pos: Math.max(0, Math.min(100, pos)), env: false, isPollutant: true };
}
