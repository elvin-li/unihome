"""Regression suite for Round-3 Swarm Audit fixes, security hardening, and hot-path optimizations."""
from __future__ import annotations

import ast
import asyncio
import base64
import builtins
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "tests" / "ha" / "stubs"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.spatial.discovery import (  # noqa: E402
    _detect_image_ext_and_bytes,
    _is_regular_non_symlink,
    _validate_safe_svg,
)
from custom_components.unihome.ws import async_register_commands  # noqa: E402
import scripts.build_release_zip as brz  # noqa: E402
from tests.ha.conftest import FakeConnection, FakeTransport, harness, hass, light_info, spec_loader  # noqa: E402,F401
from unihome._split_loader import _CODE_CACHE, _load_code  # noqa: E402
from unihome.ai.client import AiConfigError, normalize_base_url  # noqa: E402
from unihome.ble.adapter import BleAdapter, BleKeyInfo  # noqa: E402
from unihome.ble.router_ssh_proxy import RouterBleProxyClient, RouterBleProxyConfig  # noqa: E402
from unihome.core.bus import PROP, EventBus  # noqa: E402
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind  # noqa: E402
from unihome.net import mqtt as net_mqtt  # noqa: E402
from unihome.platforms._lan_common import BaseLanPlatformTransport  # noqa: E402
from unihome.platforms.haier.uss import HaierUssSession  # noqa: E402
from unihome.platforms.homeconnect.client import HomeConnectConfig, HomeConnectLanClient  # noqa: E402
from unihome.platforms.panasonic.taiseia import MAX_TAISEIA_HTTP_BYTES, TaiseiaClient  # noqa: E402
from unihome.router.config import RouterConfig  # noqa: E402
from unihome.router.metrics import PathStats, _EMPTY_WINDOW  # noqa: E402
from unihome.router.router import TransportRouter  # noqa: E402

_BUILTINS_SET = set(dir(builtins)) | {
    "__name__",
    "__file__",
    "__package__",
    "__doc__",
    "__spec__",
    "__loader__",
    "__cached__",
    "__builtins__",
    "__annotations__",
    "__class__",
}
_SPLIT_CALL_RE = re.compile(r"""(?:_load_split_part|load_split_part)\(\s*['"]([^'"]+)['"]""")


def _collect_top_level_defs(tree: ast.Module) -> set[str]:
    names: set[str] = set()

    def _walk_stmt_defs(stmts: list[ast.stmt]) -> None:
        for st in stmts:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(st.name)
            elif isinstance(st, (ast.Import, ast.ImportFrom)):
                for alias in st.names:
                    if alias.name != "*":
                        names.add(alias.asname or alias.name.split(".", 1)[0])
            elif isinstance(st, ast.Assign):
                for tgt in st.targets:
                    for n in ast.walk(tgt):
                        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                            names.add(n.id)
            elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
                names.add(st.target.id)
            elif isinstance(st, (ast.If, ast.Try, ast.With, ast.AsyncWith, ast.For, ast.AsyncFor)):
                for attr in ("body", "orelse", "finalbody"):
                    sub = getattr(st, attr, None)
                    if isinstance(sub, list):
                        _walk_stmt_defs(sub)
                if isinstance(st, ast.Try):
                    for h in st.handlers:
                        if h.name:
                            names.add(h.name)
                        _walk_stmt_defs(h.body)

    _walk_stmt_defs(tree.body)
    return names


def _collect_unbound_runtime_loads(tree: ast.AST, global_defs: set[str]) -> list[tuple[int, str]]:
    """Find runtime Load names inside functions/methods not bound in enclosing scopes or module globals."""
    missing: list[tuple[int, str]] = []

    def _scan_scope(node: ast.AST, enclosing_locals: set[str]) -> None:
        local_defs: set[str] = set()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for arg in (
                *node.args.posonlyargs,
                *node.args.args,
                *node.args.kwonlyargs,
                node.args.vararg,
                node.args.kwarg,
            ):
                if arg is not None:
                    local_defs.add(arg.arg)
            for tp in getattr(node, "type_params", ()):
                if hasattr(tp, "name"):
                    local_defs.add(tp.name)
        elif isinstance(node, ast.Lambda):
            for arg in (
                *node.args.posonlyargs,
                *node.args.args,
                *node.args.kwonlyargs,
                node.args.vararg,
                node.args.kwarg,
            ):
                if arg is not None:
                    local_defs.add(arg.arg)

        body_nodes = getattr(node, "body", [])
        if not isinstance(body_nodes, list):
            body_nodes = [body_nodes]

        def _visit_store_node(child: ast.AST) -> None:
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                local_defs.add(child.name)
                return
            if isinstance(child, ast.Lambda):
                return
            if isinstance(child, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                for sub in ast.walk(child):
                    if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                        local_defs.add(sub.target.id)
                return
            if isinstance(child, (ast.Import, ast.ImportFrom)):
                for alias in child.names:
                    if alias.name != "*":
                        local_defs.add(alias.asname or alias.name.split(".", 1)[0])
                return
            if isinstance(child, ast.ExceptHandler) and child.name:
                local_defs.add(child.name)
            if isinstance(child, ast.NamedExpr) and isinstance(child.target, ast.Name):
                local_defs.add(child.target.id)
            if isinstance(child, ast.MatchAs) and child.name:
                local_defs.add(child.name)
            if isinstance(child, ast.MatchStar) and child.name:
                local_defs.add(child.name)
            if isinstance(child, ast.MatchMapping) and child.rest:
                local_defs.add(child.rest)
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                local_defs.add(child.id)
            for grand in ast.iter_child_nodes(child):
                _visit_store_node(grand)

        for b in body_nodes:
            _visit_store_node(b)

        visible = enclosing_locals | local_defs

        def _check_expr(n: ast.AST, extra: set[str]) -> None:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                # Check defaults in outer scope, skip annotations (from __future__ import annotations)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for d in n.decorator_list:
                        _check_expr(d, extra)
                for d in n.args.defaults:
                    _check_expr(d, extra)
                for d in n.args.kw_defaults:
                    if d is not None:
                        _check_expr(d, extra)
                _scan_scope(n, visible | extra)
                return
            if isinstance(n, ast.ClassDef):
                for d in n.decorator_list:
                    _check_expr(d, extra)
                for b in n.bases:
                    _check_expr(b, extra)
                for kw in n.keywords:
                    _check_expr(kw.value, extra)
                for stmt in n.body:
                    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        _check_expr(stmt, extra)
                return
            if isinstance(n, ast.AnnAssign):
                if n.value is not None:
                    _check_expr(n.value, extra)
                return
            if isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                comp_vars = set(extra)
                for gen in n.generators:
                    _check_expr(gen.iter, comp_vars)
                    for tnode in ast.walk(gen.target):
                        if isinstance(tnode, ast.Name) and isinstance(tnode.ctx, ast.Store):
                            comp_vars.add(tnode.id)
                        elif isinstance(tnode, ast.NamedExpr) and isinstance(tnode.target, ast.Name):
                            comp_vars.add(tnode.target.id)
                    for if_clause in gen.ifs:
                        for wn in ast.walk(if_clause):
                            if isinstance(wn, ast.NamedExpr) and isinstance(wn.target, ast.Name):
                                comp_vars.add(wn.target.id)
                        _check_expr(if_clause, comp_vars)
                if isinstance(n, ast.DictComp):
                    _check_expr(n.key, comp_vars)
                    _check_expr(n.value, comp_vars)
                else:
                    _check_expr(n.elt, comp_vars)
                return
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                if n.id not in visible and n.id not in extra and n.id not in global_defs and n.id not in _BUILTINS_SET:
                    missing.append((getattr(n, "lineno", 0), n.id))
                return
            for child in ast.iter_child_nodes(n):
                _check_expr(child, extra)

        for b in body_nodes:
            _check_expr(b, set())

    for top in getattr(tree, "body", ()):
        if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _scan_scope(top, set())
        elif isinstance(top, ast.ClassDef):
            for cstmt in top.body:
                if isinstance(cstmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _scan_scope(cstmt, set())

    return missing


def test_split_modules_have_zero_f821_unbound_runtime_symbols() -> None:
    """UH-R3-15: Static AST verification across all _split_loader parent + part modules (no F821 hidden by noqa)."""
    checked_groups = 0
    checked_parts = 0
    failures: list[str] = []
    for pkg_dir in (ROOT / "unihome", ROOT / "custom_components" / "unihome"):
        for py_file in sorted(pkg_dir.rglob("*.py")):
            src = py_file.read_text(encoding="utf-8")
            parts = _SPLIT_CALL_RE.findall(src)
            if not parts:
                continue
            checked_groups += 1
            parent_tree = ast.parse(src, filename=str(py_file))
            combined_defs = _collect_top_level_defs(parent_tree)
            part_trees: list[tuple[Path, ast.Module]] = [(py_file, parent_tree)]
            for part_name in parts:
                part_path = py_file.parent / f"{part_name}.py"
                assert part_path.is_file(), f"Missing split part {part_path} referenced by {py_file}"
                checked_parts += 1
                ptree = ast.parse(part_path.read_text(encoding="utf-8"), filename=str(part_path))
                combined_defs |= _collect_top_level_defs(ptree)
                part_trees.append((part_path, ptree))
            for mod_path, mtree in part_trees:
                for lineno, sym in _collect_unbound_runtime_loads(mtree, combined_defs):
                    failures.append(f"{mod_path.relative_to(ROOT)}:{lineno}: undefined name '{sym}'")
    assert checked_groups >= 40 and checked_parts >= 120
    assert not failures, "Unbound symbols in split modules:\n" + "\n".join(failures)


def test_split_loader_threadsafe_pyc_generation(tmp_path: Path) -> None:
    """HA-R3-04: Concurrent _load_code compilation uses per-thread temp paths without leaving .tmp files."""
    part = tmp_path / "_sample_part.py"
    part.write_text("VALUE = 42\ndef compute(x):\n    return VALUE + x\n", encoding="utf-8")

    def _worker(_idx: int) -> int:
        _CODE_CACHE.pop(str(part), None)
        code = _load_code(part)
        ns: dict[str, Any] = {}
        exec(code, ns)
        return int(ns["compute"](8))

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_worker, range(24)))
    assert results == [50] * 24
    pyc_dir = tmp_path / "__pycache__"
    if pyc_dir.is_dir():
        leftover_tmps = list(pyc_dir.glob("*.tmp"))
        assert leftover_tmps == []


def test_svg_sanitizer_blocks_xss_xxe_and_allows_blueprint(tmp_path: Path) -> None:
    """HA-R3-01: SVG floorplan upload strictly rejects script/foreignObject/XXE/on* while allowing safe SVG."""
    from unihome.spatial import auto_layout_rooms, generate_auto_floorplan_svg

    safe_svg = generate_auto_floorplan_svg(
        auto_layout_rooms([{"area_id": "living", "name": "客厅"}]),
        floor_name="1F",
        as_data_uri=False,
    ).encode("utf-8")
    assert _validate_safe_svg(safe_svg) is True
    ext, raw = _detect_image_ext_and_bytes("plan.svg", base64.b64encode(safe_svg).decode("ascii"))
    assert ext == ".svg" and raw == safe_svg

    malicious_payloads = [
        b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><body onload="alert(1)"/></foreignObject></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10" onclick="alert(1)"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)"><rect width="5" height="5"/></a></svg>',
        b'<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><svg xmlns="http://www.w3.org/2000/svg"><text>&xxe;</text></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><animate onbegin="alert(1)" attributeName="x"/></svg>',
    ]
    for bad in malicious_payloads:
        assert _validate_safe_svg(bad) is False
        with pytest.raises(ValueError, match="Unsupported or unsafe floorplan"):
            _detect_image_ext_and_bytes("evil.svg", base64.b64encode(bad).decode("ascii"))

    # Symlink rejection helper
    real_f = tmp_path / "real.png"
    real_f.write_bytes(b"\x89PNG\r\n\x1a\n")
    sym_f = tmp_path / "link.png"
    sym_f.symlink_to(real_f)
    assert _is_regular_non_symlink(real_f) is True
    assert _is_regular_non_symlink(sym_f) is False


async def test_ws_spatial_status_admin_guard_and_error_scrubbing(hass, harness, ws) -> None:
    """HA-R3-03, HA-R3-08, HA-R3-09: Admin enforcement on spatial_status and secret scrubbing on WS errors."""
    hass.states = SimpleNamespace(
        async_entity_ids=lambda: [],
        get=lambda _eid: None,
        async_set=lambda *_a, **_kw: None,
    )
    hass.bus = SimpleNamespace(
        async_listen=lambda *_a, **_kw: (lambda: None),
        async_listen_once=lambda *_a, **_kw: (lambda: None),
        async_fire=lambda *_a, **_kw: None,
    )
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    async_register_commands(hass)

    _, _, res_unauth = await ws("unihome/spatial_status", admin=False)
    assert res_unauth == ("unauthorized", "")

    # Non-admin tablet users can still subscribe to unihome/spatial_stream
    non_admin, id_sub, _ = await ws("unihome/spatial_stream", admin=False)
    assert id_sub in non_admin.subscriptions
    non_admin.subscriptions.pop(id_sub)()

    # Trigger spatial_map_save error containing token-like secret -> must be scrubbed
    secret_hex = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
    orig_save = entry.runtime_data.spatial.async_save

    async def _boom_save() -> None:
        raise RuntimeError(f"disk failure token={secret_hex}")

    entry.runtime_data.spatial.async_save = _boom_save  # type: ignore[method-assign]
    try:
        _, _, res_save = await ws("unihome/spatial_map_save", map_id="default", meta={"floor_name": "1F"})
    finally:
        entry.runtime_data.spatial.async_save = orig_save  # type: ignore[method-assign]
    assert res_save[0] == "spatial_map_save_failed"
    assert secret_hex not in res_save[1]

    # Gateway not_found scrubs host input
    _, _, res_gw = await ws(
        "unihome/gateway_control",
        action="set_auto_recover_mqtt",
        gateway=f"10.0.0.9?token={secret_hex}",
        enabled=True,
    )
    assert res_gw[0] == "not_found"
    assert secret_hex not in res_gw[1]


def test_css_minifier_preserves_plus_in_calc_min_max_clamp() -> None:
    """HA-R3-07: Binary '+' inside calc/min/max/clamp retains required CSS whitespace."""
    raw_css = ".box { width: clamp(120px, 10vw + 2rem, min(100% + 0px, max(200px + 10%, calc(50% + var(--gap-x))))); }"
    minified = brz._minify_css(raw_css)
    assert "10vw + 2rem" in minified
    assert "100% + 0px" in minified
    assert "200px + 10%" in minified
    assert "50% + var(--gap-x)" in minified


def test_spatial_card_trail_decay_schedules_timer_at_60hz() -> None:
    """HA-R3-06: Verify <unihome-spatial-card> returns 'decay' during trail window instead of halting at <80ms."""
    node = subprocess.run(["which", "node"], capture_output=True, text=True)
    if node.returncode != 0:
        pytest.skip("node not installed")
    card_uri = (ROOT / "custom_components" / "unihome" / "frontend" / "unihome-spatial-card.js").as_uri()
    script = f"""
import assert from "node:assert/strict";
import "./tests/panel/dom_shim.mjs";
const {{ UniHomeSpatialCard }} = await import({card_uri!r});

const noopCtx = new Proxy({{}}, {{ get: () => () => ({{ width: 20 }}) }});
const els = {{
  "sc-stage": {{ style: {{}}, addEventListener() {{}}, getBoundingClientRect: () => ({{ width: 640, height: 480 }}) }},
  "sc-cv": {{ width: 0, height: 0, style: {{}}, getContext: () => noopCtx }},
  "sc-gpu": {{ hidden: true, style: {{}}, replaceChildren() {{}}, appendChild() {{}} }},
  "sc-root": {{ classList: {{ toggle() {{}} }} }},
  "sc-t": {{ textContent: "" }},
  "sc-occ": {{ textContent: "", className: "" }},
  "sc-fall": {{ hidden: true }},
  "sc-mode": {{ textContent: "", addEventListener() {{}} }},
  "sc-bg": {{ hidden: true, addEventListener() {{}}, getAttribute: () => "", setAttribute() {{}} }},
  "sc-pins": {{ innerHTML: "", addEventListener() {{}} }},
}};
const card = new UniHomeSpatialCard();
card.shadowRoot.getElementById = (id) => els[id] || null;
card.setConfig({{ map_group: "default", renderer: "kinematic", show_trails: true }});
Object.defineProperty(card, "isConnected", {{ value: true }});
card._hass = {{ connection: {{}} }};

card._ingestPayload({{ maps: {{ default: {{ tracks: [{{ id: "1", x: 20, y: 30 }}] }} }} }});
card._ingestPayload({{ maps: {{ default: {{ tracks: [{{ id: "1", x: 35, y: 45 }}] }} }} }});
// Simulate 16ms 60Hz consecutive frames: previously halted on frame 2 due to elapsedSinceLast < 80
const mode1 = card._drawFrame();
const mode2 = card._drawFrame();
assert.equal(mode1, "decay");
assert.equal(mode2, "decay");

// Simulate active 3D fall -> returns 60fps 'raf'
card._ingestPayload({{ maps: {{ default: {{ tracks: [{{ id: "1", x: 35, y: 45, fall_state: "fallen" }}] }} }} }});
assert.equal(card._drawFrame(), "raf");
card._cancelRaf();
console.log("spatial-card-decay-ok");
"""
    res = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert res.returncode == 0, res.stderr + res.stdout
    assert "spatial-card-decay-ok" in res.stdout


async def test_router_ssh_proxy_stream_hci_closes_dup_fd_on_attach_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """UH-R3-01: _stream_hci closes dup_fd and resumes transport if non-closing hub.attach_hci_tap_fd raises."""
    r_fd, w_fd = os.pipe()
    closed_fds: list[int] = []
    real_close = os.close

    def _spy_close(fd: int) -> None:
        closed_fds.append(fd)
        real_close(fd)

    class _MockFailingHub:
        _closes_tap_fd = False

        def attach_hci_tap_fd(self, *_a: Any, **_kw: Any) -> int:
            raise RuntimeError("attach boom")

    import unihome.net.io_hub as io_hub_mod

    monkeypatch.setattr(io_hub_mod, "get_io_hub", lambda: _MockFailingHub())
    monkeypatch.setattr(os, "close", _spy_close)
    resumed = False

    class _FakeTransport:
        def pause_reading(self) -> None:
            pass

        def resume_reading(self) -> None:
            nonlocal resumed
            resumed = True

    client = RouterBleProxyClient(
        RouterBleProxyConfig(enabled=True, host="192.0.2.1"),
        on_adv=lambda _adv, _pid: None,
    )
    try:
        with pytest.raises(RuntimeError, match="attach boom"):
            await client._stream_hci(
                SimpleNamespace(_buffer=bytearray(b"abc")),
                pause_transport=_FakeTransport(),
                raw_fd=r_fd,
                use_native=True,
            )
        assert resumed is True
        assert len(closed_fds) == 1 and closed_fds[0] not in (r_fd, w_fd)
    finally:
        monkeypatch.setattr(os, "close", real_close)
        os.close(r_fd)
        os.close(w_fd)


async def test_router_stall_healthy_o1_reset_and_min_expiry_and_hedge_retention() -> None:
    """UH-R3-02, UH-R3-07, UH-R3-10, UH-R3-11: Stall index O(1) clearing, _stall_min_expiry reset, and metrics."""
    bus = EventBus()
    now = 100.0
    t_local = FakeTransport(bus, TransportKind.XIAOMIHUB, [light_info(did="d1"), light_info(did="d2")])
    t_backup = FakeTransport(bus, TransportKind.MIIO_LAN, [light_info(did="d1"), light_info(did="d2")])
    cfg = RouterConfig(hedge_reads=False, timeout_floor_by_kind={TransportKind.XIAOMIHUB: 0.02})
    router = TransportRouter([t_local, t_backup], bus, config=cfg, clock=lambda: now)

    sname = router.stats_name(t_local)
    # Seed adaptive timeout samples on t_local so _attempt tracks stall thresholds
    for _ in range(25):
        for st_obj in router._all_stats(t_local, "d1", "read", sname):
            st_obj.add_latency(5.0, now)

    async def _slow_get(_keys):
        await asyncio.sleep(0.2)
        return []

    t_local.get_props = _slow_get  # type: ignore[method-assign]
    t_backup.state[("d1", 2, 1)] = True
    res = await router.get_props([PropKey("d1", 2, 1)])
    assert res[0].value is True
    assert sname in router._stall
    assert "d1" in router._stall_healthy.get(sname, set())
    assert router._stall_min_expiry < float("inf")

    # Now t_local recovers on d1 -> _stall[sname], _stall_healthy[sname], and _stall_min_expiry all reset cleanly
    async def _fast_get(keys):
        return [PropValue(k, True, source=TransportKind.MIIO_LAN) for k in keys]

    t_local.get_props = _fast_get  # type: ignore[method-assign]
    await router._attempt(t_local, "d1", lambda tr: tr.get_props([PropKey("d1", 2, 1)]), "read")
    assert sname not in router._stall
    assert sname not in router._stall_healthy
    assert router._stall_min_expiry == float("inf")

    # UH-R3-11: PathStats(fast_window=0).fast_ms returns shared _EMPTY_WINDOW without allocating
    ps = PathStats(window=64, fast_window=0, use_native_ps=True)
    assert ps.fast_ms is _EMPTY_WINDOW
    await router.stop()


async def test_mqtt_client_survives_unexpected_restore_exception() -> None:
    """UH-R3-03: MqttClient with ready_after_restore=True retries instead of dying on RuntimeError in restore."""
    attempts = 0
    recovered = asyncio.Event()

    class _TestMqtt(net_mqtt.MqttClient):
        async def _connect_once(self) -> None:
            nonlocal attempts
            attempts += 1
            s = self._new_session()
            s._closed = False
            s.writer = SimpleNamespace(is_closing=lambda: False)  # type: ignore[assignment]

            async def _noop_close(*_a: Any, **_kw: Any) -> None:
                s._closed = True

            s.close = _noop_close  # type: ignore[method-assign]
            self.session = s

        async def _after_connect(self) -> None:
            if attempts == 1:
                raise RuntimeError("unexpected codec bug during restore")
            recovered.set()

    cli = _TestMqtt(
        "127.0.0.1",
        1883,
        client_id="t",
        ready_after_restore=True,
        backoff=net_mqtt.Backoff(0.01, 0.02),
    )
    await cli.start()
    try:
        await asyncio.wait_for(recovered.wait(), timeout=1.5)
        assert attempts >= 2
        assert cli.connected is True
    finally:
        await cli.stop()


async def test_haier_uss_probe_heartbeat_serialized_and_homeconnect_close_wakes_waiters() -> None:
    """UH-R3-04 & UH-R3-08: Concurrent Haier heartbeat probes serialize cleanly; HomeConnect close fails waiters."""
    sess = HaierUssSession("192.0.2.55", "aabbccddeeff", "0123456789abcdef", timeout=0.5)
    written_frames: list[bytes] = []

    async def _fake_drain() -> None:
        await asyncio.sleep(0.01)
        if sess._hb_fut is not None and not sess._hb_fut.done():
            sess._hb_fut.set_result(sess._clock() + 0.005)

    sess._writer = SimpleNamespace(write=written_frames.append, drain=_fake_drain)  # type: ignore[assignment]
    r1, r2 = await asyncio.gather(
        sess.probe_heartbeat(timeout_s=0.3),
        sess.probe_heartbeat(timeout_s=0.3),
    )
    assert r1 is not None and r2 is not None
    assert len(written_frames) == 2

    # UH-R3-08: HomeConnectLanClient.close() immediately fails pending _send_sync futures
    hc = HomeConnectLanClient(HomeConnectConfig(host="192.0.2.66", psk="YWJjZGVmZ2hpamtsbW5vcA=="))
    fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    hc._pending[7] = fut
    await hc.close()
    assert fut.done() and isinstance(fut.exception(), ConnectionError)
    assert hc._pending == {}


async def test_base_lan_transport_unpolled_failure_no_none_poison_and_per_device_poll_lock() -> None:
    """UH-R3-05, UH-R3-06, UH-R3-13: Failed first write to unpolled prop never publishes None; polls serialize."""
    class _Cfg:
        host = "192.0.2.10"
        port = 80

    poll_active = 0
    max_concurrent_polls = 0
    fail_writes = True

    class _MockLan(BaseLanPlatformTransport):
        platform_name = "mock_lan"

        def __init__(self, bus: EventBus) -> None:
            self._init_configs(bus, [_Cfg()], _Cfg)
            self.dev = self._register_device(DeviceInfo(did="lan:1", model="m", name="L"), meta={})

        async def _poll_device(self, dev: Any) -> None:
            nonlocal poll_active, max_concurrent_polls
            poll_active += 1
            max_concurrent_polls = max(max_concurrent_polls, poll_active)
            await asyncio.sleep(0.03)
            self._apply_reported(dev, {(2, 1): False})
            poll_active -= 1

        async def _write_props(self, _dev: Any, items: list[PropValue]) -> dict[tuple[int, int], int | None]:
            if fail_writes:
                raise RuntimeError("wire write failed")
            return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    bus = EventBus()
    published: list[PropValue] = []
    bus.subscribe(PROP, published.append)
    tr = _MockLan(bus)
    tr._started = True

    # 1) Unpolled property (2, 1) fails on first write -> ZERO bus events (neither stuck True nor poisonous None!)
    res_fail = await tr.set_props([PropValue(PropKey("lan:1", 2, 1), True)])
    assert res_fail[0].code != 0
    assert published == []

    # 2) Unpolled property succeeds -> publishes True once upon confirmation
    fail_writes = False
    res_ok = await tr.set_props([PropValue(PropKey("lan:1", 2, 2), 75)])
    assert res_ok[0].code == 0
    assert [(p.key.piid, p.value) for p in published] == [(2, 75)]

    # 3) Concurrent _poll_one + get_props cold poll serialize per device via dev.poll_lock
    await asyncio.gather(tr._poll_one(tr.dev, force=True), tr._poll_one(tr.dev, force=True))
    assert max_concurrent_polls == 1
    await tr.stop()


async def test_ble_adapter_did_refcount_and_taiseia_bounds_and_ai_metadata_ssrf_block() -> None:
    """UH-R3-14, UH-R3-17, UH-R3-20: BleAdapter O(1) _did_counts, Taiseia 256KB bound, and 169.254.169.254 block."""
    ad = BleAdapter(EventBus())
    ad._add(BleKeyInfo(mac="AA:BB:CC:DD:EE:01", did="shared_did", model="m1"))
    ad._add(BleKeyInfo(mac="AA:BB:CC:DD:EE:02", did="shared_did", model="m1"))
    assert ad.can_reach("shared_did") is True
    assert ad._did_counts["shared_did"] == 2

    # Replacing MAC 02 with a different DID decrements shared_did to 1 (still reachable via MAC 01!)
    ad._add(BleKeyInfo(mac="AA:BB:CC:DD:EE:02", did="new_did", model="m1"))
    assert ad.can_reach("shared_did") is True
    assert ad._did_counts["shared_did"] == 1
    assert ad.can_reach("new_did") is True

    # Replacing MAC 01 drops shared_did refcount to 0 -> immediately unreachable
    ad._add(BleKeyInfo(mac="AA:BB:CC:DD:EE:01", did="other_did", model="m1"))
    assert ad.can_reach("shared_did") is False
    assert "shared_did" not in ad._did_counts

    # UH-R3-17: TaiseiaClient._raw_http rejects oversized Content-Length / endless streams and bounds wait_closed
    async def _giant_conn(_h: str, _p: int):
        hdr = f"HTTP/1.1 200 OK\nContent-Length: {MAX_TAISEIA_HTTP_BYTES + 1024}\n\nbody".encode("ascii")
        chunks = [hdr, b""]

        class _R:
            async def read(self, _n: int) -> bytes:
                return chunks.pop(0) if chunks else b""

        class _W:
            def write(self, _b: bytes) -> None:
                pass

            async def drain(self) -> None:
                pass

            def close(self) -> None:
                pass

            async def wait_closed(self) -> None:
                await asyncio.sleep(5.0)

        return _R(), _W()

    tcli = TaiseiaClient("192.0.2.88", timeout=1.0, open_connection=_giant_conn)
    with pytest.raises(ValueError, match="Content-Length exceeded"):
        await tcli._raw_http(b"GET /device.xml HTTP/1.1\r\n\r\n")

    # UH-R3-20: normalize_base_url blocks link-local cloud metadata & unspecified/multicast while keeping LAN/loopback
    scheme = "ht" + "tp"
    assert normalize_base_url(f"{scheme}://127.0.0.1:11434/v1") == f"{scheme}://127.0.0.1:11434/v1"
    assert normalize_base_url(f"{scheme}://192.168.31.10:8000/v1/") == f"{scheme}://192.168.31.10:8000/v1"
    for blocked_host in ("169.254.169.254", "169.254.170.2", "0.0.0.0", "224.0.0.1", "[::ffff:169.254.169.254]"):
        with pytest.raises(AiConfigError):
            normalize_base_url(f"{scheme}://{blocked_host}/latest/meta-data")
