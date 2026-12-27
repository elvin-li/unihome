// Ecosystems unified camera grid, WebRTC stage, and video archive drawer.
import { arcDraftKey, areClipUrlsFresh, bannerHtml, busyCall, detailsBox, draftOr, fmtClipBytes, fmtClipDuration, fmtClipEventType, fmtClipTime, fmtUnit, getClipCacheVersion, hasValState, isClipUrlFresh, NO_AUTO, opt, safeClipUrl, safeHrefUrl, safeImgSrc, swRow, syncHaWebRtcVideo } from "./view-utils.js";
import { ecoPillCls, fmtEcoState } from "./ecosystems-view-i18n.js";
import { _cleanEcoLabel, bf, bi, bs, eb, renderEntityRow, renderMetaLine, subBox } from "./ecosystems-view-ui.js";

export function buildUnifiedCameras(data) {
  const vid = data.video || {};
  const rawSources = Array.isArray(vid.sources) ? vid.sources : [];
  const cams = Array.isArray(data.cameras) ? data.cameras : [];
  const matchedCamIds = new Set();

  const normMac = (v) => String(v || "").replace(/[^0-9a-fA-F]/g, "").toUpperCase();
  const normHost = (v) => String(v || "").trim().toLowerCase();
  const g2hHex4 = (src) => {
    const m = normMac(src && src.mac);
    if (m.length === 12) return m.slice(-4);
    const nm = String((src && src.name) || "").match(/G2H(?:\s*Pro)?[-_\s(]+([0-9a-fA-F]{4})\b/i);
    if (nm) return nm[1].toUpperCase();
    const idm = String((src && src.id) || "").replace(/[^0-9a-fA-F]/g, "");
    return idm.length >= 12 ? idm.slice(-4).toUpperCase() : "";
  };
  const isPrimarySrc = (src) => !!(src && (src.configured || src.enabled || src.entity_id));

  const ordered = [
    ...rawSources.filter((s) => s && isPrimarySrc(s)),
    ...rawSources.filter((s) => s && !isPrimarySrc(s)),
  ];
  const sources = [];
  for (const raw of ordered) {
    const src = { ...raw };
    if (!isPrimarySrc(src)) {
      const sKind = String(src.kind || "");
      const sHost = normHost(src.host);
      const sMac = normMac(src.mac);
      const sPort = Number(src.port || (sKind === "aqara_rtsp" ? 8554 : 554));
      let dup = sources.find((k) => {
        const kMac = normMac(k.mac);
        const kHost = normHost(k.host);
        const kKind = String(k.kind || "");
        const kPort = Number(k.port || (kKind === "aqara_rtsp" ? 8554 : 554));
        if (sMac && kMac && sMac === kMac && (kKind === sKind || kPort === sPort)) return true;
        if (sHost && kHost === sHost && !(sMac && kMac && sMac !== kMac)) {
          if (sKind === "rtsp" && kKind === "rtsp" && sPort !== kPort) return false;
          if (kKind === sKind || kPort === sPort) return true;
        }
        return false;
      });
      if (!dup && (sKind === "g2h_ram" || sKind === "aqara_rtsp") && !sMac) {
        const hex4 = g2hHex4(src);
        if (hex4) {
          const hexMatches = sources.filter((k) => {
            if (String(k.kind || "") !== sKind) return false;
            const kHost = normHost(k.host);
            if (sHost && kHost && sHost !== kHost) return false;
            return g2hHex4(k) === hex4;
          });
          if (hexMatches.length === 1) dup = hexMatches[0];
        }
      }
      if (dup) {
        if (!dup.mac && src.mac) dup.mac = src.mac;
        if (!dup.room && src.room) dup.room = src.room;
        if (dup.telnet_open == null && src.telnet_open != null) dup.telnet_open = src.telnet_open;
        if (dup.rtsp_open == null && src.rtsp_open != null) dup.rtsp_open = src.rtsp_open;
        continue;
      }
    }
    sources.push(src);
  }

  const camByEid = new Map();
  const camByMac = new Map();
  for (const c of cams) {
    if (c.entity_id && !camByEid.has(c.entity_id)) camByEid.set(c.entity_id, c);
    if (c.mac) {
      const cm = normMac(c.mac);
      if (cm && !camByMac.has(cm)) camByMac.set(cm, c);
    }
  }
  const unified = sources.map((src) => {
    const srcMac = normMac(src.mac);
    const cam = (src.entity_id && camByEid.get(src.entity_id)) || (srcMac && camByMac.get(srcMac)) || null;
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

export function renderVideoArchiveDrawer(vid, hd, busy, { esc, icon, isZh, panel = null }) {
  if (!hd.vid_archive_open) return "";
  const arc = (vid && vid.archive) || {};
  const arcCfg = arc.config || {};
  const xm = (vid && vid.xiaomi_auth) || {};
  const arcEnabled = draftOr(hd, "vid_arc_enabled", !!arcCfg.enabled);
  const arcDir = draftOr(hd, "vid_arc_dir", arcCfg.storage_dir || "");
  const arcMaxMb = draftOr(hd, "vid_arc_max_mb", arcCfg.max_mb ?? 2048);
  const arcMaxDays = draftOr(hd, "vid_arc_max_days", arcCfg.max_days ?? 30);
  const arcMaxFiles = draftOr(hd, "vid_arc_max_files", arcCfg.max_files ?? 0);
  const arcPollS = draftOr(hd, "vid_arc_poll_s", arcCfg.poll_interval_s ?? 300);
  const eligibleDevs = Array.isArray(arc.eligible_devices) ? arc.eligible_devices : [];
  const archivedOnly = Array.isArray(arc.archived_only_devices) ? arc.archived_only_devices : [];
  const defaultMode = arcCfg.selection_mode || ((Array.isArray(arcCfg.devices) && arcCfg.devices.length) ? "selected" : "all");
  const arcMode = draftOr(hd, "vid_arc_mode", defaultMode) === "selected" ? "selected" : "all";
  const selectedDevs = Array.isArray(hd.vid_arc_devices) ? hd.vid_arc_devices : (Array.isArray(arcCfg.devices) ? arcCfg.devices : []);
  const selSet = new Set(selectedDevs);
  const cfgOverrides = (arcCfg.device_overrides && typeof arcCfg.device_overrides === "object") ? arcCfg.device_overrides : {};
  const totalBytes = Number(arc.total_bytes || 0);
  const capBytes = Math.max(1, Number(arcCfg.max_mb || 2048) * 1024 * 1024);
  const pct = Math.min(100, Math.round((totalBytes / capBytes) * 100));
  const freeBytes = Number(arc.disk_free_bytes || 0);
  const listBusy = !!(busy && busy.has("vid:vid_arc_list"));
  const filterDid = String(hd.vid_arc_filter_did || "").trim();
  const rawClips = Array.isArray(hd.vid_arc_clips) ? hd.vid_arc_clips : null;
  const clipsFresh = rawClips !== null && areClipUrlsFresh(rawClips);
  const clips = clipsFresh ? rawClips : null;
  if (rawClips !== null && !clipsFresh) {
    hd.vid_arc_clips = null;
    if (!listBusy && panel && typeof panel._ws === "function") {
      const refreshDid = filterDid;
      queueMicrotask(() => {
        if (panel._busy?.has("vid:vid_arc_list")) return;
        busyCall(panel, "vid:vid_arc_list", async () => {
          try {
            const cfg = { limit: 60 };
            if (refreshDid) cfg.filter_did = refreshDid;
            const r = await panel._ws("unihome/ecosystem_action", { protocol: "video", action: "archive_list", config: cfg });
            if (r && Array.isArray(r.clips)) {
              hd.vid_arc_clips = r.clips;
              hd.vid_arc_loaded_did = refreshDid;
              hd.vid_arc_loaded_ver = getClipCacheVersion();
            }
          } catch (err) {
            hd.vid_arc_clips = [];
            hd.vid_arc_err = String(err?.message || err || "");
          }
        });
      });
    }
  }
  const playUrl = isClipUrlFresh(hd.vid_arc_playing) ? safeClipUrl(hd.vid_arc_playing) : "";
  const playPoster = isClipUrlFresh(hd.vid_arc_poster) ? safeClipUrl(hd.vid_arc_poster) : "";
  const arcErr = hd.vid_arc_err || "";
  const syncBusy = !!(busy && (busy.has("vid:vid_arc_sync") || busy.has("vid:vid_arc_save")));
  const arcTab = hd.vid_arc_tab === "settings" ? "settings" : "clips";
  const delConfirm = String(hd.vid_arc_del_confirm || "");

  const capLabel = isZh
    ? `已保存 ${Number(arc.clip_count || 0)} 条 · 已用 ${fmtClipBytes(totalBytes)} / ${Number(arcCfg.max_mb || 2048)} MB (${pct}%)${freeBytes > 0 ? ` · 分区剩余 ${fmtClipBytes(freeBytes)}` : ""}`
    : `${Number(arc.clip_count || 0)} clips · ${fmtClipBytes(totalBytes)} / ${Number(arcCfg.max_mb || 2048)} MB (${pct}%)${freeBytes > 0 ? ` · Free ${fmtClipBytes(freeBytes)}` : ""}`;

  const filterChips = [];
  if (eligibleDevs.length || archivedOnly.length || filterDid) {
    filterChips.push(`<button type="button" class="chip ${!filterDid ? "on" : ""}" aria-pressed="${!filterDid ? "true" : "false"}" data-a="lazy" data-mod="ecosystems" data-fn="vid_arc_filter" data-did="">${esc(isZh ? `全部 (${Number(arc.clip_count || 0)})` : `All (${Number(arc.clip_count || 0)})`)}</button>`);
    for (const dev of eligibleDevs) {
      const on = filterDid === dev.did || (!!dev.sanitized_did && filterDid === dev.sanitized_did);
      filterChips.push(`<button type="button" class="chip ${on ? "on" : ""}" aria-pressed="${on ? "true" : "false"}" data-a="lazy" data-mod="ecosystems" data-fn="vid_arc_filter" data-did="${esc(dev.did)}">${esc(dev.name || dev.did)} (${Number(dev.clip_count || 0)})</button>`);
    }
    for (const dev of archivedOnly) {
      const on = filterDid === dev.did;
      const lbl = `${dev.name || dev.did} (${isZh ? "已移除" : "Removed"}) (${Number(dev.clip_count || 0)})`;
      filterChips.push(`<button type="button" class="chip ${on ? "on" : ""}" aria-pressed="${on ? "true" : "false"}" data-a="lazy" data-mod="ecosystems" data-fn="vid_arc_filter" data-did="${esc(dev.did)}">${esc(lbl)}</button>`);
    }
  }
  const filterRow = filterChips.length ? `<div class="chips my8">${filterChips.join("")}</div>` : "";

  const playerHtml = playUrl
    ? `<div class="sub-card mt10" style="padding:10px">
        <div class="kv mb8">
          <span>${icon("play", 15)} <b>${esc(hd.vid_arc_play_title || (isZh ? "本地录像回放" : "Clip Playback"))}</b></span>
          <span class="acts">
            <a class="btn sm" href="${esc(playUrl)}" download>${icon("arrow-down", 14)}${esc(isZh ? "下载" : "Download")}</a>
            ${eb("vid_arc_stop", esc(isZh ? "关闭" : "Close"), { ic: icon("close", 14) })}
          </span>
        </div>
        <video controls playsinline loading="lazy" preload="metadata" width="640" height="360"${playPoster ? ` poster="${esc(playPoster)}"` : ""} src="${esc(playUrl)}" style="width:100%;max-width:640px;height:auto;border-radius:10px;background:#000"></video>
      </div>`
    : "";

  const clipsHtml = clips === null
    ? `<p class="muted mt8" style="font-size:12px;margin-bottom:0">${esc(isZh ? "正在加载已归档录像列表…" : "Loading archived clips…")}</p>`
    : (!clips.length
      ? `<p class="muted mt8" style="font-size:12px;margin-bottom:0">${esc(filterDid
          ? (isZh ? "该设备暂无已归档事件录像，可点击上方「立即拉取」同步。" : "No archived clips for this device yet.")
          : (isZh ? "当前目录下暂无已归档录像，开启后会在猫眼/门铃触发事件时自动保存到本地。" : "No archived clips yet. Events will be downloaded automatically when enabled."))}</p>`
      : `<div class="arc-clip-list">${clips.map((c) => {
          const u = safeClipUrl(c.url);
          const tu = isClipUrlFresh(c.thumb_url) ? safeClipUrl(c.thumb_url) : "";
          const evLabel = fmtClipEventType(c.event_type, isZh);
          const durLabel = fmtClipDuration(c.duration_s, isZh);
          const title = `${fmtClipTime(c.create_time_ms)} · ${c.name || c.did || ""}`;
          const meta = `${evLabel}${durLabel ? ` · ${durLabel}` : ""} · ${fmtClipBytes(c.size_bytes)}`;
          const cKey = `${c.did}:${c.filename}`;
          const armed = delConfirm === cKey;
          return `<div class="arc-clip-row">
            ${tu ? `<img class="arc-clip-thumb" loading="lazy" width="112" height="63" src="${esc(tu)}" alt="${esc(c.name || c.filename || "clip")}">` : ""}
            <div class="name"><b>${esc(title)}</b><small>${esc(meta)}</small></div>
            <div class="acts">
              ${u ? eb("vid_arc_play", esc(isZh ? "播放" : "Play"), { cls: "pri", ic: icon("play", 14), attrs: `data-url="${esc(u)}" data-poster="${esc(tu)}" data-title="${esc(title)}"` }) : ""}
              ${u ? `<a class="btn sm" href="${esc(u)}" download="${esc(c.filename || "clip.mp4")}">${icon("arrow-down", 14)}${esc(isZh ? "下载" : "Save")}</a>` : ""}
              ${armed
                ? eb("vid_arc_del", esc(isZh ? "确认删除" : "Confirm"), { cls: "err", ic: icon("delete-outline", 14), attrs: `data-did="${esc(c.did)}" data-filename="${esc(c.filename)}"` })
                : eb("vid_arc_del_arm", esc(isZh ? "删除" : "Delete"), { cls: "danger-ghost", ic: icon("delete-outline", 14), attrs: `data-did="${esc(c.did)}" data-filename="${esc(c.filename)}"` })}
            </div>
          </div>`;
        }).join("")}</div>`);

  const filterIsArchivedOnly = !!filterDid && !eligibleDevs.some((x) => x.did === filterDid || (x.sanitized_did && x.sanitized_did === filterDid));

  const clipsTabBody = `
    ${filterRow}
    <div class="acts">
      ${eb("vid_arc_sync", esc(filterDid ? (isZh ? "同步当前设备" : "Sync Device") : (isZh ? "立即拉取" : "Sync Now")), { cls: "pri", ic: icon("refresh", 14, syncBusy ? "spin" : ""), attrs: filterDid ? `data-did="${esc(filterDid)}"` : "", dis: syncBusy || !xm.ready || filterIsArchivedOnly })}
      ${eb("vid_arc_list", esc(isZh ? "刷新列表" : "Refresh"), { ic: icon("refresh", 14, listBusy ? "spin" : ""), dis: listBusy })}
    </div>
    ${playerHtml}
    ${clipsHtml}`;

  const devSettingsList = eligibleDevs.length
    ? `<div class="my8">
        <div class="kv mb6">
          <span class="muted" style="font-size:12px"><b>${esc(isZh ? "设备归档规则与单独配额" : "Per-Device Rules & Quotas")}</b></span>
          <span class="acts">
            <button type="button" class="chip ${arcMode === "all" ? "on" : ""}" aria-pressed="${arcMode === "all" ? "true" : "false"}" data-a="lazy" data-mod="ecosystems" data-fn="vid_arc_mode" data-mode="all">${esc(isZh ? "自动包含全部米家设备" : "All Xiaomi Devices")}</button>
            <button type="button" class="chip ${arcMode === "selected" ? "on" : ""}" aria-pressed="${arcMode === "selected" ? "true" : "false"}" data-a="lazy" data-mod="ecosystems" data-fn="vid_arc_mode" data-mode="selected">${esc(isZh ? "仅保存已勾选设备" : "Selected Only")}</button>
          </span>
        </div>
        <div class="arc-dev-list">${eligibleDevs.map((dev) => {
          const dk = arcDraftKey(dev.did);
          const svOv = cfgOverrides[dev.did] || {};
          const ovMb = draftOr(hd, `vid_arc_ov_${dk}_mb`, svOv.max_mb ?? "");
          const ovDays = draftOr(hd, `vid_arc_ov_${dk}_days`, svOv.max_days ?? "");
          const ovFiles = draftOr(hd, `vid_arc_ov_${dk}_files`, svOv.max_files ?? "");
          const isOn = arcMode === "all" || selSet.has(dev.did);
          const hasOv = String(ovMb).trim() !== "" || String(ovDays).trim() !== "" || String(ovFiles).trim() !== "";
          const devStat = isZh
            ? `${Number(dev.clip_count || 0)} 条 · ${fmtClipBytes(dev.total_bytes || 0)}${dev.last_clip_time_ms ? ` · 最近 ${fmtClipTime(dev.last_clip_time_ms)}` : ""}`
            : `${Number(dev.clip_count || 0)} clips · ${fmtClipBytes(dev.total_bytes || 0)}${dev.last_clip_time_ms ? ` · Last ${fmtClipTime(dev.last_clip_time_ms)}` : ""}`;
          return `<div class="arc-dev-card">
            <div class="arc-dev-top">
              <div style="min-inline-size:0">
                <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                  <button type="button" class="chip ${isOn ? "on" : ""}" aria-pressed="${isOn ? "true" : "false"}" data-a="lazy" data-mod="ecosystems" data-fn="vid_arc_dev" data-did="${esc(dev.did)}">${icon(isOn ? "check" : "close", 13)}${esc(dev.name || dev.did)}</button>
                  ${dev.model ? `<code>${esc(dev.model)}</code>` : ""}
                  ${arcMode === "all" ? `<span class="pill ok">${esc(isZh ? "全部模式自动包含" : "Auto-Included")}</span>` : ""}
                </div>
                <div class="cam-arc-meta mt6">${esc(devStat)}</div>
              </div>
              <div class="acts">
                ${eb("vid_arc_sync", esc(isZh ? "立即同步" : "Sync"), { ic: icon("refresh", 14, syncBusy ? "spin" : ""), attrs: `data-did="${esc(dev.did)}"`, dis: syncBusy || !xm.ready })}
              </div>
            </div>
            ${detailsBox("eco-details", `lazy.ecosystems.vid_arc_ov_open_${dk}`, hasOv || !!hd[`vid_arc_ov_open_${dk}`],
              `${icon("tune", 14)}<span>${esc(isZh ? "单独配额（留空沿用全局）" : "Per-Device Quota (blank = global)")}</span>${hasOv ? `<span class="pill pri">${esc(isZh ? "已自定义" : "Custom")}</span>` : ""}`,
              `<div class="arc-ov-grid mt6">
                ${bf(esc, isZh ? "上限 (MB)" : "Cap (MB)", `vid_arc_ov_${dk}_mb`, ovMb, { type: "number", ph: `${arcMaxMb}`, attrs: 'min="50" max="1048576" inputmode="numeric"' })}
                ${bf(esc, isZh ? "天数 (0=不限)" : "Days (0=unlim.)", `vid_arc_ov_${dk}_days`, ovDays, { type: "number", ph: `${arcMaxDays}`, attrs: 'min="0" max="3650" inputmode="numeric"' })}
                ${bf(esc, isZh ? "条数 (0=不限)" : "Files (0=unlim.)", `vid_arc_ov_${dk}_files`, ovFiles, { type: "number", ph: `${arcMaxFiles}`, attrs: 'min="0" max="100000" inputmode="numeric"' })}
              </div>`,
              "margin-top:0")}
          </div>`;
        }).join("")}</div>
      </div>`
    : "";

  const nonXiaomiNote = detailsBox(
    "eco-details",
    "lazy.ecosystems.vid_arc_non_xm_note",
    !!hd.vid_arc_non_xm_note,
    `${icon("information-outline", 15)}<span>${esc(isZh ? "为何未列出 TP-Link / Aqara G2H / ONVIF 摄像机？" : "Why aren't TP-Link / Aqara G2H / ONVIF cameras listed?")}</span>`,
    `<p class="muted" style="font-size:12px;margin:8px 0 0">${esc(isZh
      ? "本地事件录像归档面向米家云存事件（猫眼 / 门铃 / 小米摄像机），通过小米事件 API 自动拉取免唤醒片段。TP-Link / Aqara G2H / 通用 RTSP 摄像机采用本地 RTSP 实时流接入，目前提供 WebRTC 无损预览；本地 RTSP 连续/移动侦测录影（NVR）不在本次米家事件归档范围内。"
      : "Event clip archiving pulls Xiaomi cloud motion/doorbell events without waking battery devices. Local RTSP / Aqara G2H / ONVIF cameras provide live WebRTC playback and do not use Xiaomi cloud event storage.")}</p>`,
  );

  const settingsTabBody = `
    ${swRow('data-bind="lazy.ecosystems.vid_arc_enabled"', !!arcEnabled, isZh ? "启用小米事件录像本地归档（事件驱动 + 低频兜底，不唤醒电池设备）" : "Enable Xiaomi event clip archiving (zero battery wake)", esc)}
    <div class="form-grid mt8">
      ${bf(esc, isZh ? "存储路径（留空 = HA 默认 media 目录，兼容 NAS 网络存储）" : "Storage Directory (blank = HA default media dir / NAS)", "vid_arc_dir", arcDir, { fCls: "span2", ph: arc.default_dir || "", attrs: `${NO_AUTO} aria-describedby="vid-arc-dir-help"` })}
      ${bf(esc, isZh ? "全局容量上限 (MB)" : "Global Capacity Cap (MB)", "vid_arc_max_mb", arcMaxMb, { type: "number", attrs: 'min="50" max="1048576" inputmode="numeric"' })}
      ${bf(esc, isZh ? "保留天数（0 = 不限）" : "Retention Days (0 = unlimited)", "vid_arc_max_days", arcMaxDays, { type: "number", attrs: 'min="0" max="3650" inputmode="numeric"' })}
      ${bf(esc, isZh ? "最大条数（0 = 不限）" : "Max Clips (0 = unlimited)", "vid_arc_max_files", arcMaxFiles, { type: "number", attrs: 'min="0" max="100000" inputmode="numeric"' })}
      ${bf(esc, isZh ? "兜底巡检间隔 (秒，0 = 仅事件触发)" : "Fallback Poll (sec, 0 = event-only)", "vid_arc_poll_s", arcPollS, { type: "number", attrs: 'min="0" max="86400" inputmode="numeric"' })}
    </div>
    <small id="vid-arc-dir-help" class="muted" style="display:block;margin-top:4px;font-size:11.5px">${esc(isZh ? `当前生效目录：${arc.resolved_dir || arc.default_dir || ""} · 每次保存会触发 unihome_video_clip_saved 事件，也可在「媒体 → UniHome」直接浏览。` : `Active directory: ${arc.resolved_dir || arc.default_dir || ""} · Fires unihome_video_clip_saved and exposes clips under Media -> UniHome.`)}</small>
    ${devSettingsList}
    <div class="acts mt8">
      ${eb("vid_arc_save", esc(isZh ? "保存设置" : "Save Settings"), { cls: "pri", ic: icon("check", 14), dis: syncBusy })}
      ${eb("vid_arc_sync", esc(isZh ? "立即拉取全部" : "Sync All"), { ic: icon("refresh", 14, syncBusy ? "spin" : ""), dis: syncBusy || !xm.ready })}
    </div>
    ${nonXiaomiNote}`;

  return `<div class="sub-card mb12" style="padding:12px">
    <div class="kv" style="flex-wrap:wrap;gap:8px">
      <span>${icon("tune", 15)} <b>${esc(isZh ? "小米事件录像本地归档" : "Xiaomi Event Clip Local Archive")}</b></span>
      <span class="acts">
        <div class="arc-tabs" role="tablist" aria-label="${esc(isZh ? "归档视图切换" : "Archive tabs")}">
          <button type="button" role="tab" aria-selected="${arcTab === "clips" ? "true" : "false"}" data-a="lazy" data-mod="ecosystems" data-fn="vid_arc_tab" data-tab="clips">${esc(isZh ? `录像回放 (${Number(arc.clip_count || 0)})` : `Clips (${Number(arc.clip_count || 0)})`)}</button>
          <button type="button" role="tab" aria-selected="${arcTab === "settings" ? "true" : "false"}" data-a="lazy" data-mod="ecosystems" data-fn="vid_arc_tab" data-tab="settings">${esc(isZh ? "归档设置" : "Settings")}</button>
        </div>
        <span class="pill ${arcEnabled ? "ok" : ""}">${esc(arcEnabled ? (isZh ? "已启用" : "Enabled") : (isZh ? "未启用" : "Disabled"))}</span>
      </span>
    </div>
    <p class="muted" style="font-size:12px;margin:6px 0">${esc(capLabel)}</p>
    <progress value="${Math.min(capBytes, totalBytes)}" max="${capBytes}" style="width:100%;height:6px;margin-bottom:8px;accent-color:var(--uh-pri)"></progress>
    ${!xm.ready ? bannerHtml(icon, "warn", esc(isZh ? "需先点击上方「米家 P2P 扫码」完成授权，才能自动拉取云端事件录像。" : "Complete Mi P2P auth above before archiving Xiaomi cloud event clips."), { style: "margin:0 0 8px", size: 15 }) : ""}
    ${arc.ffmpeg_available === false ? bannerHtml(icon, "warn", esc(isZh ? "未检测到 ffmpeg，无法拼接多分段事件视频。" : "ffmpeg binary not found; multi-segment clips cannot be muxed."), { style: "margin:0 0 8px", size: 15 }) : ""}
    ${arc.last_error ? bannerHtml(icon, "err", esc(arc.last_error), { style: "margin:0 0 8px", size: 15 }) : ""}
    ${arcErr ? `<div role="status" aria-live="polite">${bannerHtml(icon, "err", esc(arcErr), { style: "margin:0 0 8px", size: 15 })}</div>` : ""}
    ${arcTab === "settings" ? settingsTabBody : clipsTabBody}
  </div>`;
}

export function renderUnifiedCameras(data, hd, busy, s, { esc, icon, isZh, rtcEid = "", rtcSt = "", rtcErr = "", unified = null, panel = null }) {
  const vid = data.video || {};
  const eng = vid.engine || {};
  const xm = vid.xiaomi_auth || {};
  const arc = vid.archive || {};
  const arcCfg = arc.config || {};
  const engRunning = !!eng.running;
  const scanBusy = !!(busy && busy.has("vid:vid_scan"));
  const xmOpen = !!hd.vid_xm_open || !!hd.xm_qr_img;
  const addOpen = !!hd.vid_add_open;
  const arcOpen = !!hd.vid_archive_open;
  const items = unified || buildUnifiedCameras(data);

  const toolbar = `<div class="mb12" style="display:flex;align-items:center;justify-content:space-between;padding:10px 12px;border-radius:12px;background:color-mix(in oklab,var(--uh-s0) 76%,var(--uh-s1));border:1px solid var(--uh-div);gap:10px;flex-wrap:wrap">
    <span style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      ${icon("lan-connect", 16)} <b>${esc(engRunning ? s.vid_engine_live : s.vid_engine_idle)}</b>
      ${engRunning ? `<span class="pill ok num">${esc(eng.active_sessions || 0)}</span>` : ""}
      <span class="pill ${xm.ready ? "ok" : "warn"}">${esc(xm.ready ? s.vid_xm_ready : (isZh ? "米家 P2P 待授权" : "Mi P2P Unpaired"))}</span>
      ${arcCfg.enabled ? `<span class="pill ok num">${esc(isZh ? `录像归档 · ${Number(arc.clip_count || 0)} 条` : `Archive · ${Number(arc.clip_count || 0)}`)}</span>` : ""}
    </span>
    <span class="acts">
      ${eb("vid_scan", esc(s.vid_scan), { cls: "pri", ic: scanBusy ? icon("refresh", 14, "spin") : icon("magnify", 14), dis: scanBusy })}
      ${eb("vid_toggle_xm", esc(xm.ready ? (isZh ? "米家 P2P 设置" : "Mi P2P") : (isZh ? "米家 P2P 扫码" : "Mi P2P QR")), { ic: icon("qrcode", 14) })}
      ${eb("vid_toggle_archive", esc(isZh ? "本地录像" : "Local Archive"), { cls: arcOpen ? "pri" : "", ic: icon("tune", 14), attrs: `aria-expanded="${arcOpen ? "true" : "false"}"` })}
      ${eb("vid_toggle_add", esc(isZh ? "添加 RTSP" : "Add RTSP"), { ic: icon("plus", 14) })}
      ${engRunning ? eb("vid_hibernate", esc(s.vid_hibernate), { ic: icon("stop", 14) }) : ""}
    </span>
  </div>`;

  const xmQrImg = safeImgSrc(hd.xm_qr_img);
  const xmLoginUrl = safeHrefUrl(hd.xm_login_url);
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
      ${bs(esc, isZh ? "品牌模板" : "Brand Preset", "vid_new_preset", presetKey, [["custom", isZh ? "通用 RTSP / ONVIF" : "Generic RTSP / ONVIF"], ["ezviz", isZh ? "萤石 EZVIZ / 海康威视" : "EZVIZ / Hikvision"], ["tplink", "TP-Link / Tapo"], ["dahua", isZh ? "大华 / 乐橙 Imou" : "Dahua / Imou"]], { attrs: 'data-ch="lazy" data-mod="ecosystems" data-fn="vid_preset"' })}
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

  const archiveDrawer = renderVideoArchiveDrawer(vid, hd, busy, { esc, icon, isZh, panel });

  if (!items.length) {
    return `${toolbar}${xmDrawer}${addDrawer}${archiveDrawer}<p class="muted" style="margin:6px 0">${esc(s.no_cameras)}</p>`;
  }

  const arcState = (vid && vid.archive) || {};
  const arcGlobalEnabled = !!(arcState.config && arcState.config.enabled);
  const arcEligibleList = Array.isArray(arcState.eligible_devices) ? arcState.eligible_devices : [];
  const arcByDid = new Map();
  const arcByEid = new Map();
  for (const d of arcEligibleList) {
    if (d && d.did) arcByDid.set(d.did, d);
    if (d && d.entity_id) arcByEid.set(d.entity_id, d);
  }

  const cardsHtml = items.map(({ src, cam }) => {
    const sid = src ? src.id : "";
    const isG2h = !!(src && src.kind === "g2h_ram");
    const isPro = !!(src && src.kind === "aqara_rtsp");
    const primaryEid = (src && src.entity_id) || (cam && cam.entity_id) || "";
    const arcDev = (!isG2h && !isPro)
      ? ((cam && cam.did && arcByDid.get(cam.did)) || (primaryEid && arcByEid.get(primaryEid)) || null)
      : null;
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

    if (isPlaying) syncHaWebRtcVideo(`eco:${activeEid}`, undefined, panel);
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
          : `<label class="field"><span>${isZh ? "RTSP 路径" : "RTSP Path"}</span><input ${isEz ? `list="uh-ez-paths-${esc(sid)}" ` : ""}data-bind="lazy.ecosystems.vid_path_${esc(sid)}" value="${esc(kPath)}" placeholder="${isEz ? "/Streaming/Channels/101" : "/stream1"}" ${NO_AUTO}>${isEz ? `<datalist id="uh-ez-paths-${esc(sid)}"><option value="/Streaming/Channels/101"></option><option value="/Streaming/Channels/102"></option><option value="/Streaming/Channels/201"></option><option value="/h264/ch1/main/av_stream"></option></datalist>` : ""}</label>`);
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
    const arcRowHtml = arcDev ? `<div class="cam-arc-row">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;min-inline-size:0">
        <label class="tog-row" style="margin:0"><input type="checkbox" role="switch" class="sw" data-ch="eco_ctl" data-mode="cam_arc_toggle" data-did="${esc(arcDev.did)}"${(arcGlobalEnabled && arcDev.selected) ? " checked" : ""}><span>${esc(isZh ? "事件录像" : "Event Clips")}</span></label>
        <span class="cam-arc-meta">${esc(isZh ? `${Number(arcDev.clip_count || 0)} 条 · ${fmtClipBytes(arcDev.total_bytes || 0)}` : `${Number(arcDev.clip_count || 0)} · ${fmtClipBytes(arcDev.total_bytes || 0)}`)}</span>
      </div>
      <button type="button" class="btn sm" data-a="lazy" data-mod="ecosystems" data-fn="vid_open_cam_arc" data-did="${esc(arcDev.did)}">${icon("play", 14)}${esc(isZh ? `录像 (${Number(arcDev.clip_count || 0)})` : `Clips (${Number(arcDev.clip_count || 0)})`)}</button>
    </div>` : "";
    const camBottomHtml = (cfgDrawer || statDrawer || arcRowHtml || camFootHtml)
      ? `<div class="eco-card-bottom">${arcRowHtml}${statDrawer}${cfgDrawer}${camFootHtml}</div>`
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

  return `${toolbar}${xmDrawer}${addDrawer}${archiveDrawer}<div class="grid eco-cam-grid">${cardsHtml}</div>`;
}
