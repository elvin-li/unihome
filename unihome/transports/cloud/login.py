"""Web-panel login flow: ``start`` -> show QR / open OAuth URL -> ``poll`` until done.

Two methods:

* ``qr``    - Mi Home app scans a QR (legacy session, RC4 API). No app registration needed.
* ``oauth`` - browser OAuth2 code flow. The panel's redirect handler calls
  :meth:`LoginManager.submit_oauth_code`. Needed for the central-hub client cert.

Flows are in-memory and expire after ``ttl`` seconds. Status objects carry no secrets.
"""
from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from unihome.transports.cloud.api import AuthError, CloudApi, CloudError, TwoFactorRequired
from unihome.transports.cloud.legacy import LegacyApi, LegacyAuth
from unihome.transports.cloud.oauth import OAuthApi, OAuthClient

Method = Literal["qr", "oauth"]
State = Literal["pending", "done", "error", "expired"]


@dataclass(slots=True)
class LoginStart:
    flow_id: str
    method: Method
    url: str                 # OAuth authorize URL, or the URL the QR encodes
    qr_image_url: str = ""   # QR only: PNG served by the account server
    expires_in: float = 0.0


@dataclass(slots=True)
class LoginStatus:
    flow_id: str
    method: Method
    state: State
    error: str = ""


@dataclass(slots=True)
class _Flow:
    id: str
    method: Method
    deadline: float
    state: State = "pending"
    error: str = ""
    task: asyncio.Task | None = None
    oauth_state: str = ""
    api: CloudApi | None = field(default=None, repr=False)


class LoginManager:
    """Owns at most a few concurrent flows. ``make_legacy`` / ``make_oauth`` build
    the auth objects (with their injected token stores); the manager never sees
    where tokens are saved."""

    __slots__ = (
        "_clock",
        "_flows",
        "_make_legacy",
        "_make_oauth",
        "_oauth",
        "qr_poll_timeout",
        "ttl",
    )

    def __init__(
        self,
        *,
        make_legacy: Callable[[], LegacyAuth] | None = None,
        make_oauth: Callable[[], OAuthClient] | None = None,
        ttl: float = 300.0,
        qr_poll_timeout: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._make_legacy = make_legacy
        self._make_oauth = make_oauth
        self.ttl = ttl
        self.qr_poll_timeout = qr_poll_timeout
        self._clock = clock
        self._flows: dict[str, _Flow] = {}
        self._oauth: dict[str, OAuthClient] = {}

    @property
    def methods(self) -> list[Method]:
        m: list[Method] = []
        if self._make_legacy:
            m.append("qr")
        if self._make_oauth:
            m.append("oauth")
        return m

    @staticmethod
    async def _dispose_flow(flow: _Flow | None, client: OAuthClient | None) -> None:
        if flow and flow.task:
            flow.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await flow.task
        if flow and flow.api is not None:
            await flow.api.close()
            flow.api = None
        if client is not None:
            await client.close()

    async def _gc(self) -> None:
        now = self._clock()
        for fid, f in list(self._flows.items()):
            if f.state == "pending" and now >= f.deadline:
                f.state = "expired"
                if f.task:
                    f.task.cancel()
            if now >= f.deadline + self.ttl:
                self._flows.pop(fid, None)
                client = self._oauth.pop(fid, None)
                await self._dispose_flow(f, client)

    async def start(self, method: Method = "qr") -> LoginStart:
        await self._gc()
        fid = secrets.token_urlsafe(12)
        flow = _Flow(id=fid, method=method, deadline=self._clock() + self.ttl)
        if method == "qr":
            if not self._make_legacy:
                raise AuthError("QR login is not configured")
            auth = self._make_legacy()
            try:
                qr = await auth.qr_start()
            except BaseException:
                await auth.close()
                raise
            flow.task = asyncio.create_task(self._run_qr(flow, auth, qr["lp"]))
            self._flows[fid] = flow
            return LoginStart(fid, method, qr["login_url"], qr["qr"], self.ttl)
        if method == "oauth":
            if not self._make_oauth:
                raise AuthError("OAuth login is not configured (needs client_id / redirect_uri)")
            client = self._make_oauth()
            try:
                flow.oauth_state = str(getattr(client, "default_state", "") or secrets.token_urlsafe(16))
                url = client.authorize_url(state=flow.oauth_state)
            except BaseException:
                await client.close()
                raise
            self._flows[fid] = flow
            self._oauth[fid] = client
            return LoginStart(fid, method, url, "", self.ttl)
        raise ValueError(f"unknown login method {method!r}")

    async def _run_qr(self, flow: _Flow, auth: LegacyAuth, lp: str) -> None:
        # translate our clock deadline into the monotonic one qr_wait uses
        deadline = time.monotonic() + max(0.0, flow.deadline - self._clock())
        try:
            await auth.qr_wait(lp, deadline=deadline, poll_timeout=self.qr_poll_timeout)
        except asyncio.CancelledError:
            await auth.close()
            raise
        except TwoFactorRequired as e:
            flow.state = "error"
            flow.error = f"{e}: {e.url}"[:300]
            await auth.close()
            return
        except (AuthError, CloudError) as e:
            flow.state = "expired" if "expired" in str(e) else "error"
            flow.error = str(e)[:200]
            await auth.close()
            return
        except Exception as e:
            flow.state = "error"
            flow.error = str(e)[:200] or type(e).__name__
            await auth.close()
            return
        flow.api = LegacyApi(auth)
        flow.state = "done"

    async def submit_oauth_code(self, flow_id: str, code: str, state: str) -> LoginStatus:
        await self._gc()
        flow = self._flows.get(flow_id)
        client = self._oauth.get(flow_id)
        if flow is None or client is None or flow.method != "oauth":
            raise AuthError("unknown login flow")
        if flow.state != "pending":
            return self._status(flow)
        if not secrets.compare_digest((state or "").encode("utf-8"), flow.oauth_state.encode("utf-8")):
            flow.state, flow.error = "error", "OAuth state mismatch"
            self._oauth.pop(flow_id, None)
            await client.close()
            return self._status(flow)
        try:
            await client.exchange_code(code, state=state)
        except (AuthError, CloudError) as e:
            flow.state, flow.error = "error", str(e)[:200]
            self._oauth.pop(flow_id, None)
            await client.close()
            return self._status(flow)
        self._oauth.pop(flow_id, None)
        flow.api = OAuthApi(client)
        flow.state = "done"
        return self._status(flow)

    def find_oauth_flow(self, state: str | None) -> str | None:
        """Map the ``state`` echoed to the redirect URI back to its flow id."""
        if not isinstance(state, str) or not state:
            return None
        raw_state = state.encode("utf-8")
        for f in self._flows.values():
            if f.method == "oauth" and f.oauth_state and secrets.compare_digest(f.oauth_state.encode("utf-8"), raw_state):
                return f.id
        return None

    def _status(self, f: _Flow) -> LoginStatus:
        return LoginStatus(f.id, f.method, f.state, f.error)

    async def poll(self, flow_id: str) -> LoginStatus:
        await self._gc()
        f = self._flows.get(flow_id)
        if f is None:
            return LoginStatus(flow_id, "qr", "expired", "unknown or expired flow")
        return self._status(f)

    def take_api(self, flow_id: str) -> CloudApi:
        """Hand the logged-in API to the caller once, then forget the flow."""
        f = self._flows.get(flow_id)
        if f is None or f.state != "done" or f.api is None:
            raise AuthError("login not finished")
        api, f.api = f.api, None
        self._flows.pop(flow_id, None)
        self._oauth.pop(flow_id, None)
        return api

    async def cancel(self, flow_id: str) -> None:
        f = self._flows.pop(flow_id, None)
        client = self._oauth.pop(flow_id, None)
        await self._dispose_flow(f, client)

    async def close(self) -> None:
        for fid in list(self._flows):
            await self.cancel(fid)
