"""Keep the central hub client certificate fresh.

The hub accepts an app client whose cert is signed by the Mijia CA through the
cloud (`get_central_cert`). That cert expires. :class:`CertRenewer` asks the
cloud for a new one when less than 3 days are left, or immediately when the hub
rejects the current cert during the TLS handshake. The transport re-reads its
cert provider and reconnects with the new identity.

The client id never changes on renewal: it is the persistent install id that
is both the MQTT client id and the input of the CN hash.

Nothing here logs a key or a certificate.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from unihome.net.backoff import Backoff
from unihome.net.engine import cancel_task, maybe_await

_LOG = logging.getLogger(__name__)

# Renew 3 days before expiry; schedule the next check at (seconds left - margin).
RENEW_MARGIN = 3 * 24 * 3600
MIN_CHECK = 60.0              # never re-check sooner than this
RETRY_MIN, RETRY_MAX = 60.0, 3600.0
AUTH_FAILURE_COOLDOWN = 300.0  # at most one forced renewal per 5 minutes
MAX_CHECK = 6 * 3600.0        # re-read the expiry at least this often: the wait runs on the
                              # monotonic clock, the expiry is wall time, and the wall clock jumps


def cert_not_after(cert_pem: bytes | str | None) -> float | None:
    """Expiry as a Unix timestamp, None when unreadable."""
    if not cert_pem:
        return None
    import datetime as dt

    from cryptography import x509

    data = cert_pem.encode() if isinstance(cert_pem, str) else cert_pem
    try:
        cert = x509.load_pem_x509_certificate(data)
        nva = getattr(cert, "not_valid_after_utc", None)
        if nva is None:
            nva = cert.not_valid_after.replace(tzinfo=dt.UTC)
        return nva.timestamp()
    except ValueError:
        return None


class CertRenewer:
    """Owns the renew schedule; the caller supplies how to read, issue and store.

    * ``current()`` -> the cert PEM in use (or None when there is none yet);
    * ``issue(reason)`` -> awaitable bool: get a new cert from the cloud and store it;
      returns False when the cloud said no (e.g. not logged in with OAuth).
    * ``on_renewed()`` (optional) is called after a successful issue, e.g. to poke the
      transports so they reconnect now instead of at their next cert check.
    """

    __slots__ = (
        "_clock",
        "_current",
        "_forced",
        "_issue",
        "_kick",
        "_last_cert_pem",
        "_last_expires_at",
        "_last_forced",
        "_lock",
        "_on_renewed",
        "_sleep",
        "_task",
        "last_error",
        "margin",
        "renewals",
    )

    def __init__(self, *, current: Callable[[], bytes | str | None],
                 issue: Callable[[str], Awaitable[bool]],
                 on_renewed: Callable[[], Any] | None = None,
                 margin: float = RENEW_MARGIN,
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self._current = current
        self._issue = issue
        self._on_renewed = on_renewed
        self.margin = margin
        self._clock = clock
        self._sleep = sleep
        self._task: asyncio.Task | None = None
        self._kick = asyncio.Event()
        self._lock = asyncio.Lock()
        self._last_forced = -1e18
        self._forced = False
        self._last_cert_pem: bytes | str | None = None
        self._last_expires_at: float | None = None
        self.last_error = ""
        self.renewals = 0

    # ---------------------------------------------------------------- status
    @property
    def expires_at(self) -> float | None:
        pem = self._current()
        if not pem:
            self._last_cert_pem = None
            self._last_expires_at = None
            return None
        if pem == self._last_cert_pem:
            return self._last_expires_at
        exp = cert_not_after(pem)
        self._last_cert_pem = pem
        self._last_expires_at = exp
        return exp

    def seconds_left(self) -> float | None:
        exp = self.expires_at
        return None if exp is None else exp - self._clock()

    def needs_renewal(self) -> bool:
        left = self.seconds_left()
        return left is None or left <= self.margin

    def next_check_in(self) -> float:
        left = self.seconds_left()
        if left is None:
            return MIN_CHECK
        return max(MIN_CHECK, left - self.margin)

    # --------------------------------------------------------------- actions
    async def renew(self, reason: str = "expiry") -> bool:
        async with self._lock:
            try:
                ok = bool(await self._issue(reason))
            except Exception as exc:  # cloud or storage failure; retried later
                self.last_error = f"renew failed: {type(exc).__name__}"
                _LOG.warning("central cert %s", self.last_error)
                return False
            if not ok:
                self.last_error = "renew refused"
                return False
            self.last_error = ""
            self.renewals += 1
            _LOG.info("central hub client cert renewed (%s)", reason)
        if self._on_renewed is not None:
            try:
                await maybe_await(self._on_renewed())
            except Exception:
                _LOG.exception("central cert renewed hook failed")
        return True

    async def check(self) -> bool:
        """Renew when due. True when a renewal happens."""
        if self._current() is None or not self.needs_renewal():
            return False
        return await self.renew("expiry")

    def report_auth_failure(self) -> bool:
        """Request an immediate rate-limited renewal when the hub rejects the client cert."""
        now = self._clock()
        if 0.0 <= now - self._last_forced < AUTH_FAILURE_COOLDOWN:   # < 0: the clock stepped back
            return False
        self._last_forced = now
        self._forced = True
        self._kick.set()
        return True

    # ------------------------------------------------------------------ loop
    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._run(), name="central-cert-renew")

    async def stop(self) -> None:
        t, self._task = self._task, None
        await cancel_task(t)

    async def _wait(self, delay: float) -> None:
        sleeper = asyncio.ensure_future(self._sleep(delay))
        kicker = asyncio.ensure_future(self._kick.wait())
        gen_exit = False
        try:
            await asyncio.wait({sleeper, kicker}, return_when=asyncio.FIRST_COMPLETED)
        except GeneratorExit:
            gen_exit = True
            raise
        finally:
            pending = []
            for f in (sleeper, kicker):
                if not f.done():
                    with contextlib.suppress(RuntimeError):
                        f.cancel()
                    pending.append(f)
                elif not f.cancelled():
                    with contextlib.suppress(Exception):
                        f.exception()
            if pending and not gen_exit:
                with contextlib.suppress(RuntimeError):
                    await asyncio.gather(*pending, return_exceptions=True)
        self._kick.clear()

    async def _run(self) -> None:
        retry = Backoff(RETRY_MIN, RETRY_MAX)
        while True:
            forced, self._forced = self._forced, False
            if forced:
                ok = await self.renew("hub rejected the certificate")
            elif self._current() is None:
                ok = True      # nothing to renew until a login brings a first cert
            else:
                ok = not self.needs_renewal() or await self.renew("expiry")
            if ok:
                retry.reset()
                delay = min(MAX_CHECK, self.next_check_in()) if self._current() is not None else RETRY_MAX
            else:
                delay = retry.next()
            await self._wait(delay)


__all__ = ["RENEW_MARGIN", "CertRenewer", "cert_not_after"]
