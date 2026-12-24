// Renders the Settings page from a real settings_get schema (JSON from settings.py) in all 13 languages
// and prints one JSON object: lang -> {labels: {key: text}, sections: [...], options: [...]} as the page shows them.
// Run: node --import ./dom_shim.mjs settings_langs.mjs <frontend dir> <schema.json>
import { pathToFileURL } from "node:url";
import { readFileSync } from "node:fs";

const [dir, schemaFile] = process.argv.slice(2);
const P = await import(pathToFileURL(`${dir}/unihome-panel.js`));
const Root = await import(pathToFileURL(`${dir}/root-view.js`));
const { loadAllLangs, LANGS } = await import(pathToFileURL(`${dir}/i18n.js`));
await loadAllLangs();
const schema = JSON.parse(readFileSync(schemaFile, "utf8"));
const conn = { sendMessagePromise: async () => ({}), subscribeMessage: async () => () => {} };
const settings = {};
for (const f of schema) settings[f.key] = f.default;
const out = {};
for (const [lang] of LANGS) {
  const el = new P.UniHomePanel();
  el._mods = { root: Root };
  el._hass = { language: "en", states: {}, connection: conn };
  Object.assign(el._s, { status: { counts: {}, transports: [], cloud: {}, hubs: {} }, hist: {}, settings, schema, draft: {}, logs: [], langPref: lang, lazyDraft: { settings: { set_tab: "all" } } });
  const html = el._p_settings();
  const text = (s) => s.replace(/<[^>]+>/g, "|").replace(/&amp;/g, "&").replace(/&#39;/g, "'").replace(/&quot;/g, '"').replace(/&lt;/g, "<").replace(/&gt;/g, ">");
  const labels = {}, helps = {};
  for (const f of schema) {
    const m = html.indexOf(`data-bind="set.${f.key}"`);
    const row = html.lastIndexOf('<div class="set">', m);
    const b = text(html.slice(row, m)).split("|").map((x) => x.trim()).filter(Boolean);
    labels[f.key] = b[0];
  }
  out[lang] = {
    labels,
    sections: [...html.matchAll(/<div class="card"><h2>([^<]*)<\/h2>/g)].map((x) => text(x[1])),
    options: [...html.matchAll(/<option value="(auto|on|off)"[^>]*>([^<]*)<\/option>/g)].map((x) => text(x[2])),
  };
}
console.log(JSON.stringify(out));
