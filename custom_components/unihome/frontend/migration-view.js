// Lazy-loaded migration and rollback assistant + system optimizer view.
import { busyCall, copyText, esc as _esc, isZhLang, lazyDraft, swRow, useCss } from "./view-utils.js";

import { SOURCES, loc, boolOpt, sameSourceList, evaluateRefs, SRC_ZH, MATCH_REASON_ZH, CONFLICT_REASON_ZH, UNSCANNED_REASON_ZH, REF_TYPE_ZH } from "./migration-i18n.js";

const MIG_CSS = `
.mig-page{font-variant-numeric:tabular-nums;min-inline-size:0;max-inline-size:100%}
.mig-page .card,.mig-page .banner,.mig-page .row,.mig-page .name,.mig-page .form-grid,.mig-page .field{min-inline-size:0;max-inline-size:100%}
.mig-page>article.card:not(:last-child){margin-bottom:16px}
.mig-page .card>p.muted{margin:0 0 14px;font-size:13px}
.mig-page .card:hover{border-color:color-mix(in oklab,var(--uh-pri) 38%,var(--uh-div))}
.mig-page .banner{margin-bottom:12px;border:1px solid var(--uh-div)}
.mig-page .banner.warn{border-color:color-mix(in oklab,var(--uh-warn) 28%,var(--uh-div))}
.mig-page code{overflow-wrap:anywhere;word-break:break-word}
.mig-src{padding:14px 16px;cursor:pointer;background:color-mix(in oklab,var(--uh-s2) 34%,var(--uh-s1));border:1px solid var(--uh-div);transition:border-color .16s ease,background .16s ease,opacity .16s ease;min-inline-size:0;max-inline-size:100%}
.mig-src.on{border-color:color-mix(in oklab,var(--uh-pri) 48%,var(--uh-div));background:color-mix(in oklab,var(--uh-pri) 6%,var(--uh-s1))}
.mig-src.off{opacity:.62}
.mig-sources{grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
@media(max-width:900px){.mig-sources{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:600px){.mig-sources{grid-template-columns:minmax(0,1fr)}}
.mig-page .kv-rows .kv{padding:6px 0;gap:8px}
.mig-page .kv-rows .kv>span:first-child{white-space:nowrap;flex-shrink:0}
.opt-tabs{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px}
.mig-page .opt-kpis{grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
.mig-page .opt-kpis .tile{padding:14px 12px;gap:10px}
.mig-page .opt-kpis .tile .ic{width:40px;height:40px;border-radius:10px}
.mig-page .opt-kpis .tile .n{font-size:clamp(1.125rem,11.5cqi,1.625rem)}
.mig-page .opt-kpis .tile .n.opt-n-sm{font-size:clamp(.875rem,8.6cqi,1.125rem);line-height:1.25;letter-spacing:-.01em;font-variant-numeric:normal}
.mig-page .opt-kpis .tile .l{font-size:12px}
@container(max-width:760px){.mig-page .opt-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}}
@container(max-width:390px){.mig-page .opt-kpis{grid-template-columns:minmax(0,1fr)}}
.opt-pills{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
.opt-code{margin:8px 0 0;padding:10px 12px;border-radius:10px;background:color-mix(in oklab,var(--uh-s2) 65%,var(--uh-s0));border:1px solid var(--uh-div);font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;line-height:1.45;overflow-x:auto;scrollbar-width:thin;white-space:pre}
@media (max-width:640px){.mig-page .gd,.mig-page .form-grid{grid-template-columns:minmax(0,1fr)}.mig-page .card>h2{flex-wrap:wrap;row-gap:6px}.mig-page .card>h2 .acts{width:100%;flex-wrap:wrap;justify-content:flex-start;gap:6px}.mig-page .row{gap:8px}.mig-page .row .acts{justify-content:flex-start}.mig-page .btn{white-space:nowrap}}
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

function renderKpi(icon, cls, num, label, esc, numCls = "") {
  return `<div class="card tile">
    <div class="ic ${cls}">${icon}</div>
    <div><div class="n ${numCls || "num"}">${esc(num)}</div><div class="l">${esc(label)}</div></div>
  </div>`;
}

function renderSources(plan, d, s, esc, isZh) {
  const bySrc = (plan && plan.by_source) || {};
  const selected = Array.isArray(d.sources) ? new Set(d.sources) : null;
  return `<article class="card">
    <h2><span>${esc(s.sources_title)}</span><span class="sp"></span>
      <button type="button" class="btn sm${!selected ? " pri" : ""}" data-a="lazy" data-mod="migration" data-fn="src_all">${esc(s.all_sources)}</button>
    </h2>
    <div class="grid mig-sources">${SOURCES.map((src) => {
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

function renderPreview(plan, st, refState, d, s, icon, esc, isZh) {
  const dryRun = st.dry_run || null;
  const lastApply = st.last_apply || null;
  const lastRestore = st.last_restore || null;
  const matches = (plan && plan.matches) || [];
  const cross = (plan && plan.cross_domain) || [];
  const { items: refs, preservedCount, needsManualCount, unscanned } = refState;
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

  const subFold = (key, title, body, defOpen) => `<details class="sub-card" data-bind="lazy.migration.${key}" ${(d[key] !== undefined ? d[key] : defOpen) ? "open" : ""}><summary><span>${title}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="sub-card-body">${body}</div></details>`;

  return `<article class="card">
    <h2>${icon("text-box-outline", 20)}<span>${esc(s.preview_title)}</span><span class="sp"></span>
      ${dryRun ? `<span class="pill pri">${esc(s.dry_badge || "DRY-RUN")}</span>` : ""}
    </h2>
    ${!hasContent ? `<div class="empty" style="padding:24px 16px"><p>${esc(plan ? s.preview_empty : s.no_scan)}</p></div>` : `
      ${alreadyMigrated ? `<div class="banner">${icon("check", 18)}<div><b>${esc(s.already_migrated)}</b>${alreadyCount ? ` <span class="pill ok num">${esc(alreadyCount)}</span>` : ""}</div></div>` : ""}
      ${conflicts.length ? `<div class="banner warn">${icon("alert-outline", 18)}<div><b>${esc(s.conflicts_title)} (${conflicts.length})</b><div style="margin-top:6px;display:grid;gap:4px">${conflicts.slice(0, 20).map((c) => `<div><code>${esc(c.entity_id || "")}</code> · <span class="cat-tag">${esc(fmtConflictReason(c.reason, isZh))}</span> <span class="muted">${esc(c.occupant_platform || "")} ${c.occupant_unique_id ? `(${esc(c.occupant_unique_id)})` : ""}</span></div>`).join("")}</div></div></div>` : ""}
      ${cross.length ? `<div class="banner warn">${icon("alert-outline", 18)}<div><b>${esc(s.cross_list)} (${cross.length})</b><div style="margin-top:6px;display:grid;gap:4px">${cross.slice(0, 20).map((c) => `<div><code>${esc(c.source_entity_id)}</code> → <code>${esc(c.target_entity_id)}</code> <span class="muted">(${esc(c.source_domain)} → ${esc(c.target_domain)})</span></div>`).join("")}</div></div></div>` : ""}
      ${refs.length ? subFold("open_refs", `${esc(s.ref_list)} (${refs.length} · ${esc(s.preserved)} ${preservedCount} / ${esc(s.needs_manual)} ${needsManualCount})`, refs.slice(0, 30).map((r) => `<div class="row">
        <div class="name"><b><code>${esc(r.entity_id || r.device_id || "")}</code></b>${r.ref_type && r.ref_type !== "entity_id" ? ` <span class="cat-tag">${esc(fmtRefType(r.ref_type, isZh))}</span>` : ""}<small>${(r.locations || []).map((l) => `${esc(l.file)} ×${esc(l.count)}`).join(" · ")}</small></div>
        <span class="pill ${r.category === "preserved" ? "ok" : "warn"}">${esc(r.category === "preserved" ? s.preserved : s.needs_manual)}</span>
      </div>`).join(""), true) : ""}
      ${unscanned.length ? subFold("open_unscanned", `${esc(s.unscanned)} (${unscanned.length})`, unscanned.slice(0, 30).map((u) => `<div class="row">
        <div class="name"><b><code>${esc(u.file || "")}</code></b></div>
        <span class="pill warn">${esc(fmtUnscannedReason(u.reason, isZh))}</span>
      </div>`).join(""), true) : ""}
      ${matches.length ? subFold("open_matches", `${esc(s.handovers)} (${matches.length})`, matches.slice(0, 40).map((m) => `<div class="row">
        <div class="name"><b><code>${esc(m.source_entity_id)}</code></b><small>← <code>${esc(m.target_entity_id)}</code> · <span class="cat-tag">${esc(fmtMatchReason(m.match_reason, isZh))}</span></small></div>
        <span class="pill ok">${esc(m.source_platform)}</span>
      </div>`).join(""), matches.length <= 12) : ""}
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
    <details class="sub-card" style="margin-top:12px"${(d.import_json || "").trim() ? " open" : ""}>
      <summary><span>${esc(s.import_title)}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary>
      <div class="sub-card-body">
        <div class="field">
          <textarea rows="3" data-bind="lazy.migration.import_json" placeholder="${esc(s.import_ph)}" aria-label="${esc(s.import_title)}" spellcheck="false">${esc(d.import_json || "")}</textarea>
        </div>
        <div class="acts" style="margin-top:8px">
          <button type="button" class="btn sm" data-a="lazy" data-mod="migration" data-fn="import" ${isImp || !(d.import_json || "").trim() ? "disabled" : ""}>${icon("arrow-up", 14)}${esc(s.import_btn)}</button>
        </div>
      </div>
    </details>
  </article>`;
}

function fmtMb(v) {
  return v != null && Number.isFinite(Number(v)) ? `${Number(v).toFixed(1)} MB` : "–";
}

function fmtRuntimeKind(kind, s) {
  if (kind === "haos") return s.opt_runtime_haos;
  if (kind === "container") return s.opt_runtime_container;
  return s.opt_runtime_native;
}

function resolveOptTarget(it) {
  const id = it?.id || "";
  const guide = it?.target_guide || (id === "mcp_sidecar_offload" ? "mcp_sidecar" : id === "voice_pipeline_slim" ? "voice_pipeline_slim" : "");
  const subtab = it?.target_subtab || (id === "migrate_xiaomi_ecosystems" ? "migrate" : guide ? "optimizer" : "");
  const view = it?.target_view || (subtab || guide ? "migrate" : "ecosystems");
  return { view, subtab, guide };
}

function focusGuideElement(panel, guideId) {
  if (!guideId || !panel?.shadowRoot) return false;
  const nodes = panel.shadowRoot.querySelectorAll("details[data-guide-id]");
  const el = Array.from(nodes).find((n) => n.getAttribute("data-guide-id") === guideId);
  if (!el) return false;
  el.open = true;
  if (typeof el.scrollIntoView === "function") el.scrollIntoView({ behavior: "smooth", block: "center" });
  const prevOutline = el.style.outline;
  el.style.outline = "2px solid var(--uh-pri, #2563eb)";
  el.style.outlineOffset = "2px";
  setTimeout(() => { el.style.outline = prevOutline; el.style.outlineOffset = ""; }, 1800);
  return true;
}

function renderOptimizerTab(st, d, busy, s, icon, esc, isZh, panel) {
  const opt = st.optimizer || null;
  const isBusy = busy && (busy.has("opt_scan") || busy.has("opt_apply") || busy.has("opt_cfg"));
  const mem = (opt && opt.memory) || {};
  const storage = (opt && opt.storage) || {};
  const autoTrim = (opt && opt.auto_trim) || {};
  const lastTrim = st.last_opt_trim || null;
  const lastPurge = st.last_opt_purge || null;

  const autoEnabled = d.opt_auto_trim !== undefined ? !!d.opt_auto_trim : (autoTrim.auto_trim_enabled !== false);
  const intervalH = d.opt_interval_h !== undefined ? Number(d.opt_interval_h) : Number(autoTrim.trim_interval_hours || 6);

  const redundant = (opt && Array.isArray(opt.redundant_entries) && opt.redundant_entries) || [];
  const idle = (opt && Array.isArray(opt.idle_entries) && opt.idle_entries) || [];
  const disabled = (opt && Array.isArray(opt.disabled_entries) && opt.disabled_entries) || [];
  const prot = (opt && Array.isArray(opt.protected_entries) && opt.protected_entries) || [];
  const guides = (opt && Array.isArray(opt.guides) && opt.guides) || [];
  const stubs = (opt && Array.isArray(opt.override_stubs) && opt.override_stubs) || [];
  const unusedCc = (opt && Array.isArray(opt.unused_custom_components) && opt.unused_custom_components) || [];
  const takeover = (opt && Array.isArray(opt.takeover_plan) && opt.takeover_plan) || [];
  const iohub = (opt && opt.rust_io_hub) || null;
  const safeCount = Number(opt?.recommended_safe_count || 0);
  const heavy = Array.isArray(mem.heavy_modules) ? mem.heavy_modules : [];

  const orphEnts = Number(storage.deleted_entities_orphan || 0);
  const totEnts = Number(storage.deleted_entities_total || 0);
  const orphDevs = Number(storage.deleted_devices_orphan || 0);
  const totDevs = Number(storage.deleted_devices_total || 0);

  const entryRow = (item, actionFn, btnLabel, badgeCls, badgeText) => `<div class="row">
    <div class="name">
      <b>${esc(item.title || item.domain || "")} <code>${esc(item.domain || "")}</code></b>
      <small>${esc(item.reason || "")}</small>
    </div>
    <div class="acts">
      <span class="pill ${badgeCls}">${esc(badgeText)}</span>
      <button type="button" class="btn sm${actionFn === "opt_enable" ? " pri" : ""}" data-a="lazy" data-mod="migration" data-fn="${esc(actionFn)}" data-id="${esc(item.entry_id || "")}" ${isBusy ? "disabled" : ""}>${esc(btnLabel)}</button>
    </div>
  </div>`;

  return `<article class="card">
    <h2>${icon("server-network", 20)}<span>${esc(s.opt_title)}</span>
      ${opt ? `<span class="pill pri">${esc(fmtRuntimeKind(mem.runtime_kind, s))}</span>` : ""}
      <span class="sp"></span>
      <span class="acts">
        <button type="button" class="btn sm" data-a="lazy" data-mod="migration" data-fn="opt_scan" ${isBusy ? "disabled" : ""}>${icon("refresh", 14, busy && busy.has("opt_scan") ? "spin" : "")}${esc(s.opt_rescan)}</button>
        <button type="button" class="btn sm" data-a="lazy" data-mod="migration" data-fn="opt_trim" ${isBusy ? "disabled" : ""}>${icon("flash", 14)}${esc(s.opt_trim_btn)}</button>
        <button type="button" class="btn sm pri" data-a="lazy" data-mod="migration" data-fn="opt_apply_safe" ${isBusy ? "disabled" : ""}>${icon("check", 14)}${esc(s.opt_apply_safe_btn)}${safeCount ? ` (${safeCount})` : ""}</button>
      </span>
    </h2>
    <p class="muted">${esc(s.opt_hint)}</p>
    ${lastTrim ? `<div class="banner">${icon("check", 18)}<div><b>${esc(s.opt_freed_msg.replace("{freed}", String(lastTrim.freed_mb ?? 0)).replace("{before}", String(lastTrim.rss_before_mb ?? "–")).replace("{after}", String(lastTrim.rss_after_mb ?? "–")).replace("{alloc}", String(lastTrim.allocator_info?.allocator || "unknown")))}</b></div></div>` : ""}
    ${!opt ? `<div class="empty" style="padding:20px 16px"><p>${esc(s.opt_not_scanned)}</p></div>` : `
      ${opt.esphome_mdns_warning ? `<div class="banner warn">${icon("alert-outline", 18)}<div>${esc(s.opt_esphome_warn)}</div></div>` : ""}
      <div class="grid g4 opt-kpis" style="margin-bottom:14px">
        ${renderKpi(icon("server-network", 20), "", fmtMb(mem.rss_mb), s.opt_rss, esc)}
        ${renderKpi(icon("timer-outline", 20), Number(mem.swap_mb || 0) > 0 ? "warn" : "", fmtMb(mem.swap_mb), s.opt_swap, esc)}
        ${renderKpi(icon("cog-outline", 20), "", mem.threads ?? "–", s.opt_threads, esc)}
        ${renderKpi(icon("flash", 20), "ok", `${mem.python_alloc || "pymalloc"} / ${mem.c_allocator || "unknown"}`, s.opt_alloc, esc, "opt-n-sm")}
      </div>
      ${iohub ? `<div style="margin-bottom:10px"><span class="muted" style="font-size:12.5px">${esc(s.opt_iohub_title)}:</span><div class="opt-pills"><span class="pill ${iohub.active ? "ok" : ""}">${iohub.active ? "ACTIVE" : "IDLE"}</span><span class="pill num">ESPHome: ${esc(iohub.esphome_conns ?? 0)}</span><span class="pill num">HCI Taps: ${esc(iohub.hci_taps ?? 0)}</span>${iohub.mqtt_conns ? `<span class="pill num">MQTT: ${esc(iohub.mqtt_conns)}</span>` : ""}${iohub.tcp_conns ? `<span class="pill num">TCP: ${esc(iohub.tcp_conns)}</span>` : ""}${iohub.udp_conns ? `<span class="pill num">UDP: ${esc(iohub.udp_conns)}</span>` : ""}${iohub.ws_conns ? `<span class="pill num">WS: ${esc(iohub.ws_conns)}</span>` : ""}<span class="pill num">BLE Filtered/Dedup: ${esc((iohub.ble_dropped_filter || 0) + (iohub.ble_dropped_dedup || 0))}</span><span class="pill num">Bridge-Only: ${esc(iohub.bridge_only_count ?? 0)}</span></div></div>` : ""}
      <div>
        <span class="muted" style="font-size:12.5px">${esc(s.opt_heavy)}:</span>
        <div class="opt-pills">${heavy.length ? heavy.map((m) => `<span class="pill"><code>${esc(m)}</code></span>`).join("") : `<span class="muted">${esc(s.opt_heavy_none)}</span>`}</div>
      </div>
    `}
  </article>
  ${opt ? `<article class="card">
    <h2>${icon("flash", 20)}<span>${esc(s.opt_takeover_title)}</span><span class="sp"></span><span class="pill num">${takeover.length}</span></h2>
    ${takeover.length ? takeover.map((it) => {
      const tgt = resolveOptTarget(it);
      const navBtn = (tgt.guide || tgt.subtab || tgt.view === "migrate")
        ? `<button type="button" class="btn sm" data-a="lazy" data-mod="migration" data-fn="opt_goto" data-view="${esc(tgt.view)}" data-tab="${esc(tgt.subtab)}" data-guide="${esc(tgt.guide)}">${esc(s.opt_go_btn)}</button>`
        : `<button type="button" class="btn sm" data-a="nav" data-p="${esc(tgt.view)}">${esc(s.opt_go_btn)}</button>`;
      return `<div class="row"><div class="name"><b>${esc(isZh ? (it.title_zh || it.title) : it.title)}</b><small>${esc(isZh ? (it.description_zh || it.description) : it.description)}</small></div><div class="acts">${it.estimated_mb ? `<span class="pill">${esc(`~${it.estimated_mb} MB`)}</span>` : ""}<span class="pill ${it.safe ? "ok" : "warn"}">${esc(it.safe ? s.opt_safe_badge : s.opt_unsafe_badge)}</span>${it.action_kind === "apply" ? `<button type="button" class="btn sm pri" data-a="lazy" data-mod="migration" data-fn="opt_action" data-payload="${esc(JSON.stringify(it.apply_payload || {}))}" ${isBusy ? "disabled" : ""}>${esc(s.opt_apply_btn)}</button>` : navBtn}</div></div>`;
    }).join("") : `<div class="empty" style="padding:14px"><p>${esc(s.opt_takeover_none)}</p></div>`}
    ${stubs.length ? `<details class="sub-card" style="margin-top:12px" open><summary><span>${esc(s.opt_stubs_title)}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="sub-card-body">${stubs.map((sb) => `<div class="row"><div class="name"><b><code>${esc(sb.domain)}</code></b></div><div class="acts"><span class="pill ${sb.installed ? "ok" : (sb.conflict_custom ? "warn" : "")}">${esc(sb.installed ? (isZh ? "已安装" : "Installed") : (sb.conflict_custom ? (isZh ? "已有自定义" : "Custom Dir") : (isZh ? "未安装" : "Not Installed")))}</span>${!sb.conflict_custom ? (sb.installed ? `<button type="button" class="btn sm" data-a="lazy" data-mod="migration" data-fn="opt_action" data-payload="${esc(JSON.stringify({ remove_stub_domains: [sb.domain] }))}" ${isBusy ? "disabled" : ""}>${esc(s.opt_stub_remove)}</button>` : `<button type="button" class="btn sm pri" data-a="lazy" data-mod="migration" data-fn="opt_action" data-payload="${esc(JSON.stringify({ install_stub_domains: [sb.domain] }))}" ${isBusy ? "disabled" : ""}>${esc(s.opt_stub_install)}</button>`) : ""}</div></div>`).join("")}</div></details>` : ""}
    ${unusedCc.length ? `<details class="sub-card" style="margin-top:12px" open><summary><span>${esc(s.opt_unused_cc_title)} (${unusedCc.length})</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="sub-card-body">${unusedCc.map((c) => `<div class="row"><div class="name"><b>${esc(c.name || c.domain)} <code>${esc(c.domain)}</code></b><small>${esc(c.version ? `v${c.version} · ` : "")}${esc(`${c.size_kb ?? 0} KB`)}</small></div><div class="acts"><button type="button" class="btn sm" data-a="lazy" data-mod="migration" data-fn="opt_action" data-payload="${esc(JSON.stringify({ archive_custom_components: [c.domain] }))}" ${isBusy ? "disabled" : ""}>${esc(s.opt_archive_btn)}</button></div></div>`).join("")}</div></details>` : ""}
  </article>
  <article class="card">
    <h2>${icon("delete-outline", 20)}<span>${esc(s.opt_reg_title)}</span><span class="sp"></span>
      <button type="button" class="btn sm pri" data-a="lazy" data-mod="migration" data-fn="opt_purge" ${isBusy || (orphEnts === 0 && orphDevs === 0) ? "disabled" : ""}>${icon("delete-outline", 14)}${esc(s.opt_purge_btn)}</button>
    </h2>
    ${lastPurge ? `<div class="banner">${icon("check", 18)}<div><b>${esc(s.opt_purged_msg.replace("{ents}", String(lastPurge.purged_entities ?? 0)).replace("{devs}", String(lastPurge.purged_devices ?? 0)))}</b></div></div>` : ""}
    <div class="kv-rows">
      <div class="kv"><span>${esc(s.opt_del_ents)}</span><span class="num ${orphEnts ? "warn" : "ok"}">${esc(`${orphEnts} / ${totEnts}`)}</span></div>
      <div class="kv"><span>${esc(s.opt_del_devs)}</span><span class="num ${orphDevs ? "warn" : "ok"}">${esc(`${orphDevs} / ${totDevs}`)}</span></div>
      <div class="kv"><span>${esc(s.opt_ent_reg_sz)}</span><span class="num">${esc(fmtMb(storage.entity_registry_mb))}</span></div>
      <div class="kv"><span>${esc(s.opt_db_sz)}</span><span class="num">${esc(fmtMb(storage.recorder_db_mb))}</span></div>
      <div class="kv"><span>${esc(s.opt_hacs_res)}</span><span class="num">${esc(storage.hacsfiles_count ?? 0)}</span></div>
    </div>
  </article>
  <article class="card">
    <h2>${icon("devices", 20)}<span>${esc(s.opt_redundant_title)}</span><span class="sp"></span><span class="pill num">${redundant.length}</span></h2>
    ${redundant.length ? redundant.map((it) => entryRow(it, "opt_disable", s.opt_disable_btn, it.safe ? "ok" : "warn", it.safe ? s.opt_safe_badge : s.opt_unsafe_badge)).join("") : `<div class="empty" style="padding:14px"><p>${esc(s.opt_redundant_none)}</p></div>`}
  </article>
  <article class="card">
    <h2>${icon("information-outline", 20)}<span>${esc(s.opt_idle_title)}</span><span class="sp"></span><span class="pill num">${idle.length}</span></h2>
    ${idle.length ? idle.map((it) => entryRow(it, "opt_disable", s.opt_disable_btn, "ok", s.opt_safe_badge)).join("") : `<div class="empty" style="padding:14px"><p>${esc(s.opt_idle_none)}</p></div>`}
  </article>
  <article class="card">
    <h2>${icon("undo", 20)}<span>${esc(s.opt_disabled_title)}</span><span class="sp"></span><span class="pill num">${disabled.length}</span></h2>
    ${disabled.length ? disabled.map((it) => entryRow({ ...it, reason: `${it.entity_count ?? 0} ${s.ent_unit}` }, "opt_enable", s.opt_enable_btn, "warn", "disabled")).join("") : `<div class="empty" style="padding:14px"><p>${esc(s.opt_disabled_none)}</p></div>`}
    ${prot.length ? `<details class="sub-card" style="margin-top:12px"><summary><span>${esc(s.opt_protected_title)} (${prot.length})</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="sub-card-body">${prot.map((p) => `<div class="row"><div class="name"><b>${esc(p.title || p.domain || "")} <code>${esc(p.domain || "")}</code></b><small>${esc(p.reason || "")}</small></div><span class="pill ok num">${esc(p.entity_count ?? 0)}</span></div>`).join("")}</div></details>` : ""}
  </article>` : ""}
  <article class="card">
    <h2>${icon("timer-outline", 20)}<span>${esc(s.opt_auto_title)}</span></h2>
    <div class="form-grid" style="margin-bottom:12px">
      ${swRow(`data-bind="lazy.migration.opt_auto_trim"`, autoEnabled, s.opt_auto_enable, esc)}
      <label class="field"><span>${esc(s.opt_auto_interval)}</span><input type="number" min="1" max="168" data-bind="lazy.migration.opt_interval_h" value="${esc(Number.isFinite(intervalH) && intervalH >= 1 ? intervalH : 6)}"></label>
    </div>
    <div class="card-foot">
      <button type="button" class="btn sm pri" data-a="lazy" data-mod="migration" data-fn="opt_save_cfg" ${isBusy ? "disabled" : ""}>${esc(s.opt_save_cfg)}</button>
    </div>
  </article>
  ${guides.length ? `<article class="card">
    <h2>${icon("console", 20)}<span>${esc(s.opt_guides_title)}</span></h2>
    ${guides.map((g, idx) => `<details class="sub-card" data-guide-id="${esc(g.id || "")}"${g.applicable ? " open" : ""}><summary><span>${esc((isZh && g.title_zh) || g.title || "")}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="sub-card-body">
      <p class="muted" style="margin:0 0 8px">${esc((isZh && g.description_zh) || g.description || "")}</p>
      <pre class="opt-code"><code>${esc(g.snippet || "")}</code></pre>
      <div class="acts" style="margin-top:8px"><button type="button" class="btn sm" data-a="lazy" data-mod="migration" data-fn="opt_copy" data-idx="${idx}">${esc(s.opt_copy)}</button></div>
    </div></details>`).join("")}
  </article>` : ""}`;
}


function renderSwitchAsXCard(st, d, busy, s, icon, esc, isZh) {
  const saxRes = st.sax_res || null;
  const saxScan = (saxRes && saxRes.scan) || st.sax_scan || null;
  const saxBusy = !!(busy && busy.has("sax"));
  const items = Array.isArray(saxScan?.items) ? saxScan.items : [];
  const dups = Array.isArray(saxScan?.duplicates) ? saxScan.duplicates : [];
  const migratable = items.filter((it) => it && it.migratable);
  const keepMap = (d && d.sax_keep && typeof d.sax_keep === "object") ? d.sax_keep : {};
  const unresolvedSplit = dups.some((g) => g.kind === "active_split_brain" && !keepMap[g.source_entity_id] && !g.canonical_entry_id);

  const dupHtml = dups.filter((g) => g.kind === "active_split_brain").map((g) => {
    const chosen = keepMap[g.source_entity_id] || g.canonical_entry_id || "";
    const btns = (g.active_entry_ids || g.entry_ids || []).map((eid) => {
      const hit = items.find((x) => x.sax_entry_id === eid);
      const label = (hit && (hit.sax_light_entity_id || hit.sax_title)) || eid;
      const on = chosen === eid;
      return `<button type="button" class="chip ${on ? "on" : ""}" aria-pressed="${on}" data-a="lazy" data-mod="migration" data-fn="sax_pick" data-src="${esc(g.source_entity_id)}" data-eid="${esc(eid)}">${esc(label)}</button>`;
    }).join("");
    return `<div class="sub-card" style="margin-top:8px"><div class="sub-card-body">
      <div style="font-size:12.5px;margin-bottom:6px"><b>${isZh ? "重名包装冲突 — 请选择保留为主灯的实体" : "Duplicate Light Wrappers — Pick Canonical Winner"}:</b> <code>${esc(g.source_entity_id)}</code></div>
      <div class="chips">${btns}</div>
    </div></div>`;
  }).join("");

  const rowsHtml = items.slice(0, 24).map((it) => `<div class="row">
    <div class="name">
      <b><code>${esc(it.source_entity_id || "")}</code> → <code>${esc(it.sax_light_entity_id || "light.?")}</code></b>
      <small>${esc(it.sax_title || it.did || "")}${it.light_groups?.length ? ` · ${isZh ? "同步改写灯组" : "Light groups"}: ${esc(it.light_groups.join(", "))}` : ""}</small>
    </div>
    <span class="pill ${it.migratable ? "ok" : "warn"}">${esc(it.migratable ? (isZh ? "可无感直转" : "Ready") : (it.duplicate_kind || (it.target_exists ? "Target exists" : "Check")))}</span>
  </div>`).join("");

  return `<article class="card">
  <h2>${icon("lightbulb", 20)}<span>${isZh ? "Switch-as-X 开关转灯无感原地收编" : "Switch-as-X In-Place Light Migration"}</span><span class="sp"></span>
    <span class="acts">
      <button type="button" class="btn sm" data-a="lazy" data-mod="migration" data-fn="sax_scan" ${saxBusy ? "disabled" : ""}>${icon("magnify", 14, saxBusy ? "spin" : "")}${isZh ? "扫描 Switch-as-X" : "Scan Switch-as-X"}</button>
      <button type="button" class="btn sm pri" data-a="lazy" data-mod="migration" data-fn="sax_apply" ${saxBusy || !saxScan || (!migratable.length && !dups.length) || unresolvedSplit ? "disabled" : ""}>${icon("check", 14)}${isZh ? "一键原地收编为原生灯" : "Migrate In-Place"}</button>
    </span>
  </h2>
  <p class="muted">${isZh ? "将 Home Assistant 辅助元素 switch_as_x 包装出的 light.* 实体原地继承至 UniHome 原生灯实体（保留原 light entity_id、历史曲线、房间灯组引用并自动刷新 SmartCore HAP/Matter 网桥）。" : "Convert HA switch_as_x light.* wrappers into native UniHome lights in-place while preserving entity_ids, history, light groups, and SmartCore HAP/Matter bridges."}</p>
  ${saxScan ? `<div class="opt-pills" style="margin-bottom:8px">
    <span class="pill pri num">${isZh ? "发现包装器" : "Found"}: ${esc(items.length)}</span>
    <span class="pill ok num">${isZh ? "可直接迁移" : "Migratable"}: ${esc(migratable.length)}</span>
    ${dups.length ? `<span class="pill warn num">${isZh ? "重复包装组" : "Duplicates"}: ${esc(dups.length)}</span>` : ""}
  </div>${dupHtml}${rowsHtml || `<p class="muted" style="margin:6px 0 0">${isZh ? "当前未发现指向 UniHome 开关的 switch_as_x 灯包装器。" : "No switch_as_x light wrappers targeting UniHome switches found."}</p>`}` : ""}
  ${saxRes && saxRes.applied ? `<div class="banner ok" style="margin-top:10px">${icon("check", 16)}<span>${esc(isZh ? `已完成原地收编：迁移 ${(saxRes.migrated || []).length} 项，清理重复 ${(saxRes.removed_duplicates || []).length} 项，自动备份目录 ${saxRes.backup?.tag || "已创建"}` : `Migrated ${(saxRes.migrated || []).length} lights, cleaned ${(saxRes.removed_duplicates || []).length} duplicates.`)}</span></div>` : ""}
</article>`;
}

export function render({ data, busy, esc = _esc, icon, lang, draft, panel }) {
  const s = loc(lang);
  const isZh = isZhLang(lang);
  const cssHtml = useCss(panel, "data-uh-migration-css", MIG_CSS);
  const st = data || {};
  const d = draft || {};
  const tab = d.mig_tab === "optimizer" ? "optimizer" : "migrate";
  const tabChip = (id, lbl) => `<button type="button" role="tab" aria-selected="${tab === id}" class="chip ${tab === id ? "on" : ""}" data-a="lazy" data-mod="migration" data-fn="mig_tab" data-tab="${id}">${esc(lbl)}</button>`;
  const tabBar = `<div class="opt-tabs" role="tablist">${tabChip("migrate", s.tab_migrate)}${tabChip("optimizer", s.tab_optimizer)}</div>`;

  if (tab === "optimizer") {
    if (d.focus_guide && st.optimizer) {
      const targetGuide = d.focus_guide;
      delete d.focus_guide;
      setTimeout(() => { if (!panel?._dc && panel?.isConnected !== false) focusGuideElement(panel, targetGuide); }, 0);
    }
    return `${cssHtml}<div class="mig-page">${tabBar}${renderOptimizerTab(st, d, busy, s, icon, esc, isZh, panel)}</div>`;
  }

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
  const refPreserved = refState.items.length ? refState.preservedCount : (counts.references_preserved ?? 0);
  const refWarn = refState.items.length ? refState.needsManualCount : (counts.references_warn ?? 0);

  const noSources = Array.isArray(d.sources) && d.sources.length === 0;
  const pendingMatches = Number(counts.matched_entities || 0);
  return `${cssHtml}<div class="mig-page">${tabBar}
<article class="card">
  <h2>${icon("swap-horizontal", 20)}<span>${esc(s.title)}</span><span class="sp"></span>
    <span class="acts">
      <button type="button" class="btn sm pri" data-a="lazy" data-mod="migration" data-fn="scan" ${isBusy || noSources ? "disabled" : ""}>${icon("refresh", 14, busy && busy.has("migration_scan") ? "spin" : "")}${esc(s.scan)}</button>
      <button type="button" class="btn sm" data-a="lazy" data-mod="migration" data-fn="backup" ${isBusy || noSources || !plan ? "disabled" : ""}>${icon("shield-key-outline", 14)}${esc(s.backup_now)}</button>
    </span>
  </h2>
  <p class="muted">${esc(s.hint)}</p>
  <div class="grid g4 opt-kpis" style="margin-bottom:14px">
    ${renderKpi(icon("devices", 20), "", `${counts.matched_devices ?? 0}/${counts.source_devices ?? 0}`, s.devices, esc)}
    ${renderKpi(icon("check", 20), "ok", counts.matched_entities ?? 0, s.exact, esc)}
    ${renderKpi(icon("alert-outline", 20), counts.cross_domain ? "warn" : "", counts.cross_domain ?? 0, s.cross, esc)}
    ${renderKpi(icon("information-outline", 20), refWarn ? "warn" : "ok", `${refPreserved}/${refTotal}`, s.refs, esc)}
  </div>
  <div class="form-grid" style="gap:6px 18px;margin-bottom:12px">
    ${[
      ["backup", optBackup, s.opt_backup],
      ["rename_entity_ids", optRename, s.opt_rename],
      ["copy_metadata", optMeta, s.opt_meta],
      ["disable_source_entities", optDisEnt, s.opt_disable_ent],
      ["disable_source_entries", optDisEntry, s.opt_disable_entry],
    ].map(([k, on, lbl]) => swRow(`data-bind="lazy.migration.${k}"`, on, lbl, esc)).join("")}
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
${renderPreview(plan, st, refState, d, s, icon, esc, isZh)}
${renderSwitchAsXCard(st, d, busy, s, icon, esc, isZh)}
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
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function handleAction({ fn, ds, panel, WS }) {
  const s = panel._s;
  const d = lazyDraft(panel, "migration");
  const cur = (s.migration = s.migration || {});

  if (fn === "sax_pick") {
    const src = ds.src;
    const eid = ds.eid;
    if (!src || !eid) return;
    d.sax_keep = { ...(d.sax_keep || {}), [src]: eid };
    return panel._render();
  }
  if (fn === "sax_scan") {
    return busyCall(panel, "sax", async () => {
      const keepMap = (d.sax_keep && Object.keys(d.sax_keep).length) ? d.sax_keep : undefined;
      const res = await panel._ws(wsCmd(WS, "MIGRATE_SWITCH_AS_X", "unihome/migrate_switch_as_x"), {
        dry_run: true,
        ...(keepMap ? { keep_canonical_map: keepMap } : {}),
      });
      cur.sax_scan = (res && res.scan) || res;
      cur.sax_res = null;
    });
  }
  if (fn === "sax_apply") {
    return busyCall(panel, "sax", async () => {
      const keepMap = (d.sax_keep && Object.keys(d.sax_keep).length) ? d.sax_keep : undefined;
      const res = await panel._ws(wsCmd(WS, "MIGRATE_SWITCH_AS_X", "unihome/migrate_switch_as_x"), {
        dry_run: false,
        ...(keepMap ? { keep_canonical_map: keepMap } : {}),
      });
      cur.sax_res = res;
      cur.sax_scan = (res && res.scan) || cur.sax_scan;
      panel._toast?.(panel.t ? panel.t.saved : "Migrated");
    });
  }

  if (fn === "mig_tab") {
    const nextTab = ds.tab === "optimizer" ? "optimizer" : "migrate";
    d.mig_tab = nextTab;
    if (nextTab === "optimizer" && !cur.optimizer) {
      return busyCall(panel, "opt_scan", async () => {
        cur.optimizer = await panel._ws(wsCmd(WS, "SYSTEM_OPTIMIZER_SCAN", "unihome/system_optimizer_scan"), {});
      });
    }
    return panel._render();
  }

  if (fn === "opt_goto") {
    const guide = ds.guide || "";
    const nextTab = ds.tab || (guide ? "optimizer" : "");
    if (guide) {
      if (d.mig_tab !== "optimizer") {
        d.mig_tab = "optimizer";
        d.focus_guide = guide;
        if (!cur.optimizer) {
          return busyCall(panel, "opt_scan", async () => {
            cur.optimizer = await panel._ws(wsCmd(WS, "SYSTEM_OPTIMIZER_SCAN", "unihome/system_optimizer_scan"), {});
          });
        }
        return panel._render();
      }
      if (!focusGuideElement(panel, guide)) {
        const isZh = isZhLang(panel._effLang ? panel._effLang() : panel.lang);
        panel._toast?.(isZh ? `请在下方配置指南中查看「${guide}」` : `See configuration guide: ${guide}`);
      }
      return;
    }
    if (nextTab === "migrate" || nextTab === "optimizer") {
      d.mig_tab = nextTab;
      if (nextTab === "optimizer" && !cur.optimizer) {
        return busyCall(panel, "opt_scan", async () => {
          cur.optimizer = await panel._ws(wsCmd(WS, "SYSTEM_OPTIMIZER_SCAN", "unihome/system_optimizer_scan"), {});
        });
      }
      return panel._render();
    }
    if (ds.view) panel._go?.(ds.view);
    return;
  }

  if (fn === "opt_scan") {
    return busyCall(panel, "opt_scan", async () => {
      cur.optimizer = await panel._ws(wsCmd(WS, "SYSTEM_OPTIMIZER_SCAN", "unihome/system_optimizer_scan"), {});
    });
  }

  if (fn === "opt_trim") {
    return busyCall(panel, "opt_apply", async () => {
      const res = await panel._ws(wsCmd(WS, "SYSTEM_OPTIMIZER_APPLY", "unihome/system_optimizer_apply"), { trim_memory: true });
      cur.last_opt_trim = res?.trim_memory || null;
      cur.optimizer = await panel._ws(wsCmd(WS, "SYSTEM_OPTIMIZER_SCAN", "unihome/system_optimizer_scan"), {});
      panel._toast?.(panel.t ? panel.t.saved : "Done");
    });
  }

  if (fn === "opt_apply_safe" || fn === "opt_action") {
    let payload = { apply_recommended_safe: true };
    if (fn === "opt_action" && ds.payload) {
      try { payload = JSON.parse(ds.payload); } catch { payload = {}; }
    }
    return busyCall(panel, "opt_apply", async () => {
      const res = await panel._ws(wsCmd(WS, "SYSTEM_OPTIMIZER_APPLY", "unihome/system_optimizer_apply"), payload);
      if (res?.trim_memory) cur.last_opt_trim = res.trim_memory;
      cur.optimizer = await panel._ws(wsCmd(WS, "SYSTEM_OPTIMIZER_SCAN", "unihome/system_optimizer_scan"), {});
      const locStr = loc(panel._effLang ? panel._effLang() : panel.lang);
      panel._toast?.(res?.restart_required ? locStr.opt_restart_toast : (panel.t ? panel.t.saved : "Done"));
    });
  }

  if (fn === "opt_purge") {
    return busyCall(panel, "opt_apply", async () => {
      const res = await panel._ws(wsCmd(WS, "SYSTEM_OPTIMIZER_APPLY", "unihome/system_optimizer_apply"), { purge_deleted_registry: true });
      cur.last_opt_purge = res?.purge_deleted_registry || null;
      cur.optimizer = await panel._ws(wsCmd(WS, "SYSTEM_OPTIMIZER_SCAN", "unihome/system_optimizer_scan"), {});
      panel._toast?.(panel.t ? panel.t.saved : "Purged");
    });
  }

  if (fn === "opt_disable" || fn === "opt_enable") {
    const eid = ds.id;
    if (!eid) return;
    const key = fn === "opt_disable" ? "disable_entry_ids" : "enable_entry_ids";
    return busyCall(panel, "opt_apply", async () => {
      await panel._ws(wsCmd(WS, "SYSTEM_OPTIMIZER_APPLY", "unihome/system_optimizer_apply"), { [key]: [eid] });
      cur.optimizer = await panel._ws(wsCmd(WS, "SYSTEM_OPTIMIZER_SCAN", "unihome/system_optimizer_scan"), {});
      panel._toast?.(panel.t ? panel.t.saved : "Saved");
    });
  }

  if (fn === "opt_save_cfg") {
    const auto = d.opt_auto_trim !== undefined ? !!d.opt_auto_trim : (cur.optimizer?.auto_trim?.auto_trim_enabled !== false);
    const rawH = Number(d.opt_interval_h !== undefined ? d.opt_interval_h : (cur.optimizer?.auto_trim?.trim_interval_hours || 6));
    const hrs = Number.isFinite(rawH) ? Math.max(1, Math.min(168, Math.round(rawH))) : 6;
    return busyCall(panel, "opt_cfg", async () => {
      const res = await panel._ws(wsCmd(WS, "SYSTEM_OPTIMIZER_CONFIG", "unihome/system_optimizer_config"), {
        auto_trim_enabled: auto,
        trim_interval_hours: hrs,
      });
      if (cur.optimizer && res?.system_optimizer) cur.optimizer.auto_trim = res.system_optimizer;
      d.opt_auto_trim = auto;
      d.opt_interval_h = hrs;
      panel._toast?.(panel.t ? panel.t.saved : "Saved");
    });
  }

  if (fn === "opt_copy") {
    const idx = Number(ds.idx);
    const guides = cur.optimizer?.guides || [];
    const snip = guides[idx]?.snippet;
    if (snip) {
      const locStr = loc(panel._effLang ? panel._effLang() : panel.lang);
      await copyText(snip, panel, locStr.opt_copied);
    }
    return;
  }

  const noSources = Array.isArray(d.sources) && d.sources.length === 0;
  const sources = Array.isArray(d.sources) ? (d.sources.length ? d.sources : []) : null;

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
    if (noSources) return;
    return busyCall(panel, "migration_scan", async () => {
      cur.plan = await panel._ws(wsCmd(WS, "MIGRATION_SCAN", "unihome/migration_scan"), { sources });
      cur.backups = await panel._ws(wsCmd(WS, "MIGRATION_BACKUPS", "unihome/migration_backups"), {});
      cur.dry_run = null;
      cur.last_apply = null;
      cur.last_restore = null;
    });
  }

  if (fn === "backup") {
    if (noSources) return;
    return busyCall(panel, "migration_apply", async () => {
      await panel._ws(wsCmd(WS, "MIGRATION_BACKUP", "unihome/migration_backup"), {
        plan: activePlan,
        tag: optionsPayload.tag,
        ...(activeSources ? { sources: activeSources } : {}),
      });
      cur.backups = await panel._ws(wsCmd(WS, "MIGRATION_BACKUPS", "unihome/migration_backups"), {});
      panel._toast(panel.t ? panel.t.saved : "Saved");
    });
  }

  if (fn === "dry_run" || fn === "apply") {
    if (noSources) return;
    return busyCall(panel, "migration_apply", async () => {
      const res = await panel._ws(wsCmd(WS, "MIGRATION_APPLY", "unihome/migration_apply"), {
        ...optionsPayload,
        plan: activePlan,
        dry_run: fn === "dry_run",
      });
      if (fn === "dry_run") {
        cur.dry_run = res;
      } else {
        cur.last_apply = res;
        cur.last_restore = null;
        cur.dry_run = null;
        cur.plan = await panel._ws(wsCmd(WS, "MIGRATION_SCAN", "unihome/migration_scan"), { sources });
        cur.backups = await panel._ws(wsCmd(WS, "MIGRATION_BACKUPS", "unihome/migration_backups"), {});
        panel._toast(panel.t ? panel.t.saved : "Applied");
      }
    });
  }

  if (fn === "restore") {
    const id = ds.id;
    if (!id) return;
    return busyCall(panel, "migration_restore", async () => {
      cur.last_restore = await panel._ws(wsCmd(WS, "MIGRATION_RESTORE", "unihome/migration_restore"), { backup_id: id });
      cur.last_apply = null;
      cur.dry_run = null;
      cur.plan = await panel._ws(wsCmd(WS, "MIGRATION_SCAN", "unihome/migration_scan"), { sources });
      cur.backups = await panel._ws(wsCmd(WS, "MIGRATION_BACKUPS", "unihome/migration_backups"), {});
      panel._toast(panel.t ? panel.t.saved : "Restored");
    });
  }

  if (fn === "export") {
    const id = ds.id;
    if (!id) return;
    return busyCall(panel, "migration_export", async () => {
      const payload = await panel._ws(wsCmd(WS, "MIGRATION_EXPORT", "unihome/migration_export"), { backup_id: id });
      if (payload) downloadJson(`${id}.json`, payload);
    });
  }

  if (fn === "delete") {
    const id = ds.id;
    if (!id) return;
    const locStr = loc(panel._effLang ? panel._effLang() : panel.lang);
    if (typeof window !== "undefined" && typeof window.confirm === "function" && !window.confirm(locStr.delete_confirm)) return;
    return busyCall(panel, "migration_delete", async () => {
      await panel._ws(wsCmd(WS, "MIGRATION_DELETE", "unihome/migration_delete"), { backup_id: id });
      cur.backups = await panel._ws(wsCmd(WS, "MIGRATION_BACKUPS", "unihome/migration_backups"), {});
    });
  }

  if (fn === "import") {
    const raw = (d.import_json || "").trim();
    if (!raw) return;
    return busyCall(panel, "migration_import", async () => {
      await panel._ws(wsCmd(WS, "MIGRATION_IMPORT", "unihome/migration_import"), { data: raw });
      delete d.import_json;
      cur.backups = await panel._ws(wsCmd(WS, "MIGRATION_BACKUPS", "unihome/migration_backups"), {});
      panel._toast(panel.t ? panel.t.saved : "Imported");
    });
  }
}
