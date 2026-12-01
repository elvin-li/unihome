# Contract request from lane pkg (R5)

## The integration needs the `unihome` package on the Python path

`custom_components/unihome` imports `unihome.*` (stack, core, transports). A HACS install
only copies `custom_components/unihome`, and `manifest.json` has `requirements: []`, so on a
clean Home Assistant the integration ends in `StackUnavailable` / `ConfigEntryNotReady`.

What pkg did without touching code: `scripts/build_release_zip.py` writes a manifest into the
release zip only, with `requirements: ["unihome @ https://github.com/elvin-li/unihome/archive/refs/tags/<tag>.zip"]`.
Home Assistant then pip-installs the package from the tag archive. The repository manifest is unchanged.

Open for the integrator: if lane `hacs` bundles the package inside `custom_components/unihome`
instead, drop the stamping in `build_release_zip.py` (`stamped_manifest`) and the matching
assertion in `tests/pkg/test_packaging.py`.
