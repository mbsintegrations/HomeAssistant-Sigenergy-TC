"""Owner OAuth email verification using the provider's login_mfa grant.

No browser credentials or trusted-device proof is imported. The provider remains
responsible for accepting the password, email code, and device permissions.
"""

import asyncio

from sigenergy_cloud.auth import OAuthSession
from sigenergy_cloud.errors import SigenergyCloudAuthError

from .errors import AuthenticationError


class CloudOAuthSession(OAuthSession):
    """Reuse a valid session and complete a challenge only on explicit input."""

    async def authenticate(self, session, base_url, username, encrypted_password):
        if self._tokens is not None:
            await self.ensure_token(session, base_url)
            return
        await super().authenticate(session, base_url, username, encrypted_password)

    async def _request_token(self, session, base_url, form, error_type):
        form = {"scope": "server", "user_device_id": session.device_id, **form}
        try:
            tokens = await super()._request_token(session, base_url, form, error_type)
        except SigenergyCloudAuthError:
            # HTTP availability/rate failures are already handled by the gate.
            # A rejected or malformed OAuth result must not trigger more logins.
            session.gate.pause("authentication_required")
            await session.gate._persist()
            raise AuthenticationError("Cloud sign-in requires attention") from None
        if session.persist_tokens is not None:
            await session.persist_tokens(tokens)
        return tokens

    async def verify(self, session, base_url, code):
        gate = session.gate
        challenge = gate.challenge
        if not challenge or gate.clock() >= challenge["until"]:
            gate.challenge = None
            raise AuthenticationError("Cloud email verification expired")
        gate.resume_authentication()
        gate.auth_blocked = True
        gate.verification_task = asyncio.current_task()
        try:
            self._tokens = await self._request_token(session, base_url, {
                "grant_type": "login_mfa", "challenge_id": challenge["id"], "verification_code": code,
            }, SigenergyCloudAuthError)
        except Exception:
            # A network failure during code submission must not cause another
            # password login or automatically resend an email.
            gate.pause("authentication_required")
            await gate._persist()
            if (gate.last_failure or {}).get("application_code") in {"2002", "2003", "2004", "11006", "11007"}:
                raise AuthenticationError("Cloud email verification was rejected") from None
            raise
        finally:
            gate.verification_task = None
        gate.challenge = None
        gate.resume_authentication()
        await gate._persist()
