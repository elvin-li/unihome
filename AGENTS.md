# UniHome Integration Development Standards

These project rules apply to all AI agents and contributors working on `custom_components/unihome/` and `unihome/`.

## 1. Latest Home Assistant Docs & Core Source First — Minimum Floor `2026.9.0`

- **Verify against latest HA first**: Before designing, coding, or refactoring HA integration logic, check the latest Home Assistant Developer Documentation (`https://developers.home-assistant.io/`) and inspect the installed Home Assistant Core source (`homeassistant` package in the active Python environment) rather than relying on stale API patterns.
- **Minimum HA floor is `2026.9.0`**:
  - Raise and synchronize the minimum version from `2024.7.0` to `2026.9.0` across `hacs.json` (`"homeassistant": "2026.9.0"`), `README.md` (both Chinese and English sections), and `tests/tests4/test_ha_floor.py`.
  - **Never** put `"homeassistant"` in `custom_components/unihome/manifest.json` (`hassfest` forbids unknown manifest keys; keep keys sorted alphabetically after `"domain"` and `"name"`).
- **Use HA `2026.9+` native APIs directly & remove legacy shims**:
  - Use typed `ConfigEntry[RuntimeData]` / `entry.runtime_data` where applicable instead of ad-hoc `hass.data[DOMAIN]` lookups (keep explicit test-injection hooks cleanly isolated).
  - Use `async_forward_entry_setups` / `async_unload_platforms`, `has_entity_name = True`, `translation_key`, `EntityDescription`, `StaticPathConfig`, and `homeassistant.helpers.*` directly.
  - Drop pre-`2026.9` compatibility shims, `ImportError` guards, `getattr` feature probes, and legacy fallback branches across:
    - `fan.py` (`FanEntityFeature.TURN_ON` / `TURN_OFF` directly)
    - `vacuum.py` (`VacuumActivity` and `activity` directly; drop legacy string `state` fallback)
    - `alarm_control_panel.py` (`AlarmControlPanelState` directly)
    - `ai_task.py` (`homeassistant.components.ai_task` directly)
    - `sgcc_hub.py` (`StatisticMeanType` and `unit_class` directly; drop `has_mean` and `StatisticMetaData.__annotations__` runtime probing; keep monetary `unit_class=None`)
    - `tests/tests4/test_ha_floor.py` (update `FLOOR = "2026.9.0"` and prune obsolete pre-`2026.9` `NEWER_THAN_FLOOR` / `NEWER_ATTRIBUTES` assertions).
  - Never run blocking I/O or synchronous `importlib.import_module` on the event loop; prefer static relative imports.

## 2. Organize Same-Type `.py` Modules as Python Subpackages

- Avoid keeping dozens of flat `.py` files in `custom_components/unihome/` (e.g., `ws_*.py`, `eco_*.py`, `ai_*.py`, `*_bridge.py`, `sgcc_*.py`).
- **Keep HA integration root contract files at `custom_components/unihome/`**:
  - `__init__.py`, `manifest.json`, `config_flow.py`, `const.py`, `diagnostics.py`, `system_health.py`, `device_trigger.py`, `strings.json`, `services.yaml`, `translations/`, `brand/`, and thin entity platform entry modules (`climate.py`, `sensor.py`, `binary_sensor.py`, `light.py`, `switch.py`, `fan.py`, `cover.py`, `vacuum.py`, `event.py`, etc.).
- **Group cohesive internal modules into directory-based Python packages** with explicit `__init__.py` exports:
  - `ws/` (`common.py`, `cloud.py`, `ecosystems.py`, `gateway.py`, `migration.py`, `panel.py`, `xiaoai.py`, `ai.py`)
  - `ecosystems/` (`aqara.py`, `collect.py`, `config.py`, `haier_cloud.py`, `matter_bridge.py`, `payload.py`, `sgcc_hub.py`, `sgcc_sensor.py`)
  - `bridges/` (`esphome.py`, `xiaoai.py`)
  - `ai/` (`control.py`, `pipeline.py`, `voice.py`, `voice_audit.py`)
  - `migration/` (`import_xh.py`, `legacy.py`)
  - `core/` (`badge.py`, `cloud.py`, `device_notices.py`, `display.py`, `filters.py`, `latency_store.py`, `login_flow.py`, `reauth.py`, `redact.py`, `settings.py`, `settings_labels.py`, `stack_adapter.py`, `supervisor.py`, `wizard.py`, with `runtime.py` and `entity.py` at component root)
- Use static relative imports (`from .ws import ...`) and verify `scripts/` / `zip_release` packaging includes every subpackage cleanly, with `hassfest` and `hacs` checks green.

## 3. Repository Hygiene

- Never commit local paths, LAN IPs, tokens, or secrets into tracked files.
- Always run `ruff check .` and `pytest` before committing or opening PRs.
