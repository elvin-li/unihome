// Panel render cost with N fake devices: first paint, one "device" push, one HA state change.
// Run: node --import ../tests/panel/dom_shim.mjs panel_bench.mjs <frontend dir> [devices=500] [rounds=15]
// The dom shim has no DOM, so this measures the JavaScript work of a repaint (templates,
// filtering, sorting, string joins), not the browser's innerHTML parse and layout.
import { pathToFileURL } from "node:url";

const dir = process.argv[2];
const N = Number(process.argv[3] || 500);
const ROUNDS = Number(process.argv[4] || 15);
const P = await import(pathToFileURL(`${dir}/unihome-panel.js`));
const { loadAllLangs } = await import(pathToFileURL(`${dir}/i18n.js`));
await loadAllLangs();

let pending = null;
globalThis.requestAnimationFrame = (f) => { pending = f; return 1; };
const flush = () => { const f = pending; pending = null; if (f) f(); };

const states = {};
const devices = [];
for (let i = 0; i < N; i++) {
  const did = String(100000 + i), kind = i % 5, room = `Room ${i % 25}`;
  const ents = [];
  if (kind === 0 || kind === 1) {
    const eid = `light.l${i}`;
    ents.push({ key: "light_2", platform: "light", name: "Light", primary: true, entity_id: eid });
    states[eid] = { state: i % 3 ? "on" : "off", attributes: { brightness: 40 + (i % 200) } };
    ents.push({ key: "sensor_9", platform: "sensor", name: "RSSI", entity_id: `sensor.r${i}`, device_class: "signal_strength", unit: "dBm" });
    states[`sensor.r${i}`] = { state: String(-40 - (i % 40)), attributes: {} };
  } else if (kind === 2) {
    const eid = `switch.p${i}`;
    ents.push({ key: "switch_2", platform: "switch", name: "Plug", primary: true, entity_id: eid });
    states[eid] = { state: i % 2 ? "on" : "off", attributes: {} };
  } else if (kind === 3) {
    ents.push({ key: "sensor_2", platform: "sensor", name: "Temp", primary: true, entity_id: `sensor.t${i}`, device_class: "temperature", unit: "°C" });
    ents.push({ key: "sensor_3", platform: "sensor", name: "Hum", entity_id: `sensor.h${i}`, device_class: "humidity", unit: "%" });
    states[`sensor.t${i}`] = { state: String(18 + (i % 9)), attributes: { unit_of_measurement: "°C" } };
    states[`sensor.h${i}`] = { state: String(40 + (i % 30)), attributes: { unit_of_measurement: "%" } };
  } else {
    const eid = `cover.c${i}`;
    ents.push({ key: "cover_2", platform: "cover", name: "Curtain", primary: true, entity_id: eid });
    states[eid] = { state: "open", attributes: { current_position: i % 100 } };
  }
  const path = i % 7 === 0 ? "cloud_http" : "xiaomihub";
  devices.push({
    did, name: `Device ${i}`, model: ["yeelink.light.a", "yeelink.light.a", "cuco.plug.v3", "lumi.sensor_ht.b", "x.curtain.y"][kind],
    room, protocol: "wifi", online: i % 11 !== 0, path, kind: path, p50_ms: 5 + (i % 40),
    paths: [{ name: path, kind: path, p50_ms: 5 }], fallbacks: ["cloud_http"], entities: ents,
  });
}

const conn = { sendMessagePromise: async () => ({}), subscribeMessage: async () => () => {} };
const mk = (st) => ({ language: "en", states: st, connection: conn, callService: async () => {} });
const el = new P.UniHomePanel();
el._hass = mk(states);
Object.assign(el._s, {
  status: { counts: {}, transports: [{ name: "xiaomihub", kind: "xiaomihub", state: "connected", rtt_ms: 5 }], cloud: { logged_in: true, methods: [] }, hubs: { central: [], gateways: [] } },
  hist: {}, settings: {}, schema: [], logs: [],
});
await el._needLang();                         // language is already loaded; no-op
let cards = 0;
const realCard = el._devCard;
el._devCard = function (...a) { cards++; return realCard.apply(this, a); };
if (typeof el._sensPill === "function") {
  const realSens = el._sensPill;
  el._sensPill = function (...a) { cards++; return realSens.apply(this, a); };
}

const ms = (t0) => Number(process.hrtime.bigint() - t0) / 1e6;
const median = (a) => [...a].sort((x, y) => x - y)[Math.floor(a.length / 2)];

// first render: devices arrive, the page paints
let t0 = process.hrtime.bigint();
el._setDevices({ devices, rooms: [] });
el._render(); flush();
const first = ms(t0), firstCards = cards;

// one "device" push (realistic state/route push including unchanged entities), the page repaints
const pushT = [], pushCards = [];
for (let r = 0; r < ROUNDS; r++) {
  cards = 0;
  const d = devices[(r * 37) % N];
  t0 = process.hrtime.bigint();
  el._onPush({
    event: "device",
    data: {
      did: d.did,
      p50_ms: 100 + r,
      online: d.online,
      path: d.path,
      kind: d.kind,
      paths: d.paths,
      fallbacks: d.fallbacks,
      entities: d.entities.map((e) => ({ ...e })),
    },
  });
  flush();
  pushT.push(ms(t0)); pushCards.push(cards);
}

// one HA state change (a light's brightness), the page repaints
const hassT = [], hassCards = [];
for (let r = 0; r < ROUNDS; r++) {
  cards = 0;
  const i = ((r * 5) % N) - ((r * 5) % N) % 5;      // a light
  const eid = `light.l${i}`;
  const next = { ...states, [eid]: { state: "on", attributes: { brightness: 10 + r } } };
  states[eid] = next[eid];
  t0 = process.hrtime.bigint();
  el.hass = mk(next);
  flush();
  hassT.push(ms(t0)); hassCards.push(cards);
}
// a state change that does not touch any shown entity must not repaint
cards = 0;
t0 = process.hrtime.bigint();
el.hass = mk({ ...states, "sensor.other": { state: "1", attributes: {} } });
flush();
const unrelated = ms(t0), unrelatedCards = cards;

console.log(JSON.stringify({
  devices: N, rounds: ROUNDS,
  first_render_ms: +first.toFixed(2), first_render_cards: firstCards,
  push_ms_median: +median(pushT).toFixed(2), push_cards: median(pushCards),
  hass_change_ms_median: +median(hassT).toFixed(2), hass_change_cards: median(hassCards),
  unrelated_state_ms: +unrelated.toFixed(2), unrelated_state_cards: unrelatedCards,
}));
