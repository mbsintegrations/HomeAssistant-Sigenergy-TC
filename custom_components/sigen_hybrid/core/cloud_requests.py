"""Account-wide Cloud pacing and cooldown, including history and token requests."""

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import isfinite

from .errors import TransportError, VerificationRequired

LOGGER = logging.getLogger(__name__)


class CloudRequestGate:
    """A conservative client budget, not a claim about Sigenergy's quota."""

    def __init__(self, *, clock=time.monotonic, sleep=asyncio.sleep, spacing=6, wall_clock=time.time):
        self.clock, self.sleep, self.spacing = clock, sleep, spacing
        self.wall_clock = wall_clock
        self.persist = None
        self._lock = asyncio.Lock()
        self._last = float("-inf")
        self._until = float("-inf")
        self._failures = 0
        self.reason = None
        self.requests = 0
        self.auth_blocked = False
        self.last_failure = None
        self.challenge = None  # In memory only; never included in status or dump.
        self.verification_task = None

    def dump(self):
        """Store only account cooldown metadata; no response bodies or credentials."""
        return {
            "until": self.wall_clock() + max(0, self._until - self.clock()),
            "reason": self.reason,
            "failures": self._failures,
            "auth_blocked": self.auth_blocked,
            "last_failure": self.last_failure,
        }

    def restore(self, saved):
        if not isinstance(saved, dict):
            return
        reason = saved.get("reason")
        until = saved.get("until")
        failures = saved.get("failures")
        if (reason not in ("rate_limited", "session_conflict", "authentication_required", "unavailable")
                or type(until) not in (int, float) or not isfinite(until)
                or type(failures) is not int or not 0 <= failures <= 8):
            return
        self._until = self.clock() + max(0, until - self.wall_clock())
        self._failures, self.reason = failures, reason
        self.auth_blocked = saved.get("auth_blocked") is True and reason == "authentication_required"
        diagnostic = saved.get("last_failure")
        if isinstance(diagnostic, dict) and diagnostic.get("reason") == reason:
            status, code = diagnostic.get("http_status"), diagnostic.get("application_code")
            self.last_failure = {
                "reason": reason,
                "http_status": status if type(status) is int and 100 <= status <= 599 else None,
                "application_code": code if isinstance(code, str) and code.isdigit() and len(code) <= 12 else None,
            }

    async def _persist(self):
        if self.persist is not None:
            try:
                await self.persist(self.dump())
            except OSError:
                # Preserve the provider's reason and active in-memory cooldown.
                LOGGER.warning("Cloud cooldown could not be saved; avoid restarting HA until it expires")

    @property
    def status(self):
        return {
            "cooldown_seconds": round(max(0, self._until - self.clock())),
            "reason": self.reason if self.clock() < self._until or self.auth_blocked else None,
            "requests": self.requests,
            "minimum_spacing_seconds": self.spacing,
            "last_failure": self.last_failure,
        }

    def pause(self, reason, *, retry_after=0):
        self._failures = min(self._failures + 1, 8)
        base = (
            900
            if reason in ("rate_limited", "session_conflict")
            else 300
            if reason == "authentication_required"
            else 60
        )
        duration = max(float(retry_after), min(3600, base * 2 ** (self._failures - 1)))
        self._until = max(self._until, self.clock() + duration)
        self.reason = reason
        self.auth_blocked |= reason == "authentication_required"

    def resume_authentication(self):
        """One explicit credential repair may retry auth, preserving other cooldowns."""
        self.auth_blocked = False
        if self.reason == "authentication_required":
            self.reason = None
            self._until = self.clock()

    @staticmethod
    def retry_after(headers):
        raw = headers.get("Retry-After", "")
        try:
            value = float(raw)
            return max(0, value) if isfinite(value) else 0
        except TypeError, ValueError:
            try:
                stamp = parsedate_to_datetime(raw)
                return max(0, (stamp - datetime.now(timezone.utc)).total_seconds()) if stamp.tzinfo else 0
            except TypeError, ValueError, OverflowError:
                return 0

    @asynccontextmanager
    async def request(self, session, method, url, **kwargs):
        async with self._lock:
            if self.auth_blocked and self.verification_task is not asyncio.current_task():
                raise TransportError("Cloud sign-in requires attention")
            if self.clock() < self._until:
                raise TransportError("Cloud requests are cooling down")
            await self.sleep(max(0, self.spacing - (self.clock() - self._last)))
            if self.clock() < self._until:
                raise TransportError("Cloud requests are cooling down")
            self._last = self.clock()
            self.requests += 1
            kwargs.setdefault("timeout", 25)
            try:
                async with session.request(method, url, **kwargs) as response:
                    body = await response.text()
                    try:
                        payload = json.loads(body)
                    except TypeError, ValueError:
                        payload = {}
                    code = payload.get("code") if isinstance(payload, dict) else None
                    oauth = str(url).split("?", 1)[0].endswith("/auth/oauth/token")
                    challenge = payload.get("data") if isinstance(payload, dict) else None
                    if (oauth and str(code) in {"2001", "11005"}
                            and isinstance(challenge, dict)
                            and isinstance(challenge.get("challenge_id"), str)
                            and 0 < len(challenge["challenge_id"]) <= 512):
                        lifetime = challenge.get("expires_in", 300)
                        lifetime = lifetime if type(lifetime) is int and 0 < lifetime <= 3600 else 300
                        self.challenge = {"id": challenge["challenge_id"], "until": self.clock() + lifetime}
                        self.pause("authentication_required")
                        await self._persist()
                        raise VerificationRequired("Cloud email verification required")
                    message = (
                        str(payload.get("msg", payload.get("message", ""))).lower() if isinstance(payload, dict) else ""
                    )
                    reason = (
                        "session_conflict"
                        if "too many users" in message
                        else "rate_limited"
                        if response.status == 429
                        or str(code) == "429"
                        or "rate limit" in message
                        or "too many requests" in message
                        else "authentication_required"
                        if response.status == 401 or str(code) == "401"
                        or oauth and (str(code) in {"2001", "2002", "2003", "2004", "2010", "2017", "11005", "11006", "11007"}
                                      or isinstance(payload, dict) and payload.get("error") in {"invalid_grant", "invalid_token", "access_denied"})
                        else "unavailable"
                        if response.status >= 500 or response.status == 403
                        else None
                    )
                    if reason:
                        self.last_failure = {
                            "reason": reason,
                            "http_status": response.status,
                            "application_code": str(code) if str(code).isdigit() and len(str(code)) <= 12 else None,
                        }
                        self.pause(reason, retry_after=self.retry_after(response.headers))
                        await self._persist()
                        raise TransportError("Cloud request paused: " + reason)
                    # Preserve failures across partial recovery; reset after a
                    # quiet period, rather than after one successful endpoint.
                    if self.clock() - self._until > 3600:
                        self._failures = 0
                    if self.verification_task is None:
                        self.auth_blocked = False
                    yield response
            except OSError, TimeoutError:
                self.pause("unavailable")
                await self._persist()
                raise TransportError("Cloud network unavailable") from None


class SerialCloudTransport:
    """Coalesce token refreshes by serialising upstream authenticated operations."""

    def __init__(self, transport):
        self.transport = transport
        self._lock = asyncio.Lock()

    async def data(self, *args, **kwargs):
        async with self._lock:
            return await self.transport.data(*args, **kwargs)

    async def envelope(self, *args, **kwargs):
        async with self._lock:
            return await self.transport.envelope(*args, **kwargs)
