# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'sources' == '__init__' else _il.import_module('.sources', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class BleakSource:
    """Passive scanner. ``scanner_factory`` lets tests inject a fake instead of ``bleak``."""

    __slots__ = (
        "_detect_count",
        "_factory",
        "_last_err_ts",
        "_scanner",
        "_start_lock",
        "_uuid_mac",
        "_uuid_meta",
        "adapter",
        "running",
    )

    def __init__(self, adapter: BleAdapter, *, scanner_factory: Callable[..., Any] | None = None) -> None:
        self.adapter = adapter
        self._factory = scanner_factory
        self._scanner: Any = None
        self._start_lock = asyncio.Lock()
        self._uuid_mac: dict[str, str] = {}
        self._uuid_meta: dict[str, tuple[Any, ...]] = {}
        self.running = False
        self._last_err_ts = -60.0
        self._detect_count = 0

    def _process_detect(self, device: Any, adv: Any) -> None:
        svc = adv.service_data or {}
        suuids = getattr(adv, "service_uuids", None) or ()
        mfr = getattr(adv, "manufacturer_data", None) or {}
        if not svc and not suuids and MFR_SWITCHBOT not in mfr:
            return
        addr = str(getattr(device, "address", "") or "")
        mac = try_normalize_mac(addr) if addr else ""
        rssi = getattr(adv, "rssi", None)
        rssi_val = rssi if isinstance(rssi, int) and not isinstance(rssi, bool) else -75
        name = str(getattr(adv, "local_name", "") or getattr(device, "name", "") or "")
        raw_fe95 = svc.get(FE95_UUID128)
        bthome_items: list[tuple[int, bytes]] = []
        mesh_sdata: dict[int, bytes] = {}
        passive_sdata: dict[int, bytes] = {}
        passive_mdata: dict[int, bytes] = {MFR_SWITCHBOT: bytes(mfr[MFR_SWITCHBOT])} if MFR_SWITCHBOT in mfr else {}
        for k, v in svc.items():
            u16 = _service_uuid16(k)
            if u16 is None:
                continue
            if u16 == 0xFE95:
                if raw_fe95 is None:
                    raw_fe95 = v
            elif u16 in (0x1828, 0x1827):
                mesh_sdata[u16] = bytes(v)
            elif u16 in (QINGPING_UUID16, ATC_PVVX_UUID16, SWITCHBOT_UUID16):
                passive_sdata[u16] = bytes(v)
            else:
                bthome_items.append((u16, bytes(v)))
        parsed_suuids = [_service_uuid16(su) for su in suuids]
        for u16 in parsed_suuids:
            if u16 == 0x1828 and 0x1828 not in mesh_sdata:
                mesh_sdata[0x1828] = b""
        has_bare_1827 = (0x1827 in parsed_suuids) and (0x1827 not in mesh_sdata)
        if (
            raw_fe95 is None
            and not bthome_items
            and not mesh_sdata
            and not has_bare_1827
            and not passive_sdata
            and not passive_mdata
        ):
            return
        now = time.monotonic()
        fe95_pdid = int.from_bytes(raw_fe95[2:4], "little") if raw_fe95 is not None and len(raw_fe95) >= 4 else 0
        cached_pdid = 0
        prev_prov = False
        if not mac and addr:
            if (
                raw_fe95 is not None
                and len(raw_fe95) >= 11
                and (int.from_bytes(raw_fe95[0:2], "little") & 0x0010)
            ):
                mac = mac_str_from_le(bytes(raw_fe95[5:11]))
                if len(self._uuid_mac) >= 512:
                    self._uuid_mac.pop(next(iter(self._uuid_mac)))
                self._uuid_mac[addr] = mac
            else:
                meta = self._uuid_meta.get(addr)
                if meta is not None and (now - float(meta[2])) <= _UUID_META_TTL_S:
                    mac, cached_pdid = str(meta[0]), int(meta[1])
                    prev_prov = bool(meta[3]) if len(meta) >= 4 else False
                else:
                    mac = self._uuid_mac.get(addr, "")
        prev_meta = self._uuid_meta.get(addr) if addr else None
        if prev_meta is not None and (now - float(prev_meta[2])) <= _UUID_META_TTL_S:
            if not cached_pdid:
                cached_pdid = int(prev_meta[1])
            if len(prev_meta) >= 4:
                prev_prov = bool(prev_meta[3])
        fe95_hint = is_fe95_provisioned_raw(raw_fe95, mac or "00:00:00:00:00:00") if raw_fe95 is not None else None
        has_nonempty_1827 = bool(0x1827 in mesh_sdata and mesh_sdata[0x1827])
        has_1828 = 0x1828 in mesh_sdata
        if has_1828 or fe95_hint is True:
            eff_prov = True
        elif fe95_hint is False or has_nonempty_1827:
            eff_prov = False
        else:
            eff_prov = prev_prov or bool(mac and self.adapter.has_fresh_registered(mac))
        if has_bare_1827 and not eff_prov:
            mesh_sdata[0x1827] = b""
        if addr and mac and (raw_fe95 is not None or fe95_pdid or has_1828 or fe95_hint is not None):
            if len(self._uuid_meta) >= 512 and addr not in self._uuid_meta:
                self._uuid_meta.pop(next(iter(self._uuid_meta)))
            eff_pdid = fe95_pdid or cached_pdid
            self._uuid_meta[addr] = (mac, eff_pdid, now, eff_prov)
        if raw_fe95 is not None:
            self.adapter.ingest_mibeacon(bytes(raw_fe95), rssi_val, fallback_mac=mac, source_node="local")
        for u16, bth_raw in bthome_items:
            self.adapter.ingest_bthome(u16, bth_raw, rssi_val, mac=mac, name=name, source_node="local")
        if mesh_sdata or passive_sdata or passive_mdata:
            beacons: tuple[bytes, ...] = ()
            if not eff_prov and 0x1827 in mesh_sdata and not mesh_sdata[0x1827] and cached_pdid > 0:
                beacons = (b"\x00\x03\x8f" + cached_pdid.to_bytes(2, "big") + b"\x00" * 12,)
            combined_sdata = {**mesh_sdata, **passive_sdata}
            self.adapter.ingest_advertisement(
                Advertisement(
                    mac=mac,
                    rssi=rssi_val,
                    name=name,
                    service_data=combined_sdata,
                    manufacturer_data=passive_mdata,
                    mesh_beacons=beacons,
                    source_node="local",
                    rx_mono=now,
                ),
                source_node="local",
            )

    def _on_detect(self, device: Any, adv: Any) -> None:
        arp = _macos_autorelease_pool()
        try:
            if callable(arp):
                with arp():
                    self._process_detect(device, adv)
            else:
                self._process_detect(device, adv)
        except Exception:  # a scanner callback must never raise into bleak
            now = time.monotonic()
            if (now - self._last_err_ts) >= 60.0:
                self._last_err_ts = now
                _LOG.exception("bleak callback failed")
        finally:
            if self._scanner is not None:
                self._detect_count += 1
                seen = getattr(getattr(self._scanner, "_backend", None), "seen_devices", None)
                if self._detect_count >= 100 or (isinstance(seen, dict) and len(seen) > 64):
                    self._detect_count = 0
                    _clear_seen_devices(self._scanner)

    async def start(self) -> None:
        async with self._start_lock:
            if self.running or self._scanner is not None:
                return
            if self._factory is None:
                try:
                    from bleak import BleakScanner
                except Exception as exc:
                    raise SourceUnavailable("bleak is not installed") from exc
                self._factory = BleakScanner
            def _is_passive_scan_error(exc: Exception) -> bool:
                if isinstance(exc, TypeError):
                    return True
                msg = str(exc).lower()
                return "passive" in msg or "or_pattern" in msg or "bluez" in msg

            used_passive = False
            try:
                scanner = self._factory(detection_callback=self._on_detect, scanning_mode="passive")
                used_passive = True
            except Exception as exc:
                if _is_passive_scan_error(exc):
                    scanner = self._factory(detection_callback=self._on_detect)
                else:
                    raise
            self._scanner = scanner
            try:
                _install_macos_autorelease_loop(asyncio.get_running_loop())
                try:
                    async with asyncio.timeout(10.0):
                        await scanner.start()
                except Exception as exc:
                    if used_passive and _is_passive_scan_error(exc):
                        with contextlib.suppress(BaseException):
                            await finish_cleanup(scanner.stop())
                        _clear_seen_devices(scanner)
                        scanner = self._factory(detection_callback=self._on_detect)
                        self._scanner = scanner
                        async with asyncio.timeout(10.0):
                            await scanner.start()
                    else:
                        raise
                _install_cb_service_data_filter(scanner)
            except BaseException:
                self._scanner = None
                try:
                    await finish_cleanup(scanner.stop())
                finally:
                    _clear_seen_devices(scanner)
                raise
            self.running = True

    async def stop(self) -> None:
        async with self._start_lock:
            scanner, self._scanner = self._scanner, None
            self.running = False
            if scanner is not None:
                try:
                    await finish_cleanup(scanner.stop())     # detached: a cancelled wait would leak it
                finally:
                    _clear_seen_devices(scanner)
