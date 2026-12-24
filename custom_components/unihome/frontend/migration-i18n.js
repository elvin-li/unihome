// Lazy-loaded migration and rollback assistant + system optimizer view.
import { pickLocale } from "./view-utils.js";

export const SOURCES = [
  "xiaomi_home",
  "xiaomi_miot",
  "xiaomi_miio",
  "xiaomi_ble",
  "aqara_gateway",
  "xiaomi_gateway3",
];

export const L = {
  zh: {
    title: "切换助理 · 无感迁移与回滚",
    hint: "自动扫描 xiaomi_home / xiaomi_miot / xiaomi_miio / xiaomi_ble / aqara_gateway / xiaomi_gateway3，在保留 entity_id、区域、标签、别名与自动化引用的前提下安全移交至 UniHome，并支持 SHA-256 校验的一键无损回滚。",
    scan: "一键扫描",
    dry_run: "预演模拟",
    apply: "执行迁移",
    backup_now: "仅创建备份",
    sources_title: "来源集成分布",
    all_sources: "全部来源",
    devices: "匹配设备",
    exact: "同域精确移交",
    cross: "跨域变更提示",
    unmatched: "未匹配实体",
    refs: "自动化/脚本/看板引用",
    opt_backup: "迁移前自动创建 SHA-256 校验备份",
    opt_rename: "原样保留原实体 ID（推荐）",
    opt_meta: "复制自定义名称、图标、区域、别名、标签与选项",
    opt_disable_ent: "停用已移交的原集成实体",
    opt_disable_entry: "完全切换：停用原集成配置条目",
    tag: "备份备注标签（可选）",
    tag_ph: "例如：切换前快照",
    preview_title: "预演与冲突预览",
    preview_empty: "点击「一键扫描」或「预演模拟」查看将移交的实体、跨域冲突及自动化影响。",
    dry_badge: "预演结果",
    ent_unit: "个实体",
    handovers: "将移交的实体",
    cross_list: "跨域匹配（不自动改域，需手动核对）",
    ref_list: "自动化 / 脚本 / 场景 / 看板引用影响",
    backups_title: "备份与一键回滚 (SHA-256)",
    no_backups: "暂无迁移备份。执行迁移前会自动生成可校验的一键回滚快照。",
    restore: "一键回滚",
    export_btn: "导出",
    delete_btn: "删除",
    delete_confirm: "确认删除此迁移备份？删除后将无法通过该备份一键回滚。",
    import_title: "导入备份 JSON",
    import_ph: "粘贴导出的备份 JSON 内容（恢复前自动校验 SHA-256）…",
    import_btn: "校验并导入",
    valid: "校验通过",
    invalid: "校验失败",
    preserved: "已保留",
    needs_manual: "需手动更新",
    unscanned: "未扫描文件",
    conflicts_title: "命名冲突（第三方实体保持未动）",
    already_migrated: "已完成接管（幂等跳过，无需重复操作）",
    no_scan: "尚未扫描，点击右上角「一键扫描」开始分析。",
    tab_migrate: "迁移与回滚",
    tab_optimizer: "系统体检与 HAOS 瘦身",
    opt_title: "系统内存与 HAOS 运行环境体检",
    opt_hint: "实时诊断进程内存（RSS / Swap）、Python 与 C 分配器（jemalloc / glibc / darwin）、已加载重型扩展栈、孤立注册表残留与可安全停用的冗余集成。",
    opt_rescan: "重新体检",
    opt_trim_btn: "立即释放内存",
    opt_rss: "进程常驻内存 (RSS)",
    opt_swap: "交换分区 (Swap)",
    opt_threads: "活跃线程数",
    opt_alloc: "内存分配器",
    opt_heavy: "已加载重型 C 扩展模块",
    opt_heavy_none: "未检测到常驻重型扩展",
    opt_freed_msg: "已释放 {freed} MB（{before} → {after} MB · {alloc}）",
    opt_reg_title: "注册表残留与存储体检",
    opt_ent_reg_sz: "实体注册表大小",
    opt_db_sz: "Recorder 数据库",
    opt_hacs_res: "Lovelace /hacsfiles/ 引用",
    opt_del_ents: "孤立已删除实体",
    opt_del_devs: "孤立已删除设备",
    opt_purge_btn: "清理残留已删除实体/设备",
    opt_purged_msg: "已清理 {ents} 个孤立实体与 {devs} 个孤立设备",
    opt_esphome_warn: "检测到已忽略的 ESPHome 条目且内置 mDNS 发现仍使 aioesphomeapi 常驻内存。可点击下方一键安装 custom_components/esphome 空覆盖桩（或直接在设备固件 YAML 中关闭 mDNS）。",
    opt_apply_safe_btn: "一键安全优化与接管",
    opt_takeover_title: "全系统自动检测与接管建议",
    opt_takeover_none: "当前未发现待接管或可安全停用的多余集成。",
    opt_stubs_title: "零依赖空覆盖桩（屏蔽内置发现依赖）",
    opt_unused_cc_title: "未使用的 custom_components 目录",
    opt_iohub_title: "Rust SmartCoreIoHub 原生内核状态",
    opt_restart_toast: "已应用；请重启 Home Assistant 以完成依赖卸载",
    opt_stub_install: "安装空桩",
    opt_stub_remove: "移除空桩",
    opt_archive_btn: "归档目录",
    opt_go_btn: "前往处理",
    opt_apply_btn: "立即执行",
    opt_redundant_title: "可由 UniHome 替代的冗余集成",
    opt_redundant_none: "未发现冗余集成条目。",
    opt_idle_title: "零引用的闲置可选集成",
    opt_idle_none: "未发现零引用闲置集成。",
    opt_disabled_title: "已停用集成（支持一键恢复）",
    opt_disabled_none: "暂无已停用的外部集成。",
    opt_protected_title: "受保护的活跃引用集成",
    opt_disable_btn: "停用",
    opt_enable_btn: "一键恢复",
    opt_safe_badge: "依赖核验安全",
    opt_unsafe_badge: "含活跃实体/引用",
    opt_auto_title: "后台定时自动释放内存",
    opt_auto_enable: "启用定期后台自动释放缓存与分配器空闲页",
    opt_auto_interval: "自动清理周期（小时）",
    opt_save_cfg: "保存调度设置",
    opt_guides_title: "定制瘦身与配置优化指南",
    opt_copy: "复制配置",
    opt_copied: "已复制配置片段",
    opt_not_scanned: "点击「重新体检」扫描当前系统内存、注册表和集成依赖。",
    opt_runtime_haos: "HAOS 系统",
    opt_runtime_container: "容器环境",
    opt_runtime_native: "原生环境",
  },
  en: {
    title: "Migration & Rollback Assistant",
    hint: "Scan xiaomi_home, xiaomi_miot, xiaomi_miio, xiaomi_ble, aqara_gateway, and xiaomi_gateway3 to seamlessly hand over entity IDs, areas, labels, aliases, and options to UniHome with SHA-256 verified one-click rollback.",
    scan: "Scan now",
    dry_run: "Dry-Run",
    apply: "Apply Migration",
    backup_now: "Create Backup",
    sources_title: "Source Integration Breakdown",
    all_sources: "All sources",
    devices: "Matched devices",
    exact: "Exact handovers",
    cross: "Cross-domain",
    unmatched: "Unmatched",
    refs: "Automation / Dashboard refs",
    opt_backup: "Create SHA-256 verified backup first",
    opt_rename: "Preserve original entity_ids (recommended)",
    opt_meta: "Copy custom names, icons, areas, aliases, labels & options",
    opt_disable_ent: "Disable migrated source entities",
    opt_disable_entry: "Full cutover: disable source config entries",
    tag: "Backup tag (optional)",
    tag_ph: "e.g. pre-cutover snapshot",
    preview_title: "Impact, Conflicts & Dry-Run Preview",
    preview_empty: "Click Scan now or Dry-Run to inspect entity handovers, cross-domain notices, and automation references.",
    handovers: "Planned entity handovers",
    cross_list: "Cross-domain matches (manual handling required)",
    ref_list: "Automation / Script / Scene / Dashboard references",
    backups_title: "Backups & One-Click Rollback (SHA-256)",
    no_backups: "No migration backups yet. Applying migration automatically creates a verified rollback snapshot.",
    restore: "Rollback",
    export_btn: "Export",
    delete_btn: "Delete",
    delete_confirm: "Delete this migration backup? You will not be able to roll back using this snapshot.",
    import_title: "Import Backup JSON",
    import_ph: "Paste exported backup JSON (SHA-256 is verified before storing)…",
    import_btn: "Verify & Import",
    valid: "SHA-256 OK",
    invalid: "Checksum invalid",
    preserved: "Preserved",
    needs_manual: "Manual update",
    unscanned: "Unscanned files",
    conflicts_title: "Entity conflicts (third-party entities untouched)",
    already_migrated: "Already migrated (idempotent no-op)",
    no_scan: "Not scanned yet. Click Scan now to inspect source integrations.",
    dry_badge: "DRY-RUN",
    ent_unit: "entities",
    tab_migrate: "Migration & Rollback",
    tab_optimizer: "System Optimizer & HAOS",
    opt_title: "System Memory & HAOS Health Check",
    opt_hint: "Inspect live process RAM (RSS / Swap), Python & C allocators (jemalloc / glibc / darwin), loaded heavy C extensions, orphaned registry bloat, and redundant integrations.",
    opt_rescan: "Rescan",
    opt_trim_btn: "Release Memory Now",
    opt_rss: "Process RSS",
    opt_swap: "Swap Used",
    opt_threads: "Threads",
    opt_alloc: "Allocators",
    opt_heavy: "Loaded Heavy C-Extension Stacks",
    opt_heavy_none: "None loaded",
    opt_freed_msg: "Freed {freed} MB ({before} → {after} MB · {alloc})",
    opt_reg_title: "Orphaned Registry Bloat & Storage",
    opt_ent_reg_sz: "Entity Registry Size",
    opt_db_sz: "Recorder DB Size",
    opt_hacs_res: "Lovelace /hacsfiles/ Refs",
    opt_del_ents: "Orphaned Deleted Entities",
    opt_del_devs: "Orphaned Deleted Devices",
    opt_purge_btn: "Purge Orphaned Registry Entries",
    opt_purged_msg: "Purged {ents} orphaned entities and {devs} orphaned devices",
    opt_esphome_warn: "Ignored ESPHome entries detected while aioesphomeapi stays loaded via built-in mDNS discovery. Install the zero-dependency custom_components/esphome override stub below (or disable mDNS inside each ESPHome device YAML).",
    opt_apply_safe_btn: "Safe Optimize & Takeover",
    opt_takeover_title: "Auto-Detected Integrations & Takeover Plan",
    opt_takeover_none: "No pending redundant integrations or safe takeovers detected.",
    opt_stubs_title: "Zero-Dependency Override Stubs",
    opt_unused_cc_title: "Unused custom_components Directories",
    opt_iohub_title: "Rust SmartCoreIoHub Native Telemetry",
    opt_restart_toast: "Applied; restart Home Assistant to finalize stub changes",
    opt_stub_install: "Install Stub",
    opt_stub_remove: "Remove Stub",
    opt_archive_btn: "Archive",
    opt_go_btn: "Open",
    opt_apply_btn: "Apply",
    opt_redundant_title: "Redundant Integrations Superseded by UniHome",
    opt_redundant_none: "No redundant integrations found.",
    opt_idle_title: "Idle Optional Integrations (0 Refs)",
    opt_idle_none: "No idle optional integrations found.",
    opt_disabled_title: "Disabled Integrations (One-Click Restore)",
    opt_disabled_none: "No user-disabled integrations.",
    opt_protected_title: "Protected Referenced Integrations",
    opt_disable_btn: "Disable",
    opt_enable_btn: "Re-enable",
    opt_safe_badge: "Verified Safe",
    opt_unsafe_badge: "Active Entities/Refs",
    opt_auto_title: "Periodic Background Auto-Trim",
    opt_auto_enable: "Periodically trim caches and purge OS allocator pages in background",
    opt_auto_interval: "Interval (hours)",
    opt_save_cfg: "Save Schedule",
    opt_guides_title: "Tailored HAOS & Config Optimization Guides",
    opt_copy: "Copy",
    opt_copied: "Snippet copied",
    opt_not_scanned: "Click Rescan to inspect live memory, orphaned registries, and integration dependencies.",
    opt_runtime_haos: "HAOS",
    opt_runtime_container: "Container",
    opt_runtime_native: "Native",
  },
};

export const loc = (lang) => pickLocale(L, lang);

export function boolOpt(draft, key, fallback) {
  return draft && draft[key] !== undefined ? !!draft[key] : fallback;
}

export function sameSourceList(a, b) {
  const sa = new Set(Array.isArray(a) ? a : SOURCES);
  const sb = new Set(Array.isArray(b) ? b : SOURCES);
  if (sa.size !== sb.size) return false;
  for (const v of sa) if (!sb.has(v)) return false;
  return true;
}

export function evaluateRefs(plan, dryRun, optRename, optDisEnt, optDisEntry) {
  const raw = (plan && Array.isArray(plan.references) && plan.references.length)
    ? plan.references
    : ((dryRun && Array.isArray(dryRun.references) && dryRun.references) || []);
  let preservedCount = 0;
  let needsManualCount = 0;
  const items = raw.map((r) => {
    const refType = r.ref_type || "entity_id";
    let matchKind = r.match_kind || "";
    if (!matchKind) {
      if (refType === "device_id") matchKind = "device";
      else if (r.status === "preserved") matchKind = "exact";
      else if (r.target_entity_id && r.entity_id && String(r.entity_id).split(".")[0] === String(r.target_entity_id).split(".")[0]) {
        matchKind = "exact";
      } else if (r.target_entity_id) {
        matchKind = "cross_domain";
      } else {
        matchKind = "unmatched";
      }
    }
    const isPreserved = refType === "entity_id" && matchKind === "exact" && optRename;
    if (isPreserved) preservedCount++;
    else needsManualCount++;
    const category = isPreserved ? "preserved" : "needs_manual_update";
    const status = isPreserved ? "preserved" : "rename_warning";
    let warning = r.warning || null;
    if (isPreserved) {
      warning = null;
    } else if (refType === "entity_id" && matchKind === "exact" && !optRename) {
      warning = `${r.entity_id || ""} (rename_entity_ids=False${optDisEnt || optDisEntry ? ", disabled" : ""})`;
    }
    return { ...r, ref_type: refType, match_kind: matchKind, category, status, warning };
  });
  const unscanned = (plan && Array.isArray(plan.unscanned) && plan.unscanned)
    || (dryRun && Array.isArray(dryRun.unscanned) && dryRun.unscanned)
    || [];
  return { items, preservedCount, needsManualCount, unscanned };
}

export const SRC_ZH = {
  xiaomi_home: "小米官方米家",
  xiaomi_miot: "MIoT Auto 社区版",
  xiaomi_miio: "小米 miIO 集成",
  xiaomi_ble: "小米蓝牙集成",
  aqara_gateway: "绿米网关集成",
  xiaomi_gateway3: "Gateway 3 集成",
};
export const MATCH_REASON_ZH = {
  exact_siid_service: "服务精确匹配",
  unique_id: "唯一标识匹配",
  did_domain: "设备同域匹配",
  mac_domain: "物理地址匹配",
  role_match: "功能角色匹配",
  single_domain: "单实体同域",
};
export const CONFLICT_REASON_ZH = {
  conflict: "命名冲突",
  occupied_by_third_party: "第三方实体占用",
  occupied: "实体已占用",
  duplicate_target: "目标重复",
  domain_mismatch: "跨域不一致",
};
export const UNSCANNED_REASON_ZH = {
  skipped: "已跳过",
  outside_config_dir: "超出配置目录",
  too_large: "文件过大",
  decode_error: "编码跳过",
  binary_or_decode_error: "二进制跳过",
  permission_denied: "权限不足",
  symlink_skipped: "符号链接跳过",
};
export const REF_TYPE_ZH = {
  device_id: "设备 ID 引用",
  area_id: "区域引用",
  config_entry: "配置项引用",
};

