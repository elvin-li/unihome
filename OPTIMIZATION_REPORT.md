# UniHome 20h 生产级优化 · OPTIMIZATION_REPORT

分支 `opt/prod-hardening-20h`，基于 main `b82c91b1`（1.3.1 + swarm10h）。时间 2026-12-29 20:40 → 2026-12-30 CST。
逐条记录见 `OPTIMIZATION_LOG.md`。本分支不发版、不改版本号。

## 1. 前后指标

| 项 | 改前 (b82c91b1) | 改后 |
|---|---|---|
| 全量测试 | 5583 passed / 13 skipped / 0 failed | 5924 passed / 14 skipped / 0 failed（gate11） |
| 全量耗时 | 约 600 s | 648 s |
| ruff (E4,E7,E9,F,W,B,UP) | 干净 | 干净 |
| 提交 | — | 50 个（含 3 个 xg3 同步提交） |
| 产品代码 | — | 40 个文件，+1746 / −266 |
| 测试代码 | — | 50 个文件，+5291 / −20 |
| 第三方 xg3 | 65f7249 | 9d98b3a（+13 型号，逐字节同步） |
| 已知偶发测试 | test_cancel 在高负载下偶发 | 已修（T2，根因在测试测量时机） |

没有做内存和空口流量的真机测量。相关改动（退避、抖动、去重、合并回读）的效果写在下面，需要 HIL 确认。

## 2. 审计

29 个只读审计单元，按十三维度（A1 空口、A2 稳定性、A3 内存、A4 绕弯逻辑、A5 效率、B6 存储、B7 状态一致性、B8 时钟、B9 启停、B10 局域网、B11 可观测、B12 安全隐私、B13 构建）检查。

| 等级 | 条数 | 处理 |
|---|---|---|
| P0 | 1 | 已修（F01） |
| P1 | 16 | 已修 |
| P2 | 72 | 修了高价值的 15 条（P201–P215），其余留在 backlog |
| P3 | 102 | 未处理 |

## 3. 改动（按维度）

| 维度 | 任务 | 要点 |
|---|---|---|
| A1 空口 | F10, P202, P208, P212, P213, R4 | SSH 升级共享退避 60→600 s+抖动；WiZ 幂等重发；HomeConnect 快速重连带抖动；路由 SSDP 2^n 退避；中弘回读合并；博联 ac_info 每小时再探测 |
| A2 稳定性 | F01, F03, F07, P201, P203, P205, P206, P209, B1, M2, R4 | 涂鸦心跳失败重连（P0）；摄像头换 IP 自愈；SEQ 丢失/损坏安全恢复；海尔 WS 鉴权失败不永久退出；Aqara DNS 2 s 超时；大金请求串行；无证书 SSH 用户不再永久卡 waiting_certs |
| A5 效率 | L1, H1 | central_mips 恢复合并为一次同步（原 O(n²)）；轮询先拿信号量再拿设备锁，写延迟 5.20 s→0.05 s |
| B6 存储 | P204 | 国网 history.json 读错不覆盖，损坏文件改名留证 |
| B7 状态一致性 | F02, F04, F06, F11, F12, F13, F15, F16, F17, M3, P210, P214, P215, R3 | 写/轮询同锁串行，不再回滚；确认窗口从拿锁开始；云场景不确定失败不重发；toggle 不确定不换节点；松下丢写报错；HomLux 不发假默认值；海尔重连重拉状态 |
| B8 时钟 | F13, P212 | 命令缓存用 monotonic；能源统计用 HA 时区 |
| B9 启停 | P205, M2 | Aqara start 不再因 DNS/设备列表失败 |
| B10 局域网 | F03, F05, M1, P211 | IPv6-only mDNS 记作在线；hub 回环地址不误判路由变化；海尔 WS PING/PONG；Tapo 会话错误重新握手 |
| B11 可观测 | R4 | 无证书等 SSH 重试时 last_error 写清楚 |
| B12 安全隐私 | P207, M4 | 被拒 token 只强刷一次，之后慢退避（不刷爆 token 端点） |
| B13 构建 | X1, X2, X3 | xg3 上游同步，生成器支持 walrus/BinOp，Python 与 build.rs 目录一致 |
| 测试 | T1, T2 | 修两处测试偶发 |

上游同步 #142：xg3 同步到 9d98b3a。UniHome 自补条目优先，合并上游新增 conv。上游改名的实体按型号迁移 unique_id，entity_id 和历史保留。

## 4. 红队

| 轮次 | 发现 | 处理 |
|---|---|---|
| E2E | 高 1（F04 写延迟回归），中 2，低 2 | H1, M1, M2, L1 |
| RT1 | 阻塞 1（F10：无证书 SSH 用户永久 waiting_certs），中 2 | B1, M3, M4 |
| RT2 | 中 3 | M4；X3 Giot mesh 路径记录不改 |
| RT3（复审以上修复） | 阻塞 0，高 0，中 2，低 4 | R3 修 2 中；R4 修 3 低；1 低接受 |

RT3 接受不改的一条：轮询任务持平台信号量等设备锁，设备锁被慢写占用时会拉长本轮轮询。不会死锁，不影响写入。

## 5. Blocked

无。

## 6. Pending Approval

- X3：有云端 spec 时，Giot 夜灯/Aqara 勿扰时段是 number 实体（原始 uint32）。要显示 HH:MM-HH:MM 需加 text 实体或迁移 unique_id。
- F09 另见：esphome manager 的 send_* 加 device_id 参数（API 增加）后，bridge 可去掉兜底。
- 网关 auto_recover_mqtt 自动开 telnet：用户决定保持原样。

## 7. 后续（backlog 摘要）

- central_mips 被取消的 start 会短暂在 TMPDIR 写明文私钥（finally 删除）。
- 卡住的 _write_props 会挡住该设备轮询和后续写，基类没有总超时。
- tuya dps 应用两次（U13 P3）；其余 P2/P3 见审计。
- tests/tests4/test_esphome_bridge_entity_lifecycle.py 与 tests/core 一起跑有状态污染（全量顺序下通过）。

## 8. [NEEDS_HIL_VERIFY]

完整清单在 `OPTIMIZATION_LOG.md` 的 NEEDS_HIL_VERIFY 节和 B1、R3、R4 行。优先验证：

1. F04/H1/M3：大金/美的/博联 AUX 轮询中连续写，最终停在写入值。
2. B1/R4：只用 SSH、无证书的中枢重启后，按 SSH 退避重连，last_error 显示 SSH 重试。
3. R4：有证书、SSH 通道上 hub RPC 一直超时，第 2 次后回落 mTLS 并上线。
4. R3：HomLux 灯空闲时多久广播一次；没广播过的灯能否开关。
5. R3：海尔 WS 断线期间在 App 改状态，重连后 HA 同步。
6. X1：升级后日志出现 moved N entity id(s)，实体历史仍在。
7. F03：摄像头换 IP 后自动更新 host。
8. F01：涂鸦断网后一个心跳周期内离线，恢复后重连。
