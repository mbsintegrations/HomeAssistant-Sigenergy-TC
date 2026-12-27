"""Create the optional client outside HA's event loop (crypto loads native code)."""

from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CLOUD_REGIONS

# Upstream sigenergy-cloud's HA adapter documents this compatibility header:
# https://github.com/solidfox/homeassistant-sigenergy-cloud/blob/main/custom_components/sigenergy/const.py
CLOUD_USER_AGENT = "homeassistant-sigenergy/0.1.2"
# Verified owner-web request context. These are public client metadata, not
# credentials, permissions or a reused browser session.
CLOUD_OWNER_CONTEXT = {
    "AUTH-CLIENT-ID": "sigen",
    "VERSION": "RELEASE",
    "lang": "en_US",
    "sg-app-version": "4.5.0",
    "sg-env": "1",
    "sg-pkg": "sigen_app",
    "sg-platform": "web",
    "sg-source": "flutterweb",
    "sg-v": "4.5.0",
}


class CloudSession:
    """Add the cloud gateway header per request, preserving HA's shared session."""

    def __init__(self, session, *, region=None, gate=None):
        if region is not None and region not in CLOUD_REGIONS:
            raise ValueError("Unsupported cloud region")
        self._session = session
        self.gate = gate
        self.device_id = ""
        self.persist_tokens = None
        self._context = {**CLOUD_OWNER_CONTEXT, "client-server": region} if region is not None else {}

    @staticmethod
    def _headers(kwargs, context=None):
        headers = dict(kwargs.get("headers") or {})
        present = {str(name).lower() for name in headers}
        for name, value in {"User-Agent": CLOUD_USER_AGENT, **(context or {})}.items():
            if name.lower() not in present:
                headers[name] = value
        return {**kwargs, "headers": headers}

    def post(self, url, **kwargs):
        return (
            self.gate.request(self._session, "POST", url, **self._headers(kwargs, self._context))
            if self.gate
            else self._session.post(url, **self._headers(kwargs, self._context))
        )

    def request(self, method, url, **kwargs):
        return (
            self.gate.request(self._session, method, url, **self._headers(kwargs, self._context))
            if self.gate
            else self._session.request(method, url, **self._headers(kwargs, self._context))
        )


def _create_client(username, password, region, session):
    from sigenergy_cloud import SigenergyCloudClient

    from .core.cloud_auth import CloudOAuthSession
    from .core.cloud_requests import SerialCloudTransport
    from .core.owner_devices import OwnerDeviceReads

    client = SigenergyCloudClient(username, password, region=region, session=session)
    client._auth = CloudOAuthSession()
    client._transport._auth = client._auth
    if hasattr(client, "_transport"):
        client._transport = SerialCloudTransport(client._transport)
    result = OwnerDeviceReads(client)
    result.request_gate = session.gate
    return result


async def async_create_cloud_client(hass, credentials, *, reauthenticate=False):
    import asyncio
    from hashlib import sha256

    from homeassistant.helpers.storage import Store

    from .const import DOMAIN
    from .core.cloud_requests import CloudRequestGate

    username, region = credentials["username"].strip(), credentials["region"]
    account = sha256((region + ":" + username).encode()).hexdigest()
    identity = sha256((account + ":" + credentials["password"]).encode()).hexdigest()
    shared = hass.data.setdefault(DOMAIN, {}).setdefault("cloud_accounts", {})
    state = shared.setdefault(account, {"gate": CloudRequestGate()})
    gate = state["gate"]
    state.setdefault("lock", asyncio.Lock())
    async with state["lock"]:
        if "store" not in state:
            store = Store(hass, 1, f"{DOMAIN}_cloud_budget_{account}")
            gate.restore(await store.async_load())
            gate.persist = store.async_save
            state["store"] = store
        if reauthenticate:
            gate.resume_authentication()
            await state["store"].async_save(gate.dump())
        if (
            not reauthenticate
            and state.get("identity") == identity
            and state.get("client") is not None
        ):
            return state["client"]
        session = CloudSession(async_get_clientsession(hass), region=region, gate=gate)
        session.device_id = account[:32]
        token_store = Store(hass, 1, f"{DOMAIN}_cloud_session_{account}")

        async def persist_tokens(tokens):
            await token_store.async_save({"identity": identity, "access_token": tokens.access_token,
                                          "refresh_token": tokens.refresh_token, "expires_at": tokens.expires_at})

        session.persist_tokens = persist_tokens
        client = await hass.async_add_executor_job(_create_client, username, credentials["password"], region, session)
        if not reauthenticate:
            saved = await token_store.async_load()
            if (isinstance(saved, dict) and saved.get("identity") == identity
                    and all(isinstance(saved.get(key), str) and saved[key] for key in ("access_token", "refresh_token"))
                    and type(saved.get("expires_at")) in (int, float)):
                from sigenergy_cloud.auth import TokenBundle

                client.client._auth._tokens = TokenBundle(saved["access_token"], saved["refresh_token"], saved["expires_at"])
        state.update(identity=identity, client=client)
        return client


async def async_complete_cloud_verification(hass, credentials, code):
    """Submit one code against the existing in-memory challenge, then read the plant."""
    from .core.cloud import async_discover_station

    client = await async_create_cloud_client(hass, credentials)
    upstream = client.client
    await upstream._auth.verify(upstream._session, upstream.base_url, code)
    return await async_discover_station(client)
