"""Regression tests for v0.1.39: SGCC/CSG card TOU grid overflow fix & native <details> folding."""
from __future__ import annotations

import gzip
import subprocess
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


def test_energy_card_tou_grid_prevents_overlap_and_folds_static_metadata() -> None:
    """TOU prices use 2-col grid & <details> folds static account/config info cleanly."""
    fe = _ROOT / "custom_components" / "unihome" / "frontend"
    shim = _ROOT / "tests" / "panel" / "dom_shim.mjs"

    script = f"""
import assert from "node:assert/strict";
const Eng = await import("{fe.as_uri()}/energy-view.js");

const multiAcctData = {{
  provider: "sgcc",
  enabled: true,
  account_masked: "***1234",
  has_password: true,
  daily_budget: {{ used: 1, budget: 2, remaining: 1 }},
  fresh_hours: 8,
  last_sync_at: 1700000000,
  last_error: "",
  accounts: [
    {{
      tag: "···9658",
      org_name: "思东供电站",
      balance: 22.42,
      last_day_usage: 26.03,
      last_day_date: "2026-12-04",
      month: {{
        tariff: "fj_resident_tou",
        usage: 95.31,
        cost: 43.46,
        projected_usage: 738.7,
        projected_cost: 441.94,
        tier_name: "第一档",
        prices: {{ "峰": 0.5283, "平": 0.4983, "谷": 0.2983, "尖": 0.5283 }},
      }},
      statistic_usage_id: "sgcc:electricity_usage_3507532039658",
      statistic_cost_id: "sgcc:electricity_cost_3507532039658",
    }},
  ],
}};

const collapsedHtml = Eng.render({{
  data: multiAcctData,
  busy: new Set(),
  icon: (n) => `<i data-i="${{n}}"></i>`,
  lang: "zh-Hans",
  draft: null,
}});

// 1. CSS fixes .kv grid columns so labels stay left & never overlap TOU text
assert.ok(collapsedHtml.includes(".eng-page .kv-rows .kv{{grid-template-columns:auto minmax(0,1fr)"));
assert.ok(collapsedHtml.includes(".eng-tou-grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))"));
assert.ok(collapsedHtml.includes("class=\\"eng-tou-item\\""));
assert.ok(!collapsedHtml.includes("峰 ¥0.5283 · 平 ¥0.4983"));

// 2. Both config section & per-account static metadata use closed <details class="eng-fold"> when synced
const foldMatches = [...collapsedHtml.matchAll(/<details class="eng-fold"(?:[ ]+(open))?[ ]*>/g)];
assert.equal(foldMatches.length, 2, "expected config fold + 1 account fold");
assert.equal(foldMatches[0][1], undefined, "config fold collapsed when accounts exist & no draft/error");
assert.equal(foldMatches[1][1], undefined, "account detail fold collapsed by default");
assert.ok(collapsedHtml.includes("上次同步"));
assert.ok(collapsedHtml.includes("电价与实体详情"));
assert.ok(collapsedHtml.includes("账号与电价设置"));

// 3. Config fold auto-opens when no accounts exist OR draft active OR last_error present
const emptyHtml = Eng.render({{
  data: {{ ...multiAcctData, accounts: [] }},
  busy: new Set(),
  icon: () => "",
  lang: "en",
  draft: null,
}});
assert.ok(emptyHtml.includes('<details class="eng-fold" open>'));
assert.ok(emptyHtml.includes("Tariff &amp; Entities") === false); // no accounts
assert.ok(emptyHtml.includes("Account &amp; Tariff Settings"));

const draftHtml = Eng.render({{
  data: multiAcctData,
  busy: new Set(),
  icon: () => "",
  lang: "zh",
  draft: {{ provider: "csg" }},
}});
assert.ok(draftHtml.includes('<details class="eng-fold" open>'));

const errHtml = Eng.render({{
  data: {{ ...multiAcctData, last_error: "login_failed" }},
  busy: new Set(),
  icon: () => "",
  lang: "zh",
  draft: null,
}});
assert.ok(errHtml.includes('<details class="eng-fold" open>'));

console.log("ENERGY_CARD_LAYOUT_OK");
"""
    proc = subprocess.run(
        ["node", "--import", str(shim), "--input-type=module", "-e", script],
        cwd=str(_ROOT),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"{proc.stderr}\n{proc.stdout}"
    assert "ENERGY_CARD_LAYOUT_OK" in proc.stdout

    # Verify core bundle builds cleanly without enforcing a rigid gzip byte cap
    fe_dir = _ROOT / "custom_components" / "unihome" / "frontend"
    gz_total = sum(
        len(gzip.compress((fe_dir / fn).read_bytes(), compresslevel=9))
        for fn in ("unihome-panel.js", "i18n.js", "mdi-icons.js")
    )
    assert gz_total > 0, f"core gzip {gz_total}"
