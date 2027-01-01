"""SSH-assisted coexisting BLE proxy for rooted Xiaomi routers (RN01 / RP03 / RD08).

Uses a zero-flash, RAM-only Lua + ``posix`` PTY tap in ``/tmp`` on the router so
``/usr/sbin/miio_bt`` continues operating normally as the official Xiaomi sub-Bluetooth
Mesh gateway while UniHome receives a live stream of raw HCI H4 LE Advertising Reports
over SSH.

Lifecycle & safety invariants:
* Zero files written to router flash (everything lives in ``/tmp`` and ``/dev`` tmpfs).
* ``miio_bt`` is never blocked by UniHome: bytes flow UART <-> PTY first; tap frames are
  enqueued non-blockingly and dropped on slow readers.
* On HA restart, the detached router tap keeps running and the new SSH session re-attaches
  to ``/tmp/unihome_bt_tap.sock`` without restarting ``miio_bt``.
* On explicit remove/restore (or unexpected tap exit), a shell ``trap`` restores the real
  UART device symlink back to ``/dev/tty*`` and restarts ``miio_bt``.
* Host/user/port/key_path/known_hosts are strictly validated via ``ssh_bridge`` helpers;
  passwords are delivered only via ephemeral 0600 ``SSH_ASKPASS`` files and never logged.
"""
from __future__ import annotations



import asyncio
import contextlib
import hashlib
import logging
import math
import os
import secrets
import shlex
import socket
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from unihome.ble.ad import Advertisement
from unihome.core.native import get_native_core
from unihome.net.engine import finish_cleanup, kill_process, safe_close_writer, validate_host
from unihome.transports.central_mips.ssh_bridge import (
    CentralSshConfig,
    _base_ssh_argv,
    _prepare_ssh_env,
    _remove_askpass,
    needs_legacy_rsa,
    validate_port,
    validate_user,
)
_LOG = logging.getLogger(__name__)
TAP_VERSION = "3"
TAP_MAGIC = b"UH"
_MAX_TAP_PAYLOAD = 1024
_HEARTBEAT_TIMEOUT_S = 75.0
_BACKOFF_STEPS = (2.0, 5.0, 15.0, 30.0, 60.0)
_DEFAULT_DIRECT_PORT = 18890
_VALID_MODES = ("ssh_tunnel", "lan_direct")
class _LanDirectFallbackError(ConnectionError):
    """Raised when lan_direct fails prior to initial handshake so SSH tunnel can take over."""
_HCI_SUBEVT_LE_ADV_REPORT = 0x02
_HCI_SUBEVT_LE_EXT_ADV_REPORT = 0x0D
_LEGACY_REPORT_FIXED = 10   # event_type(1)+addr_type(1)+addr(6)+data_len(1)+rssi(1)
_EXT_REPORT_FIXED = 24      # ...+rssi(1) at +13, data_len(1) at +23
_CORE = get_native_core()
_PARSE_HCI_LE_ADV_REPORTS = _CORE.parse_hci_le_adv_reports
_HCI_TAP_DECODER = _CORE.HciTapDecoder
def parse_hci_le_adv_reports(
    payload: bytes | bytearray | memoryview,
    *,
    source_node: str = "",
    rx_mono: float = 0.0,
    filter_relevant: bool = True,
) -> list[Advertisement]:
    """Decode one HCI LE Meta Event payload (starting at ``subevent``) into Advertisements."""
    raw = payload if type(payload) is bytes else bytes(payload)
    if len(raw) < 2:
        return []
    return [
        Advertisement(
            mac=mac,
            rssi=rssi,
            address_type=atype,
            name=name,
            service_data=svc,
            manufacturer_data=mfr,
            mesh_messages=mesh_msgs,
            mesh_beacons=mesh_bcns,
            source_node=source_node,
            rx_mono=rx_mono,
        )
        for mac, rssi, atype, name, svc, mfr, mesh_msgs, mesh_bcns in _PARSE_HCI_LE_ADV_REPORTS(
            raw, filter_relevant
        )
    ]
class TapFrameReader:
    """Incremental parser for ``b'UH' + u16_le(len) + payload`` tap frames."""

    __slots__ = ("_buf", "heartbeats")

    def __init__(self) -> None:
        self._buf = bytearray()
        self.heartbeats = 0

    def feed(self, chunk: bytes) -> list[bytes]:
        if chunk:
            self._buf.extend(chunk)
        frames: list[bytes] = []
        buf = self._buf
        while len(buf) >= 4:
            if buf[0] != 0x55 or buf[1] != 0x48:
                idx = buf.find(TAP_MAGIC)
                if idx < 0:
                    # Keep a single trailing 'U' in case the magic splits across reads.
                    if buf[-1] == 0x55:
                        del buf[:-1]
                    else:
                        buf.clear()
                    break
                del buf[:idx]
                if len(buf) < 4:
                    break
            plen = buf[2] | (buf[3] << 8)
            if plen > _MAX_TAP_PAYLOAD:
                del buf[:1]
                continue
            total = 4 + plen
            if len(buf) < total:
                break
            if plen == 0:
                self.heartbeats += 1
            else:
                frames.append(bytes(buf[4:total]))
            del buf[:total]
        return frames
# ---------------------------------------------------------------------------
# Router-side RAM-only probe, tap daemon, stream reader, and restore scripts
# ---------------------------------------------------------------------------

_ROUTER_PROBE_SH = r'''
echo "MODEL=$(uci -q get misc.hardware.model 2>/dev/null || tr -d '\0' </proc/device-tree/model 2>/dev/null || uname -m)"
echo "ARCH=$(uname -m)"
PID=$(pidof miio_bt 2>/dev/null | awk '{print $1}')
echo "MIIO_BT_PID=${PID:-0}"
TTY=""
if [ -f /tmp/unihome_bt_tap.tty ]; then
  SAVED_TTY=$(cat /tmp/unihome_bt_tap.tty 2>/dev/null)
  if [ -n "$SAVED_TTY" ] && [ -L "$SAVED_TTY" ] && [ -e "${SAVED_TTY}.real" ]; then
    TTY="$SAVED_TTY"
  fi
fi
if [ -z "$TTY" ] && [ -n "$PID" ]; then
  TTY=$(ls -l /proc/$PID/fd 2>/dev/null | awk '$(NF-1)=="->" && $(NF-2)!~/^[012]$/ && $NF ~ /^\/dev\/tty/ && $NF !~ /^\/dev\/(tty|ttyS0)$/{print $NF; exit}')
fi
if [ -z "$TTY" ] && [ -L /dev/ttyMSM1 ] && [ -e /dev/ttyMSM1.real ]; then
  TTY=/dev/ttyMSM1
elif [ -z "$TTY" ] && [ -e /dev/ttyMSM1 ]; then
  TTY=/dev/ttyMSM1
fi
echo "TTY=$TTY"
LUA_OK=$(lua -e 'local ok,p=pcall(require,"posix"); print((ok and p and type(p.openpty)=="function" and type(p.poll)=="function" and type(p.socket)=="function") and 1 or 0)' 2>/dev/null || echo 0)
echo "LUA_POSIX=${LUA_OK:-0}"
TAP_UP=0
if [ -S /tmp/unihome_bt_tap.sock ] && [ -f /tmp/unihome_bt_tap.pid ]; then
  TP=$(cat /tmp/unihome_bt_tap.pid 2>/dev/null)
  [ -n "$TP" ] && kill -0 "$TP" 2>/dev/null && TAP_UP=1
fi
echo "TAP_RUNNING=$TAP_UP"
RPC_OK=$(lua -e 'local ok,n=pcall(require,"nixio"); if not ok then print(0); os.exit(0) end; local s=n.connect("127.0.0.1",54322); if s then pcall(function() s:close() end); print(1) else print(0) end' 2>/dev/null || echo 0)
echo "MIIO_RPC_OK=${RPC_OK:-0}"
'''.strip()
_ROUTER_TAP_LUA = r'''
local p = require("posix")
local tty_path, real_path, sock_path, init_cflag_str = arg[1], arg[2], arg[3], arg[4]
local init_cflag = tonumber(init_cflag_str) or -2147476296

local running = true
pcall(p.signal, p.SIGTERM, function() running = false end)
pcall(p.signal, p.SIGINT, function() running = false end)

local function set_raw(fd, cflag)
  local t = p.tcgetattr(fd)
  if not t then return nil end
  t.iflag = 1
  t.oflag = 0
  t.lflag = 0
  t.cflag = cflag
  t.cc = t.cc or {}
  t.cc[p.VMIN] = 1
  t.cc[p.VTIME] = 0
  return p.tcsetattr(fd, p.TCSANOW, t)
end

local uart = assert(p.open(real_path, p.O_RDWR + p.O_NOCTTY + p.O_NONBLOCK))
set_raw(uart, init_cflag)
pcall(p.tcflush, uart, p.TCIOFLUSH)

local m, s = assert(p.openpty())
local sname = assert(p.ptsname(m))
set_raw(s, init_cflag)
set_raw(m, init_cflag)
p.fcntl(m, p.F_SETFL, p.O_NONBLOCK)

os.execute("ln -sf " .. sname .. " " .. tty_path)

pcall(p.unlink, sock_path)
local srv = assert(p.socket(p.AF_UNIX, p.SOCK_STREAM, 0))
p.fcntl(srv, p.F_SETFL, p.O_NONBLOCK)
assert(p.bind(srv, {family = p.AF_UNIX, path = sock_path}))
assert(p.listen(srv, 4))

local last_cflag = init_cflag
local function q_new()
  return {parts = {}, head = 1, tail = 0, len = 0}
end

local function q_push(q, s)
  if s and #s > 0 then
    q.tail = q.tail + 1
    q.parts[q.tail] = s
    q.len = q.len + #s
  end
end

local function q_drain(fd, q)
  while q.head <= q.tail do
    local s = q.parts[q.head]
    local w, _err, eno = p.write(fd, s)
    if w and w > 0 then
      q.len = q.len - w
      if w >= #s then
        q.parts[q.head] = nil
        q.head = q.head + 1
      else
        q.parts[q.head] = s:sub(w + 1)
      end
    elseif eno == p.EAGAIN or eno == p.EINTR then
      break
    else
      return nil
    end
  end
  if q.head > q.tail then
    q.head = 1
    q.tail = 0
    q.len = 0
  end
  return true
end

local to_pty = q_new()
local to_uart = q_new()
local clients = {} -- array of {fd=int, out=queue}

local h4_buf = ""
local function pack_uh(payload)
  local n = #payload
  local lo = n % 256
  local hi = math.floor(n / 256)
  return "UH" .. string.char(lo, hi) .. payload
end

local function ad_is_relevant(buf, pos, ad_len)
  local stop = pos + ad_len - 1
  if stop >= pos + 2 and buf:byte(pos) == 2 and buf:byte(pos + 1) == 0x01 then
    pos = pos + 3
  end
  while pos <= stop do
    local ln = buf:byte(pos)
    pos = pos + 1
    if not ln or ln == 0 or pos + ln - 1 > stop then break end
    local ad_type = buf:byte(pos)
    if ad_type == 0x29 or ad_type == 0x2A or ad_type == 0x2B then
      if ln >= 2 then return true end
    elseif ad_type == 0x16 then
      if ln >= 3 then
        local lo, hi = buf:byte(pos + 1, pos + 2)
        local u16 = lo + hi * 256
        if u16 == 0xFE95 or u16 == 0xFCD2 or u16 == 0x1827 or u16 == 0x1828
           or u16 == 0xFDCD or u16 == 0x181A or u16 == 0xFD3D
           or u16 == 0x181C or u16 == 0x181D or u16 == 0x181B
           or u16 == 0x181E or u16 == 0xFD50 then
          return true
        end
      end
    elseif ad_type == 0xFF then
      if ln >= 3 then
        local lo, hi = buf:byte(pos + 1, pos + 2)
        local cid = lo + hi * 256
        if cid == 0x0969 then return true end
        if cid == 0x038F and ln >= 14 then
          local fc_lo, fc_hi = buf:byte(pos + 3, pos + 4)
          if (fc_lo % 32) >= 16 and fc_hi >= 32 and fc_hi < 96 then
            return true
          end
        end
      end
    elseif ad_type == 0x02 or ad_type == 0x03 then
      local end_pos = pos + ln - 1
      local idx = pos + 1
      while idx + 1 <= end_pos do
        local lo, hi = buf:byte(idx, idx + 1)
        local u16 = lo + hi * 256
        if u16 == 0x1827 or u16 == 0x1828 or u16 == 0xFE95 then
          return true
        end
        idx = idx + 2
      end
    end
    pos = pos + ln
  end
  return false
end

local function extract_hci_adv(buf, pkt_len)
  if buf:byte(2) ~= 0x3E or pkt_len < 5 then return nil end
  local payload = buf:sub(4, pkt_len)
  local n = #payload
  if n < 2 then return nil end
  local sub = payload:byte(1)
  local num = payload:byte(2)
  if num == 0 then return nil end
  if sub == 0x02 then
    local off = 3
    for _ = 1, num do
      if off + 9 > n then break end
      local dlen = payload:byte(off + 8)
      local nxt = off + 10 + dlen
      if nxt - 1 > n then break end
      local rssi = payload:byte(off + 9 + dlen)
      if dlen > 0 and rssi ~= 127 and ad_is_relevant(payload, off + 9, dlen) then
        return payload
      end
      off = nxt
    end
    return nil
  elseif sub == 0x0D then
    local off = 3
    for _ = 1, num do
      if off + 23 > n then break end
      local rssi = payload:byte(off + 13)
      local dlen = payload:byte(off + 23)
      local nxt = off + 24 + dlen
      if nxt - 1 > n then break end
      if dlen > 0 and rssi ~= 127 and ad_is_relevant(payload, off + 24, dlen) then
        return payload
      end
      off = nxt
    end
    return nil
  end
  return nil
end

local function enqueue_clients(frame)
  local i = 1
  while i <= #clients do
    local c = clients[i]
    if c.out.len + #frame <= 32768 then
      q_push(c.out, frame)
    end
    i = i + 1
  end
end

local function feed_h4(chunk)
  h4_buf = h4_buf .. chunk
  while #h4_buf > 0 do
    local ptype = h4_buf:byte(1)
    local pkt_len = nil
    if ptype == 4 then
      if #h4_buf < 3 then break end
      pkt_len = 3 + h4_buf:byte(3)
    elseif ptype == 2 then
      if #h4_buf < 5 then break end
      local b4, b5 = h4_buf:byte(4, 5)
      pkt_len = 5 + b4 + b5 * 256
    elseif ptype == 3 then
      if #h4_buf < 4 then break end
      pkt_len = 4 + h4_buf:byte(4)
    elseif ptype == 5 then
      if #h4_buf < 5 then break end
      local b4, b5 = h4_buf:byte(4, 5)
      pkt_len = 5 + b4 + (b5 % 64) * 256
    else
      -- Resync on unexpected H4 byte
      local nxt = h4_buf:find("[\2\3\4\5]", 2)
      if not nxt then
        h4_buf = ""
        break
      end
      h4_buf = h4_buf:sub(nxt)
    end
    if pkt_len then
      if #h4_buf < pkt_len then break end
      if ptype == 4 then
        local adv_pl = extract_hci_adv(h4_buf, pkt_len)
        if adv_pl then
          enqueue_clients(pack_uh(adv_pl))
        end
      end
      h4_buf = h4_buf:sub(pkt_len + 1)
    end
  end
  if #h4_buf > 8192 then
    h4_buf = h4_buf:sub(-2048)
  end
end

local fds = {
  [uart] = {events = {IN = true, OUT = false}},
  [m]    = {events = {IN = true, OUT = false}},
  [srv]  = {events = {IN = true}},
}

local function close_client(idx)
  local c = table.remove(clients, idx)
  if c then
    fds[c.fd] = nil
    pcall(p.close, c.fd)
  end
end

local hb_frame = "UH\0\0"
local last_hb = os.time()
local last_termios_at = os.time()

while running do
  local now = os.time()
  if now - last_hb >= 25 then
    last_hb = now
    for i = 1, #clients do
      if clients[i].out.len == 0 then
        q_push(clients[i].out, hb_frame)
      end
    end
  end

  if (now - last_termios_at) >= 2 then
    last_termios_at = now
    local tm = p.tcgetattr(m)
    if tm and tm.cflag and tm.cflag ~= last_cflag then
      last_cflag = tm.cflag
      set_raw(uart, last_cflag)
    end
  end

  fds[uart].events.IN = (to_pty.len < 65536)
  fds[uart].events.OUT = (to_uart.len > 0)
  fds[m].events.IN = (to_uart.len < 65536)
  fds[m].events.OUT = (to_pty.len > 0)
  for i = 1, #clients do
    local c = clients[i]
    local entry = fds[c.fd]
    if entry then
      entry.events.OUT = (c.out.len > 0)
    end
  end

  local n = p.poll(fds, 250)
  if n and n > 0 then
    local ur = fds[uart].revents
    if ur and (ur.HUP or ur.NVAL) then running = false end
    if ur and ur.ERR then last_termios_at = 0 end
    if running and ur and ur.IN then
      local h4_chunks = {}
      while to_pty.len < 65536 do
        local chunk, _e, eno = p.read(uart, 4096)
        if not chunk or #chunk == 0 then
          if chunk == "" or (chunk == nil and eno ~= p.EAGAIN and eno ~= p.EINTR) then
            running = false
          end
          break
        end
        q_push(to_pty, chunk)
        h4_chunks[#h4_chunks + 1] = chunk
      end
      if #h4_chunks > 0 then
        feed_h4(table.concat(h4_chunks))
      end
      if to_pty.len > 0 then
        if not q_drain(m, to_pty) then running = false end
      end
    end
    if running and ur and ur.OUT and to_uart.len > 0 then
      if not q_drain(uart, to_uart) then running = false end
    end

    local mr = fds[m].revents
    if mr and (mr.HUP or mr.NVAL) then running = false end
    if mr and mr.ERR then last_termios_at = 0 end
    if running and mr and mr.IN then
      while to_uart.len < 65536 do
        local chunk, _e, eno = p.read(m, 4096)
        if not chunk or #chunk == 0 then
          if chunk == "" or (chunk == nil and eno ~= p.EAGAIN and eno ~= p.EINTR) then
            running = false
          end
          break
        end
        q_push(to_uart, chunk)
      end
      if to_uart.len > 0 then
        if not q_drain(uart, to_uart) then running = false end
      end
    end
    if running and mr and mr.OUT and to_pty.len > 0 then
      if not q_drain(m, to_pty) then running = false end
    end

    local sr = fds[srv].revents
    if sr and sr.IN then
      while true do
        local cfd = p.accept(srv)
        if not cfd then break end
        p.fcntl(cfd, p.F_SETFL, p.O_NONBLOCK)
        if #clients >= 2 then close_client(1) end
        local cq = q_new()
        q_push(cq, hb_frame)
        clients[#clients + 1] = {fd = cfd, out = cq}
        fds[cfd] = {events = {IN = true, OUT = true}}
      end
    end

    local i = 1
    while i <= #clients do
      local c = clients[i]
      local cr = fds[c.fd] and fds[c.fd].revents
      local dead = false
      if cr and (cr.ERR or cr.HUP or cr.NVAL) then
        dead = true
      elseif cr and cr.IN then
        local d, _e, eno = p.read(c.fd, 256)
        if d == "" or (d == nil and eno ~= p.EAGAIN and eno ~= p.EINTR) then
          dead = true
        end
      end
      if not dead and c.out.len > 0 then
        if not q_drain(c.fd, c.out) then dead = true end
      end
      if dead then
        close_client(i)
      else
        i = i + 1
      end
    end
  end
end

for i = #clients, 1, -1 do close_client(i) end
pcall(p.close, srv)
pcall(p.unlink, sock_path)
pcall(p.close, s)
pcall(p.close, m)
pcall(p.close, uart)
'''.strip()
_ROUTER_STREAM_LUA = r'''
local p = require("posix")
local OUT_CAP = 65536
local COALESCE_MS = 80
local BATCH_BYTES = 1360
local DEDUP_TTL_MS = 1200
local DEDUP_URGENT_MS = 1000
local DEDUP_MAX = 512
local allow_macs = {}
local filter_on = false
local dedup = {}
local dedup_n = 0

local has_subsec = false
local now_ms
do
  local ok_cg, s1 = pcall(p.clock_gettime, p.CLOCK_MONOTONIC)
  if ok_cg and s1 ~= nil then
    has_subsec = true
    now_ms = function()
      local a, b = p.clock_gettime(p.CLOCK_MONOTONIC)
      if type(a) == "table" then
        return (a.tv_sec or a.sec or 0) * 1000 + math.floor((a.tv_nsec or a.nsec or 0) / 1000000)
      end
      return (a or 0) * 1000 + math.floor((b or 0) / 1000000)
    end
  else
    local ok_gt, g1 = pcall(p.gettimeofday)
    if ok_gt and g1 ~= nil then
      has_subsec = true
      now_ms = function()
        local a, b = p.gettimeofday()
        if type(a) == "table" then
          return (a.tv_sec or a.sec or 0) * 1000 + math.floor((a.tv_usec or a.usec or 0) / 1000)
        end
        return (a or 0) * 1000 + math.floor((b or 0) / 1000)
      end
    else
      now_ms = function()
        return os.time() * 1000
      end
    end
  end
end

local function dedup_seen(key, ts, ttl)
  if not key then return false end
  local exp = dedup[key]
  if exp and exp > ts and (exp - ts) <= 5000 then
    return true
  end
  if exp == nil then
    if dedup_n >= DEDUP_MAX then
      local fresh = {}
      local n = 0
      for k, v in pairs(dedup) do
        if v > ts and (v - ts) <= 5000 then
          fresh[k] = v
          n = n + 1
        end
      end
      dedup = fresh
      dedup_n = n
      if dedup_n >= DEDUP_MAX then
        dedup = {}
        dedup_n = 0
      end
    end
    dedup_n = dedup_n + 1
  end
  dedup[key] = ts + ttl
  return false
end

local function eq_const(a, b)
  local la, lb = #a, #b
  local diff = (la == lb) and 0 or 1
  local n = (la < lb) and la or lb
  for i = 1, n do
    if a:byte(i) ~= b:byte(i) then
      diff = diff + 1
    end
  end
  return diff == 0 and la == lb
end

local function set_mac_filter(csv)
  allow_macs = {}
  dedup = {}
  dedup_n = 0
  local count = 0
  if csv and #csv > 0 then
    for hex in csv:gmatch("([0-9A-Fa-f]+)") do
      if #hex == 12 then
        local b1 = tonumber(hex:sub(1, 2), 16)
        local b2 = tonumber(hex:sub(3, 4), 16)
        local b3 = tonumber(hex:sub(5, 6), 16)
        local b4 = tonumber(hex:sub(7, 8), 16)
        local b5 = tonumber(hex:sub(9, 10), 16)
        local b6 = tonumber(hex:sub(11, 12), 16)
        if b1 and b2 and b3 and b4 and b5 and b6 then
          allow_macs[string.char(b6, b5, b4, b3, b2, b1)] = true
          count = count + 1
        end
      end
    end
  end
  filter_on = (count > 0)
end

local function ad_has_mesh(buf, pos, ad_len)
  local stop = pos + ad_len - 1
  if stop >= pos + 2 and buf:byte(pos) == 2 and buf:byte(pos + 1) == 0x01 then
    pos = pos + 3
  end
  local mesh = false
  local urgent = false
  while pos <= stop do
    local ln = buf:byte(pos)
    pos = pos + 1
    if not ln or ln == 0 or pos + ln - 1 > stop then break end
    local ad_type = buf:byte(pos)
    if (ad_type == 0x29 or ad_type == 0x2A) and ln >= 2 then
      return true, true
    elseif ad_type == 0x2B and ln >= 2 then
      mesh = true
      if buf:byte(pos + 1) == 0x00 then
        urgent = true
      end
    elseif ad_type == 0x16 and ln >= 3 then
      local lo, hi = buf:byte(pos + 1, pos + 2)
      local u16 = lo + hi * 256
      if u16 == 0x1827 or u16 == 0x1828 then
        mesh = true
      elseif filter_on and u16 == 0xFE95 and ln >= 14 then
        local fc_lo, fc_hi = buf:byte(pos + 3, pos + 4)
        if (fc_lo % 32) >= 16 and fc_hi >= 32 and fc_hi < 96 and allow_macs[buf:sub(pos + 8, pos + 13)] then
          mesh = true
        end
      end
    elseif filter_on and ad_type == 0xFF and ln >= 14 then
      local lo, hi = buf:byte(pos + 1, pos + 2)
      if lo + hi * 256 == 0x038F then
        local fc_lo, fc_hi = buf:byte(pos + 3, pos + 4)
        if (fc_lo % 32) >= 16 and fc_hi >= 32 and fc_hi < 96 and allow_macs[buf:sub(pos + 8, pos + 13)] then
          mesh = true
        end
      end
    elseif (ad_type == 0x02 or ad_type == 0x03) and ln >= 3 then
      local end_pos = pos + ln - 1
      local idx = pos + 1
      while idx + 1 <= end_pos do
        local lo, hi = buf:byte(idx, idx + 1)
        local u16 = lo + hi * 256
        if u16 == 0x1827 or u16 == 0x1828 then
          mesh = true
          break
        end
        idx = idx + 2
      end
    end
    pos = pos + ln
  end
  return mesh, urgent
end

local function frame_matches_filter(frame, plen)
  if plen == 0 then return true, true, nil end
  if plen < 2 then return (not filter_on), false, nil end
  local end_f = 4 + plen
  local sub = frame:byte(5)
  local num = frame:byte(6)
  if num == 0 then return false, false, nil end
  local matched = not filter_on
  local urgent = false
  local dkey = nil
  if sub == 0x02 then
    local off = 7
    for _ = 1, num do
      if off + 9 > end_f then break end
      local dlen = frame:byte(off + 8)
      local nxt = off + 10 + dlen
      if nxt - 1 > end_f then break end
      local mac6 = frame:sub(off + 2, off + 7)
      local m, u = false, false
      if dlen > 0 then
        m, u = ad_has_mesh(frame, off + 9, dlen)
      end
      if (not filter_on) or allow_macs[mac6] or m then
        matched = true
        if u then urgent = true end
        if num == 1 then
          dkey = frame:sub(off + 1, off + 8 + dlen)
        end
      end
      off = nxt
    end
    return matched, urgent, dkey
  elseif sub == 0x0D then
    local off = 7
    for _ = 1, num do
      if off + 23 > end_f then break end
      local dlen = frame:byte(off + 23)
      local nxt = off + 24 + dlen
      if nxt - 1 > end_f then break end
      local mac6 = frame:sub(off + 3, off + 8)
      local m, u = false, false
      if dlen > 0 then
        m, u = ad_has_mesh(frame, off + 24, dlen)
      end
      if (not filter_on) or allow_macs[mac6] or m then
        matched = true
        if u then urgent = true end
        if num == 1 then
          dkey = frame:sub(off + 2, off + 8) .. frame:sub(off + 23, off + 23 + dlen)
        end
      end
      off = nxt
    end
    return matched, urgent, dkey
  end
  return false, false, nil
end

local function parse_frames(st, chunk, ts)
  st.rx = st.rx .. chunk
  local out = st.out
  while #st.rx >= 4 do
    if st.rx:byte(1) ~= 0x55 or st.rx:byte(2) ~= 0x48 then
      local idx = st.rx:find("UH", 1, true)
      if not idx then
        if st.rx:byte(#st.rx) == 0x55 then st.rx = "U" else st.rx = "" end
        break
      end
      st.rx = st.rx:sub(idx)
      if #st.rx < 4 then break end
    end
    local lo, hi = st.rx:byte(3, 4)
    local plen = lo + hi * 256
    if plen > 1024 then
      st.rx = st.rx:sub(2)
    else
      local total = 4 + plen
      if #st.rx < total then break end
      local frame = st.rx:sub(1, total)
      st.rx = st.rx:sub(total + 1)
      local ok_f, urgent, dkey = frame_matches_filter(frame, plen)
      if ok_f and not dedup_seen(dkey, ts, urgent and DEDUP_URGENT_MS or DEDUP_TTL_MS) then
        if #st.active == 0 and out.len == 0 then
          st.flush_at = ts + COALESCE_MS
        end
        if urgent then
          st.urgent = true
        end
        out.tail = out.tail + 1
        out.parts[out.tail] = frame
        out.len = out.len + total
        while (#st.active + out.len) > OUT_CAP and out.head <= out.tail do
          local dropped = out.parts[out.head]
          out.parts[out.head] = nil
          out.head = out.head + 1
          out.len = out.len - #dropped
        end
        if out.head > out.tail then
          out.head = 1
          out.tail = 0
          out.len = 0
        end
      end
    end
  end
  if #st.rx > 4096 then
    st.rx = st.rx:sub(-2048)
  end
end

local function consume_cmd_lines(in_buf)
  while true do
    local nl = in_buf:find("\n", 1, true)
    if not nl then break end
    local line = in_buf:sub(1, nl - 1):gsub("\r$", "")
    in_buf = in_buf:sub(nl + 1)
    if line:sub(1, 2) == "M " then
      set_mac_filter(line:sub(3))
    end
  end
  return in_buf
end

local function serve_stream(in_fd, out_fd, cli, initial_in_buf)
  p.fcntl(cli, p.F_SETFL, p.O_NONBLOCK)
  p.fcntl(in_fd, p.F_SETFL, p.O_NONBLOCK)
  if out_fd ~= in_fd then
    p.fcntl(out_fd, p.F_SETFL, p.O_NONBLOCK)
  end
  dedup = {}
  dedup_n = 0
  local st = {
    rx = "",
    active = "",
    urgent = false,
    flush_at = 0,
    out = {parts = {}, head = 1, tail = 0, len = 0},
  }
  local in_buf = consume_cmd_lines(initial_in_buf or "")
  local fds
  if in_fd == out_fd then
    fds = {
      [cli] = {events = {IN = true}},
      [in_fd] = {events = {IN = true, OUT = false}},
    }
  else
    fds = {
      [cli] = {events = {IN = true}},
      [in_fd] = {events = {IN = true}},
      [out_fd] = {events = {OUT = false}},
    }
  end

  local cli_closed = false
  while true do
    local out = st.out
    local pending = #st.active + out.len
    local ts = now_ms()
    local due = pending > 0 and (
      #st.active > 0 or st.urgent or cli_closed or (not has_subsec)
      or out.len >= BATCH_BYTES or ts >= st.flush_at or (st.flush_at - ts) > COALESCE_MS
    )
    fds[out_fd].events.OUT = due
    local wait_ms = 1000
    if pending > 0 and not due then
      local rem = st.flush_at - ts
      if rem < 1 then rem = 1 end
      if rem < wait_ms then wait_ms = rem end
    end
    local n = p.poll(fds, wait_ms)
    if n and n > 0 then
      if out_fd ~= in_fd then
        local r1 = fds[out_fd].revents
        if r1 and (r1.ERR or r1.HUP or r1.NVAL) then break end
      end
      local rin = fds[in_fd].revents
      if rin and (rin.HUP or rin.ERR or rin.NVAL) then break end
      if rin and rin.IN then
        local eof_in = false
        while true do
          local d, _e, eno = p.read(in_fd, 4096)
          if not d or #d == 0 then
            if d == "" or (d == nil and eno ~= p.EAGAIN and eno ~= p.EINTR) then
              eof_in = true
            end
            break
          end
          in_buf = in_buf .. d
          if #in_buf > 262144 then
            in_buf = in_buf:sub(-8192)
          end
        end
        in_buf = consume_cmd_lines(in_buf)
        if eof_in then break end
      end
      local rc = (not cli_closed) and fds[cli] and fds[cli].revents
      if rc and rc.IN then
        local rx_chunks = {}
        local eof = false
        while true do
          local chunk, _e, eno = p.read(cli, 4096)
          if not chunk or #chunk == 0 then
            if chunk == "" or (chunk == nil and eno ~= p.EAGAIN and eno ~= p.EINTR) then
              eof = true
            end
            break
          end
          rx_chunks[#rx_chunks + 1] = chunk
        end
        if #rx_chunks > 0 then
          parse_frames(st, table.concat(rx_chunks), now_ms())
        end
        if eof then
          cli_closed = true
          fds[cli] = nil
          pcall(p.close, cli)
          if (#st.active + out.len) == 0 then break end
        end
      end
      if not cli_closed and rc and (rc.HUP or rc.ERR or rc.NVAL) then
        cli_closed = true
        fds[cli] = nil
        pcall(p.close, cli)
        if (#st.active + out.len) == 0 then break end
      end
    end
    local pending_now = #st.active + out.len
    if pending_now > 0 then
      local ts2 = now_ms()
      local flush_now = (
        #st.active > 0 or st.urgent or cli_closed or (not has_subsec)
        or out.len >= BATCH_BYTES or ts2 >= st.flush_at or (st.flush_at - ts2) > COALESCE_MS
      )
      if flush_now then
        st.urgent = false
        local write_err = false
        while #st.active > 0 or out.head <= out.tail do
          if #st.active == 0 then
            if out.head == out.tail then
              st.active = out.parts[out.head]
            else
              st.active = table.concat(out.parts, "", out.head, out.tail)
            end
            out.parts = {}
            out.head = 1
            out.tail = 0
            out.len = 0
          end
          local w, _e, eno = p.write(out_fd, st.active)
          if w and w > 0 then
            if w >= #st.active then
              st.active = ""
            else
              st.active = st.active:sub(w + 1)
            end
          elseif eno == p.EAGAIN or eno == p.EINTR then
            break
          else
            write_err = true
            break
          end
        end
        if write_err or (cli_closed and (#st.active + out.len) == 0) then break end
      end
    elseif cli_closed then
      break
    end
  end
  if not cli_closed then
    pcall(p.close, cli)
  end
end

if arg[1] == "--tcp" then
  local port = assert(tonumber(arg[2]))
  local tok_path = assert(arg[3])
  local sp = assert(arg[4])
  local banner = arg[5]
  local allowed_ip = (arg[6] or ""):gsub("^::[fF][fF][fF][fF]:", ""):gsub("%%.*$", "")
  local tf = assert(io.open(tok_path, "rb"))
  local expected_tok = (tf:read("*a") or ""):gsub("[\r\n%s]+$", "")
  tf:close()
  assert(#expected_tok > 0)

  local MAX_PENDING_AUTH = 8
  local AUTH_TIMEOUT_MS = 4000
  local function peer_ip(fd, sa)
    local info = sa
    if type(info) ~= "table" and p.getpeername then
      local ok, res = pcall(p.getpeername, fd)
      if ok and type(res) == "table" then info = res end
    end
    if type(info) == "table" and type(info.addr) == "string" then
      return (info.addr:gsub("^::[fF][fF][fF][fF]:", ""))
    end
    return nil
  end

  local srv = assert(p.socket(p.AF_INET, p.SOCK_STREAM, 0))
  pcall(p.setsockopt, srv, p.SOL_SOCKET, p.SO_REUSEADDR, 1)
  assert(p.bind(srv, {family = p.AF_INET, addr = "0.0.0.0", port = port}))
  assert(p.listen(srv, 8))
  p.fcntl(srv, p.F_SETFL, p.O_NONBLOCK)

  local pending = {}
  local pending_n = 0
  local function drop_pending(fd)
    if pending[fd] then
      pending[fd] = nil
      pending_n = pending_n - 1
      pcall(p.close, fd)
    end
  end

  while true do
    local ts = now_ms()
    local fds = {[srv] = {events = {IN = true}}}
    local wait_ms = 1000
    local expired = {}
    for fd, pst in pairs(pending) do
      local rem = pst.deadline - ts
      if rem <= 0 then
        expired[#expired + 1] = fd
      else
        fds[fd] = {events = {IN = true}}
        if rem < wait_ms then wait_ms = rem end
      end
    end
    for i = 1, #expired do
      drop_pending(expired[i])
    end
    if wait_ms < 1 then wait_ms = 1 end

    local n = p.poll(fds, wait_ms)
    if n and n > 0 then
      local sr = fds[srv] and fds[srv].revents
      if sr and sr.IN then
        while true do
          local peer, sa = p.accept(srv)
          if not peer then break end
          local ok_peer = true
          if #allowed_ip > 0 then
            local pip = peer_ip(peer, sa)
            if not pip or pip ~= allowed_ip then
              ok_peer = false
            end
          end
          if not ok_peer or pending_n >= MAX_PENDING_AUTH then
            pcall(p.close, peer)
          else
            p.fcntl(peer, p.F_SETFL, p.O_NONBLOCK)
            pending[peer] = {buf = "", deadline = now_ms() + AUTH_TIMEOUT_MS}
            pending_n = pending_n + 1
          end
        end
      end

      local authed_peer = nil
      local authed_rest = ""
      local to_drop = {}
      local to_reject = {}
      for fd, pst in pairs(pending) do
        local pr = fds[fd] and fds[fd].revents
        if pr then
          if pr.ERR or pr.HUP or pr.NVAL then
            to_drop[#to_drop + 1] = fd
          elseif pr.IN then
            local d, _e, eno = p.read(fd, 512)
            if not d or #d == 0 then
              if d == "" or (d == nil and eno ~= p.EAGAIN and eno ~= p.EINTR) then
                to_drop[#to_drop + 1] = fd
              end
            else
              pst.buf = pst.buf .. d
              if #pst.buf > 512 then
                to_reject[#to_reject + 1] = fd
              else
                local nl = pst.buf:find("\n", 1, true)
                if nl then
                  local line = pst.buf:sub(1, nl - 1):gsub("\r$", "")
                  local rest = pst.buf:sub(nl + 1)
                  if line:sub(1, 5) == "AUTH " and eq_const(line:sub(6), expected_tok) and authed_peer == nil then
                    authed_peer = fd
                    authed_rest = rest
                  else
                    to_reject[#to_reject + 1] = fd
                  end
                end
              end
            end
          end
        end
      end
      for i = 1, #to_drop do
        drop_pending(to_drop[i])
      end
      for i = 1, #to_reject do
        local fd = to_reject[i]
        pcall(p.write, fd, "ERR AUTH\n")
        drop_pending(fd)
      end
      if authed_peer ~= nil then
        pending[authed_peer] = nil
        pending_n = pending_n - 1
        local cli = p.socket(p.AF_UNIX, p.SOCK_STREAM, 0)
        if not cli or not p.connect(cli, {family = p.AF_UNIX, path = sp}) then
          if cli then pcall(p.close, cli) end
          pcall(p.write, authed_peer, "TAP_NOT_READY\n")
          pcall(p.close, authed_peer)
        else
          set_mac_filter("")
          pcall(p.write, authed_peer, banner and ("TAP_READY " .. banner .. "\n") or "TAP_READY_STREAM\n")
          serve_stream(authed_peer, authed_peer, cli, authed_rest)
          pcall(p.close, authed_peer)
        end
      end
    end
  end
else
  local sp = arg[1]
  local cli = assert(p.socket(p.AF_UNIX, p.SOCK_STREAM, 0))
  assert(p.connect(cli, {family = p.AF_UNIX, path = sp}))
  p.write(1, arg[2] and ("TAP_READY " .. arg[2] .. "\n") or "TAP_READY_STREAM\n")
  if arg[3] and #arg[3] > 0 then
    set_mac_filter(arg[3])
  end
  serve_stream(0, 1, cli, "")
end
'''.strip()
STREAM_VERSION = hashlib.sha256(_ROUTER_STREAM_LUA.encode("utf-8")).hexdigest()[:12]
def _build_ensure_tap_sh() -> str:
    return (
        f"TAP_VER={shlex.quote(TAP_VERSION)}\n"
        r'''
SOCK=/tmp/unihome_bt_tap.sock
PIDF=/tmp/unihome_bt_tap.pid
SHPIDF=/tmp/unihome_bt_tap.sh.pid
VERF=/tmp/unihome_bt_tap.ver
LUAF=/tmp/unihome_bt_tap.lua
RUNF=/tmp/unihome_bt_tap_run.sh

if [ -S "$SOCK" ] && [ -f "$PIDF" ] && [ "$(cat "$VERF" 2>/dev/null)" = "$TAP_VER" ]; then
  TP=$(cat "$PIDF" 2>/dev/null)
  if [ -n "$TP" ] && kill -0 "$TP" 2>/dev/null && lua -e 'local p=require("posix"); local s=p.socket(p.AF_UNIX,p.SOCK_STREAM,0); local ok=p.connect(s,{family=p.AF_UNIX,path="/tmp/unihome_bt_tap.sock"}); pcall(p.close,s); os.exit(ok==0 and 0 or 1)' 2>/dev/null; then
    MP=$(pidof miio_bt 2>/dev/null | awk '{print $1}')
    echo "TAP_READY reused=1 pid=$TP miio_bt=${MP:-0}"
    exit 0
  fi
fi

MP=$(pidof miio_bt 2>/dev/null | awk '{print $1}')
TTY=""
if [ -f /tmp/unihome_bt_tap.tty ]; then
  SAVED_TTY=$(cat /tmp/unihome_bt_tap.tty 2>/dev/null)
  if [ -n "$SAVED_TTY" ] && [ -L "$SAVED_TTY" ] && [ -e "${SAVED_TTY}.real" ]; then
    TTY="$SAVED_TTY"
  fi
fi
if [ -z "$TTY" ] && [ -n "$MP" ]; then
  TTY=$(ls -l /proc/$MP/fd 2>/dev/null | awk '$(NF-1)=="->" && $(NF-2)!~/^[012]$/ && $NF ~ /^\/dev\/tty/ && $NF !~ /^\/dev\/(tty|ttyS0)$/{print $NF; exit}')
fi
if [ -z "$TTY" ] && [ -L /dev/ttyMSM1 ] && [ -e /dev/ttyMSM1.real ]; then
  TTY=/dev/ttyMSM1
elif [ -z "$TTY" ] && [ -e /dev/ttyMSM1 ]; then
  TTY=/dev/ttyMSM1
fi
[ -n "$TTY" ] || { echo "NO_TTY"; exit 2; }

INIT_CFLAG="-2147476296"
if [ -e "$TTY" ] && [ ! -L "$TTY" ]; then
  CF=$(lua -e "local p=require('posix'); local fd=p.open('$TTY', p.O_RDONLY+p.O_NOCTTY+p.O_NONBLOCK); if fd then local t=p.tcgetattr(fd); if t and t.cflag then print(t.cflag) end; p.close(fd) end" 2>/dev/null)
  [ -n "$CF" ] && INIT_CFLAG="$CF"
fi

umask 077
cat > "$LUAF" <<'__UH_TAP_LUA__'
'''
        + _ROUTER_TAP_LUA
        + "\n__UH_TAP_LUA__\n"
        + r'''
{
  echo '#!/bin/sh'
  printf "TTY='%s'\nSOCK='%s'\nPIDF='%s'\nSHPIDF='%s'\nVERF='%s'\nLUAF='%s'\nINIT_CFLAG='%s'\nTAP_VER='%s'\n" \
    "$TTY" "$SOCK" "$PIDF" "$SHPIDF" "$VERF" "$LUAF" "$INIT_CFLAG" "$TAP_VER"
  cat <<'__UH_TAP_RUN__'
trap '' PIPE
echo "$$" > "$SHPIDF"
restore_tty() {
  [ "$(cat "$SHPIDF" 2>/dev/null)" = "$$" ] || return 0
  if [ -e "${TTY}.real" ]; then
    [ -L "$TTY" ] && rm -f "$TTY"
    [ ! -e "$TTY" ] && mv "${TTY}.real" "$TTY"
  fi
  rm -f "$SOCK" "$PIDF" "$SHPIDF"
  /etc/init.d/miio_bt start >/dev/null 2>&1 || true
}
trap restore_tty EXIT INT TERM

/etc/init.d/miio_bt stop >/dev/null 2>&1 || true
i=0
while [ $i -lt 30 ] && pidof miio_bt >/dev/null 2>&1; do
  usleep 100000 2>/dev/null || sleep 1
  i=$((i+1))
done
killall -9 miio_bt >/dev/null 2>&1 || true

if [ -L "$TTY" ] && [ -e "${TTY}.real" ]; then
  rm -f "$TTY"
  mv "${TTY}.real" "$TTY"
fi
[ -e "$TTY" ] && [ ! -L "$TTY" ] && mv "$TTY" "${TTY}.real"

echo "$TTY" > /tmp/unihome_bt_tap.tty
echo "$TAP_VER" > "$VERF"
lua "$LUAF" "$TTY" "${TTY}.real" "$SOCK" "$INIT_CFLAG" &
LP=$!
echo "$LP" > "$PIDF"
j=0
while [ $j -lt 30 ] && [ ! -S "$SOCK" ]; do
  usleep 100000 2>/dev/null || sleep 1
  j=$((j+1))
done
/etc/init.d/miio_bt start >/dev/null 2>&1 || true
wait "$LP"
__UH_TAP_RUN__
} > "$RUNF"
chmod 700 "$RUNF"

OLDSHP=$(cat "$SHPIDF" 2>/dev/null)
if [ -f "$PIDF" ]; then
  OLDP=$(cat "$PIDF" 2>/dev/null)
  if [ -n "$OLDP" ]; then
    kill "$OLDP" 2>/dev/null || true
    w=0
    while [ $w -lt 20 ] && kill -0 "$OLDP" 2>/dev/null; do
      usleep 100000 2>/dev/null || sleep 1
      w=$((w+1))
    done
    kill -9 "$OLDP" 2>/dev/null || true
  fi
fi
if [ -n "$OLDSHP" ]; then
  w=0
  while [ $w -lt 30 ] && kill -0 "$OLDSHP" 2>/dev/null; do
    usleep 100000 2>/dev/null || sleep 1
    w=$((w+1))
  done
  kill "$OLDSHP" 2>/dev/null || true
  w=0
  while [ $w -lt 10 ] && kill -0 "$OLDSHP" 2>/dev/null; do
    usleep 100000 2>/dev/null || sleep 1
    w=$((w+1))
  done
  kill -9 "$OLDSHP" 2>/dev/null || true
fi
rm -f "$SOCK" "$PIDF" "$SHPIDF"
( trap '' HUP PIPE; exec sh "$RUNF" </dev/null >/tmp/unihome_bt_tap.log 2>&1 ) &

k=0
while [ $k -lt 50 ]; do
  if [ -S "$SOCK" ] && pidof miio_bt >/dev/null 2>&1; then
    TP=$(cat "$PIDF" 2>/dev/null)
    MP=$(pidof miio_bt 2>/dev/null | awk '{print $1}')
    echo "TAP_READY reused=0 pid=${TP:-0} miio_bt=${MP:-0}"
    exit 0
  fi
  usleep 100000 2>/dev/null || sleep 1
  k=$((k+1))
done
echo "TAP_START_TIMEOUT"
tail -n 20 /tmp/unihome_bt_tap.log 2>/dev/null || true
exit 3
'''
    )
def _normalize_mac_filter(macs: Iterable[str] | None) -> tuple[str, ...]:
    """Normalize MAC strings to sorted unique uppercase 12-hex-char tokens."""
    if not macs:
        return ()
    out: set[str] = set()
    for raw in macs:
        cleaned = str(raw or "").strip().replace(":", "").replace("-", "").upper()
        if len(cleaned) == 12 and all(ch in "0123456789ABCDEF" for ch in cleaned):
            out.add(cleaned)
    return tuple(sorted(out))
def _build_upload_stream_sh() -> str:
    return (
        f"SVER={shlex.quote(STREAM_VERSION)}\n"
        "umask 077\n"
        "cat > /tmp/unihome_bt_stream.lua.tmp <<'__UH_STREAM_LUA__'\n"
        + _ROUTER_STREAM_LUA
        + "\n__UH_STREAM_LUA__\n"
        "mv -f /tmp/unihome_bt_stream.lua.tmp /tmp/unihome_bt_stream.lua\n"
        'printf "%s" "$SVER" > /tmp/unihome_bt_stream.ver\n'
        "echo STREAM_UPLOADED\n"
    )
def _build_stream_sh(tracked_macs: Sequence[str] = ()) -> str:
    macs = _normalize_mac_filter(tracked_macs)
    mac_arg = f" {shlex.quote(','.join(macs))}" if macs else ""
    if len(mac_arg) > 1024:
        mac_arg = ""
    return (
        f"TAP_VER={shlex.quote(TAP_VERSION)}\n"
        f"SVER={shlex.quote(STREAM_VERSION)}\n"
        "SOCK=/tmp/unihome_bt_tap.sock\n"
        "PIDF=/tmp/unihome_bt_tap.pid\n"
        "VERF=/tmp/unihome_bt_tap.ver\n"
        "SLUA=/tmp/unihome_bt_stream.lua\n"
        "SVERF=/tmp/unihome_bt_stream.ver\n"
        'if [ ! -S "$SOCK" ] || [ ! -f "$PIDF" ] || [ "$(cat "$VERF" 2>/dev/null)" != "$TAP_VER" ]; then echo TAP_NOT_READY; exit 2; fi\n'
        'TP=$(cat "$PIDF" 2>/dev/null)\n'
        '[ -n "$TP" ] && kill -0 "$TP" 2>/dev/null || { echo TAP_NOT_READY; exit 2; }\n'
        '[ -f "$SLUA" ] && [ "$(cat "$SVERF" 2>/dev/null)" = "$SVER" ] || { echo STREAM_NOT_READY; exit 4; }\n'
        'MP=$(pidof miio_bt 2>/dev/null | awk \'{print $1}\')\n'
        "trap '' PIPE\n"
        f'exec lua /tmp/unihome_bt_stream.lua "$SOCK" "reused=1 pid=$TP miio_bt=${{MP:-0}}"{mac_arg}\n'
    )
def _build_ensure_direct_sh(lan_port: int, token: str) -> str:
    """Build shell command (fed via ``sh -s`` stdin so token never hits argv) to launch LAN TCP bridge.

    Note: ``lan_direct`` streams HCI traffic in cleartext on the LAN (use ``ssh_tunnel`` for
    encrypted transport). Peers are restricted to the SSH session's source IP (``$SSH_CLIENT``);
    if ``$SSH_CLIENT`` is empty the bridge refuses to start (exit 97)."""
    port_i = validate_port(lan_port)
    return (
        "umask 077\n"
        'ALLOW_IP="${SSH_CLIENT%% *}"\n'
        'ALLOW_IP="${ALLOW_IP#::ffff:}"\n'
        'ALLOW_IP="${ALLOW_IP%%%*}"\n'
        '[ -n "$ALLOW_IP" ] || { echo NO_SSH_CLIENT; exit 97; }\n'
        f"TAP_VER={shlex.quote(TAP_VERSION)}\n"
        f"SVER={shlex.quote(STREAM_VERSION)}\n"
        f"PORT={port_i}\n"
        f"TOK={shlex.quote(token)}\n"
        "SOCK=/tmp/unihome_bt_tap.sock\n"
        "PIDF=/tmp/unihome_bt_tap.pid\n"
        "VERF=/tmp/unihome_bt_tap.ver\n"
        "SLUA=/tmp/unihome_bt_stream.lua\n"
        "SVERF=/tmp/unihome_bt_stream.ver\n"
        "DPIDF=/tmp/unihome_bt_direct.pid\n"
        "TOKF=/tmp/unihome_bt_direct.tok\n"
        "DLOG=/tmp/unihome_bt_direct.log\n"
        'if [ ! -S "$SOCK" ] || [ ! -f "$PIDF" ] || [ "$(cat "$VERF" 2>/dev/null)" != "$TAP_VER" ]; then echo TAP_NOT_READY; exit 2; fi\n'
        'TP=$(cat "$PIDF" 2>/dev/null)\n'
        '[ -n "$TP" ] && kill -0 "$TP" 2>/dev/null || { echo TAP_NOT_READY; exit 2; }\n'
        '[ -f "$SLUA" ] && [ "$(cat "$SVERF" 2>/dev/null)" = "$SVER" ] || { echo STREAM_NOT_READY; exit 4; }\n'
        'DIRECT_PIDS=""\n'
        'if [ -f "$DPIDF" ]; then\n'
        '  OLDD=$(cat "$DPIDF" 2>/dev/null)\n'
        '  [ -n "$OLDD" ] && DIRECT_PIDS="$OLDD "\n'
        "fi\n"
        'PS_PIDS=$(ps w 2>/dev/null | awk -v p="--tcp $PORT " \'index($0, "lua /tmp/unihome_bt_stream.lua") > 0 && index($0, p) > 0 {print $1}\')\n'
        'for OP in $DIRECT_PIDS$PS_PIDS; do\n'
        '  case "$OP" in ""|*[!0-9]*) continue ;; esac\n'
        '  [ "$OP" = "$$" ] || [ "$OP" = "${PPID:-0}" ] && continue\n'
        '  if [ -r "/proc/$OP/cmdline" ] && ! tr \'\\0\' \' \' < "/proc/$OP/cmdline" 2>/dev/null | grep -q unihome_bt_stream; then continue; fi\n'
        '  kill "$OP" 2>/dev/null || true\n'
        "  w=0\n"
        '  while [ $w -lt 10 ] && kill -0 "$OP" 2>/dev/null; do usleep 100000 2>/dev/null || sleep 1; w=$((w+1)); done\n'
        '  kill -9 "$OP" 2>/dev/null || true\n'
        "done\n"
        'rm -f "$DPIDF"\n'
        'printf "%s\\n" "$TOK" > "$TOKF"\n'
        'chmod 600 "$TOKF" 2>/dev/null || true\n'
        'MP=$(pidof miio_bt 2>/dev/null | awk \'{print $1}\')\n'
        '( trap \'\' HUP PIPE; exec lua "$SLUA" --tcp "$PORT" "$TOKF" "$SOCK" "reused=1 pid=$TP miio_bt=${MP:-0}" "$ALLOW_IP" </dev/null >"$DLOG" 2>&1 ) &\n'
        'echo "$!" > "$DPIDF"\n'
        "usleep 300000 2>/dev/null || sleep 1\n"
        'DP=$(cat "$DPIDF" 2>/dev/null)\n'
        'if [ -n "$DP" ] && kill -0 "$DP" 2>/dev/null; then\n'
        '  echo "DIRECT_READY port=$PORT"\n'
        "else\n"
        '  echo DIRECT_START_FAILED\n'
        '  tail -n 10 "$DLOG" 2>/dev/null || true\n'
        "  exit 5\n"
        "fi\n"
    )
_ROUTER_RESTORE_SH = r'''
/etc/init.d/miio_bt stop >/dev/null 2>&1 || true
i=0
while [ $i -lt 30 ] && pidof miio_bt >/dev/null 2>&1; do
  usleep 100000 2>/dev/null || sleep 1
  i=$((i+1))
done
killall -9 miio_bt >/dev/null 2>&1 || true
OLDSHP=$(cat /tmp/unihome_bt_tap.sh.pid 2>/dev/null)
rm -f /tmp/unihome_bt_tap.sh.pid
if [ -f /tmp/unihome_bt_tap.pid ]; then
  TP=$(cat /tmp/unihome_bt_tap.pid 2>/dev/null)
  if [ -n "$TP" ]; then
    kill "$TP" 2>/dev/null || true
    w=0
    while [ $w -lt 20 ] && kill -0 "$TP" 2>/dev/null; do
      usleep 100000 2>/dev/null || sleep 1
      w=$((w+1))
    done
    kill -9 "$TP" 2>/dev/null || true
  fi
fi
if [ -n "$OLDSHP" ]; then
  w=0
  while [ $w -lt 30 ] && kill -0 "$OLDSHP" 2>/dev/null; do
    usleep 100000 2>/dev/null || sleep 1
    w=$((w+1))
  done
  kill "$OLDSHP" 2>/dev/null || true
  w=0
  while [ $w -lt 10 ] && kill -0 "$OLDSHP" 2>/dev/null; do
    usleep 100000 2>/dev/null || sleep 1
    w=$((w+1))
  done
  kill -9 "$OLDSHP" 2>/dev/null || true
fi
RESTORE_TTYS=""
if [ -f /tmp/unihome_bt_tap.tty ]; then
  SAVED_TTY=$(cat /tmp/unihome_bt_tap.tty 2>/dev/null)
  [ -n "$SAVED_TTY" ] && RESTORE_TTYS="$SAVED_TTY "
fi
for dev in $RESTORE_TTYS/dev/ttyMSM1 /dev/ttyMSM0; do
  if [ -e "${dev}.real" ]; then
    [ -L "$dev" ] && rm -f "$dev"
    [ ! -e "$dev" ] && mv "${dev}.real" "$dev"
  fi
done
DIRECT_PIDS=""
if [ -f /tmp/unihome_bt_direct.pid ]; then
  DP=$(cat /tmp/unihome_bt_direct.pid 2>/dev/null)
  [ -n "$DP" ] && DIRECT_PIDS="$DP "
fi
PS_DPIDS=$(ps w 2>/dev/null | awk 'index($0, "lua /tmp/unihome_bt_stream.lua --tcp ") > 0 {print $1}')
for DP in $DIRECT_PIDS$PS_DPIDS; do
  case "$DP" in ""|*[!0-9]*) continue ;; esac
  [ "$DP" = "$$" ] || [ "$DP" = "${PPID:-0}" ] && continue
  if [ -r "/proc/$DP/cmdline" ] && ! tr '\0' ' ' < "/proc/$DP/cmdline" 2>/dev/null | grep -q unihome_bt_stream; then continue; fi
  kill "$DP" 2>/dev/null || true
  w=0
  while [ $w -lt 10 ] && kill -0 "$DP" 2>/dev/null; do
    usleep 100000 2>/dev/null || sleep 1
    w=$((w+1))
  done
  kill -9 "$DP" 2>/dev/null || true
done
rm -f /tmp/unihome_bt_tap.sock /tmp/unihome_bt_tap.pid /tmp/unihome_bt_tap.sh.pid /tmp/unihome_bt_tap.ver /tmp/unihome_bt_tap.tty /tmp/unihome_bt_tap.lua /tmp/unihome_bt_tap_run.sh /tmp/unihome_bt_stream.lua /tmp/unihome_bt_stream.ver /tmp/unihome_bt_stream.lua.tmp /tmp/unihome_bt_tap.log /tmp/unihome_bt_direct.pid /tmp/unihome_bt_direct.tok /tmp/unihome_bt_direct.log
/etc/init.d/miio_bt start >/dev/null 2>&1 || true
sleep 1
MP=$(pidof miio_bt 2>/dev/null | awk '{print $1}')
echo "RESTORED miio_bt=${MP:-0}"
'''.strip()
# ---------------------------------------------------------------------------
# Configuration, probe, restore, client, and manager
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class RouterBleProxyConfig:
    """Configuration for one SSH-accessible Xiaomi router BLE proxy."""

    host: str
    port: int = 22
    user: str = "root"
    password: str = field(default="", repr=False)
    key_path: str = ""
    proxy_id: str = ""
    name: str = ""
    room: str = ""
    enabled: bool = True
    control_enabled: bool = True
    connect_timeout: float = 10.0
    known_hosts: str = ""
    mode: str = "ssh_tunnel"
    lan_port: int = _DEFAULT_DIRECT_PORT

    def listen_key(self) -> tuple[Any, ...]:
        """Return fields that affect the active BLE-listening stream."""
        return (
            self.host,
            self.port,
            self.user,
            self.password,
            self.key_path,
            self.known_hosts,
            self.enabled,
            self.connect_timeout,
            self.mode,
            self.lan_port,
        )

    @property
    def effective_id(self) -> str:
        return self.proxy_id.strip() or f"router_ble:{self.host.strip()}"

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any] | None, *, known_hosts: str = "") -> RouterBleProxyConfig:
        if not isinstance(raw, Mapping):
            return cls(host="")
        host = str(raw.get("host") or "").strip()
        port_raw = raw.get("port", 22)
        port = 22
        if port_raw not in (None, "") and not isinstance(port_raw, bool):
            with contextlib.suppress(TypeError, ValueError, OverflowError):
                p_val = int(port_raw)
                if 1 <= p_val <= 65535:
                    port = p_val
        lan_port_raw = raw.get("lan_port", _DEFAULT_DIRECT_PORT)
        lan_port = _DEFAULT_DIRECT_PORT
        if lan_port_raw not in (None, "") and not isinstance(lan_port_raw, bool):
            with contextlib.suppress(TypeError, ValueError, OverflowError):
                lp_val = int(lan_port_raw)
                if 1 <= lp_val <= 65535:
                    lan_port = lp_val
        raw_mode = str(raw.get("mode") or "ssh_tunnel").strip().lower() or "ssh_tunnel"
        pid = str(raw.get("proxy_id") or raw.get("id") or "").strip()
        if not pid and host:
            pid = f"router_ble:{host}"
        return cls(
            host=host,
            port=port,
            user=str(raw.get("user") or "root").strip() or "root",
            password=str(raw.get("password") or ""),
            key_path=str(raw.get("key_path") or "").strip(),
            proxy_id=pid,
            name=str(raw.get("name") or raw.get("friendly_name") or "").strip(),
            room=str(raw.get("room") or raw.get("area") or "").strip(),
            enabled=bool(raw.get("enabled", True)),
            control_enabled=bool(raw.get("control_enabled", True)),
            connect_timeout=(
                ct_f
                if (
                    not isinstance(raw.get("connect_timeout"), bool)
                    and raw.get("connect_timeout") is not None
                    and math.isfinite(ct_f := float(raw.get("connect_timeout") or 10.0))
                    and ct_f > 0.0
                )
                else 10.0
            ),
            known_hosts=str(raw.get("known_hosts") or known_hosts or "").strip(),
            mode=raw_mode,
            lan_port=lan_port,
        )

    def validated(self) -> RouterBleProxyConfig:
        host = validate_host(self.host)
        user = validate_user(self.user)
        port = validate_port(self.port)
        lan_port = validate_port(self.lan_port)
        mode = str(self.mode or "ssh_tunnel").strip().lower() or "ssh_tunnel"
        if mode not in _VALID_MODES:
            raise ValueError(f"invalid router BLE mode: {mode!r}")
        kp = str(self.key_path or "").strip()
        if kp.startswith("-"):
            raise ValueError("invalid key_path")
        kh = str(self.known_hosts or "").strip()
        if kh and (not kh.startswith("/") or any(c in kh for c in '\r\n"')):
            raise ValueError("invalid known_hosts path")
        pid = self.proxy_id.strip() or f"router_ble:{host}"
        return RouterBleProxyConfig(
            host=host,
            port=port,
            user=user,
            password=self.password,
            key_path=kp,
            proxy_id=pid,
            name=self.name.strip() or pid,
            room=self.room.strip(),
            enabled=bool(self.enabled),
            control_enabled=bool(self.control_enabled),
            connect_timeout=(
                10.0
                if isinstance(self.connect_timeout, bool) or not math.isfinite(float(self.connect_timeout))
                else max(2.0, min(float(self.connect_timeout), 30.0))
            ),
            known_hosts=kh,
            mode=mode,
            lan_port=lan_port,
        )

    def to_ssh_config(self) -> CentralSshConfig:
        return CentralSshConfig(
            enabled=self.enabled,
            host=self.host,
            port=self.port,
            user=self.user,
            key_path=self.key_path,
            password=self.password,
            connect_timeout=self.connect_timeout,
            known_hosts=self.known_hosts,
        )

    def redacted_dict(self) -> dict[str, Any]:
        return {
            "proxy_id": self.effective_id,
            "host": self.host,
            "port": self.port,
            "user": self.user,
            "name": self.name or self.effective_id,
            "room": self.room,
            "enabled": self.enabled,
            "control_enabled": self.control_enabled,
            "has_password": bool(self.password),
            "key_path": self.key_path,
            "mode": self.mode,
            "lan_port": self.lan_port,
            "kind": "router_ssh",
        }
@dataclass(slots=True)
class RouterBleProbe:
    reachable: bool
    host: str
    model: str = ""
    arch: str = ""
    miio_bt_pid: int = 0
    tty_device: str = ""
    has_lua_posix: bool = False
    tap_running: bool = False
    miio_rpc_ok: bool = False
    listen_supported: bool = False
    control_supported: bool = False
    supported: bool = False
    legacy_rsa: bool = False
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.reachable and self.supported,
            "reachable": self.reachable,
            "host": self.host,
            "model": self.model,
            "arch": self.arch,
            "miio_bt_pid": self.miio_bt_pid,
            "tty_device": self.tty_device,
            "has_lua_posix": self.has_lua_posix,
            "tap_running": self.tap_running,
            "miio_rpc_ok": self.miio_rpc_ok,
            "listen_supported": self.listen_supported,
            "control_supported": self.control_supported,
            "supported": self.supported,
            "error": self.error,
        }
CmdRunner = Callable[[list[str], dict[str, str] | None, float], Awaitable[tuple[int, str, str]]]
async def _exec_ssh_cmd(
    argv: list[str],
    env: dict[str, str] | None,
    timeout: float,
    stdin_bytes: bytes | None = None,
) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE if stdin_bytes is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(input=stdin_bytes), timeout=timeout)
    except (TimeoutError, asyncio.CancelledError):
        await finish_cleanup(kill_process(proc))
        raise
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
async def _run_ssh_oneshot(
    cfg: RouterBleProxyConfig,
    remote_cmd: str,
    *,
    runner: CmdRunner | None = None,
    timeout: float | None = None,
    stdin_bytes: bytes | None = None,
    legacy_rsa: bool = False,
) -> tuple[int, str, str, bool]:
    v = cfg.validated()
    ssh_cfg = v.to_ssh_config()
    eff_timeout = timeout if timeout is not None else v.connect_timeout + 6.0
    askpass_holder: list[str] = []
    askpass_cancel = threading.Event()
    env: dict[str, str] | None = None
    exec_fn = runner

    async def _call(argv: list[str]) -> tuple[int, str, str]:
        if exec_fn is not None:
            return await exec_fn(argv, env, eff_timeout)
        return await _exec_ssh_cmd(argv, env, eff_timeout, stdin_bytes=stdin_bytes)

    try:
        if v.password or v.known_hosts:
            env = await asyncio.to_thread(
                _prepare_ssh_env,
                v.password,
                v.known_hosts,
                askpass_holder,
                cancel_event=askpass_cancel,
            )
        argv = _base_ssh_argv(ssh_cfg, legacy_rsa=legacy_rsa) + [f"{v.user}@{v.host}", remote_cmd]
        rc, out, err = await _call(argv)
        legacy = legacy_rsa
        if not legacy_rsa and rc != 0 and needs_legacy_rsa(err):
            legacy = True
            argv2 = _base_ssh_argv(ssh_cfg, legacy_rsa=True) + [f"{v.user}@{v.host}", remote_cmd]
            rc, out, err = await _call(argv2)
        return rc, out, err, legacy
    finally:
        askpass_cancel.set()
        if askpass_holder:
            await asyncio.to_thread(_remove_askpass, askpass_holder[0])
def parse_router_ble_probe(host: str, stdout: str, *, legacy_rsa: bool = False) -> RouterBleProbe:
    kv: dict[str, str] = {}
    for line in (stdout or "").splitlines():
        k, sep, val = line.partition("=")
        if sep:
            kv[k.strip()] = val.strip()
    try:
        pid = int(kv.get("MIIO_BT_PID") or 0)
    except ValueError:
        pid = 0
    tty = kv.get("TTY", "")
    lua_ok = kv.get("LUA_POSIX") == "1"
    tap_up = kv.get("TAP_RUNNING") == "1"
    rpc_ok = kv.get("MIIO_RPC_OK") == "1"
    listen_ok = bool(tty and lua_ok)
    return RouterBleProbe(
        reachable=True,
        host=host,
        model=kv.get("MODEL", "")[:80],
        arch=kv.get("ARCH", "")[:32],
        miio_bt_pid=pid,
        tty_device=tty,
        has_lua_posix=lua_ok,
        tap_running=tap_up,
        miio_rpc_ok=rpc_ok,
        listen_supported=listen_ok,
        control_supported=rpc_ok,
        supported=bool(listen_ok or rpc_ok),
        legacy_rsa=legacy_rsa,
    )
async def probe_router_ble_ssh(
    config: RouterBleProxyConfig | Mapping[str, Any],
    *,
    runner: CmdRunner = _exec_ssh_cmd,
) -> RouterBleProbe:
    """Read-only SSH check of router BLE UART and Lua/posix capability."""
    cfg = config if isinstance(config, RouterBleProxyConfig) else RouterBleProxyConfig.from_dict(config)
    try:
        v = cfg.validated()
    except ValueError as err:
        return RouterBleProbe(reachable=False, host=cfg.host, error=str(err))
    try:
        rc, out, err, legacy = await _run_ssh_oneshot(v, _ROUTER_PROBE_SH, runner=runner)
    except TimeoutError:
        return RouterBleProbe(reachable=False, host=v.host, error="ssh timeout")
    except OSError as err:
        return RouterBleProbe(reachable=False, host=v.host, error=str(err))
    if rc != 0:
        msg = (err or out or f"ssh exited {rc}").strip().splitlines()[-1][:200]
        return RouterBleProbe(reachable=False, host=v.host, error=msg, legacy_rsa=legacy)
    probe = parse_router_ble_probe(v.host, out, legacy_rsa=legacy)
    if not probe.supported:
        reasons = []
        if not probe.tty_device:
            reasons.append("no BT UART tty detected")
        if not probe.has_lua_posix:
            reasons.append("lua posix/poll/openpty missing")
        if not probe.miio_rpc_ok:
            reasons.append("miio_client :54322 unreachable")
        probe.error = "; ".join(reasons)
    return probe


async def restore_router_ble_ssh(
    config: RouterBleProxyConfig | Mapping[str, Any],
    *,
    runner: CmdRunner = _exec_ssh_cmd,
) -> dict[str, Any]:
    """Stop the RAM tap on the router, restore real UART symlink, and restart miio_bt."""
    cfg = config if isinstance(config, RouterBleProxyConfig) else RouterBleProxyConfig.from_dict(config)
    v = cfg.validated()
    try:
        rc, out, err, _ = await _run_ssh_oneshot(
            v, _ROUTER_RESTORE_SH, runner=runner, timeout=max(12.0, v.connect_timeout + 8.0)
        )
    except (TimeoutError, OSError) as err:
        return {"ok": False, "host": v.host, "error": str(err)}
    pid = 0
    for line in out.splitlines():
        if line.startswith("RESTORED"):
            for tok in line.split():
                if tok.startswith("miio_bt="):
                    with contextlib.suppress(ValueError):
                        pid = int(tok.split("=", 1)[1])
    if rc != 0:
        return {"ok": False, "host": v.host, "error": (err or out).strip()[:200], "miio_bt_pid": pid}
    return {"ok": True, "host": v.host, "miio_bt_pid": pid}


class RouterBleProxyClient:
    """Persistent coexisting BLE advertisement stream from one SSH router."""
    def __init__(
        self,
        config: RouterBleProxyConfig,
        on_adv: Callable[[Advertisement, str], Any],
        *,
        spawn_fn: Callable[..., Awaitable[Any]] | None = None,
        restore_fn: Callable[[RouterBleProxyConfig], Awaitable[dict[str, Any]]] | None = None,
        tracked_macs: Callable[[], Iterable[str]] | Iterable[str] | None = None,
    ) -> None:
        self.config = config.validated()
        self._on_adv = on_adv
        self._spawn_fn = spawn_fn
        self._restore_fn = restore_fn or restore_router_ble_ssh
        self._tracked_macs = tracked_macs
        self._last_pushed_macs: tuple[str, ...] = ()
        self._task: asyncio.Task[None] | None = None
        self._proc: Any = None
        self._direct_writer: Any = None
        self._direct_token: str = ""
        self._io_hub: Any = None
        self._native_tap_id: int = 0
        self._askpass: str | None = None
        self._stop_ev = asyncio.Event()
        self._legacy_rsa = False
        self._err_tail = ""
        self.connected = False
        self.active_mode = ""
        self.adv_count = 0
        self.last_adv_ts = 0.0
        self.last_heartbeat_ts = 0.0
        self.last_rssi: int | None = None
        self.miio_bt_pid = 0
        self.reused_tap = False
        self.last_error = ""

    def set_tracked_macs(self, tracked_macs: Callable[[], Iterable[str]] | Iterable[str] | None) -> None:
        self._tracked_macs = tracked_macs
        self.push_tracked_macs()
        if self._native_tap_id and self._io_hub is not None:
            self._io_hub.refresh_tracked_macs()
    def _resolve_tracked_macs(self) -> tuple[str, ...]:
        src = self._tracked_macs
        if src is None:
            return ()
        try:
            raw = src() if callable(src) else src
            return _normalize_mac_filter(raw)
        except Exception:
            return ()
    def _resolve_tracked_macs_or_none(self) -> tuple[str, ...] | None:
        src = self._tracked_macs
        if src is None:
            return None
        try:
            raw = src() if callable(src) else src
            if raw is None:
                return None
            return _normalize_mac_filter(raw)
        except Exception:
            return None
    def push_tracked_macs(self, *, force: bool = False) -> bool:
        """Push updated tracked-MAC allowlist over live stream stdin/socket when changed."""
        if self._native_tap_id and self._io_hub is not None:
            self._io_hub.refresh_tracked_macs()
        macs = self._resolve_tracked_macs()
        if not force and macs == self._last_pushed_macs:
            return False
        if not self.connected:
            return False
        if self.active_mode == "lan_direct" and self._direct_writer is None and self._native_tap_id and self._io_hub is not None:
            send_fn = getattr(self._io_hub, "send_hci_tap", None)
            if callable(send_fn):
                try:
                    send_fn(self._native_tap_id, f"M {','.join(macs)}\n".encode("ascii"))
                    self._last_pushed_macs = macs
                    return True
                except Exception:
                    return False
        target = (
            self._direct_writer
            if self.active_mode == "lan_direct" and self._direct_writer is not None
            else getattr(self._proc, "stdin", None) if self._proc is not None else None
        )
        if target is None or not callable(getattr(target, "write", None)):
            return False
        is_closing = getattr(target, "is_closing", None)
        if callable(is_closing) and is_closing():
            return False
        try:
            target.write(f"M {','.join(macs)}\n".encode("ascii"))
            self._last_pushed_macs = macs
            return True
        except Exception:
            return False
    @property
    def proxy_id(self) -> str:
        return self.config.effective_id
    def start(self) -> None:
        if not self.config.enabled:
            return
        if self._task is not None and not self._task.done():
            return
        self._stop_ev.clear()
        self._task = asyncio.create_task(self._run_loop(), name=f"unihome_router_ble_{self.proxy_id}")
    async def stop(self, *, restore_router: bool = False) -> None:
        self._stop_ev.set()
        task, self._task = self._task, None
        try:
            w, self._direct_writer = self._direct_writer, None
            if w is not None:
                await safe_close_writer(w, timeout=1.5)
            await self._kill_proc()
        finally:
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await finish_cleanup(task, grace=2.5)
            await self._kill_proc()
            ap, self._askpass = self._askpass, None
            if ap:
                await finish_cleanup(asyncio.to_thread(_remove_askpass, ap))
            self.connected = False
            self.active_mode = ""
            if restore_router:
                with contextlib.suppress(Exception):
                    await self._restore_fn(self.config)
    async def _kill_proc(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            await finish_cleanup(kill_process(proc))
    @staticmethod
    async def _reap_proc_and_err(proc: Any, err_task: asyncio.Task[None] | None) -> None:
        try:
            if proc is not None:
                await kill_process(proc)
        finally:
            if err_task is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(err_task, timeout=0.5)
                if not err_task.done():
                    err_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await err_task
    async def _drain_stderr(self, stream: Any) -> None:
        with contextlib.suppress(Exception):
            while chunk := await stream.read(1024):
                self._err_tail = (self._err_tail + chunk.decode("utf-8", "replace"))[-2048:]
    def _parse_ready_line(self, line: str) -> bool:
        if line == "TAP_READY_STREAM":
            return True
        if not line.startswith("TAP_READY"):
            return False
        for tok in line.split()[1:]:
            k, _, val = tok.partition("=")
            if k == "miio_bt":
                with contextlib.suppress(ValueError):
                    self.miio_bt_pid = int(val)
            elif k == "reused":
                self.reused_tap = val == "1"
        return True
    async def _ensure_tap_oneshot(self) -> None:
        rc, out, err, legacy = await _run_ssh_oneshot(
            self.config,
            "sh -s",
            stdin_bytes=_build_ensure_tap_sh().encode("utf-8"),
            timeout=self.config.connect_timeout + 15.0,
            legacy_rsa=self._legacy_rsa,
        )
        if legacy:
            self._legacy_rsa = True
        for line in (out or "").splitlines():
            if self._parse_ready_line(line.strip()):
                return
        msg = (err or out or f"tap setup exited {rc}").strip().splitlines()[-1][:240]
        raise ConnectionError(msg)
    async def _upload_stream_oneshot(self) -> None:
        rc, out, err, legacy = await _run_ssh_oneshot(
            self.config,
            "sh -s",
            stdin_bytes=_build_upload_stream_sh().encode("utf-8"),
            timeout=self.config.connect_timeout + 10.0,
            legacy_rsa=self._legacy_rsa,
        )
        if legacy:
            self._legacy_rsa = True
        for line in (out or "").splitlines():
            if line.strip() == "STREAM_UPLOADED":
                return
        msg = (err or out or f"stream upload exited {rc}").strip().splitlines()[-1][:240]
        raise ConnectionError(msg)
    async def _ensure_direct_oneshot(self, token: str) -> None:
        for _step in range(3):
            rc, out, err, legacy = await _run_ssh_oneshot(
                self.config,
                "sh -s",
                stdin_bytes=_build_ensure_direct_sh(self.config.lan_port, token).encode("utf-8"),
                timeout=self.config.connect_timeout + 15.0,
                legacy_rsa=self._legacy_rsa,
            )
            if legacy:
                self._legacy_rsa = True
            lines = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
            if any(ln.startswith("DIRECT_READY") for ln in lines):
                return
            if "TAP_NOT_READY" in lines:
                await self._ensure_tap_oneshot()
                continue
            if "STREAM_NOT_READY" in lines:
                await self._upload_stream_oneshot()
                continue
            msg = (err or out or f"direct setup exited {rc}").strip().splitlines()[-1][:240]
            raise ConnectionError(msg)
        raise ConnectionError("router BLE direct setup retries exhausted")
    def _ingest_native_adv_tuple(self, adv_tuple: tuple[Any, ...], now: float | None = None) -> None:
        if now is None:
            now = time.monotonic()
        mac, rssi, atype, name, svc, mfr, mesh_msgs, mesh_bcns = adv_tuple
        self.last_heartbeat_ts = now
        adv = Advertisement(
            mac=mac,
            rssi=rssi,
            address_type=atype,
            name=name,
            service_data=svc,
            manufacturer_data=mfr,
            mesh_messages=mesh_msgs,
            mesh_beacons=mesh_bcns,
            source_node=self.proxy_id,
            rx_mono=now,
        )
        self.adv_count += 1
        self.last_adv_ts = now
        self.last_rssi = rssi
        self._on_adv(adv, self.proxy_id)

    async def _await_native_tap(
        self,
        hub: Any,
        tap_id: int,
        closed_fut: asyncio.Future[str],
        eof_label: str,
    ) -> None:
        self._io_hub = hub
        self._native_tap_id = tap_id
        stop_task = asyncio.create_task(self._stop_ev.wait())
        try:
            await asyncio.wait(
                {closed_fut, stop_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            if not stop_task.done():
                stop_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await stop_task
            hub.close_hci_tap(tap_id)
            self._native_tap_id = 0
            self._io_hub = None
        if closed_fut.done() and not self._stop_ev.is_set():
            reason = closed_fut.result() or eof_label
            if "timeout" in reason.lower():
                raise TimeoutError(reason)
            raise ConnectionError(self._err_tail.strip() or reason or eof_label)

    async def _stream_hci(
        self,
        reader: Any,
        *,
        pause_transport: Any = None,
        raw_fd: int = -1,
        eof_label: str = "ssh stream EOF",
        use_native: bool = True,
    ) -> None:
        from unihome.net.io_hub import get_io_hub

        hub = get_io_hub() if use_native else None
        attached_native = False
        if hub is not None and pause_transport is not None and raw_fd >= 0:
            pause_transport.pause_reading()
            dup_fd = -1
            handed_to_closing_hub = False
            try:
                dup_fd = os.dup(raw_fd)
                buf = getattr(reader, "_buffer", None)
                leftover = bytes(buf) if buf else b""
                if buf is not None:
                    buf.clear()
                closed_fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()

                def _on_native_hb() -> None:
                    self.last_heartbeat_ts = time.monotonic()

                def _on_native_closed(reason: str) -> None:
                    if not closed_fut.done():
                        closed_fut.set_result(reason)

                handed_to_closing_hub = bool(getattr(hub, "_closes_tap_fd", False))
                tap_id = hub.attach_hci_tap_fd(
                    dup_fd,
                    leftover,
                    int(_HEARTBEAT_TIMEOUT_S * 1000),
                    on_adv=self._ingest_native_adv_tuple,
                    on_hb=_on_native_hb,
                    on_closed=_on_native_closed,
                    tracked_provider=self._resolve_tracked_macs_or_none,
                )
            except BaseException:
                if dup_fd >= 0 and not handed_to_closing_hub:
                    with contextlib.suppress(OSError):
                        os.close(dup_fd)
                with contextlib.suppress(Exception):
                    pause_transport.resume_reading()
                raise
            attached_native = True
            await self._await_native_tap(hub, tap_id, closed_fut, eof_label)

        if not attached_native:
            decoder = _HCI_TAP_DECODER()
            hb_tail = b""
            while not self._stop_ev.is_set():
                try:
                    chunk = await asyncio.wait_for(reader.read(4096), timeout=_HEARTBEAT_TIMEOUT_S)
                except TimeoutError:
                    raise TimeoutError("router BLE tap heartbeat timeout") from None
                if not chunk:
                    raise ConnectionError(self._err_tail.strip() or eof_label)
                now = time.monotonic()
                adv_tuples = decoder.feed_adv_reports(chunk, True)
                hb_window = hb_tail + chunk if hb_tail else chunk
                hb_tail = hb_window[-3:]
                if adv_tuples or b"UH\x00\x00" in hb_window:
                    self.last_heartbeat_ts = now
                for adv_tuple in adv_tuples:
                    self._ingest_native_adv_tuple(adv_tuple, now)
    async def _run_once_lan_direct(self) -> None:
        cfg = self.config
        reached_connected = False

        async def _try_connect(token: str) -> tuple[Any, Any]:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(cfg.host, cfg.lan_port),
                timeout=cfg.connect_timeout,
            )
            try:
                transport = getattr(writer, "transport", None)
                sock = transport.get_extra_info("socket") if transport is not None else None
                if sock is not None:
                    with contextlib.suppress(OSError):
                        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                writer.write(f"AUTH {token}\n".encode("ascii"))
                drain = getattr(writer, "drain", None)
                if callable(drain):
                    await asyncio.wait_for(drain(), timeout=cfg.connect_timeout)
                banner_deadline = time.monotonic() + cfg.connect_timeout + 5.0
                while not self._stop_ev.is_set():
                    rem = banner_deadline - time.monotonic()
                    if rem <= 0:
                        raise TimeoutError("router BLE direct handshake timeout")
                    raw_line = await asyncio.wait_for(reader.readline(), timeout=rem)
                    if not raw_line:
                        raise ConnectionError("router BLE direct closed before TAP_READY")
                    text = raw_line.decode("utf-8", "replace").strip()
                    if self._parse_ready_line(text):
                        return reader, writer
                    if text.startswith("ERR") or text == "TAP_NOT_READY":
                        raise ConnectionError(text)
                raise asyncio.CancelledError()
            except BaseException:
                await safe_close_writer(writer, timeout=1.0)
                raise

        reader: Any = None
        writer: Any = None
        try:
            use_native_tcp = self._spawn_fn is None and sys.platform != "win32"
            hub: Any = None
            if use_native_tcp:
                with contextlib.suppress(Exception):
                    from unihome.net.io_hub import get_io_hub

                    hub = get_io_hub()
            if hub is not None and callable(getattr(hub, "open_hci_tap_tcp", None)):
                async def _run_native_direct(token: str) -> None:
                    nonlocal reached_connected
                    closed_fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()

                    def _on_native_hb() -> None:
                        nonlocal reached_connected
                        self.last_heartbeat_ts = time.monotonic()
                        if not reached_connected:
                            reached_connected = True
                            self.active_mode = "lan_direct"
                            self.connected = True
                            self._last_pushed_macs = ()
                            self.last_error = ""
                            self.push_tracked_macs()

                    def _on_native_closed(reason: str) -> None:
                        if not closed_fut.done():
                            closed_fut.set_result(reason)

                    tap_id = hub.open_hci_tap_tcp(
                        cfg.host,
                        cfg.lan_port,
                        auth_token=token,
                        heartbeat_timeout_ms=int(_HEARTBEAT_TIMEOUT_S * 1000),
                        on_adv=self._ingest_native_adv_tuple,
                        on_hb=_on_native_hb,
                        on_closed=_on_native_closed,
                        tracked_provider=self._resolve_tracked_macs_or_none,
                    )
                    await self._await_native_tap(hub, tap_id, closed_fut, "lan_direct stream EOF")

                native_ok = True
                try:
                    if self._direct_token:
                        try:
                            await _run_native_direct(self._direct_token)
                        except NotImplementedError:
                            raise
                        except Exception:
                            if reached_connected:
                                raise
                    if not reached_connected and not self._stop_ev.is_set():
                        if not self._direct_token:
                            self._direct_token = secrets.token_hex(24)
                        try:
                            await self._ensure_direct_oneshot(self._direct_token)
                            await _run_native_direct(self._direct_token)
                        except Exception:
                            self._direct_token = secrets.token_hex(24)
                            raise
                except NotImplementedError:
                    native_ok = False
                if native_ok:
                    return

            if self._direct_token:
                with contextlib.suppress(Exception):
                    reader, writer = await _try_connect(self._direct_token)
            if writer is None:
                if not self._direct_token:
                    self._direct_token = secrets.token_hex(24)
                try:
                    await self._ensure_direct_oneshot(self._direct_token)
                    reader, writer = await _try_connect(self._direct_token)
                except Exception:
                    self._direct_token = secrets.token_hex(24)
                    raise
            assert reader is not None and writer is not None
            self._direct_writer = writer
            self.active_mode = "lan_direct"
            self.connected = True
            reached_connected = True
            self._last_pushed_macs = ()
            self.last_error = ""
            self.last_heartbeat_ts = time.monotonic()
            self.push_tracked_macs()

            transport = getattr(writer, "transport", None)
            sock = transport.get_extra_info("socket") if transport is not None else None
            raw_fd = -1
            if sock is not None:
                with contextlib.suppress(Exception):
                    raw_fd = int(sock.fileno())
            await self._stream_hci(
                reader,
                pause_transport=transport,
                raw_fd=raw_fd,
                eof_label="lan_direct stream EOF",
                use_native=self._spawn_fn is None and sys.platform != "win32",
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not reached_connected and not self._stop_ev.is_set():
                raise _LanDirectFallbackError(str(exc)) from exc
            raise
        finally:
            self.connected = False
            self.active_mode = ""
            self._last_pushed_macs = ()
            w, self._direct_writer = self._direct_writer, None
            if w is not None:
                await safe_close_writer(w, timeout=1.5)

    async def _run_once(self) -> None:
        cfg = self.config
        if cfg.mode == "lan_direct":
            try:
                await self._run_once_lan_direct()
                return
            except _LanDirectFallbackError as exc:
                _LOG.debug(
                    "Router BLE proxy %s lan_direct unavailable (%s); falling back to ssh_tunnel",
                    self.proxy_id,
                    exc,
                )
        ssh_cfg = cfg.to_ssh_config()
        askpass_holder: list[str] = []
        askpass_cancel = threading.Event()
        env: dict[str, str] | None = None
        stream_cmd = _build_stream_sh()
        err_task: asyncio.Task[None] | None = None
        ensured_tap = False
        uploaded_stream = False
        try:
            for _phase in range(4):
                if self._stop_ev.is_set():
                    return
                if (cfg.password or cfg.known_hosts) and not askpass_holder:
                    env = await asyncio.to_thread(
                        _prepare_ssh_env,
                        cfg.password,
                        cfg.known_hosts,
                        askpass_holder,
                        cancel_event=askpass_cancel,
                    )
                    if askpass_holder:
                        self._askpass = askpass_holder[0]
                    if self._stop_ev.is_set():
                        return
                argv = _base_ssh_argv(ssh_cfg, legacy_rsa=self._legacy_rsa) + [
                    f"{cfg.user}@{cfg.host}",
                    stream_cmd,
                ]
                self._err_tail = ""
                if self._spawn_fn is not None:
                    self._proc = await self._spawn_fn(argv, env)
                else:
                    self._proc = await asyncio.create_subprocess_exec(
                        *argv,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env=env,
                    )
                stderr = getattr(self._proc, "stderr", None)
                if stderr is not None and callable(getattr(stderr, "read", None)):
                    err_task = asyncio.create_task(self._drain_stderr(stderr))
                stdout = self._proc.stdout
                assert stdout is not None

                # Wait for the single-line handshake banner ("TAP_READY ..." or "TAP_NOT_READY").
                ready = False
                need_retry_rsa = False
                need_ensure_tap = False
                need_upload_stream = False
                banner_deadline = time.monotonic() + cfg.connect_timeout + 10.0
                while not self._stop_ev.is_set():
                    rem = banner_deadline - time.monotonic()
                    if rem <= 0:
                        raise TimeoutError("router BLE tap startup timeout")
                    raw_line = await asyncio.wait_for(stdout.readline(), timeout=rem)
                    if not raw_line:
                        if err_task is not None:
                            with contextlib.suppress(Exception):
                                await asyncio.wait_for(err_task, timeout=0.5)
                        if not self._legacy_rsa and needs_legacy_rsa(self._err_tail):
                            self._legacy_rsa = True
                            need_retry_rsa = True
                            break
                        raise ConnectionError(self._err_tail.strip() or "ssh stream closed before TAP_READY")
                    text = raw_line.decode("utf-8", "replace").strip()
                    if text == "TAP_NOT_READY":
                        if not ensured_tap:
                            need_ensure_tap = True
                            break
                        raise RuntimeError(text)
                    if text == "STREAM_NOT_READY":
                        if not uploaded_stream:
                            need_upload_stream = True
                            break
                        raise RuntimeError(text)
                    if self._parse_ready_line(text):
                        ready = True
                        break
                    if text in ("NO_TTY", "TAP_START_TIMEOUT") or text.startswith("ERR"):
                        raise RuntimeError(text)
                if need_retry_rsa or need_ensure_tap or need_upload_stream:
                    await self._kill_proc()
                    if err_task is not None:
                        if not err_task.done():
                            err_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await err_task
                        err_task = None
                    if need_ensure_tap:
                        await self._ensure_tap_oneshot()
                        ensured_tap = True
                    if need_upload_stream:
                        await self._upload_stream_oneshot()
                        uploaded_stream = True
                    continue
                if not ready:
                    return
                break
            else:
                raise ConnectionError(self._err_tail.strip() or "router BLE tap handshake retries exhausted")

            # Auth has succeeded once TAP_READY arrived; remove askpass immediately.
            ap, self._askpass = self._askpass, None
            if ap:
                await asyncio.to_thread(_remove_askpass, ap)
            if askpass_holder:
                askpass_holder.clear()

            self.active_mode = "ssh_tunnel"
            self.connected = True
            self._last_pushed_macs = ()
            self.last_error = ""
            self.last_heartbeat_ts = time.monotonic()
            self.push_tracked_macs()

            sub_t = getattr(self._proc, "_transport", None)
            pipe_t = sub_t.get_pipe_transport(1) if sub_t is not None else None
            pipe = pipe_t.get_extra_info("pipe") if pipe_t is not None else None
            fd = -1
            if pipe is not None:
                with contextlib.suppress(Exception):
                    fd = int(pipe.fileno())
            await self._stream_hci(
                stdout,
                pause_transport=pipe_t,
                raw_fd=fd,
                eof_label="ssh stream EOF",
                use_native=self._spawn_fn is None and sys.platform != "win32",
            )
        finally:
            askpass_cancel.set()
            self.connected = False
            self.active_mode = ""
            self._last_pushed_macs = ()
            ap = self._askpass or (askpass_holder[0] if askpass_holder else None)
            self._askpass = None
            if ap:
                await finish_cleanup(asyncio.to_thread(_remove_askpass, ap))
            proc, self._proc = self._proc, None
            await finish_cleanup(self._reap_proc_and_err(proc, err_task), grace=2.5)
    async def _run_loop(self) -> None:
        attempt = 0
        while not self._stop_ev.is_set():
            t0 = time.monotonic()
            try:
                await self._run_once()
                attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                msg = str(exc).strip() or type(exc).__name__
                if not self._legacy_rsa and needs_legacy_rsa(self._err_tail or msg):
                    self._legacy_rsa = True
                    _LOG.debug("Router BLE proxy %s requires legacy ssh-rsa; retrying", self.proxy_id)
                    continue
                self.last_error = msg[:240]
                if (time.monotonic() - t0) > 60.0:
                    attempt = 0
                delay = _BACKOFF_STEPS[min(attempt, len(_BACKOFF_STEPS) - 1)]
                attempt += 1
                _LOG.debug("Router BLE proxy %s disconnected (%s); retry in %.0fs", self.proxy_id, self.last_error, delay)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop_ev.wait(), timeout=delay)
    def snapshot(self) -> dict[str, Any]:
        return {
            **self.config.redacted_dict(),
            "connected": self.connected,
            "active_mode": self.active_mode,
            "adv_count": self.adv_count,
            "last_adv_ts": self.last_adv_ts,
            "last_heartbeat_ts": self.last_heartbeat_ts,
            "last_rssi": self.last_rssi,
            "miio_bt_pid": self.miio_bt_pid,
            "reused_tap": self.reused_tap,
            "last_error": self.last_error,
        }


class RouterBleProxyManager:
    """Manages a dynamic set of coexisting SSH router BLE proxies."""

    def __init__(
        self,
        on_adv: Callable[[Advertisement, str], Any],
        *,
        known_hosts: str = "",
        spawn_fn: Callable[..., Awaitable[Any]] | None = None,
        restore_fn: Callable[[RouterBleProxyConfig], Awaitable[dict[str, Any]]] | None = None,
        tracked_macs: Callable[[], Iterable[str]] | Iterable[str] | None = None,
    ) -> None:
        self._on_adv = on_adv
        self._known_hosts = known_hosts
        self._spawn_fn = spawn_fn
        self._restore_fn = restore_fn
        self._tracked_macs = tracked_macs
        self._configs: dict[str, RouterBleProxyConfig] = {}
        self._clients: dict[str, RouterBleProxyClient] = {}
        self._stop_tasks: set[asyncio.Task[Any]] = set()
        self._pending_stop_by_pid: dict[str, asyncio.Task[Any]] = {}
        self._stopping_clients: set[RouterBleProxyClient] = set()
        self._running = False

    def set_tracked_macs(self, tracked_macs: Callable[[], Iterable[str]] | Iterable[str] | None) -> None:
        self._tracked_macs = tracked_macs
        for cli in self._clients.values():
            cli.set_tracked_macs(tracked_macs)

    def push_tracked_macs(self, *, force: bool = False) -> int:
        pushed = 0
        for cli in tuple(self._clients.values()):
            if cli.push_tracked_macs(force=force):
                pushed += 1
        return pushed

    def set_proxies(self, rows: Sequence[RouterBleProxyConfig | Mapping[str, Any]]) -> None:
        parsed: dict[str, RouterBleProxyConfig] = {}
        for item in rows or ():
            cfg = (
                item
                if isinstance(item, RouterBleProxyConfig)
                else RouterBleProxyConfig.from_dict(item, known_hosts=self._known_hosts)
            )
            if not cfg.host:
                continue
            if not cfg.known_hosts and self._known_hosts:
                cfg.known_hosts = self._known_hosts
            try:
                v = cfg.validated()
            except ValueError as err:
                _LOG.warning("Ignoring invalid router BLE proxy config (%s): %s", cfg.host, err)
                continue
            parsed[v.effective_id] = v
        self._configs = parsed
        if self._running:
            self._reconcile_sync_hint()

    def _track_pid_task(self, pid: str, task: asyncio.Task[Any]) -> None:
        self._stop_tasks.add(task)
        self._pending_stop_by_pid[pid] = task

        def _done(done_task: asyncio.Task[Any]) -> None:
            self._stop_tasks.discard(done_task)
            if self._pending_stop_by_pid.get(pid) is done_task:
                self._pending_stop_by_pid.pop(pid, None)
            if not done_task.cancelled():
                exc = done_task.exception()
                if exc is not None:
                    _LOG.debug("router ble proxy background task for %s failed: %s", pid, exc)

        task.add_done_callback(_done)

    def _reconcile_sync_hint(self) -> None:
        # Remove/stop any proxy removed or disabled while running, then start newly enabled ones.
        to_stop: list[tuple[str, RouterBleProxyClient, bool]] = []
        to_restart: list[tuple[str, RouterBleProxyConfig, RouterBleProxyClient, bool]] = []
        for pid in list(self._clients):
            cfg = self._configs.get(pid)
            if cfg is None or not cfg.enabled or self._clients[pid].config.listen_key() != cfg.listen_key():
                old = self._clients.pop(pid)
                do_restore = cfg is None or not cfg.enabled
                if cfg is not None and cfg.enabled:
                    to_restart.append((pid, cfg, old, do_restore))
                else:
                    to_stop.append((pid, old, do_restore))
            else:
                self._clients[pid].config = cfg

        async def _stop_detached(old: RouterBleProxyClient, do_restore: bool) -> None:
            completed = False
            try:
                await old.stop(restore_router=do_restore)
                completed = True
            except Exception:
                completed = True
                raise
            finally:
                if completed:
                    self._stopping_clients.discard(old)

        async def _stop_after_prev(
            prev: asyncio.Task[Any] | None,
            old: RouterBleProxyClient,
            do_restore: bool,
        ) -> None:
            if prev is not None and not prev.done():
                with contextlib.suppress(Exception):
                    await prev
            await _stop_detached(old, do_restore)

        async def _swap_and_start(
            pid: str,
            cfg: RouterBleProxyConfig,
            prev: asyncio.Task[Any] | None,
            old: RouterBleProxyClient | None,
            do_restore: bool,
        ) -> None:
            if prev is not None and not prev.done():
                with contextlib.suppress(Exception):
                    await prev
            if old is not None:
                await _stop_detached(old, do_restore)
            if self._running and pid not in self._clients and self._configs.get(pid) == cfg:
                cli = RouterBleProxyClient(
                    cfg,
                    self._on_adv,
                    spawn_fn=self._spawn_fn,
                    restore_fn=self._restore_fn,
                    tracked_macs=self._tracked_macs,
                )
                self._clients[pid] = cli
                cli.start()

        for pid, old, do_restore in to_stop:
            self._stopping_clients.add(old)
            prev = self._pending_stop_by_pid.get(pid)
            t = asyncio.create_task(_stop_after_prev(prev, old, do_restore))
            self._track_pid_task(pid, t)

        for pid, cfg, old, do_restore in to_restart:
            self._stopping_clients.add(old)
            prev = self._pending_stop_by_pid.get(pid)
            t = asyncio.create_task(_swap_and_start(pid, cfg, prev, old, do_restore))
            self._track_pid_task(pid, t)

        for pid, cfg in self._configs.items():
            if cfg.enabled and pid not in self._clients and not any(p == pid for p, *_ in to_restart):
                prev = self._pending_stop_by_pid.get(pid)
                if prev is not None and not prev.done():
                    t = asyncio.create_task(_swap_and_start(pid, cfg, prev, None, False))
                    self._track_pid_task(pid, t)
                else:
                    cli = RouterBleProxyClient(
                        cfg,
                        self._on_adv,
                        spawn_fn=self._spawn_fn,
                        restore_fn=self._restore_fn,
                        tracked_macs=self._tracked_macs,
                    )
                    self._clients[pid] = cli
                    cli.start()

    async def async_apply(
        self,
        rows: Sequence[RouterBleProxyConfig | Mapping[str, Any]],
        *,
        restore_removed: bool = True,
    ) -> None:
        parsed: dict[str, RouterBleProxyConfig] = {}
        for item in rows or ():
            cfg = (
                item
                if isinstance(item, RouterBleProxyConfig)
                else RouterBleProxyConfig.from_dict(item, known_hosts=self._known_hosts)
            )
            if not cfg.host:
                continue
            if not cfg.known_hosts and self._known_hosts:
                cfg.known_hosts = self._known_hosts
            v = cfg.validated()
            parsed[v.effective_id] = v
        self._configs = parsed

        to_stop: list[tuple[RouterBleProxyClient, bool]] = []
        for pid in list(self._clients):
            cfg = self._configs.get(pid)
            if cfg is None or not cfg.enabled or self._clients[pid].config.listen_key() != cfg.listen_key():
                old = self._clients.pop(pid)
                do_restore = restore_removed and (cfg is None or not cfg.enabled)
                to_stop.append((old, do_restore))
            else:
                self._clients[pid].config = cfg
        pending = [t for t in tuple(self._stop_tasks) if not t.done()]
        if pending:
            for res in await asyncio.gather(*pending, return_exceptions=True):
                if isinstance(res, asyncio.CancelledError):
                    me = asyncio.current_task()
                    if me is not None and me.cancelling():
                        raise res
                elif isinstance(res, Exception):
                    _LOG.debug("router ble proxy background stop failed: %s", res)
        for old, do_restore in to_stop:
            await old.stop(restore_router=do_restore)

        if self._running:
            for pid, cfg in self._configs.items():
                if cfg.enabled and pid not in self._clients:
                    cli = RouterBleProxyClient(
                        cfg,
                        self._on_adv,
                        spawn_fn=self._spawn_fn,
                        restore_fn=self._restore_fn,
                        tracked_macs=self._tracked_macs,
                    )
                    self._clients[pid] = cli
                    cli.start()

    async def start(self) -> None:
        self._running = True
        for pid, cfg in self._configs.items():
            if cfg.enabled and pid not in self._clients:
                cli = RouterBleProxyClient(
                    cfg,
                    self._on_adv,
                    spawn_fn=self._spawn_fn,
                    restore_fn=self._restore_fn,
                    tracked_macs=self._tracked_macs,
                )
                self._clients[pid] = cli
                cli.start()

    async def stop(self, *, restore_router: bool = False) -> None:
        self._running = False
        pending = [t for t in tuple(self._stop_tasks) if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._stop_tasks.clear()
        self._pending_stop_by_pid.clear()
        clients = list(dict.fromkeys((*self._clients.values(), *self._stopping_clients)))
        self._clients.clear()
        self._stopping_clients.clear()
        if clients:
            for res in await asyncio.gather(
                *(c.stop(restore_router=restore_router) for c in clients),
                return_exceptions=True,
            ):
                if isinstance(res, asyncio.CancelledError):
                    me = asyncio.current_task()
                    if me is not None and me.cancelling():
                        raise res
                elif isinstance(res, Exception):
                    _LOG.debug("router ble proxy stop failed: %s", res)

    def proxy_ids(self) -> set[str]:
        """Return configured and active router BLE proxy identifiers."""
        return set(self._configs) | set(self._clients)

    def label_for(self, proxy_id: str) -> str:
        """Return human-readable label for a configured router BLE proxy."""
        cfg = self._configs.get(proxy_id)
        return (cfg.name or proxy_id) if cfg is not None else ""

    def room_for(self, proxy_id: str) -> str:
        cfg = self._configs.get(proxy_id)
        return cfg.room if cfg is not None else ""

    def host_for(self, proxy_id: str) -> str:
        cfg = self._configs.get(proxy_id)
        return cfg.host if cfg is not None else ""

    def snapshot(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for pid, cfg in self._configs.items():
            cli = self._clients.get(pid)
            if cli is not None:
                rows.append(cli.snapshot())
            else:
                rows.append({
                    **cfg.redacted_dict(),
                    "connected": False,
                    "adv_count": 0,
                    "last_adv_ts": 0.0,
                    "last_heartbeat_ts": 0.0,
                    "last_rssi": None,
                    "miio_bt_pid": 0,
                    "reused_tap": False,
                    "last_error": "",
                })
        return rows
