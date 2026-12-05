// Lazy-loaded Migration & Rollback Assistant ("切换助理") view.

const SOURCES = [
  "xiaomi_home",
  "xiaomi_miot",
  "xiaomi_miio",
  "xiaomi_ble",
  "aqara_gateway",
  "xiaomi_gateway3",
];

const L = {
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
    refs_ok: "保留原实体 ID 无需修改",
    refs_warn: "需手动检查",
    opts_title: "迁移选项",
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
    warning: "需核对",
    needs_manual: "需手动更新",
    unscanned: "未扫描文件",
    conflicts_title: "命名冲突（第三方实体保持未动）",
    already_migrated: "已完成接管（幂等跳过，无需重复操作）",
    no_scan: "尚未扫描，点击右上角「一键扫描」开始分析。",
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
    refs_ok: "preserved cleanly",
    refs_warn: "needs review",
    opts_title: "Migration Options",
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
    warning: "Review",
    needs_manual: "Manual update",
    unscanned: "Unscanned files",
    conflicts_title: "Entity conflicts (third-party entities untouched)",
    already_migrated: "Already migrated (idempotent no-op)",
    no_scan: "Not scanned yet. Click Scan now to inspect source integrations.",
    dry_badge: "DRY-RUN",
    ent_unit: "entities",
  },
};

function loc(lang) {
  return lang && lang.startsWith("zh") ? L.zh : L.en;
}

function escHtml(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function boolOpt(draft, key, fallback) {
  return draft && draft[key] !== undefined ? !!draft[key] : fallback;
}

function sameSourceList(a, b) {
  const sa = [...new Set(Array.isArray(a) && a.length ? a : SOURCES)].sort();
  const sb = [...new Set(Array.isArray(b) && b.length ? b : SOURCES)].sort();
  return sa.length === sb.length && sa.every((v, i) => v === sb[i]);
}

function evaluateRefs(plan, dryRun, optRename, optDisEnt, optDisEntry) {
  const raw = (plan && Array.isArray(plan.references) && plan.references.length)
    ? plan.references
    : ((dryRun && Array.isArray(dryRun.references) && dryRun.references) || []);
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
    let category = "needs_manual_update";
    if (refType === "entity_id" && matchKind === "exact" && optRename) {
      category = "preserved";
    }
    const status = category === "preserved" ? "preserved" : "rename_warning";
    let warning = r.warning || null;
    if (category === "preserved") {
      warning = null;
    } else if (refType === "entity_id" && matchKind === "exact" && !optRename) {
      warning = `${r.entity_id || ""} (rename_entity_ids=False${optDisEnt || optDisEntry ? ", disabled" : ""})`;
    }
    return { ...r, ref_type: refType, match_kind: matchKind, category, status, warning };
  });
  const preserved = items.filter((r) => r.category === "preserved");
  const needsManual = items.filter((r) => r.category !== "preserved");
  const unscanned = (plan && Array.isArray(plan.unscanned) && plan.unscanned)
    || (dryRun && Array.isArray(dryRun.unscanned) && dryRun.unscanned)
    || [];
  return { items, preserved, needsManual, unscanned };
}

const SRC_ZH = {
  xiaomi_home: "小米官方米家",
  xiaomi_miot: "MIoT Auto 社区版",
  xiaomi_miio: "小米 miIO 集成",
  xiaomi_ble: "小米蓝牙集成",
  aqara_gateway: "绿米网关集成",
  xiaomi_gateway3: "Gateway 3 集成",
};
const MATCH_REASON_ZH = {
  exact_siid_service: "服务精确匹配",
  unique_id: "唯一标识匹配",
  did_domain: "设备同域匹配",
  mac_domain: "物理地址匹配",
  role_match: "功能角色匹配",
  single_domain: "单实体同域",
};
const CONFLICT_REASON_ZH = {
  conflict: "命名冲突",
  occupied_by_third_party: "第三方实体占用",
  occupied: "实体已占用",
  duplicate_target: "目标重复",
  domain_mismatch: "跨域不一致",
};
const UNSCANNED_REASON_ZH = {
  skipped: "已跳过",
  outside_config_dir: "超出配置目录",
  too_large: "文件过大",
  decode_error: "编码跳过",
  binary_or_decode_error: "二进制跳过",
  permission_denied: "权限不足",
  symlink_skipped: "符号链接跳过",
};
const REF_TYPE_ZH = {
  device_id: "设备 ID 引用",
  area_id: "区域引用",
  config_entry: "配置项引用",
};

const MIG_CSS = `
.mig-page{font-variant-numeric:tabular-nums;min-inline-size:0;max-inline-size:100%}
.mig-page .card,.mig-page .banner,.mig-page .row,.mig-page .name,.mig-page .form-grid,.mig-page .field{min-inline-size:0;max-inline-size:100%}
.mig-page code{overflow-wrap:anywhere;word-break:break-word}
.mig-src{padding:14px 16px;cursor:pointer;background:color-mix(in oklab,var(--uh-s2) 34%,var(--uh-s1));border:1px solid var(--uh-div);transition:border-color .16s ease,background .16s ease,opacity .16s ease,transform .16s ease;min-inline-size:0;max-inline-size:100%}
.mig-src.on{border-color:color-mix(in oklab,var(--uh-pri) 48%,var(--uh-div));background:color-mix(in oklab,var(--uh-pri) 6%,var(--uh-s1))}
.mig-src.off{opacity:.62}
.mig-page .kv-rows .kv{padding:6px 0;gap:8px}
.mig-page .kv-rows .kv>span:first-child{white-space:nowrap;flex-shrink:0}
@media (max-width:640px){.mig-page .gd,.mig-page .form-grid{grid-template-columns:minmax(0,1fr)}.mig-page .card>h2{flex-wrap:wrap;row-gap:6px}.mig-page .card>h2 .acts{width:100%;flex-wrap:wrap;justify-content:flex-start;gap:6px}.mig-page .row{flex-wrap:wrap;gap:8px}.mig-page .row .acts{width:100%;flex-wrap:wrap;justify-content:flex-start}.mig-page .btn,.mig-page .pill{white-space:nowrap}}
`;

export function fmtMatchReason(r, isZh) {
  const s = String(r ?? "");
  if (!isZh || !s) return s;
  const low = s.trim().toLowerCase();
  if (MATCH_REASON_ZH[low]) return MATCH_REASON_ZH[low];
  let m = low.match(/^prop:(\d+)\.(\d+)$/);
  if (m) return `属性 S${m[1]}.P${m[2]}`;
  m = low.match(/^action:(\d+)\.(\d+)$/);
  if (m) return `动作 S${m[1]}.A${m[2]}`;
  m = low.match(/^event:(\d+)\.(\d+)$/);
  if (m) return `事件 S${m[1]}.E${m[2]}`;
  return s;
}

function fmtConflictReason(r, isZh) {
  const s = String(r || "conflict");
  if (!isZh) return s;
  return CONFLICT_REASON_ZH[s.trim().toLowerCase()] || s;
}

function fmtUnscannedReason(r, isZh) {
  const s = String(r || "skipped");
  if (!isZh) return s;
  return UNSCANNED_REASON_ZH[s.trim().toLowerCase()] || s;
}

function fmtRefType(rt, isZh) {
  const s = String(rt ?? "");
  if (!isZh || !s) return s;
  return REF_TYPE_ZH[s.trim().toLowerCase()] || s;
}

function renderKpi(icon, cls, num, label, esc) {
  return `<div class="card tile">
    <div class="ic ${cls}">${icon}</div>
    <div><div class="n num">${esc(num)}</div><div class="l">${esc(label)}</div></div>
  </div>`;
}

function renderSources(plan, d, s, esc, isZh) {
  const bySrc = (plan && plan.by_source) || {};
  const selected = Array.isArray(d.sources) ? new Set(d.sources) : null;
  return `<article class="card" style="margin-bottom:16px">
    <h2><span>${esc(s.sources_title)}</span><span class="sp"></span>
      <button type="button" class="btn sm${!selected ? " pri" : ""}" data-a="lazy" data-mod="migration" data-fn="src_all">${esc(s.all_sources)}</button>
    </h2>
    <div class="grid gd">${SOURCES.map((src) => {
      const st = bySrc[src] || { devices: 0, matched_devices: 0, entities: 0, exact_matches: 0, cross_domain: 0, unmatched: 0 };
      const on = !selected || selected.has(src);
      const hasAny = (st.devices || 0) > 0 || (st.entities || 0) > 0;
      const zhName = isZh && SRC_ZH[src] ? `<small class="muted" style="display:block;font-size:11.5px;margin-top:2px">${esc(SRC_ZH[src])}</small>` : "";
      return `<div class="card mig-src ${on ? "on" : "off"}" data-a="lazy" data-mod="migration" data-fn="src_toggle" data-src="${esc(src)}">
        <div class="acts" style="margin-bottom:8px;align-items:flex-start">
          <div><b style="font-size:13.5px"><code>${esc(src)}</code></b>${zhName}</div>
          <span class="sp"></span>
          <span class="pill num ${hasAny ? "pri" : ""}">${esc(st.matched_devices ?? 0)}/${esc(st.devices ?? 0)}</span>
        </div>
        <div class="kv-rows">
          <div class="kv"><span>${esc(s.exact)}</span><span class="num ok">${esc(st.exact_matches ?? 0)}</span></div>
          <div class="kv"><span>${esc(s.cross)}</span><span class="num warn">${esc(st.cross_domain ?? 0)}</span></div>
          <div class="kv"><span>${esc(s.unmatched)}</span><span class="num">${esc(st.unmatched ?? 0)}</span></div>
        </div>
      </div>`;
    }).join("")}</div>
  </article>`;
}

function renderPreview(plan, st, refState, s, icon, esc, isZh) {
  const dryRun = st.dry_run || null;
  const lastApply = st.last_apply || null;
  const lastRestore = st.last_restore || null;
  const matches = (plan && plan.matches) || [];
  const cross = (plan && plan.cross_domain) || [];
  const { items: refs, preserved, needsManual, unscanned } = refState;
  const handovers = (dryRun && dryRun.entity_handovers) || [];
  const conflicts = [
    ...((dryRun && dryRun.conflicts) || []),
    ...((lastApply && lastApply.conflicts) || []),
    ...((lastRestore && lastRestore.conflicts) || []),
  ];
  const scanAlready = Number(plan?.counts?.already_migrated || 0);
  const alreadyMigrated = (dryRun && (dryRun.already_migrated || (dryRun.already_migrated_count || 0) > 0))
    || (lastApply && (lastApply.already_migrated || (lastApply.already_migrated_count || 0) > 0))
    || (scanAlready > 0 && matches.length === 0);
  const alreadyCount = (dryRun && dryRun.already_migrated_count) || (lastApply && lastApply.already_migrated_count) || scanAlready || 0;
  const hasContent = matches.length || cross.length || refs.length || handovers.length || unscanned.length || conflicts.length || alreadyMigrated;

  return `<article class="card" style="margin-bottom:16px">
    <h2>${icon("text-box-outline", 20)}<span>${esc(s.preview_title)}</span><span class="sp"></span>
      ${dryRun ? `<span class="pill pri">${esc(s.dry_badge || "DRY-RUN")}</span>` : ""}
    </h2>
    ${!hasContent ? `<div class="empty" style="padding:24px 16px"><p>${esc(plan ? s.preview_empty : s.no_scan)}</p></div>` : `
      ${alreadyMigrated ? `<div class="banner" style="margin-bottom:12px">${icon("check", 18)}<div><b>${esc(s.already_migrated)}</b>${alreadyCount ? ` <span class="pill ok num">${esc(alreadyCount)}</span>` : ""}</div></div>` : ""}
      ${conflicts.length ? `<div class="banner warn" style="margin-bottom:12px">${icon("alert-outline", 18)}<div><b>${esc(s.conflicts_title)} (${conflicts.length})</b><div style="margin-top:6px;display:grid;gap:4px">${conflicts.slice(0, 20).map((c) => `<div><code>${esc(c.entity_id || "")}</code> · <span class="cat-tag">${esc(fmtConflictReason(c.reason, isZh))}</span> <span class="muted">${esc(c.occupant_platform || "")} ${c.occupant_unique_id ? `(${esc(c.occupant_unique_id)})` : ""}</span></div>`).join("")}</div></div></div>` : ""}
      ${cross.length ? `<div class="banner warn" style="margin-bottom:12px">${icon("alert-outline", 18)}<div><b>${esc(s.cross_list)} (${cross.length})</b><div style="margin-top:6px;display:grid;gap:4px">${cross.slice(0, 20).map((c) => `<div><code>${esc(c.source_entity_id)}</code> → <code>${esc(c.target_entity_id)}</code> <span class="muted">(${esc(c.source_domain)} → ${esc(c.target_domain)})</span></div>`).join("")}</div></div></div>` : ""}
      ${refs.length ? `<details class="sub-card" open><summary><span>${esc(s.ref_list)} (${refs.length} · ${esc(s.preserved)} ${preserved.length} / ${esc(s.needs_manual)} ${needsManual.length})</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="sub-card-body">${refs.slice(0, 30).map((r) => `<div class="row">
        <div class="name"><b><code>${esc(r.entity_id || r.device_id || "")}</code></b>${r.ref_type && r.ref_type !== "entity_id" ? ` <span class="cat-tag">${esc(fmtRefType(r.ref_type, isZh))}</span>` : ""}<small>${(r.locations || []).map((l) => `${esc(l.file)} ×${esc(l.count)}`).join(" · ")}</small></div>
        <span class="pill ${r.category === "preserved" ? "ok" : "warn"}">${esc(r.category === "preserved" ? s.preserved : s.needs_manual)}</span>
      </div>`).join("")}</div></details>` : ""}
      ${unscanned.length ? `<details class="sub-card" open><summary><span>${esc(s.unscanned)} (${unscanned.length})</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="sub-card-body">${unscanned.slice(0, 30).map((u) => `<div class="row">
        <div class="name"><b><code>${esc(u.file || "")}</code></b></div>
        <span class="pill warn">${esc(fmtUnscannedReason(u.reason, isZh))}</span>
      </div>`).join("")}</div></details>` : ""}
      ${matches.length ? `<details class="sub-card" ${matches.length <= 12 ? "open" : ""}><summary><span>${esc(s.handovers)} (${matches.length})</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="sub-card-body">${matches.slice(0, 40).map((m) => `<div class="row">
        <div class="name"><b><code>${esc(m.source_entity_id)}</code></b><small>← <code>${esc(m.target_entity_id)}</code> · <span class="cat-tag">${esc(fmtMatchReason(m.match_reason, isZh))}</span></small></div>
        <span class="pill ok">${esc(m.source_platform)}</span>
      </div>`).join("")}</div></details>` : ""}
    `}
  </article>`;
}

function renderBackups(backups, d, busy, s, icon, esc) {
  const isImp = busy && busy.has("migration_import");
  return `<article class="card">
    <h2>${icon("shield-key-outline", 20)}<span>${esc(s.backups_title)}</span><span class="sp"></span>
      <span class="pill num">${backups.length}</span>
    </h2>
    ${backups.length ? backups.map((b) => `<div class="row">
      <div class="name">
        <b><code>${esc(b.backup_id)}</code>${b.tag ? ` <span class="cat-tag">${esc(b.tag)}</span>` : ""}</b>
        <small class="num">${esc(b.created_at || "–")} · <span class="num">${esc(b.entity_count ?? 0)}</span> ${esc(s.ent_unit || "entities")} · <code>${esc(String(b.sha256 || "").slice(0, 12))}</code></small>
      </div>
      <div class="acts">
        <span class="pill ${b.valid !== false ? "ok" : "err"}">${esc(b.valid !== false ? s.valid : s.invalid)}</span>
        <button type="button" class="btn sm" data-a="lazy" data-mod="migration" data-fn="export" data-id="${esc(b.backup_id)}">${icon("arrow-down", 14)}${esc(s.export_btn)}</button>
        <button type="button" class="btn sm pri" data-a="lazy" data-mod="migration" data-fn="restore" data-id="${esc(b.backup_id)}" ${b.valid === false ? "disabled" : ""}>${icon("refresh", 14)}${esc(s.restore)}</button>
        <button type="button" class="btn sm danger-ghost" data-a="lazy" data-mod="migration" data-fn="delete" data-id="${esc(b.backup_id)}">${icon("close", 14)}${esc(s.delete_btn)}</button>
      </div>
    </div>`).join("") : `<div class="empty" style="padding:20px 16px"><p>${esc(s.no_backups)}</p></div>`}
    <div style="margin-top:14px;padding-top:12px;border-top:1px solid var(--uh-div)">
      <div class="field"><span>${esc(s.import_title)}</span>
        <textarea rows="3" data-bind="lazy.migration.import_json" placeholder="${esc(s.import_ph)}" spellcheck="false">${esc(d.import_json || "")}</textarea>
      </div>
      <div class="acts" style="margin-top:8px">
        <button type="button" class="btn sm" data-a="lazy" data-mod="migration" data-fn="import" ${isImp || !(d.import_json || "").trim() ? "disabled" : ""}>${icon("arrow-up", 14)}${esc(s.import_btn)}</button>
      </div>
    </div>
  </article>`;
}

export function render({ data, busy, esc = escHtml, icon, lang, draft }) {
  const s = loc(lang);
  const isZh = !!(lang && lang.startsWith("zh"));
  const st = data || {};
  const d = draft || {};
  const plan = st.plan || null;
  const counts = (plan && plan.counts) || {};
  const backups = Array.isArray(st.backups) ? st.backups : [];
  const isBusy = busy && (busy.has("migration_scan") || busy.has("migration_apply") || busy.has("migration_restore"));

  const optBackup = boolOpt(d, "backup", true);
  const optRename = boolOpt(d, "rename_entity_ids", true);
  const optMeta = boolOpt(d, "copy_metadata", true);
  const optDisEnt = boolOpt(d, "disable_source_entities", true);
  const optDisEntry = boolOpt(d, "disable_source_entries", false);

  const refState = evaluateRefs(plan, st.dry_run, optRename, optDisEnt, optDisEntry);
  const refTotal = refState.items.length || (counts.references_total ?? 0);
  const refPreserved = refState.items.length ? refState.preserved.length : (counts.references_preserved ?? 0);
  const refWarn = refState.items.length ? refState.needsManual.length : (counts.references_warn ?? 0);

  const pendingMatches = Number(counts.matched_entities || 0);
  return `<style>${MIG_CSS}</style><div class="mig-page">
<article class="card" style="margin-bottom:16px">
  <h2>${icon("swap-horizontal", 20)}<span>${esc(s.title)}</span><span class="sp"></span>
    <span class="acts">
      <button type="button" class="btn sm pri" data-a="lazy" data-mod="migration" data-fn="scan" ${isBusy ? "disabled" : ""}>${icon("refresh", 14, busy && busy.has("migration_scan") ? "spin" : "")}${esc(s.scan)}</button>
      <button type="button" class="btn sm" data-a="lazy" data-mod="migration" data-fn="backup" ${isBusy || !plan ? "disabled" : ""}>${icon("shield-key-outline", 14)}${esc(s.backup_now)}</button>
    </span>
  </h2>
  <p class="muted" style="margin:0 0 14px;font-size:13px">${esc(s.hint)}</p>
  <div class="grid g4" style="margin-bottom:14px">
    ${renderKpi(icon("devices", 22), "", `${counts.matched_devices ?? 0}/${counts.source_devices ?? 0}`, s.devices, esc)}
    ${renderKpi(icon("check", 22), "ok", counts.matched_entities ?? 0, s.exact, esc)}
    ${renderKpi(icon("alert-outline", 22), counts.cross_domain ? "warn" : "", counts.cross_domain ?? 0, s.cross, esc)}
    ${renderKpi(icon("information-outline", 22), refWarn ? "warn" : "ok", `${refPreserved}/${refTotal}`, s.refs, esc)}
  </div>
  <div style="display:grid;gap:6px;margin-bottom:12px">
    <label class="tog-row"><input type="checkbox" class="sw" data-bind="lazy.migration.backup" ${optBackup ? "checked" : ""}><span>${esc(s.opt_backup)}</span></label>
    <label class="tog-row"><input type="checkbox" class="sw" data-bind="lazy.migration.rename_entity_ids" ${optRename ? "checked" : ""}><span>${esc(s.opt_rename)}</span></label>
    <label class="tog-row"><input type="checkbox" class="sw" data-bind="lazy.migration.copy_metadata" ${optMeta ? "checked" : ""}><span>${esc(s.opt_meta)}</span></label>
    <label class="tog-row"><input type="checkbox" class="sw" data-bind="lazy.migration.disable_source_entities" ${optDisEnt ? "checked" : ""}><span>${esc(s.opt_disable_ent)}</span></label>
    <label class="tog-row"><input type="checkbox" class="sw" data-bind="lazy.migration.disable_source_entries" ${optDisEntry ? "checked" : ""}><span>${esc(s.opt_disable_entry)}</span></label>
  </div>
  <div class="form-grid" style="margin-bottom:12px">
    <label class="field span2"><span>${esc(s.tag)}</span><input data-bind="lazy.migration.tag" value="${esc(d.tag || "")}" placeholder="${esc(s.tag_ph)}"></label>
  </div>
  <div class="card-foot">
    <button type="button" class="btn sm" data-a="lazy" data-mod="migration" data-fn="dry_run" ${isBusy || !plan ? "disabled" : ""}>${esc(s.dry_run)}</button>
    <button type="button" class="btn sm pri" data-a="lazy" data-mod="migration" data-fn="apply" ${isBusy || !plan || (pendingMatches === 0 && !optDisEntry) ? "disabled" : ""}>${icon("home-import-outline", 15)}${esc(s.apply)}</button>
  </div>
</article>
${renderSources(plan, d, s, esc, isZh)}
${renderPreview(plan, st, refState, s, icon, esc, isZh)}
${renderBackups(backups, d, busy, s, icon, esc)}</div>`;
}

function wsCmd(WS, key, fallback) {
  return (WS && WS[key]) || fallback;
}

function downloadJson(filename, obj) {
  if (typeof document === "undefined" || typeof Blob === "undefined") return;
  const blob = new Blob([JSON.stringify(obj, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export async function handleAction({ fn, ds, panel, WS }) {
  const s = panel._s;
  const d = ((s.lazyDraft = s.lazyDraft || {}).migration = s.lazyDraft.migration || {});
  const cur = (s.migration = s.migration || {});
  const sources = Array.isArray(d.sources) && d.sources.length ? d.sources : null;

  if (fn === "src_all") {
    delete d.sources;
    cur.plan = null;
    cur.dry_run = null;
    return panel._render();
  }
  if (fn === "src_toggle") {
    const src = ds.src;
    if (!src) return;
    const set = new Set(Array.isArray(d.sources) ? d.sources : SOURCES);
    if (set.has(src)) set.delete(src);
    else set.add(src);
    d.sources = [...set];
    cur.plan = null;
    cur.dry_run = null;
    return panel._render();
  }

  const planMatchesSources = !!(cur.plan && (!Array.isArray(cur.plan.sources) || sameSourceList(sources, cur.plan.sources)));
  const activePlan = planMatchesSources ? cur.plan : null;
  const activeSources = activePlan && Array.isArray(activePlan.sources) ? activePlan.sources : sources;

  const optionsPayload = {
    backup: boolOpt(d, "backup", true),
    rename_entity_ids: boolOpt(d, "rename_entity_ids", true),
    copy_metadata: boolOpt(d, "copy_metadata", true),
    disable_source_entities: boolOpt(d, "disable_source_entities", true),
    disable_source_entries: boolOpt(d, "disable_source_entries", false),
    tag: (d.tag || "").trim() || null,
    ...(activeSources ? { sources: activeSources } : {}),
  };

  if (fn === "scan") {
    if (panel._busy.has("migration_scan")) return;
    panel._busy.add("migration_scan");
    panel._render();
    try {
      cur.plan = await panel._ws(wsCmd(WS, "MIGRATION_SCAN", "unihome/migration_scan"), { sources });
      cur.backups = await panel._ws(wsCmd(WS, "MIGRATION_BACKUPS", "unihome/migration_backups"), {});
      cur.dry_run = null;
    } finally {
      panel._busy.delete("migration_scan");
    }
    return panel._render();
  }

  if (fn === "backup") {
    if (panel._busy.has("migration_apply")) return;
    panel._busy.add("migration_apply");
    panel._render();
    try {
      await panel._ws(wsCmd(WS, "MIGRATION_BACKUP", "unihome/migration_backup"), {
        plan: activePlan,
        tag: optionsPayload.tag,
        ...(activeSources ? { sources: activeSources } : {}),
      });
      cur.backups = await panel._ws(wsCmd(WS, "MIGRATION_BACKUPS", "unihome/migration_backups"), {});
      panel._toast(panel.t ? panel.t.saved : "Saved");
    } finally {
      panel._busy.delete("migration_apply");
    }
    return panel._render();
  }

  if (fn === "dry_run" || fn === "apply") {
    if (panel._busy.has("migration_apply")) return;
    panel._busy.add("migration_apply");
    panel._render();
    try {
      const res = await panel._ws(wsCmd(WS, "MIGRATION_APPLY", "unihome/migration_apply"), {
        ...optionsPayload,
        plan: activePlan,
        dry_run: fn === "dry_run",
      });
      if (fn === "dry_run") {
        cur.dry_run = res;
      } else {
        cur.last_apply = res;
        cur.dry_run = null;
        cur.plan = await panel._ws(wsCmd(WS, "MIGRATION_SCAN", "unihome/migration_scan"), { sources });
        cur.backups = await panel._ws(wsCmd(WS, "MIGRATION_BACKUPS", "unihome/migration_backups"), {});
        panel._toast(panel.t ? panel.t.saved : "Applied");
      }
    } finally {
      panel._busy.delete("migration_apply");
    }
    return panel._render();
  }

  if (fn === "restore") {
    const id = ds.id;
    if (!id || panel._busy.has("migration_restore")) return;
    panel._busy.add("migration_restore");
    panel._render();
    try {
      cur.last_restore = await panel._ws(wsCmd(WS, "MIGRATION_RESTORE", "unihome/migration_restore"), { backup_id: id });
      cur.dry_run = null;
      cur.plan = await panel._ws(wsCmd(WS, "MIGRATION_SCAN", "unihome/migration_scan"), { sources });
      cur.backups = await panel._ws(wsCmd(WS, "MIGRATION_BACKUPS", "unihome/migration_backups"), {});
      panel._toast(panel.t ? panel.t.saved : "Restored");
    } finally {
      panel._busy.delete("migration_restore");
    }
    return panel._render();
  }

  if (fn === "export") {
    const id = ds.id;
    if (!id) return;
    const payload = await panel._ws(wsCmd(WS, "MIGRATION_EXPORT", "unihome/migration_export"), { backup_id: id });
    if (payload) downloadJson(`${id}.json`, payload);
    return;
  }

  if (fn === "delete") {
    const id = ds.id;
    if (!id) return;
    const s = loc(panel._effLang ? panel._effLang() : panel.lang);
    if (typeof window !== "undefined" && typeof window.confirm === "function" && !window.confirm(s.delete_confirm)) return;
    await panel._ws(wsCmd(WS, "MIGRATION_DELETE", "unihome/migration_delete"), { backup_id: id });
    cur.backups = await panel._ws(wsCmd(WS, "MIGRATION_BACKUPS", "unihome/migration_backups"), {});
    return panel._render();
  }

  if (fn === "import") {
    const raw = (d.import_json || "").trim();
    if (!raw) return;
    panel._busy.add("migration_import");
    panel._render();
    try {
      await panel._ws(wsCmd(WS, "MIGRATION_IMPORT", "unihome/migration_import"), { data: raw });
      delete d.import_json;
      cur.backups = await panel._ws(wsCmd(WS, "MIGRATION_BACKUPS", "unihome/migration_backups"), {});
      panel._toast(panel.t ? panel.t.saved : "Imported");
    } finally {
      panel._busy.delete("migration_import");
    }
    return panel._render();
  }
}
