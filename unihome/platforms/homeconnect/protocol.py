"""Home Connect local LAN protocol: mDNS discovery, TLS-PSK/AES framing, messages, and XML profiles."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hmac
import io
import json
import os
import socket
import ssl
import struct
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree as ET

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from unihome.platforms._lan_common import ipv4_broadcast_addrs, norm_mac_colon

MDNS_ADDR = "224.0.0.251"
MDNS_PORT = 5353
SERVICE_TYPE = "_homeconnect._tcp.local."
DEFAULT_TLS_PORT = 443
DEFAULT_AES_PORT = 80
MAX_PROFILE_UPLOAD_BYTES = 4 * 1024 * 1024

ENCRYPT_DIRECTION = b"E"
DECRYPT_DIRECTION = b"C"

# Standard BSH Home Connect feature map fallback (PDC 6.0 / Dishcare UIDs).
DEFAULT_BSH_FEATURES: dict[int, dict[str, Any]] = {
    256: {"name": "BSH.Common.Root.ActiveProgram", "kind": "activeProgram", "access": "readwrite"},
    257: {"name": "BSH.Common.Root.SelectedProgram", "kind": "selectedProgram", "access": "readwrite"},
    512: {"name": "BSH.Common.Command.AbortProgram", "kind": "command", "access": "writeonly"},
    517: {"name": "BSH.Common.Status.RemoteControlStartAllowed", "kind": "status", "access": "read"},
    523: {"name": "BSH.Common.Status.RemoteControlActive", "kind": "status", "access": "read"},
    524: {"name": "BSH.Common.Setting.ChildLock", "kind": "setting", "access": "readwrite"},
    525: {"name": "BSH.Common.Command.ResumeProgram", "kind": "command", "access": "writeonly"},
    527: {"name": "BSH.Common.Status.DoorState", "kind": "status", "access": "read", "values": {"0": "Open", "1": "Closed", "2": "Locked"}},
    539: {"name": "BSH.Common.Setting.PowerState", "kind": "setting", "access": "readwrite", "values": {"1": "Off", "2": "On", "3": "Standby"}},
    542: {"name": "BSH.Common.Option.ProgramProgress", "kind": "option", "access": "read"},
    544: {"name": "BSH.Common.Option.RemainingProgramTime", "kind": "option", "access": "read"},
    552: {"name": "BSH.Common.Status.OperationState", "kind": "status", "access": "read", "values": {"0": "Inactive", "1": "Ready", "2": "DelayedStart", "3": "Run", "4": "Pause", "5": "ActionRequired", "6": "Finished", "7": "Error", "8": "Aborting"}},
    4096: {"name": "Dishcare.Dishwasher.Status.ProgramPhase", "kind": "status", "access": "read", "values": {"0": "None", "1": "PreRinse", "2": "MainWash", "3": "FinalRinse", "4": "Drying"}},
    5136: {"name": "Dishcare.Dishwasher.Option.SilenceOnDemand", "kind": "option", "access": "readwrite"},
    8193: {"name": "Dishcare.Dishwasher.Program.Auto1", "kind": "program"},
    8194: {"name": "Dishcare.Dishwasher.Program.Intensiv70", "kind": "program"},
    8195: {"name": "Dishcare.Dishwasher.Program.Auto2", "kind": "program"},
    8196: {"name": "Dishcare.Dishwasher.Program.Eco50", "kind": "program"},
    8197: {"name": "Dishcare.Dishwasher.Program.Glas40", "kind": "program"},
    8198: {"name": "Dishcare.Dishwasher.Program.Auto3", "kind": "program"},
    8199: {"name": "Dishcare.Dishwasher.Program.Quick45", "kind": "program"},
    8200: {"name": "Dishcare.Dishwasher.Program.PreRinse", "kind": "program"},
    8201: {"name": "Dishcare.Dishwasher.Program.Kurz60", "kind": "program"},
    8202: {"name": "Dishcare.Dishwasher.Program.NightWash", "kind": "program"},
    8203: {"name": "Dishcare.Dishwasher.Program.Quick65", "kind": "program"},
    8211: {"name": "Dishcare.Dishwasher.Program.MagicDaily", "kind": "program"},
    8215: {"name": "Dishcare.Dishwasher.Program.MachineCare", "kind": "program"},
    8216: {"name": "Dishcare.Dishwasher.Program.SteamFresh", "kind": "program"},
    8217: {"name": "Dishcare.Dishwasher.Program.MaximumCleaning", "kind": "program"},
    8222: {"name": "Dishcare.Dishwasher.Program.QuickD", "kind": "program"},
    32828: {"name": "BSH.Common.Program.Favorite.001", "kind": "program"},
}


class HomeConnectProtocolError(Exception):
    """Protocol, framing, or profile parse error."""


class HomeConnectAuthError(HomeConnectProtocolError):
    """PSK/AES authentication or TLS-PSK handshake failure."""


@dataclass(slots=True)
class HomeConnectDiscoveryInfo:
    """Appliance discovered from ``_homeconnect._tcp.local.`` mDNS."""

    host: str
    port: int = DEFAULT_TLS_PORT
    ha_id: str = ""
    mac: str = ""
    brand: str = ""
    appliance_type: str = ""
    vib: str = ""
    name: str = ""
    tls: bool = True
    vers: str = ""


@dataclass(slots=True)
class HCMessage:
    """Local Home Connect WebSocket JSON envelope."""

    sid: int | None = None
    msg_id: int | None = None
    resource: str = ""
    version: int = 1
    action: str = "GET"
    data: Any = None
    code: int | None = None

    def respond(self, data: Any = None) -> HCMessage:
        return HCMessage(
            sid=self.sid,
            msg_id=self.msg_id,
            resource=self.resource,
            version=self.version,
            action="RESPONSE",
            data=data,
        )

    def dump(self) -> str:
        payload: dict[str, Any] = {
            "sID": self.sid,
            "msgID": self.msg_id,
            "resource": self.resource,
            "version": self.version,
            "action": self.action,
        }
        if self.data is not None:
            payload["data"] = self.data if isinstance(self.data, list) else [self.data]
        if self.code is not None:
            payload["code"] = self.code
        return json.dumps(payload, separators=(",", ":"))


def parse_hc_message(raw: str | Mapping[str, Any]) -> HCMessage:
    """Parse a JSON text message into :class:`HCMessage`."""
    obj = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(obj, Mapping):
        raise HomeConnectProtocolError("message payload must be a JSON object")
    try:
        sid = int(obj["sID"]) if obj.get("sID") is not None else None
        msg_id = int(obj["msgID"]) if obj.get("msgID") is not None else None
        resource = str(obj["resource"])
        version = int(obj.get("version") or 1)
        action = str(obj["action"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HomeConnectProtocolError(f"invalid HC message header: {exc}") from exc
    return HCMessage(
        sid=sid,
        msg_id=msg_id,
        resource=resource,
        version=version,
        action=action,
        data=obj.get("data"),
        code=int(obj["code"]) if obj.get("code") is not None else None,
    )


def decode_b64_key(raw: str) -> bytes:
    """Decode urlsafe/standard base64 (with or without padding) or hex key material."""
    s = str(raw or "").strip()
    if not s:
        raise HomeConnectAuthError("empty Home Connect key")
    padded = s + ("=" * (-len(s) % 4))
    try:
        dec = base64.urlsafe_b64decode(padded.encode("ascii"))
        if dec:
            return dec
    except Exception:
        pass
    if len(s) >= 32 and len(s) % 2 == 0:
        try:
            return bytes.fromhex(s)
        except ValueError:
            pass
    raise HomeConnectAuthError("invalid base64/hex Home Connect key")


def build_psk_ssl_context(psk: bytes) -> ssl.SSLContext:
    """Create a TLS 1.2 PSK client SSLContext supported on Python 3.13+ / OpenSSL."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    with contextlib.suppress(ssl.SSLError):
        ctx.set_ciphers("PSK")
    setter = getattr(ctx, "set_psk_client_callback", None)
    if not callable(setter):
        raise HomeConnectAuthError(
            "TLS-PSK requires Python 3.13+ with OpenSSL PSK callback support"
        )
    setter(lambda _hint: (None, psk))
    return ctx


class HCAesCipher:
    """Stateful AES-256-CBC + HMAC-SHA256 framing for older port-80 Home Connect appliances."""

    def __init__(self, psk64: str, iv64: str) -> None:
        psk = decode_b64_key(psk64)
        self._iv = decode_b64_key(iv64)
        if len(self._iv) != 16:
            raise HomeConnectAuthError("Home Connect AES IV must be 16 bytes")
        enckey = hmac.digest(psk, b"ENC", "sha256")
        self._mackey = hmac.digest(psk, b"MAC", "sha256")
        self._enc = Cipher(algorithms.AES(enckey), modes.CBC(self._iv)).encryptor()
        self._dec = Cipher(algorithms.AES(enckey), modes.CBC(self._iv)).decryptor()
        self._last_tx_hmac = bytes(16)
        self._last_rx_hmac = bytes(16)

    def encrypt(self, clear_msg: str | bytes, *, rng: Callable[[int], bytes] = os.urandom) -> bytes:
        raw = clear_msg.encode("utf-8") if isinstance(clear_msg, str) else bytes(clear_msg)
        pad_len = 16 - (len(raw) % 16)
        if pad_len == 1:
            pad_len += 16
        padded = raw + b"\x00" + rng(pad_len - 2) + bytes([pad_len])
        enc_msg = self._enc.update(padded)
        hmac_input = self._iv + ENCRYPT_DIRECTION + self._last_tx_hmac + enc_msg
        self._last_tx_hmac = hmac.digest(self._mackey, hmac_input, "sha256")[:16]
        return enc_msg + self._last_tx_hmac

    def decrypt(self, buf: bytes) -> str:
        if len(buf) < 32 or len(buf) % 16 != 0:
            raise HomeConnectProtocolError(f"invalid AES frame length {len(buf)}")
        enc_msg, recv_hmac = buf[:-16], buf[-16:]
        hmac_input = self._iv + DECRYPT_DIRECTION + self._last_rx_hmac + enc_msg
        calc_hmac = hmac.digest(self._mackey, hmac_input, "sha256")[:16]
        if not hmac.compare_digest(recv_hmac, calc_hmac):
            raise HomeConnectAuthError("AES-CBC frame HMAC verification failed")
        self._last_rx_hmac = recv_hmac
        plain = self._dec.update(enc_msg)
        pad_len = plain[-1]
        if pad_len < 2 or pad_len > len(plain):
            raise HomeConnectProtocolError("invalid AES-CBC frame padding")
        return plain[:-pad_len].decode("utf-8")


# ------------------------------------------------------------------ XML / profile parsing


def _safe_xml_root(xml_text: str) -> ET.Element:
    low = xml_text.lower()
    if "<!doctype" in low or "<!entity" in low:
        raise HomeConnectProtocolError("unsafe XML DOCTYPE/ENTITY declaration rejected")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise HomeConnectProtocolError(f"invalid profile XML: {exc}") from exc
    for el in root.iter():
        if "}" in el.tag:
            el.tag = el.tag.rsplit("}", 1)[-1]
    return root


def parse_feature_and_description_xml(
    feature_xml: str,
    desc_xml: str,
) -> dict[str, Any]:
    """Parse ``*_FeatureMapping.xml`` and ``*_DeviceDescription.xml`` into a compact feature table."""
    feat_root = _safe_xml_root(feature_xml)
    desc_root = _safe_xml_root(desc_xml)

    uid_names: dict[int, str] = {}
    enums: dict[int, dict[str, str]] = {}

    for el in feat_root.findall(".//featureDescription/feature"):
        ref_uid = el.attrib.get("refUID")
        name = (el.text or "").strip()
        if ref_uid and name:
            with contextlib.suppress(ValueError):
                uid_names[int(ref_uid, 16)] = name

    for el in feat_root.findall(".//enumDescriptionList/enumDescription"):
        ref_enid = el.attrib.get("refENID")
        if not ref_enid:
            continue
        with contextlib.suppress(ValueError):
            enid = int(ref_enid, 16)
            members: dict[str, str] = {}
            for m in el.findall("enumMember"):
                rv = m.attrib.get("refValue")
                txt = (m.text or "").strip()
                if rv is not None and txt:
                    members[str(int(rv))] = txt
            if members:
                enums[enid] = members

    # Some BSH profiles declare subset enums inside DeviceDescription.
    for el in desc_root.findall(".//enumerationTypeList/enumerationType"):
        enid_raw = el.attrib.get("enid")
        sub_raw = el.attrib.get("subsetOf")
        if not enid_raw or not sub_raw:
            continue
        with contextlib.suppress(ValueError):
            enid = int(enid_raw, 16)
            parent = enums.get(int(sub_raw, 16), {})
            sub_map: dict[str, str] = {}
            for m in el.findall("enumeration"):
                val_s = m.attrib.get("value")
                if val_s is not None:
                    iv = str(int(val_s))
                    sub_map[iv] = (m.text or "").strip() or parent.get(iv, iv)
            if sub_map:
                enums[enid] = sub_map

    features: dict[str, dict[str, Any]] = {}
    kind_tags = (
        ("status", "status"),
        ("setting", "setting"),
        ("option", "option"),
        ("command", "command"),
        ("program", "program"),
        ("event", "event"),
        ("activeProgram", "activeProgram"),
        ("selectedProgram", "selectedProgram"),
    )
    for tag, kind in kind_tags:
        for el in desc_root.findall(f".//{tag}"):
            uid_raw = el.attrib.get("uid")
            if not uid_raw:
                continue
            try:
                uid_int = int(uid_raw, 16)
            except ValueError:
                continue
            name = uid_names.get(uid_int) or DEFAULT_BSH_FEATURES.get(uid_int, {}).get("name") or f"uid_{uid_int}"
            entry: dict[str, Any] = {"name": name, "kind": kind}
            acc = (el.attrib.get("access") or "").strip().lower()
            if acc:
                entry["access"] = acc
            en_ref = el.attrib.get("enumerationType")
            if en_ref:
                with contextlib.suppress(ValueError):
                    ev = enums.get(int(en_ref, 16))
                    if ev:
                        entry["values"] = ev
            features[str(uid_int)] = entry

    info: dict[str, Any] = {}
    desc_el = desc_root.find("./description")
    if desc_el is not None:
        for child in desc_el:
            if child.tag != "pairableDeviceTypes" and child.text:
                info[child.tag] = child.text.strip()
    return {"info": info, "features": features}


def normalize_features_map(raw: Any) -> dict[int, dict[str, Any]]:
    """Merge default BSH UID metadata with user/profile UID mappings."""
    merged: dict[int, dict[str, Any]] = {}
    raw_names: set[str] = set()
    if isinstance(raw, Mapping):
        for k, v in raw.items():
            if not isinstance(v, Mapping):
                continue
            try:
                uid = int(str(k), 0)
            except ValueError:
                continue
            cur = dict(v)
            merged[uid] = cur
            nm = str(cur.get("name") or "").strip().lower()
            if nm:
                raw_names.add(nm)
    for uid, meta in DEFAULT_BSH_FEATURES.items():
        if uid in merged:
            # Fill missing metadata attributes (e.g. values map) if imported XML omitted them.
            for mk, mv in meta.items():
                merged[uid].setdefault(mk, mv)
            continue
        nm = str(meta.get("name") or "").strip().lower()
        # Treat imported full XML profiles (>= 10 UIDs) as authoritative without conflicting defaults.
        if len(merged) >= 10 and nm in raw_names:
            continue
        merged[uid] = dict(meta)
    return merged


def _profile_record_from_json(obj: Mapping[str, Any], features: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    ha_id = str(obj.get("haId") or obj.get("identifier") or obj.get("device_id") or "").strip()
    key = str(obj.get("key") or obj.get("psk") or "").strip()
    if not key:
        return None
    conn_type = str(obj.get("connectionType") or "").strip().upper()
    iv = str(obj.get("iv") or "").strip()
    use_tls = conn_type != "AES" and not iv
    brand = str(obj.get("brand") or obj.get("brand_name") or "Bosch").strip()
    app_type = str(obj.get("type") or obj.get("appliance_type") or "Dishwasher").strip()
    vib = str(obj.get("vib") or "").strip()
    host = str(obj.get("host") or "").strip()
    if not host and brand and app_type and ha_id:
        host = f"{brand.lower()}-{app_type.lower()}-{ha_id}.local"
    rec: dict[str, Any] = {
        "brand": "homeconnect",
        "ha_id": ha_id,
        "mac": norm_mac_colon(str(obj.get("mac") or "")),
        "brand_name": brand.title() if brand.isupper() else brand,
        "appliance_type": app_type,
        "vib": vib,
        "model": vib or app_type,
        "name": str(obj.get("name") or f"{brand.title()} {vib or app_type}".strip()),
        "host": host,
        "port": int(obj.get("port") or (DEFAULT_TLS_PORT if use_tls else DEFAULT_AES_PORT)),
        "tls": use_tls,
        "key": key,
    }
    if iv:
        rec["iv"] = iv
    if features:
        rec["features"] = dict(features)
    return rec


def parse_profile_upload(raw_bytes: bytes, filename: str = "") -> list[dict[str, Any]]:
    """Parse a ``homeconnect-profile-downloader`` ZIP/JSON or ``hcpy`` JSON upload."""
    if not raw_bytes or len(raw_bytes) > MAX_PROFILE_UPLOAD_BYTES:
        raise HomeConnectProtocolError("profile upload empty or exceeds 4 MiB limit")

    # 1) Try JSON profile (.json or hcpy list)
    if filename.lower().endswith(".json") or raw_bytes[:1] in (b"{", b"["):
        try:
            doc = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HomeConnectProtocolError(f"invalid profile JSON: {exc}") from exc
        items = doc if isinstance(doc, list) else [doc]
        out: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            feats = item.get("features") if isinstance(item.get("features"), Mapping) else None
            # hcpy stores {name, host, key, [iv], description, features: {uid_int: {...}}}
            if feats and "haId" not in item:
                desc = item.get("description") if isinstance(item.get("description"), Mapping) else {}
                host_str = str(item.get("host") or "")
                ha_id = host_str.rsplit("-", 1)[-1] if "-" in host_str else host_str
                synth = {
                    "haId": ha_id,
                    "key": item.get("key"),
                    "iv": item.get("iv"),
                    "brand": desc.get("brand") or "Bosch",
                    "type": item.get("name") or desc.get("type") or "Appliance",
                    "vib": desc.get("model") or "",
                }
                rec = _profile_record_from_json(synth, feats)
            else:
                rec = _profile_record_from_json(item, feats)
            if rec is not None:
                out.append(rec)
        if not out:
            raise HomeConnectProtocolError("no valid appliance key found in JSON profile")
        return out

    # 2) ZIP archive from homeconnect-profile-downloader
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as exc:
        raise HomeConnectProtocolError("file must be a valid .zip or .json profile") from exc

    total_uncomp = 0
    names = zf.namelist()
    json_profiles: dict[str, dict[str, Any]] = {}
    feature_xmls: dict[str, str] = {}
    desc_xmls: dict[str, str] = {}

    for name in names:
        info = zf.getinfo(name)
        total_uncomp += info.file_size
        if total_uncomp > MAX_PROFILE_UPLOAD_BYTES * 4:
            raise HomeConnectProtocolError("zip archive uncompressed size exceeds limit")
        base = os.path.basename(name)
        if not base or name.endswith("/"):
            continue
        raw_entry = zf.read(name).decode("utf-8", errors="replace")
        if base.endswith(".json"):
            with contextlib.suppress(json.JSONDecodeError):
                obj = json.loads(raw_entry)
                if isinstance(obj, Mapping):
                    hid = str(obj.get("haId") or base.removesuffix(".json")).strip()
                    json_profiles[hid] = dict(obj)
        elif base.endswith("_FeatureMapping.xml"):
            hid = base.removesuffix("_FeatureMapping.xml")
            feature_xmls[hid] = raw_entry
        elif base.endswith("_DeviceDescription.xml"):
            hid = base.removesuffix("_DeviceDescription.xml")
            desc_xmls[hid] = raw_entry

    out_recs: list[dict[str, Any]] = []
    for hid, pobj in json_profiles.items():
        feats: dict[str, Any] = {}
        fxml = feature_xmls.get(hid) or next(iter(feature_xmls.values()), "")
        dxml = desc_xmls.get(hid) or next(iter(desc_xmls.values()), "")
        if fxml and dxml:
            parsed = parse_feature_and_description_xml(fxml, dxml)
            feats = parsed["features"]
        rec = _profile_record_from_json(pobj, feats)
        if rec is not None:
            out_recs.append(rec)

    if not out_recs:
        raise HomeConnectProtocolError("no <haId>.json key profile found inside zip archive")
    return out_recs


# ------------------------------------------------------------------ mDNS DNS-SD discovery


def _encode_dns_name(name: str) -> bytes:
    parts = [p.encode("utf-8") for p in name.strip(".").split(".") if p]
    return b"".join(bytes([len(p)]) + p for p in parts) + b"\x00"


def _build_mdns_ptr_query(service_type: str = SERVICE_TYPE) -> bytes:
    # Header: ID=0, Flags=0, QDCOUNT=1, ANCOUNT=0, NSCOUNT=0, ARCOUNT=0
    return struct.pack("!HHHHHH", 0, 0, 1, 0, 0, 0) + _encode_dns_name(service_type) + struct.pack("!HH", 12, 1)


def _decode_dns_name(pkt: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    orig_next = -1
    cur = offset
    seen_jumps = 0
    while cur < len(pkt):
        ln = pkt[cur]
        if ln == 0:
            cur += 1
            break
        if (ln & 0xC0) == 0xC0:
            if cur + 1 >= len(pkt):
                raise ValueError("truncated DNS pointer")
            ptr = ((ln & 0x3F) << 8) | pkt[cur + 1]
            if orig_next < 0:
                orig_next = cur + 2
            seen_jumps += 1
            if seen_jumps > 20 or ptr >= len(pkt):
                raise ValueError("DNS pointer loop")
            cur = ptr
            continue
        cur += 1
        if cur + ln > len(pkt):
            raise ValueError("truncated DNS label")
        labels.append(pkt[cur : cur + ln].decode("utf-8", errors="replace"))
        cur += ln
    return ".".join(labels) + (". "[:-1] if labels else ""), (orig_next if orig_next >= 0 else cur)


def parse_mdns_homeconnect_packet(
    pkt: bytes,
    sender_ip: str = "",
) -> list[HomeConnectDiscoveryInfo]:
    """Parse one mDNS response packet and return any ``_homeconnect._tcp`` records."""
    if len(pkt) < 12:
        return []
    _, flags, qdcount, ancount, nscount, arcount = struct.unpack("!HHHHHH", pkt[:12])
    if (flags & 0x8000) == 0:
        return []

    off = 12
    try:
        for _ in range(qdcount):
            _, off = _decode_dns_name(pkt, off)
            off += 4
            if off > len(pkt):
                return []

        srv_by_inst: dict[str, tuple[str, int]] = {}
        txt_by_inst: dict[str, dict[str, str]] = {}
        ptr_insts: list[str] = []
        a_by_host: dict[str, str] = {}

        for _ in range(ancount + nscount + arcount):
            if off >= len(pkt):
                break
            rname, off = _decode_dns_name(pkt, off)
            if off + 10 > len(pkt):
                break
            rtype, _rclass, _ttl, rdlen = struct.unpack("!HHIH", pkt[off : off + 10])
            off += 10
            rend = off + rdlen
            if rend > len(pkt):
                break

            low_name = rname.lower()
            if rtype == 12 and low_name == SERVICE_TYPE.lower():  # PTR
                target, _ = _decode_dns_name(pkt, off)
                if target not in ptr_insts:
                    ptr_insts.append(target)
            elif rtype == 33:  # SRV
                if rdlen >= 6:
                    _prio, _w, port = struct.unpack("!HHH", pkt[off : off + 6])
                    target_host, _ = _decode_dns_name(pkt, off + 6)
                    srv_by_inst[low_name] = (target_host, int(port))
            elif rtype == 16:  # TXT
                pos = off
                kv: dict[str, str] = {}
                while pos < rend:
                    tlen = pkt[pos]
                    pos += 1
                    item = pkt[pos : min(pos + tlen, rend)].decode("utf-8", errors="replace")
                    pos += tlen
                    if "=" in item:
                        k, v = item.split("=", 1)
                        kv[k.strip().lower()] = v.strip()
                txt_by_inst[low_name] = kv
            elif rtype == 1 and rdlen == 4:  # A
                a_by_host[low_name] = socket.inet_ntoa(pkt[off:rend])
            off = rend
    except Exception:
        return []

    cand_insts = [i.lower() for i in ptr_insts if SERVICE_TYPE.lower() in i.lower()]
    if not cand_insts:
        cand_insts = [
            k for k in set(srv_by_inst) | set(txt_by_inst)
            if SERVICE_TYPE.lower() in k
        ]

    out: list[HomeConnectDiscoveryInfo] = []
    for inst in cand_insts:
        txt = txt_by_inst.get(inst, {})
        srv_host, srv_port = srv_by_inst.get(inst, ("", 0))
        ip = a_by_host.get(srv_host.lower(), "") if srv_host else ""
        if not ip and a_by_host:
            ip = next(iter(a_by_host.values()))
        if not ip:
            ip = sender_ip
        if not ip:
            continue
        tls = txt.get("tls", "").lower() in ("1", "true", "yes") or (srv_port == DEFAULT_TLS_PORT)
        port = srv_port or (DEFAULT_TLS_PORT if tls else DEFAULT_AES_PORT)
        brand = txt.get("brand", "") or "BOSCH"
        app_type = txt.get("type", "") or "Appliance"
        vib = txt.get("vib", "")
        ha_id = txt.get("id", "")
        mac = norm_mac_colon(txt.get("mac", ""))
        display = " ".join(p for p in (brand.title(), vib or app_type) if p)
        out.append(
            HomeConnectDiscoveryInfo(
                host=ip,
                port=port,
                ha_id=ha_id,
                mac=mac,
                brand=brand.title() if brand.isupper() else brand,
                appliance_type=app_type,
                vib=vib,
                name=display or f"Home Connect ({ip})",
                tls=tls,
                vers=txt.get("vers", ""),
            )
        )
    return out


async def async_discover_homeconnect(
    timeout: float = 1.5,
    *,
    create_datagram_endpoint: Callable[..., Any] | None = None,
) -> list[HomeConnectDiscoveryInfo]:
    """Browse-only UDP mDNS query for ``_homeconnect._tcp.local.`` (never advertises)."""
    found: dict[str, HomeConnectDiscoveryInfo] = {}
    loop = asyncio.get_running_loop()
    endpoint_factory = create_datagram_endpoint or loop.create_datagram_endpoint

    class _MdnsProto(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
            sender = str(addr[0]) if addr else ""
            for rec in parse_mdns_homeconnect_packet(data, sender_ip=sender):
                key = rec.ha_id or rec.mac or rec.host
                found[key] = rec

    transport = None
    try:
        transport, _ = await endpoint_factory(
            _MdnsProto,
            local_addr=("0.0.0.0", 0),
            allow_broadcast=True,
        )
        pkt = _build_mdns_ptr_query(SERVICE_TYPE)
        targets = [MDNS_ADDR, *ipv4_broadcast_addrs()]
        for tgt in targets:
            with contextlib.suppress(OSError):
                transport.sendto(pkt, (tgt, MDNS_PORT))
        await asyncio.sleep(max(0.05, float(timeout)))
    except OSError:
        return []
    finally:
        if transport is not None:
            transport.close()
    return sorted(found.values(), key=lambda x: (x.host, x.ha_id))
