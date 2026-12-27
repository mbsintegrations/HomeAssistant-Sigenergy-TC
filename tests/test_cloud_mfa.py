"""Exercise the SDK, real request gate and verification grant without network."""

import asyncio
import json

import pytest
from sigenergy_cloud.auth import TokenBundle

from custom_components.sigen_hybrid.core.cloud_auth import CloudOAuthSession
from custom_components.sigen_hybrid.core.cloud_requests import CloudRequestGate
from custom_components.sigen_hybrid.core.errors import AuthenticationError, TransportError, VerificationRequired


class Reply:
    status = 200
    headers = {}

    def __init__(self, payload, status=200):
        self.payload, self.status = payload, status

    async def text(self):
        return json.dumps(self.payload)

    async def json(self):
        return self.payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


class Session:
    def __init__(self):
        self.now = 1000
        self.gate = CloudRequestGate(clock=lambda: self.now, sleep=self.sleep)
        self.device_id = "synthetic-device"
        self.persist_tokens = None
        self.calls = []
        self.reply = Reply({"code": 2001, "data": {"challenge_id": "private-challenge", "expires_in": 300}})

    async def sleep(self, seconds):
        self.now += seconds

    def request(self, method, url, **kwargs):
        self.calls.append(kwargs["data"])
        return self.reply

    def post(self, url, **kwargs):
        return self.gate.request(self, "POST", url, **kwargs)


async def test_real_sdk_challenge_stops_background_auth_even_after_restart():
    session, auth = Session(), CloudOAuthSession()
    with pytest.raises(VerificationRequired):
        await auth.authenticate(session, "https://synthetic.invalid/", "fixture-user", "fixture-password")
    assert session.gate.auth_blocked and session.gate.challenge["id"] == "private-challenge"
    session.now += 4000
    with pytest.raises(TransportError):
        await auth.authenticate(session, "https://synthetic.invalid/", "fixture-user", "fixture-password")
    assert len(session.calls) == 1
    saved = session.gate.dump()
    assert "private-challenge" not in str(saved) and "fixture-password" not in str(saved)
    gate = CloudRequestGate()
    gate.restore(saved)
    assert gate.auth_blocked and gate.challenge is None


async def test_code_uses_same_challenge_then_reuses_tokens_instead_of_password_login():
    session, auth = Session(), CloudOAuthSession()
    with pytest.raises(VerificationRequired):
        await auth.authenticate(session, "https://synthetic.invalid/", "fixture-user", "fixture-password")
    session.reply = Reply({"data": {"access_token": "fixture-access", "refresh_token": "fixture-refresh", "expires_in": 3600}})
    await auth.verify(session, "https://synthetic.invalid/", "123456")
    assert session.calls[-1] == {"scope": "server", "user_device_id": "synthetic-device",
                                 "grant_type": "login_mfa", "challenge_id": "private-challenge", "verification_code": "123456"}
    assert session.gate.challenge is None and not session.gate.auth_blocked
    await auth.authenticate(session, "https://synthetic.invalid/", "fixture-user", "fixture-password")
    assert len(session.calls) == 2
    assert auth.headers["Authorization"] == "Bearer fixture-access"
    assert "123456" not in str(session.gate.dump())


async def test_rejected_code_can_be_corrected_without_sending_another_email():
    session, auth = Session(), CloudOAuthSession()
    with pytest.raises(VerificationRequired):
        await auth.authenticate(session, "https://synthetic.invalid/", "fixture-user", "fixture-password")
    session.reply = Reply({"code": 2003, "data": {}})
    with pytest.raises(AuthenticationError):
        await auth.verify(session, "https://synthetic.invalid/", "111111")
    assert session.gate.auth_blocked and len(session.calls) == 2
    session.reply = Reply({"access_token": "fixture-access", "refresh_token": "fixture-refresh", "expires_in": 3600})
    await auth.verify(session, "https://synthetic.invalid/", "123456")
    assert not session.gate.auth_blocked
    assert [row["grant_type"] for row in session.calls] == ["password", "login_mfa", "login_mfa"]


async def test_expired_code_and_network_failure_never_start_another_login():
    session, auth = Session(), CloudOAuthSession()
    with pytest.raises(VerificationRequired):
        await auth.authenticate(session, "https://synthetic.invalid/", "fixture-user", "fixture-password")
    session.now += 301
    with pytest.raises(AuthenticationError):
        await auth.verify(session, "https://synthetic.invalid/", "123456")
    assert len(session.calls) == 1


async def test_provider_502_is_not_misreported_as_bad_credentials():
    session, auth = Session(), CloudOAuthSession()
    session.reply = Reply({}, status=502)
    with pytest.raises(TransportError):
        await auth.authenticate(session, "https://synthetic.invalid/", "fixture-user", "fixture-password")
    assert session.gate.reason == "unavailable" and not session.gate.auth_blocked


async def test_expired_access_token_uses_refresh_grant_not_password():
    session, auth = Session(), CloudOAuthSession()
    auth._tokens = TokenBundle("expired", "fixture-refresh", 0)
    session.reply = Reply({"access_token": "fresh", "refresh_token": "rotated", "expires_in": 3600})
    await auth.authenticate(session, "https://synthetic.invalid/", "fixture-user", "fixture-password")
    assert session.calls[0]["grant_type"] == "refresh_token" and "password" not in session.calls[0]


async def test_background_poll_cannot_restart_login_while_verified_tokens_are_saved():
    session, auth = Session(), CloudOAuthSession()
    with pytest.raises(VerificationRequired):
        await auth.authenticate(session, "https://synthetic.invalid/", "fixture-user", "fixture-password")
    saving, release = asyncio.Event(), asyncio.Event()

    async def persist(tokens):
        saving.set()
        await release.wait()

    session.persist_tokens = persist
    session.reply = Reply({"access_token": "fixture-access", "refresh_token": "fixture-refresh", "expires_in": 3600})
    verification = asyncio.create_task(auth.verify(session, "https://synthetic.invalid/", "123456"))
    await saving.wait()
    with pytest.raises(TransportError):
        await auth.authenticate(session, "https://synthetic.invalid/", "fixture-user", "fixture-password")
    assert len(session.calls) == 2
    release.set()
    await verification
    assert not session.gate.auth_blocked and session.gate.verification_task is None
