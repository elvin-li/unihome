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
import logging
import shlex
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from unihome.ble.ad import Advertisement, has_relevant_ble_ad, parse_ad_structures
from unihome.net.engine import finish_cleanup, kill_process, validate_host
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

TAP_VERSION = "1"
TAP_MAGIC = b"UH"
_MAX_TAP_PAYLOAD = 1024
_DEFAULT_CFLAG = -2147476296  # 0x80001cb8: B1000000 | CS8 | CREAD | HUPCL | CLOCAL | CRTSCTS
_HEARTBEAT_TIMEOUT_S = 75.0
_BACKOFF_STEPS = (2.0, 5.0, 15.0, 30.0, 60.0)

_HCI_LE_META_EVENT = 0x3E
_HCI_SUBEVT_LE_ADV_REPORT = 0x02
_HCI_SUBEVT_LE_EXT_ADV_REPORT = 0x0D

_LEGACY_REPORT_FIXED = 10   # event_type(1)+addr_type(1)+addr(6)+data_len(1)+rssi(1)
_EXT_REPORT_FIXED = 24      # ...+rssi(1) at +13, data_len(1) at +23


def parse_hci_le_adv_reports(
    payload: bytes | bytearray | memoryview,
    *,
    source_node: str = "",
    rx_mono: float = 0.0,
    filter_relevant: bool = True,
) -> list[Advertisement]:
    """Decode one HCI LE Meta Event payload (starting at ``subevent``) into Advertisements."""
    mv = payload if isinstance(payload, memoryview) else memoryview(payload)
    n = len(mv)
    if n < 2:
        return []
    subevent = mv[0]
    num_reports = mv[1]
    if num_reports == 0:
        return []
    out: list[Advertisement] = []

    if subevent == _HCI_SUBEVT_LE_ADV_REPORT:
        off = 2
        for _ in range(num_reports):
            if off + _LEGACY_REPORT_FIXED > n:
                break
            addr_type = mv[off + 1]
            data_len = mv[off + 8]
            end = off + _LEGACY_REPORT_FIXED + data_len
            if end > n:
                break
            rssi_byte = mv[off + 9 + data_len]
            rssi = rssi_byte - 256 if rssi_byte >= 128 else rssi_byte
            if data_len > 0 and rssi != 127:
                raw_data = bytes(mv[off + 9 : off + 9 + data_len])
                if not filter_relevant or has_relevant_ble_ad(raw_data):
                    mac = bytes(mv[off + 2 : off + 8])[::-1].hex(":").upper()
                    out.append(
                        parse_ad_structures(
                            mac,
                            rssi,
                            raw_data,
                            address_type=addr_type & 1,
                            source_node=source_node,
                            rx_mono=rx_mono,
                        )
                    )
            off = end
        return out

    if subevent == _HCI_SUBEVT_LE_EXT_ADV_REPORT:
        off = 2
        for _ in range(num_reports):
            if off + _EXT_REPORT_FIXED > n:
                break
            addr_type = mv[off + 2]
            rssi_byte = mv[off + 13]
            rssi = rssi_byte - 256 if rssi_byte >= 128 else rssi_byte
            data_len = mv[off + 23]
            end = off + _EXT_REPORT_FIXED + data_len
            if end > n:
                break
            if data_len > 0 and rssi != 127:
                raw_data = bytes(mv[off + 24 : off + 24 + data_len])
                if not filter_relevant or has_relevant_ble_ad(raw_data):
                    mac = bytes(mv[off + 3 : off + 9])[::-1].hex(":").upper()
                    out.append(
                        parse_ad_structures(
                            mac,
                            rssi,
                            raw_data,
                            address_type=addr_type & 1,
                            source_node=source_node,
                            rx_mono=rx_mono,
                        )
                    )
            off = end
        return out

    return out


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
if [ -n "$PID" ]; then
  TTY=$(ls -l /proc/$PID/fd 2>/dev/null | awk '/\/dev\/tty/{print $NF; exit}')
fi
if [ -L /dev/ttyMSM1 ] && [ -e /dev/ttyMSM1.real ]; then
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
local to_pty = ""
local to_uart = ""
local clients = {} -- array of {fd=int, out=str, last_tx=number}

local h4_buf = ""
local function pack_uh(payload)
  local n = #payload
  local lo = n % 256
  local hi = math.floor(n / 256)
  return "UH" .. string.char(lo, hi) .. payload
end

local function enqueue_clients(frame)
  local i = 1
  while i <= #clients do
    local c = clients[i]
    if #c.out + #frame <= 32768 then
      c.out = c.out .. frame
      i = i + 1
    else
      -- Drop frame for slow reader; never let a tap consumer stall miio_bt.
      i = i + 1
    end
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
      if ptype == 4 and h4_buf:byte(2) == 0x3E and pkt_len >= 5 then
        local sub = h4_buf:byte(4)
        if sub == 0x02 or sub == 0x0D then
          enqueue_clients(pack_uh(h4_buf:sub(4, pkt_len)))
        end
      end
      h4_buf = h4_buf:sub(pkt_len + 1)
    end
  end
  if #h4_buf > 8192 then
    h4_buf = h4_buf:sub(-2048)
  end
end

local function drain_write(fd, buf)
  while #buf > 0 do
    local w, _err, eno = p.write(fd, buf)
    if w and w > 0 then
      buf = buf:sub(w + 1)
    elseif eno == p.EAGAIN or eno == p.EINTR then
      break
    else
      return nil, buf
    end
  end
  return true, buf
end

local function close_client(idx)
  local c = table.remove(clients, idx)
  if c then pcall(p.close, c.fd) end
end

local hb_frame = "UH\0\0"
local last_hb = os.time()

while running do
  local now = os.time()
  if now - last_hb >= 25 then
    last_hb = now
    for i = 1, #clients do
      if #clients[i].out == 0 then
        clients[i].out = hb_frame
      end
    end
  end

  local tm = p.tcgetattr(m)
  if tm and tm.cflag and tm.cflag ~= last_cflag then
    last_cflag = tm.cflag
    set_raw(uart, last_cflag)
  end

  local fds = {
    [uart] = {events = {IN = true, OUT = (#to_uart > 0)}},
    [m]    = {events = {IN = true, OUT = (#to_pty > 0)}},
    [srv]  = {events = {IN = true}},
  }
  for i = 1, #clients do
    local c = clients[i]
    fds[c.fd] = {events = {IN = true, OUT = (#c.out > 0)}}
  end

  local n = p.poll(fds, 50)
  if n and n > 0 then
    local ur = fds[uart].revents
    if ur and ur.IN then
      while true do
        local chunk, _e, eno = p.read(uart, 4096)
        if not chunk or #chunk == 0 then break end
        if #to_pty < 65536 then
          to_pty = to_pty .. chunk
        end
        feed_h4(chunk)
      end
      if #to_pty > 0 then
        local ok, rem = drain_write(m, to_pty)
        to_pty = rem or ""
        if not ok then running = false end
      end
    end
    if ur and ur.OUT and #to_uart > 0 then
      local ok, rem = drain_write(uart, to_uart)
      to_uart = rem or ""
      if not ok then running = false end
    end

    local mr = fds[m].revents
    if mr and mr.IN then
      while true do
        local chunk = p.read(m, 4096)
        if not chunk or #chunk == 0 then break end
        if #to_uart < 65536 then
          to_uart = to_uart .. chunk
        end
      end
      if #to_uart > 0 then
        local ok, rem = drain_write(uart, to_uart)
        to_uart = rem or ""
        if not ok then running = false end
      end
    end
    if mr and mr.OUT and #to_pty > 0 then
      local ok, rem = drain_write(m, to_pty)
      to_pty = rem or ""
      if not ok then running = false end
    end

    local sr = fds[srv].revents
    if sr and sr.IN then
      while true do
        local cfd = p.accept(srv)
        if not cfd then break end
        p.fcntl(cfd, p.F_SETFL, p.O_NONBLOCK)
        if #clients >= 2 then close_client(1) end
        clients[#clients + 1] = {fd = cfd, out = hb_frame}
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
      if not dead and #c.out > 0 then
        local ok, rem = drain_write(c.fd, c.out)
        c.out = rem or ""
        if not ok then dead = true end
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
local sp = arg[1]
local cli = assert(p.socket(p.AF_UNIX, p.SOCK_STREAM, 0))
assert(p.connect(cli, {family = p.AF_UNIX, path = sp}))
p.write(1, "TAP_READY_STREAM\n")
p.fcntl(cli, p.F_SETFL, p.O_NONBLOCK)
p.fcntl(0, p.F_SETFL, p.O_NONBLOCK)
p.fcntl(1, p.F_SETFL, p.O_NONBLOCK)
local out = ""
while true do
  local fds = {
    [cli] = {events = {IN = true}},
    [0]   = {events = {IN = true}},
    [1]   = {events = {OUT = (#out > 0)}},
  }
  local n = p.poll(fds, 1000)
  if n and n > 0 then
    local r0 = fds[0].revents
    if r0 and (r0.HUP or r0.ERR) then break end
    if r0 and r0.IN then
      local d, _e, eno = p.read(0, 64)
      if d == "" or (d == nil and eno ~= p.EAGAIN and eno ~= p.EINTR) then break end
    end
    local rc = fds[cli].revents
    if rc and rc.IN then
      while true do
        local chunk, _e, eno = p.read(cli, 4096)
        if not chunk or #chunk == 0 then
          if chunk == "" or (chunk == nil and eno ~= p.EAGAIN and eno ~= p.EINTR) then
            pcall(p.close, cli)
            os.exit(0)
          end
          break
        end
        out = out .. chunk
      end
    end
    if rc and (rc.HUP or rc.ERR) and #out == 0 then break end
    if #out > 0 then
      while #out > 0 do
        local w, _e, eno = p.write(1, out)
        if w and w > 0 then
          out = out:sub(w + 1)
        elseif eno == p.EAGAIN or eno == p.EINTR then
          break
        else
          os.exit(0)
        end
      end
    end
  end
end
pcall(p.close, cli)
'''.strip()


def _build_ensure_tap_sh() -> str:
    return (
        f"TAP_VER={shlex.quote(TAP_VERSION)}\n"
        r'''
SOCK=/tmp/unihome_bt_tap.sock
PIDF=/tmp/unihome_bt_tap.pid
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
if [ -n "$MP" ]; then
  TTY=$(ls -l /proc/$MP/fd 2>/dev/null | awk '/\/dev\/tty/{print $NF; exit}')
fi
if [ -L /dev/ttyMSM1 ] && [ -e /dev/ttyMSM1.real ]; then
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
  printf "TTY='%s'\nSOCK='%s'\nPIDF='%s'\nVERF='%s'\nLUAF='%s'\nINIT_CFLAG='%s'\nTAP_VER='%s'\n" \
    "$TTY" "$SOCK" "$PIDF" "$VERF" "$LUAF" "$INIT_CFLAG" "$TAP_VER"
  cat <<'__UH_TAP_RUN__'
trap '' PIPE
restore_tty() {
  if [ -e "${TTY}.real" ]; then
    [ -L "$TTY" ] && rm -f "$TTY"
    [ ! -e "$TTY" ] && mv "${TTY}.real" "$TTY"
  fi
  rm -f "$SOCK" "$PIDF"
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
rm -f "$SOCK"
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


def _build_stream_sh() -> str:
    return (
        "[ -S /tmp/unihome_bt_tap.sock ] || { echo TAP_NOT_READY; exit 2; }\n"
        "umask 077\ncat > /tmp/unihome_bt_stream.lua <<'__UH_STREAM_LUA__'\n"
        + _ROUTER_STREAM_LUA
        + "\n__UH_STREAM_LUA__\ntrap '' PIPE\nexec lua /tmp/unihome_bt_stream.lua /tmp/unihome_bt_tap.sock\n"
    )


_ROUTER_RESTORE_SH = r'''
/etc/init.d/miio_bt stop >/dev/null 2>&1 || true
i=0
while [ $i -lt 30 ] && pidof miio_bt >/dev/null 2>&1; do
  usleep 100000 2>/dev/null || sleep 1
  i=$((i+1))
done
killall -9 miio_bt >/dev/null 2>&1 || true
if [ -f /tmp/unihome_bt_tap.pid ]; then
  TP=$(cat /tmp/unihome_bt_tap.pid 2>/dev/null)
  if [ -n "$TP" ]; then
    kill "$TP" 2>/dev/null || true
    w=0
    while [ $w -lt 20 ] && kill -0 "$TP" 2>/dev/null; do
      usleep 100000 2>/dev/null || sleep 1
      w=$((w+1))
    done
  fi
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
rm -f /tmp/unihome_bt_tap.sock /tmp/unihome_bt_tap.pid /tmp/unihome_bt_tap.ver /tmp/unihome_bt_tap.tty /tmp/unihome_bt_tap.lua /tmp/unihome_bt_tap_run.sh /tmp/unihome_bt_stream.lua /tmp/unihome_bt_tap.log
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

    def listen_key(self) -> tuple[Any, ...]:
        """Return fields that affect the active SSH BLE-listening stream."""
        return (
            self.host,
            self.port,
            self.user,
            self.password,
            self.key_path,
            self.known_hosts,
            self.enabled,
            self.connect_timeout,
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
        try:
            port = int(port_raw) if port_raw not in (None, "") else 22
        except (TypeError, ValueError):
            port = 22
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
            connect_timeout=float(raw.get("connect_timeout") or 10.0),
            known_hosts=str(raw.get("known_hosts") or known_hosts or "").strip(),
        )

    def validated(self) -> RouterBleProxyConfig:
        host = validate_host(self.host)
        user = validate_user(self.user)
        port = validate_port(self.port)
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
            connect_timeout=max(2.0, min(float(self.connect_timeout), 30.0)),
            known_hosts=kh,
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
        await kill_process(proc)
        raise
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


async def _run_ssh_oneshot(
    cfg: RouterBleProxyConfig,
    remote_cmd: str,
    *,
    runner: CmdRunner | None = None,
    timeout: float | None = None,
    stdin_bytes: bytes | None = None,
) -> tuple[int, str, str, bool]:
    v = cfg.validated()
    ssh_cfg = v.to_ssh_config()
    eff_timeout = timeout if timeout is not None else v.connect_timeout + 6.0
    askpass_holder: list[str] = []
    env: dict[str, str] | None = None
    exec_fn = runner

    async def _call(argv: list[str]) -> tuple[int, str, str]:
        if exec_fn is not None:
            return await exec_fn(argv, env, eff_timeout)
        return await _exec_ssh_cmd(argv, env, eff_timeout, stdin_bytes=stdin_bytes)

    try:
        if v.password or v.known_hosts:
            env = await asyncio.to_thread(_prepare_ssh_env, v.password, v.known_hosts, askpass_holder)
        argv = _base_ssh_argv(ssh_cfg, legacy_rsa=False) + [f"{v.user}@{v.host}", remote_cmd]
        rc, out, err = await _call(argv)
        legacy = False
        if rc != 0 and needs_legacy_rsa(err):
            legacy = True
            argv2 = _base_ssh_argv(ssh_cfg, legacy_rsa=True) + [f"{v.user}@{v.host}", remote_cmd]
            rc, out, err = await _call(argv2)
        return rc, out, err, legacy
    finally:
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
    ) -> None:
        self.config = config.validated()
        self._on_adv = on_adv
        self._spawn_fn = spawn_fn
        self._restore_fn = restore_fn or restore_router_ble_ssh
        self._task: asyncio.Task[None] | None = None
        self._proc: Any = None
        self._askpass: str | None = None
        self._stop_ev = asyncio.Event()
        self._legacy_rsa = False
        self._err_tail = ""
        self.connected = False
        self.adv_count = 0
        self.last_adv_ts = 0.0
        self.last_heartbeat_ts = 0.0
        self.last_rssi: int | None = None
        self.miio_bt_pid = 0
        self.reused_tap = False
        self.last_error = ""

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
        await self._kill_proc()
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self.connected = False
        ap, self._askpass = self._askpass, None
        if ap:
            await asyncio.to_thread(_remove_askpass, ap)
        if restore_router:
            with contextlib.suppress(Exception):
                await self._restore_fn(self.config)

    async def _kill_proc(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            await finish_cleanup(kill_process(proc))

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
        )
        if legacy:
            self._legacy_rsa = True
        for line in (out or "").splitlines():
            if self._parse_ready_line(line.strip()):
                return
        msg = (err or out or f"tap setup exited {rc}").strip().splitlines()[-1][:240]
        raise ConnectionError(msg)

    async def _run_once(self) -> None:
        cfg = self.config
        if self._spawn_fn is None:
            await self._ensure_tap_oneshot()
        ssh_cfg = cfg.to_ssh_config()
        askpass_holder: list[str] = []
        env: dict[str, str] | None = None
        stream_cmd = _build_stream_sh()
        err_task: asyncio.Task[None] | None = None
        try:
            if cfg.password or cfg.known_hosts:
                env = await asyncio.to_thread(_prepare_ssh_env, cfg.password, cfg.known_hosts, askpass_holder)
                if askpass_holder:
                    self._askpass = askpass_holder[0]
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

            # Wait for the handshake banner ("TAP_READY ...").
            ready = False
            banner_deadline = time.monotonic() + cfg.connect_timeout + 10.0
            while not self._stop_ev.is_set():
                rem = banner_deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError("router BLE tap startup timeout")
                raw_line = await asyncio.wait_for(stdout.readline(), timeout=rem)
                if not raw_line:
                    raise ConnectionError(self._err_tail.strip() or "ssh stream closed before TAP_READY")
                text = raw_line.decode("utf-8", "replace").strip()
                if self._parse_ready_line(text):
                    ready = True
                    break
                if text in ("NO_TTY", "TAP_START_TIMEOUT") or text.startswith("ERR"):
                    raise RuntimeError(text)
            if not ready:
                return

            # Auth has succeeded once TAP_READY arrived; remove askpass immediately.
            ap, self._askpass = self._askpass, None
            if ap:
                await asyncio.to_thread(_remove_askpass, ap)
            if askpass_holder:
                askpass_holder.clear()

            self.connected = True
            self.last_error = ""
            self.last_heartbeat_ts = time.monotonic()
            reader = TapFrameReader()
            while not self._stop_ev.is_set():
                try:
                    chunk = await asyncio.wait_for(stdout.read(4096), timeout=_HEARTBEAT_TIMEOUT_S)
                except TimeoutError:
                    raise TimeoutError("router BLE tap heartbeat timeout") from None
                if not chunk:
                    raise ConnectionError(self._err_tail.strip() or "ssh stream EOF")
                now = time.monotonic()
                prev_hb = reader.heartbeats
                frames = reader.feed(chunk)
                if frames or reader.heartbeats != prev_hb:
                    self.last_heartbeat_ts = now
                for payload in frames:
                    advs = parse_hci_le_adv_reports(payload, source_node=self.proxy_id, rx_mono=now)
                    for adv in advs:
                        self.adv_count += 1
                        self.last_adv_ts = now
                        self.last_rssi = adv.rssi
                        self._on_adv(adv, self.proxy_id)
        finally:
            self.connected = False
            await self._kill_proc()
            if err_task is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(err_task, timeout=0.5)
                if not err_task.done():
                    err_task.cancel()
            ap = self._askpass or (askpass_holder[0] if askpass_holder else None)
            self._askpass = None
            if ap:
                await asyncio.to_thread(_remove_askpass, ap)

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
    ) -> None:
        self._on_adv = on_adv
        self._known_hosts = known_hosts
        self._spawn_fn = spawn_fn
        self._restore_fn = restore_fn
        self._configs: dict[str, RouterBleProxyConfig] = {}
        self._clients: dict[str, RouterBleProxyClient] = {}
        self._stop_tasks: set[asyncio.Task[Any]] = set()
        self._running = False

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

    def _reconcile_sync_hint(self) -> None:
        # Remove/stop any proxy removed or disabled while running, then start newly enabled ones.
        to_restart: list[tuple[str, RouterBleProxyConfig, RouterBleProxyClient, bool]] = []
        for pid in list(self._clients):
            cfg = self._configs.get(pid)
            if cfg is None or not cfg.enabled or self._clients[pid].config.listen_key() != cfg.listen_key():
                old = self._clients.pop(pid)
                do_restore = cfg is None or not cfg.enabled
                if cfg is not None and cfg.enabled:
                    to_restart.append((pid, cfg, old, do_restore))
                else:
                    t = asyncio.create_task(old.stop(restore_router=do_restore))
                    self._stop_tasks.add(t)
                    t.add_done_callback(self._stop_tasks.discard)
            else:
                self._clients[pid].config = cfg

        async def _swap_and_start(
            pid: str, cfg: RouterBleProxyConfig, old: RouterBleProxyClient, do_restore: bool
        ) -> None:
            await old.stop(restore_router=do_restore)
            if self._running and pid not in self._clients and self._configs.get(pid) == cfg:
                cli = RouterBleProxyClient(
                    cfg,
                    self._on_adv,
                    spawn_fn=self._spawn_fn,
                    restore_fn=self._restore_fn,
                )
                self._clients[pid] = cli
                cli.start()

        for pid, cfg, old, do_restore in to_restart:
            t = asyncio.create_task(_swap_and_start(pid, cfg, old, do_restore))
            self._stop_tasks.add(t)
            t.add_done_callback(self._stop_tasks.discard)
        for pid, cfg in self._configs.items():
            if cfg.enabled and pid not in self._clients and not any(p == pid for p, *_ in to_restart):
                cli = RouterBleProxyClient(
                    cfg,
                    self._on_adv,
                    spawn_fn=self._spawn_fn,
                    restore_fn=self._restore_fn,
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
                )
                self._clients[pid] = cli
                cli.start()

    async def stop(self, *, restore_router: bool = False) -> None:
        self._running = False
        clients = list(self._clients.values())
        self._clients.clear()
        if clients:
            await asyncio.gather(*(c.stop(restore_router=restore_router) for c in clients), return_exceptions=True)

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
