# UniHome 20h 生产级优化 · OPTIMIZATION_LOG（主控唯一进度源）

开始：2026-12-29 20:40 CST · 目标结束：2026-12-30 16:40 CST
仓库：UniHome（elvin-li/unihome），基线 1.3.1。
本文件是主控工作日志的脱敏副本（已去掉本机路径和局域网 IP）。审计原文 audit/*.md 不入库。

## Phase 0 基线

| 项 | 值 |
|---|---|
| 审计基线 | 2731d6c6（origin/main 3b518275 + swarm10h 7 个已审查提交） |
| 主优化分支 | `opt/prod-hardening-20h`，待 swarm10h W4（86d185e2）完成后从 swarm10h/unihome 头创建 |
| 语言 | Python 3.14（HA 集成 + 独立 daemon），Rust 原生内核 rust/unihome_core（PyO3 abi3，预编译 .so，smarthome-core 090dabe3） |
| 测试 | `python -m pytest -q -p no:cacheprovider tests`：5583 passed / 13 skipped / 0 failed，约 10 分钟 |
| 静态检查 | `ruff check .`（E4,E7,E9,F,W,B,UP）：All checks passed |
| 编译缓存 | 无 sccache/ccache；Python 改动无需编译；Rust 内核不在本轮改动范围（只审计） |
| 规模 | platforms 46.5k、transports 36.2k、cc/core 17.9k、cc/ecosystems 17.1k、rust 16.1k、core 15.0k、ble 12.9k 行等 |
| 资源 | 可用内存 12.8 GB，10 核，exec cap 32/32，posture AMPLE |

## 上游同步
- issue #142：xg3 65f7249 → 9d98b3a（30 个提交：新设备、converter、gate/shell 修复）；miot、xiaomi_home 无变化。→ Phase 1 单元 U29 出移植方案，Phase 2 实施。

## Phase 1 审计单元（只读，规则 BRIEF-audit.md，输出 audit/<单元>.md）

| 单元 | 范围 | 子代理 | 状态 |
|---|---|---|---|
| (见 dispatch 记录) | | | |

## Backlog
- T2 另见：central_mips 被取消的 start 仍会在 TMPDIR 写一份明文私钥（finally 删除），macOS 无 /dev/shm；io_hub 换 loop 后旧 wakeup socketpair 延迟释放。
- F11 另见：midea transport.py:286 写路径 send_frame 未传 expect，写期间到达的推送可能让该次响应不更新 last_state。
- F04 另见：卡住的 _write_props 会同时挡住该设备轮询和后续写，基类无总超时兜底。
- UH-01 根因在 central_mips/transport.py:1640-1652（dedup 提前 return 未 _mark_confirmed_online），需单开任务（F08 另见）。
- 新增（F06 另见）：keys_sync.py async_run_scene sibling LegacyApi 重试仍可能重复执行；central_mips tr_run 吞超时后又走云端；api.py _call_with_refresh 对 5xx 刷新重发并误报 AuthError。
- 新增（F01 另见）：tuya transport dps 应用两次（U13 P3）。
（Phase 1 汇总后填）

## 质量门禁
- gate8 @ 54e60c9c（36 个修复+T1+T2）：全量 5890 passed / 14 skipped / 0 failed（606 s）。
- gate7 @ 038b4c79（33 个修复+T1）：全量 5864 passed / 14 skipped / 3 failed（678 s）。3 个都是已知偶发：test_cancel central_mips[start]/[strict-start]（多出 1-2 个非 socket fd）和 test_browser_probe。单独重跑 5 次 3 次全过；改动前 b82c91b1 上也出现过（F02 全量）。派 T2 查根因。
- gate6 @ 048ed84d（27 个修复+T1）：全量 5843 passed / 14 skipped / 0 failed（593 s）。
- gate5 @ 758e9a04（含 xg3 同步 + 新 .so）：全量 5815 passed / 14 skipped / 0 failed（576 s）。
- gate4 @ ee5699fb（18 个修复+T1）：全量 5762 passed / 13 skipped / 0 failed（594 s）。
- gate3 @ 44528543（14 个修复）：全量 5677 passed / 13 skipped / 0 failed（713 s）。
- gate2 @ 7684af03（9 个修复）：全量 5663 passed / 13 skipped / 0 failed；运行中途 cherry-pick 了 F11，gate2 视为覆盖 7684af03，F11 由下一次 gate3 完整覆盖。
- gate1 @ bb0b3ca3（5 个修复）：全量 5611 passed / 13 skipped / 0 failed（592 s）；ruff 干净。

## 已完成（commit）

| 任务 | 合入 commit | 内容 | 验证 |
|---|---|---|---|
| F02 | 76aa9cc6 | panasonic LAN 冰箱 (2,1) 不再映射为 power（读写两方向） | tests/platforms 307 passed；全量 5589p（2 偶发 test_cancel） |
| F01 | b98c338f | tuya 心跳失败后重连而不是退出 supervisor（P0） | 新测试 3 个 + 相关 38 passed；全量 5586p/0f |
| F03 | cd3bfc25 | video：IPv6-only mDNS 记录保留作在线证据（不改已存 host）；端口复检失败后每摄像头 ≥300s 冷却+抖动重扫 mDNS 自愈换 IP | 新测试 7 个；tests/video 130p；全量 5590p/0f |
| F06 | be97263e | cloud run_scene：只在业务码明确拒绝时才换变体，timeout/连接错误/5xx 不重发 | 新测试 4 组；相关 31p；全量 5607p/0f |
| F07 | bb0b3ca3 | esphome_mesh：已知网络 SEQ 文件丢失时轮换控制端单播并从 SEQ=1 起步 | 新测试；tests/ble 等 290p；全量 0f |
| F05 | 2c56d965 | xiaomihub refresh_http：hub 报的回环/未指定 broker 地址等同 hub 自身，不再每 5 分钟误判路由变化断线 | 新测试；tests/link+xhub 179p；全量 5612p（4 轮中 1 轮 1 个偶发） |
| F08 | d7c6a13d | hub：写超时导致的离线可被之后的真实上行（属性推送/事件/成功写回执）恢复，transport 自己投的离线不被覆盖 | 新测试；tests/core 251p；全量 5617p/0f |
| F09 | d279a630 | esphome bridge：子设备实体的 switch/number/button/select/climate/cover/fan/lock/text/water_heater 命令带 device_id | 新测试；相关 1894p；全量 5644p/0f |
| F04 | 7684af03 | _lan_common：同设备写/轮询/ping 共用 poll_lock 串行，轮询回包不再在写入编码期间覆盖全量快照（大金/美的/博联 AUX 回滚根因） | 新测试 2 个；tests/platforms+相关 363p；全量 5585p/0f；改了 1 个依赖写重叠的旧测试（断言保留） |
| F11 | ecc2f3b1 | midea LAN：发送前无阻塞丢弃已到达的主动上报帧，读响应时跳过解码不通过的通知帧 | 新测试；tests/platforms 314p；全量 5626p/0f |
| F13 | c03d9284 | panasonic 中国云：命令缓存带 monotonic 时间戳，20s 确认窗口内覆盖滞后轮询值，不再清缓存/回跳/把刚开的机关掉 | 新测试 4 个；tests/platforms 314p；全量 5665p/0f |
| F10 | 33667df6 | central_mips：SSH 通道起来但 MQTT/会话失败时同次回落 LAN mTLS；SSH 升级失败用共享退避（60→600s+抖动），不再每 60s 打断 mTLS | 新测试 2 个；相关 130p；全量 5624p/0f |
| F16 | 656b87a8 | midea 写路径也传 expect，写期间到达的推送不再顶替响应 | 新测试；tests/platforms 全过；全量 5670p（2 偶发无关） |
| F17 | 44528543 | tuya dp_query/set_dps 回复只应用一次（client read loop 已应用），避免旧数据覆盖新推送 | 新测试；全量 0f |
| X2 | 90d3d4d1 | xg3 G4：semantics 加 GiotTimePatternConv/AqaraDNDTimeConv 编解码（生产路径由 X3 接通） | 新测试；gwroot+ble 492p；全量 5711p/0f |
| F12 | da83917f | central_mips：demote 后相同值推送也恢复在线（UH-01，demote 期间关 native dedup），恢复时同步 specV2Access（UH-02） | 新测试；相关 1174p；全量 5677p/0f |
| F15 | 625c0353 | 云场景：本地/云端不确定失败不再回落重发；_call_with_refresh 只对 401/403/426 刷新重发，5xx 不再误报 AuthError | 新测试 27 个；相关 124p；全量 5697p（1 偶发 test_cancel） |
| T1 | 792ee27e | 主控：F10 新测试首个间隔与第二个重叠导致 ~45% 偶发失败，改为从第二个间隔起检查增长 | 单跑 0/25、组合 0/5 失败 |
| X3 | ee5699fb | xg3 目录路径的 Giot 夜灯/Aqara 勿扰时段 text 实体显示 HH:MM-HH:MM，写入正则校验后编码下发（用户已批准改状态格式） | 新测试 14 个；相关 520p；全量 5725p/0f |
| X1-G1 | 218f8029 | xg3 vendor 同步到 9d98b3a（逐字节一致），生成器支持 walrus/BinOp，+13 型号 | R8 ACCEPT；需重建 native .so（已拷入 main） |
| X1-G2 | d31ed4b4 | UniHome 自补 XG3 条目优先并合并上游 conv，删 17768 的 2wpro2 别名，Python 与 build.rs 同步 | R8 ACCEPT；1110 查找键 Python/.rodata 0 差异 |
| X1-G3 | 758e9a04 | 按型号限定迁移上游改名的实体 unique_id（37 行，保留 entity_id 和历史） | R8 ACCEPT；X1 全量 5724p/0f；合入后 gwroot+xa+r47 331p |
| P201 | 7a0a4ef5 | esphome_mesh：SEQ 文件损坏时改名 .corrupt-* 留证，走文件缺失的安全恢复路径（轮换单播、SEQ=1） | 全量 5772p/0f |
| P202 | e93170af | WiZ：幂等 UDP 请求在同一 deadline 内按 0.5s/1.0s 重发 | 全量 5767p/0f |
| P203 | b8c092f6 | 海尔云 WS：鉴权失败后长退避重试不再永久退出；空闲超时断开半开连接 | 全量 5766p/0f |
| P204 | 87f05d92 | 国网 history.json：非 FileNotFound 读错不缓存空结果、不覆盖；JSON 损坏先改名 .corrupt-* | 全量 5765p/0f |
| P205 | f8f8c66f | Aqara LAN：主机名异步解析后按 IP 过滤/发送；设备列表后台带退避重试，start 不再失败；长时间无上报的子设备置离线 | 全量 5819p/0f |
| P206 | 048ed84d | 网关 MQTT 桥：parent_scan 分批限速；手动恢复只恢复断线前在线的设备 | 全量 0f |
| P207 | c3eedc9d | 云 MQTT：同一 token 被拒只强刷一次，新 token 再被拒进长退避；共享家庭列表部分失败时不把缺失设备判离线 | 全量 5819p/0f |
| P208 | 9b59e2ea | HomeConnect：WS 断开后 3s·2^k±40% 快速重连并唤醒轮询；连接失败退避加抖动，上限 720s 不变 | 新测试 3 个；tests/platforms 327p；全量 5818p/0f |
| P210 | 043b6015 | 博联：UDP 超时/OSError 不再永久关闭 ac_info（室温），只有连续 3 次协议错误才关 | 全量 5851p/0f |
| P211 | 879bc6d0 | TP-Link Tapo：KLAP 回 200 但带会话/认证错误码（9999/-40401/-1012/-1501）时清会话，下次重新握手，不自动重发 | 全量 5852p/0f |
| P209 | e884c2bc | 大金：每适配器一把最内层请求锁，轮询/写/注册的 HTTP 请求严格串行；refresh 不再 gather 并发 | 全量 5850p/0f |
| P212 | 038b4c79 | 国网：last_reset 与能源统计时间戳用 HA 时区，UTC 不再误判 +08；路由 WAN：miwifi 元信息失败 1h 后再试，离线 SSDP 重发现按 2^n 退避（≤30min，±10%） | 新测试；全量 5852p/0f |
| P213 | fcf51b16 | 中弘：收到首帧才报在线；只有收到过帧的会话才重置退避；多台写入的回读去抖合并为一次 query_all | 新测试；全量 5874p/0f |
| P214 | 820424e6 | HomLux BLE：只有近期收到过广播才置在线/发布；全部节点失败返回错误码；不确定结果时 toggle 不换节点重发 | 新测试；全量 5875p/0f |
| P215 | e30f0062 | 松下：ECHONET 写入全部被丢弃时返回错误码而不是假成功；云会话持续不可用时云端设备置离线 | 新测试；全量 5874p/0f |
| T2 | 54e60c9c | test_cancel：被取消的 start 留下的 _build_tls 线程（写/读临时 PEM）和慢 loopback connect 被误判为泄漏/超时；sweep 等待线程任务与在途 connect 完成。根因在测试测量时机，产品无泄漏 | 单跑 15/15、负载下 15/15；全量 5868p/0f |
| H1 | 491c3436 | _lan_common：_poll_one 改为先拿平台 Semaphore 再拿 dev.poll_lock（修 F04 引入的写延迟回归，复现 5.20s→0.05s）；轮询失败退避加 ±20% 抖动 | 新测试；全量 0f |
| M1 | f8739be7 | 海尔云 WS：ws_connect heartbeat=30 由 PONG 证明活着，空闲超时只作兜底；短时间重连跳过 digital model 重拉（修 P203 引入） | 新测试；全量 0f |
| M2 | 2b4d513c | Aqara：getaddrinfo 2s 超时，失败交给后台；未解析时按 sid 过滤而不是全丢；慢 tick 重新解析主机名（修 P205 引入） | 新测试；全量 0f |
| L1 | 9975edd4 | central_mips：设备恢复合并为一次 _sync_native_prop_diff；只有 SSH 相关失败才推 SSH 退避（修 F12/F10 引入） | 新测试；全量 0f |

## 待修测试
- tests/tests4/test_esphome_bridge_entity_lifecycle.py：与 tests/core 一起跑时 6 个失败（HomeAssistant.__new__ 缺 config_dir），单独跑 7 passed，全量顺序下通过；合入前 2c56d965 同样。测试间状态污染。
- tests/stab1/test_cancel.py（central_mips[start]/[strict-start] fd 泄漏报告、gateway_root[stop] 超时）高负载偶发，R6 与 F02 都见到。

## Phase3 红队/E2E 发现（处理中）
- E2E 高（F04 引入）：_poll_one 先持 dev.poll_lock 再等平台 Semaphore，写入被其他离线设备轮询拖住（5.20s vs 基线 0.05s）→ H1 修
- E2E 中（P203 引入）：海尔 WS 空闲超时只看入站帧，网关不回 HeartBeat 时每 ~180s 重连+全量拉取 → M1 修
- E2E 中（P205 引入）：Aqara getaddrinfo 无超时可拖住 setup；未解析时丢所有帧 → M2 修
- E2E 低（F12/F10 引入）：central_mips 恢复 O(n²) 同步；会话失败也推 SSH 退避 → L1 修
- E2E 低（既有）：Router.start gather 无单 transport 预算；HomLux 冷启动先显示不可用（有意）

- RT1 阻塞（F10 引入）：无 mTLS 证书只走 SSH 时，SSH 失败一次后 _ssh_retry_at 门挡住 SSH，转 mTLS 又因无证书进入永久 waiting_certs → B1 修
- RT1 中（F04 引入）：写确认窗口在等锁前开始计时，等锁过久写成功后 UI 跳回 → M3 修（基于 H1）
- RT1 中（P207）：新 token 也被拒后直接 20-30min 重连 → M4c 修
- RT2 中（P210）：不回包型号每次轮询多等一个超时 → M4a 修
- RT2 中（P214）：连接阶段失败 toggle 不换节点；冷启动首条广播前一直不可用 → M4b 修
- RT2 中（X3）：Giot mesh 型号的 text 实体在生产路径不出现（ble/catalog.entities_for 无调用者），Aqara acn040 路径有效 → 记录，不改

## Blocked

## Pending Approval
- ~~网关 MQTT 桥 auto_recover_mqtt 自动注入 telnet~~：用户 12-30 01:13 决定保持原样，不改。
- X3：有云端 spec 时（主路径）这两个属性是 number 实体 number_3_16 / number_6_3（默认禁用，显示原始 uint32）。要显示 HH:MM-HH:MM 需另加 text 实体或把 number 迁移成 text（改 unique_id）。
- F09 另见：给 unihome/platforms/esphome/manager.py 的 send_switch/number/button/select/text/lock 加 device_id 参数（API 增加），之后 bridge 可去掉 _send_fixed 兜底。
- xg3 上游同步（#142，方案 audit/U29-xg3-sync.md）：实际 110 个非 merge 提交，移植 25 条 devices.py 数据（+13 型号）。阻塞决策：(a) 7 个 UniHome 自补型号与上游重复，建议 UniHome 版优先并合并上游新增 conv；(b) 上游在 22 个已有型号上改了 32 个实体 key，不迁移会让 HA 实体变孤儿，建议按型号限定的 unique_id 迁移（保留 entity_id 和历史）。G1+G2+G3 必须同批合入。

## [NEEDS_HIL_VERIFY]
- P213：中弘网关拔网线/只 accept 不应答时 HA 不显示在线、重连间隔逐次增长；场景一次关多台空调只触发一次全量回读。
- P214：HomLux 蓝牙设备断电后几十秒内变离线；所有 ESPHome 代理都失败时 HA 报错；fan_nature/fan_reverse 不会被翻转两次。
- P208：洗碗机断电/断 AP，debug 日志 2-5s 内有 connect，之后约 6s、12s… 不超过 120s；恢复后首个推送几秒内到达；离线时连接失败间隔不均匀且 ≤720s。
- X1：升级后 HA 日志出现 moved N entity id(s)，抽查受影响设备 entity_id 和历史仍在；MBS-17 两组 eid 温湿度正常；T501 finish 事件；Dooya 30198 run_state 开/关/停正确；w2b/w3 新实体有值；14746 若有 MIoT 电量传感器则 BLE battery 被去重为不可用（不迁移也一样）。
- X3：acn040 无云 spec 时 text.*_led_dnd_time 显示 HH:MM-HH:MM；设 23:59-10:44 抓 zigbee/send 应为 value 738868023 且指示灯按时段熄灭；与米家 App 对照字节顺序。
- F12：Central 下 Wi-Fi 插座短暂断网被 demote，恢复后推一次相同值应一个推送内恢复在线且无重复 state_changed；native .so 加载时同样。
- F15：本地中枢超时报 outcome unknown 且只执行一次；中枢无该场景时回落云端；OAuth 403 回落 sibling 只执行一次；云端 5xx 不标重新认证。
- F16：真机 0xAC/0xCC 连续写，确认写回执是解码器接受的状态帧（否则每次写等满 2.5s 超时失败）；写期间按遥控器，HA 最终停在写入值。
- F17：涂鸦插座开关一次只有一次状态变化；app 命令后马上按实体按钮，最终跟随最后一次物理操作；v3.4/3.5 空 dps 回执仍由后续 STATUS/回读确认。
- F10：ssh_tunnel 模式停掉 hub 远端 MIPS 端口，日志出现 falling back to LAN mTLS 且实体在线；bridge 启动持续失败时升级尝试间隔约 60→120→240→480→600s；SSH 恢复后能重新升级。
- F13：真机记录命令到云端回显的秒数（>20s 需调大窗口）；开机后 30s 内调温不被关机；窗口内实体遥控器相反操作最多晚 20s 显示。
- F11：轮询期间按遥控器几次，日志无 Expected 0xC0、设备不掉线；CC(VRF) 面板主动上报帧应被 decode_cc_state 拒绝（抓原始帧核对）；写后回读无一个周期延迟。
- F04：大金/美的/博联 AUX 在轮询进行中连续改模式和温度，最终状态为写入值，下一次全量写不回滚；debug 日志里轮询与写不交叠；掉线时写延迟（最多一次客户端超时 3~4s）可接受。
- F08：只走 CLOUD_MQTT 的设备断上行让写超时 2 次→unavailable；恢复后设备推一次属性应立即 available。
- F09：带同名子设备实体的 ESPHome 节点上逐类操作，只目标子设备动作，ESPHome 日志 device_id 匹配；主设备行为不变。
- F05：真机 hub 的 /api/ha-bridge 报 host=127.0.0.1 时观察 ≥2 个 refresh 周期（300s），xhub MQTT 不断、设备不闪离线；改 broker 端口后下一次 refresh 应重连。
- F06：Scene 1.0 场景点一次，日志依次 /scene/run(str)→(int)→/scene/start 且只执行一次；断网点一次只发 1 次 POST。
- F07：积累高 SEQ 后删 SEQ 状态文件再启动，日志出现 rotated controller unicast，单播立即有 ACK；正常重启地址不变。
- F03：(1) G2H Pro 断 IPv4 只剩 IPv6 广播时面板应显示在线，已存 host 不变；(2) 路由器给摄像头换 IP，15-75s 内触发一次重扫并自动更新 host，5 分钟内不重复扫；(3) 确认广播的是全局 IPv6 还是只有 fe80。
- F01：真机阻断涂鸦设备流量 >read_timeout（或拔网口 20s），HA 应在一个心跳周期内离线；恢复后自动重连（diagnostics sessions 增加）。
- F02：真机设冷藏 5°C，ECHONET Get 0xE2 确认；抓包确认无 0x80 SetC。若设备用 0xE0/0xE1 需改 echonet.py。

### 更正（2026-12-30）
第一次合并 H1/M1/M2/L1 时用了错误的提交号，cherry-pick 实际失败，上表曾写入不存在的哈希。已按真实提交重新合并：H1 b80d23a9→491c3436，M1 234f43d1→f8739be7，M2 708b7a6e→2b4d513c，L1 9ba74565→9975edd4。合并后 tests/platforms + tests/central 473 passed，ruff 通过。
| B1 | c53ea634 | central_mips：无证书且只有 SSH 可用时，按 SSH 退避重试，不再永久停在 waiting_certs（修 RT1 blocker，F10 引入）；与 L1 的 _ssh_hub_session_fail 冲突已合并保留两者 | 新测试 3 个；tests/central 95p；ruff ok；lane 全量 5893p/0f [NEEDS_HIL_VERIFY] |
| M3 | 6938907a | _lan_common：写入排在慢轮询后面时，乐观值的确认窗口从拿到 poll_lock 才开始计时（排队期间 deadline=inf，不被旧轮询值冲掉）（修 H1 后 RT 发现）。lane 进程随网关重启中断，主控审读后补提交 | 新测试；tests/platforms 376p；ruff ok |
| M4 | 18655bdb, b29710e0, 01f717ac | broadlink：不回 cmd=2 的机型停止 ac_info 轮询；midea：HomLux 连接阶段错误走故障转移 + 启动宽限；云 MQTT：鉴权拒绝退避逐级增长、换新 token 清零（修 RT2 mediums）。lane 进程随网关重启中断，提交已完成 | 新测试；gate9 验证 |

### gate9 @ 01f717ac：5921 passed / 14 skipped / 0 failed（652 s）

### RT3 复审（audit/RT3.md）：无阻塞、无高；2 中已修，4 低记录
| R3 | 41a55090 | 海尔：去掉"30 分钟内重连跳过 digital model"，每次 WS 重连都重新拉取（断线期间推送已丢）；只保留 PING/PONG。美的 HomLux：去掉 300 s 启动宽限，从未收到广播的设备保持可用（状态未知、不发默认值），只有收到过广播又静默超过 HOMLUX_OFFLINE_AFTER_S 才判离线 | 新/改测试；旧代码下新海尔测试失败；tests/platforms 通过；ruff ok [NEEDS_HIL_VERIFY: HomLux 空闲广播间隔] |

RT3 低（未改，列入后续）：H1 轮询持 sem 等 poll_lock 会拉长轮询周期；L1 隧道正常但 hub RPC 一直失败时不回落 mTLS；B1 无证书 SSH 用户 last_error 文案误导、恢复按 SSH 退避（60–600 s）；broadlink 首次成功前 3 次丢包会永久关 ac_info。

### gate10 @ 41a55090：5919 passed / 14 skipped / 0 failed（622 s；+1 新海尔测试，−3 删掉的美的宽限期测试）
| R4 | 87c8f4fd, da0927a4 | broadlink：因超时关掉的 ac_info 每 3600 s 再探测一次；central_mips：同一 SSH 通道连续 2 次 hub RPC 失败且有证书时回落 mTLS（修 RT3 L1 低）；无证书等 SSH 重试时 last_error 写 "SSH fast-link retry in N s"（修 RT3 B1 低） | 新测试 5 个；tests/central+platforms 492p；ruff ok [NEEDS_HIL_VERIFY ×3] |
RT3 剩余低：H1 轮询持 sem 等 poll_lock（不死锁，只拉长轮询周期），接受不改。
