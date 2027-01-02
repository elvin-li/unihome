"""Yeelight Wi-Fi light persistent TCP JSON-RPC (port 55443) client and probe."""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from unihome.net.engine import configure_tcp_socket, finish_cleanup, safe_close_writer

from . import converter as C
from . import protocol as P

_LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class YeelightConfig:
    """Connection and polling configuration for one Yeelight Wi-Fi light."""

    host: str
    port: int = P.DEFAULT_PORT
    mac: str = ""
    device_id: str = ""
    model: str = ""
    name: str = ""
    timeout: float = 4.0
    poll_interval: float = 6.0
    confirm_window: float = 6.0


class YeelightLanClient:
    """Persistent CRLF-delimited TCP JSON-RPC client for Yeelight Wi-Fi lights."""

    __slots__ = (
        "_closing",
        "_connect_lock",
        "_next_id",
        "_on_disconnect",
        "_on_props",
        "_open_connection",
        "_pending",
        "_reader",
        "_reader_task",
        "_write_lock",
        "_writer",
        "cfg",
    )

    def __init__(
        self,
        cfg: YeelightConfig,
        *,
        on_props: Callable[[dict[str, Any]], Any] | None = None,
        on_disconnect: Callable[[], Any] | None = None,
        open_connection: Callable[..., Any] | None = None,
    ) -> None:
        self.cfg = cfg
        self._on_props = on_props
        self._on_disconnect = on_disconnect
        self._open_connection = open_connection or asyncio.open_connection
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._connect_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._next_id = 1
        self._closing = False

    @property
    def connected(self) -> bool:
        """Return True when the persistent TCP socket and reader loop are active."""
        return (
            self._writer is not None
            and not self._writer.is_closing()
            and self._reader_task is not None
            and not self._reader_task.done()
        )

    async def __aenter__(self) -> YeelightLanClient:
        await self.connect()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def connect(self) -> None:
        """Open a persistent TCP connection and start the JSON-RPC reader task."""
        async with self._connect_lock:
            if self.connected:
                return
            await self._cleanup_connection(notify_disconnect=False)
            self._closing = False
            reader, writer = await asyncio.wait_for(
                self._open_connection(self.cfg.host, self.cfg.port),
                timeout=self.cfg.timeout,
            )
            if self._closing:
                await safe_close_writer(writer, timeout=0.5)
                raise ConnectionError("yeelight client closed during connect")
            try:
                if hasattr(writer, "get_extra_info"):
                    configure_tcp_socket(writer)
                self._reader = reader
                self._writer = writer
                self._reader_task = asyncio.get_running_loop().create_task(self._read_loop())
            except BaseException:
                self._reader = None
                self._writer = None
                await safe_close_writer(writer, timeout=0.5)
                raise

    async def close(self) -> None:
        """Close the persistent TCP connection and cancel pending RPC futures."""
        self._closing = True

        async def _teardown() -> None:
            async with self._connect_lock:
                task, self._reader_task = self._reader_task, None
                if task is not None:
                    task.cancel()
                try:
                    if task is not None:
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await task
                finally:
                    await self._cleanup_connection(notify_disconnect=False)

        await finish_cleanup(_teardown())

    async def _cleanup_connection(self, *, notify_disconnect: bool) -> None:
        writer = self._writer
        self._writer = None
        self._reader = None
        await safe_close_writer(writer, timeout=0.5)
        pending = list(self._pending.values())
        self._pending.clear()
        for fut in pending:
            if not fut.done():
                fut.set_exception(ConnectionError("yeelight connection closed"))
        if notify_disconnect and self._on_disconnect is not None:
            with contextlib.suppress(Exception):
                res = self._on_disconnect()
                if inspect.isawaitable(res):
                    await res

    async def _dispatch_props(self, params: Mapping[str, Any]) -> None:
        if self._on_props is None:
            return
        try:
            res = self._on_props(dict(params))
            if inspect.isawaitable(res):
                await res
        except Exception:
            _LOG.debug("yeelight on_props callback failed", exc_info=True)

    async def _read_loop(self) -> None:
        reader = self._reader
        notify = False
        try:
            while reader is not None:
                line = await reader.readline()
                if not line:
                    notify = not self._closing
                    break
                try:
                    msg = P.parse_json_line(line)
                except P.YeelightProtocolError as exc:
                    _LOG.debug("ignoring malformed yeelight frame: %s", exc)
                    continue

                if "id" in msg and msg["id"] is not None:
                    raw_id = msg["id"]
                    if isinstance(raw_id, bool):
                        continue
                    try:
                        cmd_id = int(raw_id)
                    except (TypeError, ValueError):
                        continue
                    fut = self._pending.pop(cmd_id, None)
                    if fut is not None and not fut.done():
                        err = msg.get("error")
                        if err is not None:
                            fut.set_exception(P.YeelightProtocolError(f"yeelight RPC error: {err}"))
                        else:
                            fut.set_result(msg.get("result"))
                elif msg.get("method") == "props" and isinstance(msg.get("params"), Mapping):
                    await self._dispatch_props(msg["params"])
        except asyncio.CancelledError:
            raise
        except (OSError, EOFError, ValueError, OverflowError, asyncio.LimitOverrunError) as exc:
            _LOG.debug("yeelight reader stopped: %s", exc)
            notify = not self._closing
        finally:
            cur = asyncio.current_task()
            if self._reader_task is cur:
                async with self._connect_lock:
                    if self._reader_task is cur:
                        self._reader_task = None
                        await self._cleanup_connection(notify_disconnect=notify)

    async def call(self, method: str, params: Sequence[Any] = ()) -> Any:
        """Send one JSON-RPC request over the persistent socket and await its response."""
        await self.connect()
        cmd_id = self._next_id
        self._next_id = (cmd_id % 0x7FFFFFFF) + 1
        frame = P.encode_command(cmd_id, method, params)
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        writer: asyncio.StreamWriter | None = None

        try:
            async with self._write_lock:
                writer = self._writer
                if writer is None or writer.is_closing() or not self.connected:
                    raise ConnectionError("yeelight TCP writer unavailable")
                self._pending[cmd_id] = fut
                writer.write(frame)
                await asyncio.wait_for(writer.drain(), timeout=self.cfg.timeout)
            return await asyncio.wait_for(fut, timeout=self.cfg.timeout)
        except (TimeoutError, OSError):
            self._pending.pop(cmd_id, None)
            if writer is not None:
                async with self._connect_lock:
                    if self._writer is writer:
                        task = self._reader_task
                        self._reader_task = None
                        if task is not None:
                            if not task.done():
                                task.cancel()
                                with contextlib.suppress(asyncio.CancelledError, Exception):
                                    await task
                            elif not task.cancelled():
                                task.exception()
                        await self._cleanup_connection(notify_disconnect=not self._closing)
            raise
        except BaseException:
            self._pending.pop(cmd_id, None)
            raise
        finally:
            if fut.done() and not fut.cancelled():
                fut.exception()

    async def get_prop(self, props: Sequence[str] = P.DEFAULT_PROPS) -> dict[str, Any]:
        """Query light properties via ``get_prop`` and return ``{prop_name: value}``."""
        req_props = list(props)
        result = await self.call("get_prop", req_props)
        if isinstance(result, Mapping):
            return dict(result)
        if not isinstance(result, list):
            raise P.YeelightProtocolError(f"unexpected get_prop result: {result!r}")
        return dict(zip(req_props, result, strict=False))

    async def set_power(
        self,
        on: bool | str,
        effect: str = "smooth",
        duration: int = 500,
        mode: int | None = None,
    ) -> Any:
        """Turn the light ``on`` or ``off`` via ``set_power``."""
        state = on.strip().lower() if isinstance(on, str) else ("on" if on else "off")
        params: list[Any] = [state, effect, int(duration)]
        if mode is not None:
            params.append(int(mode))
        return await self.call("set_power", params)

    async def set_bright(
        self,
        brightness: int,
        effect: str = "smooth",
        duration: int = 500,
    ) -> Any:
        """Set brightness (1..100) via ``set_bright``."""
        clamped = max(1, min(100, int(brightness)))
        return await self.call("set_bright", [clamped, effect, int(duration)])

    async def set_ct_abx(
        self,
        ct: int,
        effect: str = "smooth",
        duration: int = 500,
    ) -> Any:
        """Set color temperature in Kelvin (1700..6500) via ``set_ct_abx``."""
        clamped = max(1700, min(6500, int(ct)))
        return await self.call("set_ct_abx", [clamped, effect, int(duration)])

    async def set_rgb(
        self,
        rgb: int,
        effect: str = "smooth",
        duration: int = 500,
    ) -> Any:
        """Set 24-bit RGB color (0..16777215) via ``set_rgb``."""
        clamped = max(0, min(0xFFFFFF, int(rgb)))
        return await self.call("set_rgb", [clamped, effect, int(duration)])


async def probe_yeelight_lan(
    host: str,
    port: int = P.DEFAULT_PORT,
    timeout: float = 3.0,
    *,
    open_connection: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Probe a Yeelight bulb on TCP port 55443 and return normalized reachability metadata."""
    client = YeelightLanClient(
        YeelightConfig(host=host, port=port, timeout=timeout),
        open_connection=open_connection,
    )
    try:
        props = await client.get_prop()
    except Exception as exc:
        return {
            "reachable": False,
            "host": host,
            "port": port,
            "error": str(exc),
        }
    finally:
        await client.close()

    return {
        "reachable": True,
        "host": host,
        "port": port,
        "model": C.MODEL,
        "name": str(props.get("name") or ""),
        "props": props,
    }
