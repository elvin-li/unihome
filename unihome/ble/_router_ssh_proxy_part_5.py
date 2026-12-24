# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'router_ssh_proxy' == '__init__' else _il.import_module('.router_ssh_proxy', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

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
        try:
            port = int(port_raw) if port_raw not in (None, "") else 22
        except (TypeError, ValueError):
            port = 22
        lan_port_raw = raw.get("lan_port", _DEFAULT_DIRECT_PORT)
        try:
            lan_port = int(lan_port_raw) if lan_port_raw not in (None, "") else _DEFAULT_DIRECT_PORT
        except (TypeError, ValueError):
            lan_port = _DEFAULT_DIRECT_PORT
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
            connect_timeout=float(raw.get("connect_timeout") or 10.0),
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
            connect_timeout=max(2.0, min(float(self.connect_timeout), 30.0)),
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
