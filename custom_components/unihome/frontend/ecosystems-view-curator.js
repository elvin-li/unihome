// Ecosystems room/entity curator card and filter helpers.
import { bannerHtml, detailsBox, draftOr, swRow } from "./view-utils.js";
import { bf, bs, eb, ecoBox, renderHaCards } from "./ecosystems-view-ui.js";

export function mbCurrentFilter(cfg, d) {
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

export function collectAvailableAreas(data, d, ov) {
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

export function localizeRoomFlag(flag, isZh) {
  const f = String(flag || "").trim();
  const zh = {
    bilingual_detected_in_google_devices: "检测到英文设备",
    zh_detected_in_google_devices: "检测到中文设备",
    empty_area: "空房间",
    ambiguous_with_specific_bedrooms: "与细分卧室易混",
    home_level_area: "全屋区域",
    duplicate_name: "名称重复",
  };
  const en = {
    bilingual_detected_in_google_devices: "English Google devices",
    zh_detected_in_google_devices: "Chinese Google devices",
    empty_area: "Empty area",
    ambiguous_with_specific_bedrooms: "Ambiguous bedroom",
    home_level_area: "Home-level area",
    duplicate_name: "Duplicate name",
  };
  return (isZh ? zh[f] : en[f]) || f.replace(/_/g, " ");
}

export function localizeCuratorReason(reason, isZh) {
  const r = String(reason || "").trim();
  if (!r) return "";
  if (r.startsWith("unsupported_homekit_sensor_class")) {
    const cls = r.split(":")[1] || "";
    return isZh ? `HomeKit 暂不支持 (${cls || "传感"})` : `Unsupported HK sensor (${cls || "class"})`;
  }
  const zh = {
    primary_control: "主控核心设备",
    critical_power_guard: "常电防误关保护",
    light_group_prefer_individual: "单灯优先（避重复）",
    light_group_prefer_group: "灯组优先（收纳单灯）",
    light_group_keep_both: "灯组与单灯共存",
    appliance_power_switch: "家电辅助开关",
    safety_sensor: "安防传感",
    climate_sensor: "环境传感",
    security_domain_excluded: "门锁/安防域（默认隔离）",
    security_domain: "门锁/安防域",
    folded_into_parent: "已折叠至主设备",
    linked_to_parent: "已联动至主设备",
    disabled: "HA 已禁用",
    hidden: "HA 已隐藏",
    entity_category: "配置/诊断实体",
    orphaned_restored_entity: "失效残留实体",
    manual_override: "手动改写",
    not_supported_in_target: "目标生态暂不支持",
    room_prefix_duplicate: "精简房名前缀",
    accessory_mode_recommended: "建议独立配件模式",
  };
  const en = {
    primary_control: "Primary control",
    critical_power_guard: "Critical power guard",
    light_group_prefer_individual: "Prefer individual lights",
    light_group_prefer_group: "Prefer light group",
    light_group_keep_both: "Keep group & singles",
    appliance_power_switch: "Appliance power switch",
    safety_sensor: "Safety sensor",
    climate_sensor: "Climate sensor",
    security_domain_excluded: "Security domain (excluded)",
    security_domain: "Security domain",
    folded_into_parent: "Folded into parent",
    linked_to_parent: "Linked to parent",
    disabled: "Disabled in HA",
    hidden: "Hidden in HA",
    entity_category: "Config/diagnostic entity",
    orphaned_restored_entity: "Orphaned entity",
    manual_override: "Manual override",
    not_supported_in_target: "Unsupported in target",
    room_prefix_duplicate: "Strip room prefix",
    accessory_mode_recommended: "Accessory mode",
  };
  return (isZh ? zh[r] : en[r]) || r.replace(/_/g, " ");
}

export function renderCuratorCard(ov, d, busy, s, esc, icon, isZh = true) {
  const validTabs = ["homekit", "google_assistant", "matter_bridge"];
  let curView = ["rooms", ...validTabs].includes(d.cur_view) ? d.cur_view : "";
  if (!curView) {
    curView = (Number(d.cur_step) >= 2 && validTabs.includes(d.cur_tab)) ? d.cur_tab : "rooms";
  }
  const curTab = validTabs.includes(curView) ? curView : (validTabs.includes(d.cur_tab) ? d.cur_tab : "homekit");
  const ecoStep = [1, 2, 3].includes(Number(d.cur_substep))
    ? Number(d.cur_substep)
    : ([2, 3].includes(Number(d.cur_step)) ? Number(d.cur_step) : 1);
  const rmMode = d.cur_rm_mode === "all" ? "all" : "cards";
  const curBusy = busy && (busy.has("curator") || busy.has("curator_rm"));
  const spin = curBusy ? icon("refresh", 14, "spin") : "";
  const rmState = d.curator_rm || null;
  const audit = (rmState && rmState.audit) || {};
  const auditCounts = audit.counts || (ov && ov.room_hygiene_summary) || {};
  const rooms = (rmState && Array.isArray(rmState.rooms)) ? rmState.rooms : [];
  const plan = (d.curator_plan && d.curator_plan.target === curTab) ? d.curator_plan : null;
  const resBanner = d.curator_res || null;
  const overrides = (d.cur_overrides && typeof d.cur_overrides === "object") ? d.cur_overrides : {};
  const rmKey = (aid, field) => `cur_rm_${encodeURIComponent(String(aid || ""))}_${field}`;
  const rmRowVal = (r, field) => {
    const v = d[rmKey(r.area_id, field)];
    return v !== undefined ? v : (r[field] || r.ha_name || "");
  };
  const ggLang = draftOr(d, "cur_gg_lang", (rmState && rmState.google_room_lang) || (plan && plan.google_room_lang) || "detected");
  const hkLang = draftOr(d, "cur_hk_lang", (rmState && rmState.homekit_room_lang) || (plan && plan.homekit_room_lang) || "zh");
  const mtLang = draftOr(d, "cur_mt_lang", (rmState && rmState.matter_room_lang) || (plan && plan.matter_room_lang) || "ha");
  const curPrefs = (rmState && rmState.prefs) || (plan && plan.prefs) || null;
  const tabPrefs = (curPrefs && curPrefs[curTab] && typeof curPrefs[curTab] === "object") ? curPrefs[curTab] : null;
  const hkPrefixPolicy = draftOr(d, "cur_hk_prefix", (tabPrefs && tabPrefs.name_prefix_policy) || "strip_for_hk_keep_for_voice");
  const prefOr = (draftKey, prefKey, fallback) => (
    d[draftKey] !== undefined ? d[draftKey] : (tabPrefs && tabPrefs[prefKey] !== undefined ? tabPrefs[prefKey] : fallback)
  );
  const effOverrides = Object.keys(overrides).length
    ? overrides
    : ((tabPrefs && tabPrefs.overrides && typeof tabPrefs.overrides === "object") ? tabPrefs.overrides : {});

  const scopeField = curTab === "homekit" ? "homekit_room" : (curTab === "google_assistant" ? "google_room" : "matter_room");
  let scopeDirtyCount = 0;
  let allDirtyCount = 0;
  const mappedPairs = [];
  for (const r of rooms) {
    const ggV = rmRowVal(r, "google_room");
    const hkV = rmRowVal(r, "homekit_room");
    const mtV = rmRowVal(r, "matter_room");
    const scV = rmRowVal(r, scopeField);
    if (scV !== (r[scopeField] || r.ha_name || "")) scopeDirtyCount += 1;
    if (ggV !== (r.google_room || r.ha_name || "") || hkV !== (r.homekit_room || r.ha_name || "") || mtV !== (r.matter_room || r.ha_name || "")) {
      allDirtyCount += 1;
    }
    if (scV && r.ha_name && scV !== r.ha_name) {
      mappedPairs.push({ from: r.ha_name, to: scV });
    }
  }

  const renderTopTabs = () => `<div class="cur-tabs" role="tablist" focusgroup="tablist nomemory" aria-label="${esc(s.cur_title)}">
    ${[
      ["rooms", s.cur_tab_rooms],
      ["homekit", s.cur_tab_hk],
      ["google_assistant", s.cur_tab_google],
      ["matter_bridge", s.cur_tab_matter],
    ].map(([tid, lbl]) => `<button type="button" role="tab" id="cur-tab-${tid}" aria-selected="${curView === tid ? "true" : "false"}" ${curView === tid ? "focusgroupstart" : ""} data-a="lazy" data-mod="ecosystems" data-fn="cur_view" data-view="${tid}">${esc(lbl)}</button>`).join("")}
  </div>`;

  const unassignedList = Array.isArray(audit.unassigned_entities) ? audit.unassigned_entities : [];
  const suggestedAssigns = unassignedList.filter((u) => u && u.suggested_area_id);
  const nameMismatchList = Array.isArray(audit.name_area_mismatches) ? audit.name_area_mismatches : [];

  const renderRoomsBase = () => {
    const kpiHtml = `<div class="cur-kpi-grid">
      <div class="cur-kpi"><small>${esc(isZh ? "HA 区域底座" : "HA Areas")}</small><b>${esc(rooms.length || auditCounts.areas || 0)}</b></div>
      <div class="cur-kpi"><small>${esc(s.cur_unassigned)}</small><b style="color:${auditCounts.unassigned ? "var(--uh-warn)" : "var(--uh-ok)"}">${esc(auditCounts.unassigned ?? 0)}</b></div>
      <div class="cur-kpi"><small>${esc(s.cur_redundant)}</small><b style="color:${auditCounts.redundant_areas ? "var(--uh-warn)" : "var(--uh-ok)"}">${esc(auditCounts.redundant_areas ?? 0)}</b></div>
      <div class="cur-kpi"><small>${esc(s.cur_name_mismatch)}</small><b style="color:${auditCounts.name_mismatches ? "var(--uh-warn)" : "var(--uh-ok)"}">${esc(auditCounts.name_mismatches ?? 0)}</b></div>
    </div>`;

    const createAreaDrawer = detailsBox(
      "eco-details",
      "lazy.ecosystems.cur_create_open",
      !!(d.cur_create_open || d.cur_new_area_name),
      `${icon("plus", 15)}<span>${esc(s.cur_create_area)}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}`,
      `<div class="cur-create-row">
        ${bf(esc, s.cur_create_area, "cur_new_area_name", draftOr(d, "cur_new_area_name", ""), { ph: s.cur_new_area_ph })}
        ${bf(esc, s.cur_gg_room, "cur_new_area_gg", draftOr(d, "cur_new_area_gg", ""), { ph: s.cur_new_area_gg_ph })}
        <div>${eb("cur_area_create", esc(s.cur_create_area), { cls: "pri", ic: spin || icon("plus", 14), dis: curBusy })}</div>
      </div>`,
      "margin:8px 0",
    );

    const unassignedHtml = unassignedList.length
      ? detailsBox(
        "eco-details",
        "lazy.ecosystems.cur_unassigned_open",
        d.cur_unassigned_open !== false,
        `${icon("alert-circle-outline", 15)}<span>${esc(s.cur_unassigned)} (${esc(unassignedList.length)})</span><span class="sp"></span><span class="pill warn">${esc(unassignedList.length)}</span>${icon("chevron-down", 16, "chev")}`,
        rooms.length ? `
          ${suggestedAssigns.length ? `<div class="cur-drawer-bar">
            <span class="muted" style="font-size:12px">${esc(isZh ? `已按名称自动识别 ${suggestedAssigns.length} 项建议归属房间` : `Auto-matched ${suggestedAssigns.length} suggested room(s)`)}</span>
            ${eb("cur_area_assign_all", `${esc(s.cur_assign_all)} (${suggestedAssigns.length})`, { cls: "pri", ic: spin || icon("check", 14), dis: curBusy })}
          </div>` : ""}
          <div class="cur-assign-grid">${unassignedList.slice(0, 14).map((u) => {
            const eid = String(u.entity_id || "");
            const bindKey = `cur_assign_aid_${encodeURIComponent(eid)}`;
            const selAid = draftOr(d, bindKey, u.suggested_area_id || rooms[0].area_id || "");
            return `<div class="cur-assign-item">
              <div class="cur-assign-info">
                <div class="cur-assign-top">
                  <b title="${esc(u.name || eid)}">${esc(u.name || eid)}</b>
                  ${u.suggested_area_name ? `<span class="pill ok">${esc(isZh ? "建议" : "Match")}: ${esc(u.suggested_area_name)}</span>` : ""}
                </div>
                <code class="cur-eid" title="${esc(eid)}">${esc(eid)}</code>
              </div>
              <div class="cur-assign-act">
                <select aria-label="${esc(s.cur_assign_area)} ${esc(eid)}" data-bind="lazy.ecosystems.${esc(bindKey)}">${rooms.map((rm) => `<option value="${esc(rm.area_id)}"${rm.area_id === selAid ? " selected" : ""}>${esc(rm.ha_name)}</option>`).join("")}</select>
                ${eb("cur_area_assign", esc(s.cur_assign_area), { attrs: `data-eid="${esc(eid)}"`, dis: curBusy })}
              </div>
            </div>`;
          }).join("")}</div>` : `<p class="muted my6">${esc(isZh ? "请先在上方扫描或创建 HA 房间。" : "Create or scan HA areas above first.")}</p>`,
        "margin:8px 0",
      )
      : "";

    const mismatchHtml = nameMismatchList.length
      ? detailsBox(
        "eco-details",
        "lazy.ecosystems.cur_mismatch_open",
        !!d.cur_mismatch_open,
        `${icon("swap-horizontal", 15)}<span>${esc(s.cur_name_mismatch)} (${esc(nameMismatchList.length)})</span><span class="sp"></span><span class="pill warn">${esc(nameMismatchList.length)}</span>${icon("chevron-down", 16, "chev")}`,
        `<div class="cur-assign-grid">${nameMismatchList.slice(0, 10).map((m) => {
          const eid = String(m.entity_id || "");
          const curArea = String(m.assigned_area_name || m.current_area_name || "?");
          const tgtArea = String(m.name_mentions_area_name || m.suggested_area_name || "?");
          const tgtAid = String(m.name_mentions_area_id || m.suggested_area_id || "");
          return `<div class="cur-assign-item">
            <div class="cur-assign-info">
              <div class="cur-assign-top">
                <b title="${esc(m.name || eid)}">${esc(m.name || eid)}</b>
                <span class="pill warn">${esc(curArea)} → ${esc(tgtArea)}</span>
              </div>
              <code class="cur-eid" title="${esc(eid)}">${esc(eid)}</code>
            </div>
            <div class="cur-assign-act">
              ${tgtAid ? eb("cur_mismatch_fix", esc(s.cur_mismatch_fix), { cls: "pri", attrs: `data-eid="${esc(eid)}" data-aid="${esc(tgtAid)}"`, dis: curBusy }) : ""}
            </div>
          </div>`;
        }).join("")}</div>`,
        "margin:8px 0",
      )
      : "";

    const viewSwitchBar = rooms.length ? `<div class="row my6">
      <div class="name"><b style="font-size:13px">${esc(isZh ? "各 HA 房间在三大生态中的独立映射总览" : "Independent Room Targets per HA Area")}</b></div>
      <div class="acts">
        <div class="cur-seg" role="group" aria-label="${esc(isZh ? "展示方式" : "View mode")}">
          <button type="button" class="btn sm ${rmMode === "cards" ? "pri" : ""}" data-a="lazy" data-mod="ecosystems" data-fn="cur_rm_mode" data-mode="cards">${esc(isZh ? "房间总览卡" : "Room Cards")}</button>
          <button type="button" class="btn sm ${rmMode === "all" ? "pri" : ""}" data-a="lazy" data-mod="ecosystems" data-fn="cur_rm_mode" data-mode="all">${esc(isZh ? "三生态矩阵编辑" : "All-3 Matrix")}</button>
        </div>
      </div>
    </div>` : "";

    const renderHaCards = () => `<div class="cur-ha-grid">
      ${rooms.map((r) => {
        const aid = String(r.area_id || "");
        const hkV = rmRowVal(r, "homekit_room");
        const ggV = rmRowVal(r, "google_room");
        const mtV = rmRowVal(r, "matter_room");
        const flags = Array.isArray(r.flags) ? r.flags : [];
        const isEmpty = flags.includes("empty_area");
        const renaming = d.cur_rename_aid === aid;
        return `<div class="cur-ha-card ${flags.some((f) => f.includes("empty") || f.includes("ambiguous")) ? "dirty" : ""}">
          <div class="cur-ha-head">
            <div class="cur-rm-title">
              <b>${esc(r.ha_name)}</b>
              <span class="sp"></span>
              <span class="pill num">${esc(r.entity_count ?? 0)} ${esc(s.entities)}</span>
            </div>
            ${flags.length ? `<div class="cur-ha-flags">${flags.map((fl) => `<span class="pill ${fl.includes("empty") || fl.includes("ambiguous") ? "warn" : "pri"}">${esc(localizeRoomFlag(fl, isZh))}</span>`).join("")}</div>` : ""}
          </div>
          <div class="cur-eco-rows">
            ${[
              ["homekit", s.cur_tab_hk, "Apple", hkV],
              ["google_assistant", s.cur_tab_google, "Google", ggV],
              ["matter_bridge", s.cur_tab_matter, "Matter", mtV],
            ].map(([vid, ttl, lbl, val]) => `<button type="button" class="cur-eco-row${val && r.ha_name && val !== r.ha_name ? " is-custom" : ""}" title="${esc(ttl)}" data-a="lazy" data-mod="ecosystems" data-fn="cur_view" data-view="${vid}"><span>${esc(lbl)}</span><b title="${esc(val)}">${esc(val)}</b></button>`).join("")}
          </div>
          ${renaming ? `<div class="cur-ha-foot">
            <input type="text" aria-label="${esc(isZh ? "重命名房间" : "Rename room")}" data-bind="lazy.ecosystems.cur_rename_val" value="${esc(draftOr(d, "cur_rename_val", r.ha_name))}" style="flex:1;min-width:110px">
            ${eb("cur_area_rename_save", esc(s.save), { cls: "pri", attrs: `data-aid="${esc(aid)}"`, dis: curBusy })}
            ${eb("cur_area_rename_cancel", esc(isZh ? "取消" : "Cancel"))}
          </div>` : `<div class="cur-ha-foot">
            ${eb("cur_area_rename_open", esc(isZh ? "改名" : "Rename"), { attrs: `data-aid="${esc(aid)}" data-name="${esc(r.ha_name)}"`, dis: curBusy })}
            ${isEmpty ? eb("cur_area_delete", esc(s.cur_del_area), { cls: "danger-ghost", attrs: `data-aid="${esc(aid)}"`, dis: curBusy }) : ""}
            <span class="sp"></span>
            ${eb("cur_inspect_room", esc(isZh ? "看设备 →" : "Devices →"), { attrs: `data-room="${esc(r.ha_name)}"` })}
          </div>`}
        </div>`;
      }).join("")}
    </div>`;

    const renderThreeTable = () => `<div tabindex="0" role="region" aria-label="${esc(s.cur_tab_rooms)}" class="table-wrapper my8">
      <table class="cur-table">
        <thead><tr>
          <th>${esc(s.cur_ha_area)}</th>
          <th>${esc(s.cur_hk_room)}</th>
          <th>${esc(s.cur_gg_room)}</th>
          <th>${esc(s.cur_mt_room)}</th>
          <th>${esc(s.cur_room_flags)}</th>
        </tr></thead>
        <tbody>
          ${rooms.map((r) => {
            const aid = String(r.area_id || "");
            const hkVal = rmRowVal(r, "homekit_room");
            const ggVal = rmRowVal(r, "google_room");
            const mtVal = rmRowVal(r, "matter_room");
            const flags = Array.isArray(r.flags) ? r.flags : [];
            const isEmpty = flags.includes("empty_area");
            return `<tr>
              <td data-label="${esc(s.cur_ha_area)}"><b>${esc(r.ha_name)}</b> <small class="muted num">(${esc(r.entity_count ?? 0)})</small></td>
              <td data-label="${esc(s.cur_hk_room)}"><input type="text" aria-label="${esc(s.cur_hk_room)} ${esc(r.ha_name)}" value="${esc(hkVal)}" data-bind="lazy.ecosystems.${rmKey(aid, "homekit_room")}"></td>
              <td data-label="${esc(s.cur_gg_room)}"><input type="text" aria-label="${esc(s.cur_gg_room)} ${esc(r.ha_name)}" value="${esc(ggVal)}" data-bind="lazy.ecosystems.${rmKey(aid, "google_room")}"></td>
              <td data-label="${esc(s.cur_mt_room)}"><input type="text" aria-label="${esc(s.cur_mt_room)} ${esc(r.ha_name)}" value="${esc(mtVal)}" data-bind="lazy.ecosystems.${rmKey(aid, "matter_room")}"></td>
              <td data-label="${esc(s.cur_room_flags)}">${flags.length ? flags.map((fl) => `<span class="pill ${fl.includes("empty") || fl.includes("ambiguous") ? "warn" : "pri"}">${esc(localizeRoomFlag(fl, isZh))}</span>`).join(" ") : "–"}${isEmpty ? ` <span class="mt4">${eb("cur_area_delete", esc(s.cur_del_area), { cls: "danger-ghost", attrs: `data-aid="${esc(aid)}"`, dis: curBusy })}</span>` : ""}</td>
            </tr>`;
          }).join("")}
        </tbody>
      </table>
    </div>`;

    return `<div role="tabpanel" id="cur-panel-rooms" aria-labelledby="cur-tab-rooms" class="cur-tabpanel">
      ${kpiHtml}
      ${createAreaDrawer}
      ${unassignedHtml}
      ${mismatchHtml}
      ${viewSwitchBar}
      ${rooms.length
        ? (rmMode === "all" ? renderThreeTable() : renderHaCards())
        : `<div class="sub-card my8"><div class="sub-card-body" style="display:flex;align-items:center;gap:10px;flex-wrap:wrap"><span class="muted">${esc(isZh ? "尚未加载 HA 房间映射，点击右侧按钮立即扫描房间与体检。" : "Scan HA areas to inspect room hygiene and independent ecosystem room tables.")}</span><span class="sp"></span>${eb("cur_load_rm", esc(s.cur_load_rm), { cls: "pri", ic: spin || icon("magnify", 14), dis: curBusy })}</div></div>`}
      <div class="cur-foot">
        <div class="acts">
          ${rmMode === "all" && allDirtyCount ? `<span class="pill warn num">${esc(isZh ? `待保存 ${allDirtyCount} 项` : `${allDirtyCount} modified`)}</span>` : ""}
          ${rmMode === "all"
            ? eb("cur_save_rm_all", esc(isZh ? "保存三生态矩阵" : "Save All 3 Matrix"), { ic: icon("check", 14), dis: curBusy || !rooms.length })
            : `<span class="cur-foot-note">${esc(isZh ? `已扫描 ${rooms.length} 房${unassignedList.length ? ` · ${unassignedList.length} 项待分配` : " · 房间底座已就绪"}` : `${rooms.length} rooms${unassignedList.length ? ` · ${unassignedList.length} unassigned` : " · ready"}`)}</span>`}
        </div>
        <div class="acts">
          ${eb("cur_view", esc(isZh ? "Google · Gemini" : "Google"), { attrs: 'data-view="google_assistant" data-step="1"', dis: curBusy })}
          ${eb("cur_view", "Matter", { attrs: 'data-view="matter_bridge" data-step="1"', dis: curBusy })}
          ${eb("cur_view", `${esc(isZh ? "进入 Apple HomeKit 梳理 →" : "Next: Apple HomeKit →")}`, { cls: "pri", attrs: 'data-view="homekit" data-step="1"', dis: curBusy })}
        </div>
      </div>
    </div>`;
  };

  const renderEcoSubSteps = () => {
    const isHk = curTab === "homekit";
    const step1Title = isHk
      ? (isZh ? "Apple 房间与前缀" : "Apple Rooms & Prefix")
      : (curTab === "google_assistant"
        ? (isZh ? "Google 房间映射 A→B" : "Google Rooms (A → B)")
        : (isZh ? "Matter 房间映射" : "Matter Rooms"));
    const step1Sub = rooms.length
      ? (isZh ? `${rooms.length} 房 · ${mappedPairs.length} 项独立命名` : `${rooms.length} rooms · ${mappedPairs.length} custom`)
      : (isZh ? "点击扫描房间" : "Load rooms");
    const step2Sub = plan
      ? `${plan.after_count ?? 0}${isHk ? "/149" : ""} ${esc(s.entities)}`
      : (isZh ? "筛选规则 & 微调" : "Rules & filter");
    const diffAdd = (plan && plan.diff && Array.isArray(plan.diff.added)) ? plan.diff.added.length : 0;
    const diffRem = (plan && plan.diff && Array.isArray(plan.diff.removed)) ? plan.diff.removed.length : 0;
    const step3Sub = plan
      ? (isZh ? `+${diffAdd} / -${diffRem} 对比` : `+${diffAdd} / -${diffRem} diff`)
      : (isZh ? "演练与安全应用" : "Dry run & apply");

    return `<div class="cur-substeps-wrap" role="group" aria-label="${esc(s.cur_step2)}">
      <ol class="cur-substeps">
        ${[
          [1, step1Title, step1Sub, ecoStep > 1],
          [2, isZh ? "设备筛选与规则" : "Curate & Filter", step2Sub, !!plan && ecoStep > 2],
          [3, isZh ? "演练对比与安全应用" : "Diff & Apply", step3Sub, !!(resBanner && resBanner.ok)],
        ].map(([n, title, sub, done]) => `<li>
          <button type="button" class="cur-step-btn ${done ? "done" : ""}" ${ecoStep === n ? 'aria-current="step"' : ""} data-a="lazy" data-mod="ecosystems" data-fn="cur_substep" data-step="${n}">
            <span class="cur-step-num">${done && ecoStep !== n ? "✓" : n}</span>
            <span class="cur-step-txt"><b>${esc(title)}</b><small>${esc(sub)}</small></span>
          </button>
        </li>`).join("")}
      </ol>
    </div>`;
  };

  const renderEcoStep1 = () => {
    const isHk = curTab === "homekit";
    const isGg = curTab === "google_assistant";
    const ecoBannerText = isHk ? s.cur_hk_room_note : (isGg ? s.cur_gg_banner : s.cur_mt_banner);
    const controlsHtml = isHk
      ? `<div class="form-grid mb8" style="align-items:end">
          ${bs(esc, s.cur_hk_lang_lbl, "cur_hk_lang", hkLang, [
            ["zh", s.cur_hk_lang_zh],
            ["en", s.cur_hk_lang_en],
          ], { attrs: 'data-ch="lazy" data-mod="ecosystems" data-fn="cur_hk_lang"' })}
          ${bs(esc, s.cur_hk_prefix_lbl, "cur_hk_prefix", hkPrefixPolicy, [
            ["strip_for_hk_keep_for_voice", s.cur_hk_prefix_strip],
            ["keep", s.cur_hk_prefix_keep],
            ["strip", s.cur_hk_prefix_all_strip],
          ], { attrs: 'data-ch="lazy" data-mod="ecosystems" data-fn="cur_hk_prefix"' })}
        </div>`
      : (isGg
        ? `<div class="form-grid mb8" style="align-items:end">
            ${bs(esc, s.cur_gg_lang_lbl, "cur_gg_lang", ggLang, [
              ["detected", s.cur_gg_lang_detected],
              ["zh", s.cur_gg_lang_zh],
              ["en", s.cur_gg_lang_en],
            ], { attrs: 'data-ch="lazy" data-mod="ecosystems" data-fn="cur_gg_lang"' })}
          </div>`
        : `<div class="form-grid mb8" style="align-items:end">
            ${bs(esc, s.cur_mt_lang_lbl, "cur_mt_lang", mtLang, [
              ["ha", s.cur_mt_lang_ha],
              ["google", s.cur_mt_lang_gg],
              ["en", s.cur_mt_lang_en],
            ], { attrs: 'data-ch="lazy" data-mod="ecosystems" data-fn="cur_mt_lang"' })}
          </div>`);

    const roomListHtml = rooms.length
      ? `<div class="cur-rm-grid">
          ${rooms.map((r) => {
            const aid = String(r.area_id || "");
            const val = rmRowVal(r, scopeField);
            const savedVal = r[scopeField] || r.ha_name || "";
            const isDirty = val !== savedVal;
            const isMapped = !!(val && r.ha_name && val !== r.ha_name);
            const enCands = Array.isArray(r.en_candidates) && r.en_candidates.length
              ? r.en_candidates
              : (r.recommended_google_en ? [r.recommended_google_en] : []);
            const altCands = enCands.filter((c) => c && c !== val).slice(0, 3);
            const hintLine = isGg && r.detected_google_hint
              ? (isZh ? `识别 Google 设备房间：${r.detected_google_hint}` : `Detected Google room: ${r.detected_google_hint}`)
              : (r.recommended_google_en ? `${isZh ? "建议英文" : "Suggested EN"}: ${r.recommended_google_en}` : (isZh ? "沿用 HA 房间名" : "Uses HA area name"));
            return `<div class="cur-rm-card ${isDirty ? "dirty" : ""}">
              <div class="cur-rm-src">
                <div class="cur-rm-title">
                  <b>${esc(r.ha_name)}</b>
                  <span class="pill num">${esc(r.entity_count ?? 0)} ${esc(s.entities)}</span>
                </div>
                <small class="muted">${esc(hintLine)}</small>
              </div>
              <div class="cur-rm-arrow ${isMapped ? "changed" : ""}" aria-hidden="true">→</div>
              <div class="cur-rm-dst">
                <div class="cur-rm-input-row">
                  <input type="text" aria-label="${esc(scopeField)} ${esc(r.ha_name)}" value="${esc(val)}" data-bind="lazy.ecosystems.${rmKey(aid, scopeField)}">
                  ${isDirty ? `<span class="pill warn">● ${esc(isZh ? "待保存" : "Modified")}</span>` : (isMapped ? `<span class="pill ok">${esc(r.ha_name)} → ${esc(val)}</span>` : "")}
                </div>
                ${altCands.length ? `<div class="cur-rm-preview">
                  <span>${esc(isZh ? "快捷填入：" : "Quick fill:")}</span>
                  ${altCands.map((c) => eb("cur_accept_en", esc(c), { attrs: `data-aid="${esc(aid)}" data-en="${esc(c)}" data-field="${esc(scopeField)}"` })).join("")}
                </div>` : ""}
              </div>
            </div>`;
          }).join("")}
        </div>`
      : `<div class="sub-card my8"><div class="sub-card-body" style="display:flex;align-items:center;gap:10px;flex-wrap:wrap"><span class="muted">${esc(isZh ? "先扫描 HA 房间底座，即可查看并独立编辑当前生态的房间映射。" : "Load HA rooms first to customize this ecosystem's room names.")}</span><span class="sp"></span>${eb("cur_load_rm", esc(s.cur_load_rm), { cls: "pri", ic: spin || icon("magnify", 14), dis: curBusy })}</div></div>`;

    const setupSheet = (isHk && plan && Array.isArray(plan.setup_sheet)) ? plan.setup_sheet : [];
    const hkSheetHtml = isHk ? ecoBox(
      icon,
      "home-automation",
      15,
      `${esc(s.cur_setup_sheet)}${setupSheet.length ? ` (${setupSheet.length} ${esc(isZh ? "房" : "rooms")})` : ""}`,
      setupSheet.length
        ? `<div class="cur-drawer-bar">
            <span class="muted" style="font-size:12px">${esc(isZh ? "按你在 Apple「家庭」App 内应放入的房间归类，复制后可照单分房。" : "Grouped by Apple Home room for quick assignment inside the Home app.")}</span>
            ${eb("cur_copy_hk_sheet", esc(s.cur_copy_hk_sheet), { ic: icon("text-box-outline", 14) })}
          </div>
          <div class="cur-sheet-list">
            ${setupSheet.map((rm) => {
              const ents = Array.isArray(rm.entities) ? rm.entities : [];
              const previewNames = ents.slice(0, 5).map((e) => e.clean_name || e.name || e.entity_id).join(" · ");
              return `<div class="cur-sheet-row">
                <div><b>${esc(rm.room || "Unassigned")}</b> <span class="pill num">${esc(ents.length)} ${esc(s.entities)}</span> <small class="muted">${esc(previewNames)}${ents.length > 5 ? " …" : ""}</small></div>
                <div class="acts">
                  <span class="pill ok num">${esc(isZh ? "保持原位" : "Kept")}: ${esc(rm.kept_count ?? 0)}</span>
                  ${(rm.new_or_reset_count || 0) > 0 ? `<span class="pill warn num">${esc(isZh ? "需确认分房" : "Assign")}: ${esc(rm.new_or_reset_count)}</span>` : ""}
                </div>
              </div>`;
            }).join("")}
          </div>`
        : `<div class="acts my6"><span class="muted" style="font-size:12.5px">${esc(isZh ? "点击生成或刷新梳理预览，即可按 Apple 房间生成分房对照清单。" : "Generate a preview to inspect the room-grouped Apple Home Setup Sheet.")}</span><span class="sp"></span>${eb("cur_plan", esc(s.cur_plan_btn), { cls: "pri", ic: spin || icon("magnify", 14), dis: curBusy })}</div>`,
      { bind: "lazy.ecosystems.cur_hk_sheet_open", open: d.cur_hk_sheet_open !== undefined ? !!d.cur_hk_sheet_open : !!setupSheet.length, style: "margin:10px 0 0" },
    ) : "";

    return `
      ${bannerHtml(icon, isHk ? "info" : (isGg ? "ok" : ""), esc(ecoBannerText), { style: "margin:0 0 10px" })}
      ${controlsHtml}
      ${roomListHtml}
      ${hkSheetHtml}
      <div class="cur-foot">
        <div class="acts">
          ${scopeDirtyCount ? `<span class="pill warn num">${esc(isZh ? `待保存 ${scopeDirtyCount} 项` : `${scopeDirtyCount} modified`)}</span>` : ""}
          ${eb("cur_save_rm", esc(s.cur_save_rm), { ic: icon("check", 14), dis: curBusy || !rooms.length })}
        </div>
        <div class="acts">
          ${eb("cur_save_and_next", esc(isZh ? (scopeDirtyCount ? "保存并筛选设备 →" : "下一步：筛选设备与规则 →") : (scopeDirtyCount ? "Save & Curate →" : "Next: Curate Entities →")), { cls: "pri", ic: spin || icon("chevron-right", 15), dis: curBusy })}
        </div>
      </div>`;
  };

  const lgp = prefOr("cur_lgp", "light_group_policy", "prefer_individual");
  const optSafety = !!prefOr("cur_opt_safety", "include_safety_sensors", false);
  const optClimate = !!prefOr("cur_opt_climate", "include_climate_sensors", false);
  const optSecurity = !!prefOr("cur_opt_security", "include_security_domains", false);
  const optCrit = !!prefOr("cur_opt_crit", "critical_power_guard", true);
  const optAlias = !!prefOr("cur_opt_alias", "bilingual_aliases", true);
  const optResetHk = !!d.cur_opt_reset_hk;
  const optSyncGg = !!d.cur_opt_sync_gg;

  const renderEcoStep2 = () => {
    const polBody = `<div class="cur-pol-top">
      ${bs(esc, s.cur_lgp_lbl, "cur_lgp", lgp, [["prefer_individual", s.cur_lgp_ind], ["prefer_group", s.cur_lgp_grp], ["keep_both", s.cur_lgp_both]])}
      ${eb("cur_plan", esc(s.cur_plan_btn), { cls: "pri", ic: spin || icon("magnify", 14), dis: curBusy })}
    </div>
    <div class="cur-pol-grid">
      ${swRow('data-bind="lazy.ecosystems.cur_opt_crit"', optCrit, s.cur_opt_crit, esc)}
      ${swRow('data-bind="lazy.ecosystems.cur_opt_safety"', optSafety, s.cur_opt_safety, esc)}
      ${swRow('data-bind="lazy.ecosystems.cur_opt_climate"', optClimate, s.cur_opt_climate, esc)}
      ${swRow('data-bind="lazy.ecosystems.cur_opt_security"', optSecurity, s.cur_opt_security, esc)}
      ${swRow('data-bind="lazy.ecosystems.cur_opt_alias"', optAlias, s.cur_opt_alias, esc)}
      ${curTab === "homekit" ? swRow('data-bind="lazy.ecosystems.cur_opt_reset_hk"', optResetHk, s.cur_opt_reset_hk, esc) : ""}
      ${curTab === "google_assistant" ? swRow('data-bind="lazy.ecosystems.cur_opt_sync_gg"', optSyncGg, s.cur_opt_sync_gg, esc) : ""}
    </div>`;

    const polBox = detailsBox(
      "eco-details",
      "lazy.ecosystems.cur_pol_open",
      d.cur_pol_open !== undefined ? !!d.cur_pol_open : !plan,
      `${icon("tune", 15)}<span>${esc(isZh ? "筛选规则与灯组策略" : "Curation Rules & Light Groups")}</span><span class="sp"></span><span class="pill pri">${esc(lgp === "prefer_group" ? s.cur_lgp_grp : (lgp === "keep_both" ? s.cur_lgp_both : s.cur_lgp_ind))}</span>${icon("chevron-down", 16, "chev")}`,
      polBody,
      "margin:8px 0",
    );

    const isHk = curTab === "homekit";
    const allItems = (plan && Array.isArray(plan.items)) ? plan.items : [];
    const incCount = Number((plan && plan.after_count) ?? 0);
    const befCount = Number((plan && plan.before_count) ?? 0);
    const pct = isHk ? Math.min(100, Math.round((incCount / 149) * 100)) : 100;
    const statusFilter = ["all", "include", "exclude", "warn"].includes(d.cur_filter) ? d.cur_filter : "all";
    const roomFilter = String(d.cur_room_filter || "");
    const q = String(d.cur_q || "").trim().toLowerCase();
    const roomOpts = [...new Set(allItems.map((it) => it.ha_area_name || it.target_room).filter(Boolean))];
    const filtered = allItems.filter((it) => {
      const eid = String(it.entity_id || "");
      const ovVal = effOverrides[eid];
      const effInc = ovVal !== undefined ? !!ovVal : (it.decision === "include");
      const isCrit = Array.isArray(it.flags) && it.flags.includes("critical_power");
      if (statusFilter === "include" && !effInc) return false;
      if (statusFilter === "exclude" && effInc) return false;
      if (statusFilter === "warn" && !isCrit && !(it.mapping && it.mapping.needs_accessory_mode)) return false;
      if (roomFilter && it.ha_area_name !== roomFilter && it.target_room !== roomFilter) return false;
      if (q) {
        const hay = `${it.clean_name || ""} ${it.name || ""} ${eid} ${it.target_room || ""} ${it.ha_area_name || ""} ${it.mapping?.display_label || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    const showAll = !!d.cur_show_all;
    const displayItems = showAll ? filtered : filtered.slice(0, 100);
    const showingTxt = !showAll && filtered.length > 100
      ? (isZh ? `前 100 / ${filtered.length} 项（共 ${allItems.length}）` : `Top 100 / ${filtered.length} (${allItems.length} total)`)
      : (isZh ? `显示 ${filtered.length} / ${allItems.length} 项` : `Showing ${filtered.length} / ${allItems.length}`);

    const itemsSection = plan ? `<div class="mt8">
      <div class="meta-line mb6">
        <span class="pill ok num">${esc(s.cur_before_after)}: ${esc(befCount)} → ${esc(incCount)}${isHk ? " / 149" : ""}</span>
        <span class="pill pri num">${esc(showingTxt)}</span>
      </div>
      ${isHk ? `<div class="eco-meter ${incCount >= 149 ? "err" : (incCount >= 120 ? "warn" : "")}"><i style="width:${pct}%"></i></div>` : ""}
      <search class="cur-toolbar">
        <div class="search">${icon("magnify")}<input type="search" aria-label="${esc(isZh ? "搜索实体或房间" : "Search entities or rooms")}" placeholder="${esc(isZh ? "搜索设备、entity_id、房间…" : "Search entity, room, type…")}" data-bind="lazy.ecosystems.cur_q" value="${esc(d.cur_q || "")}"></div>
        <select aria-label="${esc(s.cur_room)}" data-bind="lazy.ecosystems.cur_room_filter">
          <option value="">${esc(isZh ? "全部房间" : "All rooms")}</option>
          ${roomOpts.map((rm) => `<option value="${esc(rm)}"${roomFilter === rm ? " selected" : ""}>${esc(rm)}</option>`).join("")}
        </select>
        <div class="cur-seg">
          ${[
            ["all", isZh ? "全部" : "All"],
            ["include", s.cur_inc],
            ["exclude", s.cur_exc],
            ["warn", isZh ? "预警" : "Warnings"],
          ].map(([fk, fl]) => `<button type="button" class="btn sm ${statusFilter === fk ? "pri" : ""}" data-a="lazy" data-mod="ecosystems" data-fn="cur_filter" data-val="${fk}">${esc(fl)}</button>`).join("")}
        </div>
      </search>
      ${displayItems.length ? `<div tabindex="0" role="region" aria-label="${esc(s.cur_step2)}" class="table-wrapper my8" style="max-height:380px;overflow-y:auto">
        <table class="cur-table cur-table-ents">
          <colgroup><col style="width:38%"><col style="width:13%"><col style="width:22%"><col style="width:9%"><col style="width:18%"></colgroup>
          <thead><tr>
            <th>${esc(s.cur_ent)}</th>
            <th>${esc(s.cur_room)}</th>
            <th>${esc(s.cur_mapped_type)}</th>
            <th>${esc(s.cur_status)}</th>
            <th>${esc(s.cur_reason)}</th>
          </tr></thead>
          <tbody>
            ${displayItems.map((it) => {
              const eid = String(it.entity_id || "");
              const ovVal = effOverrides[eid];
              const effInc = ovVal !== undefined ? !!ovVal : (it.decision === "include");
              const isCrit = Array.isArray(it.flags) && it.flags.includes("critical_power");
              const blocked = ["disabled", "hidden", "entity_category", "orphaned_restored_entity"].includes(it.reason);
              const mp = (it.mapping && typeof it.mapping === "object") ? it.mapping : {};
              const mpLabel = String(mp.display_label || it.recommended_type || "");
              const sp = (mp.semantic_profile && typeof mp.semantic_profile === "object") ? mp.semantic_profile : null;
              const futHint = (!mp.supported && sp && (sp.future_google_type || sp.future_matter_type))
                ? `Future-ready: Google ${sp.future_google_type || "–"} / Matter ${sp.future_matter_type || "–"}`
                : "";
              const linkedCnt = (mp.linked_sensors && typeof mp.linked_sensors === "object") ? Object.keys(mp.linked_sensors).length : 0;
              const haRm = String(it.ha_area_name || "").trim();
              const tgtRm = String(it.target_room || "").trim();
              const rmTxt = (haRm && tgtRm && haRm !== tgtRm) ? `${haRm} → ${tgtRm}` : (tgtRm || haRm || "–");
              const dispName = it.clean_name || it.name || eid;
              return `<tr>
                <td data-label="${esc(s.cur_ent)}"><div class="cur-cell-ent"><b title="${esc(dispName)}">${esc(dispName)}</b><code class="cur-eid" title="${esc(eid)}">${esc(eid)}</code></div></td>
                <td data-label="${esc(s.cur_room)}">${esc(rmTxt)}</td>
                <td data-label="${esc(s.cur_mapped_type)}"${futHint ? ` title="${esc(futHint)}"` : ""}><div class="cur-cell-type">${mpLabel ? `<code class="cur-code-trunc" title="${esc(mpLabel)}">${esc(mpLabel)}</code>` : "–"}${linkedCnt ? `<span class="pill ok">+${esc(linkedCnt)} ${esc(s.cur_linked_cnt)}</span>` : ""}${mp.needs_accessory_mode ? `<span class="pill warn">Accessory</span>` : ""}</div></td>
                <td data-label="${esc(s.cur_status)}">
                  <button type="button" class="btn sm ${effInc ? "pri" : ""}" data-a="lazy" data-mod="ecosystems" data-fn="cur_ov_toggle" data-eid="${esc(eid)}" data-cur="${effInc ? "1" : "0"}" ${blocked ? "disabled" : ""}>${esc(effInc ? s.cur_inc : s.cur_exc)}</button>
                </td>
                <td data-label="${esc(s.cur_reason)}"><div class="cur-cell-reason">
                  ${isCrit ? `<span class="pill cur-crit">${esc(s.cur_critical_warn.split("（")[0])}</span>` : ""}
                  <span class="pill ${effInc ? "ok" : ""}">${esc(localizeCuratorReason(it.reason, isZh))}</span>
                </div></td>
              </tr>`;
            }).join("")}
          </tbody>
        </table>
      </div>${!showAll && filtered.length > 100 ? `<div class="acts mb6">${eb("cur_show_all", esc(isZh ? `展开全部 ${filtered.length} 项` : `Show all ${filtered.length}`))}</div>` : ""}` : `<p class="muted my8">${esc(isZh ? "当前筛选条件下无匹配设备。" : "No entities match current filter.")}</p>`}
    </div>` : `<div class="sub-card my8"><div class="sub-card-body" style="display:flex;align-items:center;gap:10px;flex-wrap:wrap"><span class="muted">${esc(isZh ? "选择上方规则后点击「生成梳理预览」，查看每个设备的去留与目标映射类型。" : "Generate a curation preview to review included/excluded entities and target types.")}</span><span class="sp"></span>${eb("cur_plan", esc(s.cur_plan_btn), { cls: "pri", ic: spin || icon("magnify", 14), dis: curBusy })}</div></div>`;

    return `
      ${polBox}
      ${itemsSection}
      <div class="cur-foot">
        <div class="acts">${eb("cur_substep", esc(isZh ? "← 上一步：生态房间体系" : "← Back: Rooms"), { attrs: 'data-step="1"' })}</div>
        <div class="acts">
          ${eb("cur_dry_run", esc(s.cur_dry_run_btn), { ic: icon("flash", 14), dis: curBusy })}
          ${eb("cur_substep", esc(isZh ? "下一步：对比与安全应用 →" : "Next: Diff & Apply →"), { cls: "pri", ic: icon("chevron-right", 15), attrs: 'data-step="3"' })}
        </div>
      </div>`;
  };

  const renderEcoStep3 = () => {
    const isHk = curTab === "homekit";
    const isGg = curTab === "google_assistant";
    const incCount = Number((plan && plan.after_count) ?? 0);
    const befCount = Number((plan && plan.before_count) ?? 0);
    const critList = (plan && Array.isArray(plan.critical_power_items)) ? plan.critical_power_items : [];
    const dcWarns = (plan && Array.isArray(plan.device_class_warnings)) ? plan.device_class_warnings : [];
    const saxWarns = (plan && Array.isArray(plan.switch_as_x_warnings)) ? plan.switch_as_x_warnings : [];
    const overlaps3 = (plan && Array.isArray(plan.three_way_overlaps)) ? plan.three_way_overlaps : [];
    const snaps = (plan && Array.isArray(plan.snapshots)) ? plan.snapshots : [];
    const latestSnap = snaps[0] || null;
    const addedList = (plan && plan.diff && Array.isArray(plan.diff.added)) ? plan.diff.added : [];
    const removedList = (plan && plan.diff && Array.isArray(plan.diff.removed)) ? plan.diff.removed : [];

    const rmSummaryText = mappedPairs.length
      ? mappedPairs.slice(0, 4).map((p) => `${p.from} → ${p.to}`).join(" · ") + (mappedPairs.length > 4 ? ` +${mappedPairs.length - 4}` : "")
      : (isZh ? `${rooms.length || 0} 房已对齐` : `${rooms.length || 0} rooms aligned`);

    const kpiGrid = plan ? `<div class="cur-kpi-grid">
      <div class="cur-kpi"><small>${esc(s.cur_before_after)}</small><b>${esc(befCount)} → ${esc(incCount)}${isHk ? " / 149" : ""}</b></div>
      <div class="cur-kpi"><small>${esc(isZh ? "本次增减对比" : "Add / Remove")}</small><b>+${esc(addedList.length)} / -${esc(removedList.length)}</b></div>
      <div class="cur-kpi"><small>${esc(isZh ? "当前生态房间确认" : "Scoped Room Check")}</small><b style="font-size:13px">${esc(rmSummaryText)}</b></div>
    </div>` : "";

    const diffBox = plan && (addedList.length || removedList.length) ? detailsBox(
      "eco-details",
      "lazy.ecosystems.cur_diff_open",
      !!d.cur_diff_open,
      `${icon("swap-horizontal", 15)}<span>${esc(isZh ? `变更明细 (+${addedList.length} / -${removedList.length})` : `Diff Details (+${addedList.length} / -${removedList.length})`)}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}`,
      `<div style="display:grid;gap:6px;font-size:12.5px">
        ${addedList.length ? `<div><b class="ok">+ ${esc(isZh ? "新增暴露" : "Added")} (${esc(addedList.length)}):</b> <code>${esc(addedList.slice(0, 20).join(", "))}${addedList.length > 20 ? "…" : ""}</code></div>` : ""}
        ${removedList.length ? `<div><b class="muted">- ${esc(isZh ? "安全剔除" : "Removed")} (${esc(removedList.length)}):</b> <code>${esc(removedList.slice(0, 20).join(", "))}${removedList.length > 20 ? "…" : ""}</code></div>` : ""}
      </div>`,
      "margin:8px 0",
    ) : "";

    const yamlBox = plan && plan.yaml_preview ? detailsBox(
      "eco-details",
      "lazy.ecosystems.cur_yaml_open",
      !!d.cur_yaml_open,
      `${icon("text-box-outline", 15)}<span>${esc(isZh ? "配置 YAML 预览与复制" : "YAML Config Preview")}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}`,
      `<pre class="cur-yaml" style="margin:0 0 8px">${esc(plan.yaml_preview.slice(0, 2600))}${plan.yaml_preview.length > 2600 ? "\n# …" : ""}</pre>${eb("cur_copy_yaml", esc(s.cur_copy_yaml), { ic: icon("text-box-outline", 14) })}`,
      "margin:8px 0",
    ) : "";

    return `
      ${plan ? `
        ${kpiGrid}
        ${critList.length ? bannerHtml(icon, "err", `<b>${esc(s.cur_critical_warn)} (${esc(critList.length)}):</b> ${critList.map((c) => `<span class="pill cur-crit">${esc(c.name || c.entity_id)}</span>`).join(" ")}`, { style: "margin:8px 0" }) : ""}
        ${isGg && dcWarns.length ? bannerHtml(icon, "warn", `<b>${esc(s.cur_dc_warn)} (${esc(dcWarns.length)}):</b> <code>${esc(dcWarns.slice(0, 5).map((w) => w.entity_id).join(", "))}${dcWarns.length > 5 ? "…" : ""}</code>`, { style: "margin:8px 0" }) : ""}
        ${saxWarns.length ? bannerHtml(icon, "warn", `<b>${esc(s.cur_sax_warn)} (${esc(saxWarns.length)}):</b> <code>${esc(saxWarns.slice(0, 5).map((w) => w.entity_id).join(", "))}</code>`, { style: "margin:8px 0" }) : ""}
        ${overlaps3.length ? bannerHtml(icon, "warn", `<b>${esc(s.cur_overlap_warn)} (${esc(overlaps3.length)}):</b> <code>${esc(overlaps3.slice(0, 5).map((w) => w.entity_id).join(", "))}</code>`, { style: "margin:8px 0" }) : ""}
        ${isGg && plan.sync_hint ? bannerHtml(icon, "", esc(plan.sync_hint), { style: "margin:8px 0" }) : ""}
        ${diffBox}
        ${yamlBox}
      ` : `<div class="sub-card my8"><div class="sub-card-body" style="display:flex;align-items:center;gap:10px;flex-wrap:wrap"><span class="muted">${esc(isZh ? "尚未生成当前生态的对比预览，点击按钮先生成完整清单与增删对比。" : "Generate a preview first to inspect exact additions, removals, and safety checks.")}</span><span class="sp"></span>${eb("cur_plan", esc(s.cur_plan_btn), { cls: "pri", ic: spin || icon("magnify", 14), dis: curBusy })}</div></div>`}
      ${resBanner ? `<div role="status" aria-live="polite" style="margin-top:8px">${bannerHtml(icon, resBanner.ok ? "ok" : "err", esc(resBanner.msg || s.probe_fail))}</div>` : ""}
      <div class="cur-foot">
        <div class="acts">${eb("cur_substep", esc(isZh ? "← 上一步：微调设备" : "← Back: Entities"), { attrs: 'data-step="2"' })}</div>
        <div class="acts">
          ${latestSnap ? eb("cur_rollback", `${esc(s.cur_rollback_btn)} (${esc(latestSnap.target || "")})`, { cls: "danger-ghost", ic: icon("undo", 14), attrs: `data-sid="${esc(latestSnap.snapshot_id)}"`, dis: curBusy }) : ""}
          ${eb("cur_dry_run", esc(s.cur_dry_run_btn), { ic: icon("flash", 14), dis: curBusy })}
          ${eb("cur_apply", esc(s.cur_apply_btn), { cls: "pri", ic: spin || icon("check", 14), dis: curBusy })}
        </div>
      </div>`;
  };

  const ecoPanel = `<div role="tabpanel" id="cur-panel-${curTab}" aria-labelledby="cur-tab-${curTab}" class="cur-tabpanel">
    ${renderEcoSubSteps()}
    ${ecoStep === 1 ? renderEcoStep1() : (ecoStep === 2 ? renderEcoStep2() : renderEcoStep3())}
  </div>`;

  return `<article class="card">
    <h2>${icon("tune", 20)}<span>${esc(s.cur_title)}</span><span class="sp"></span>
      ${eb("cur_load_rm", esc(s.cur_load_rm), { ic: spin || icon("magnify", 14), dis: curBusy })}
    </h2>
    <p class="muted eco-note">${esc(s.cur_hint)}</p>
    ${renderTopTabs()}
    ${curView === "rooms" ? renderRoomsBase() : ecoPanel}
  </article>`;
}
