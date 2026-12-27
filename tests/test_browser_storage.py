import base64
from hashlib import sha256
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import FastAPI, HTTPException, Request
import jwt
import pytest

from api.domain.media_allocation_grant import AllocationRejected, owner_key_hex
from api.domain.tenant_objects import TenantObjects, ObjectMetadata, ObjectInputError, ObjectUnavailable
from api.domain.tenant_records import TenantRecords
from api.infrastructure.externals.tenant_object_azure import AzureTenantObjects
from api.infrastructure.externals.tenant_object_s3 import S3TenantObjects
from api.infrastructure.persistence.media_observation import observe_media
from api.infrastructure.security import storage_browser, storage_session
from api.interfaces.api_controllers.media_retirement_endpoint import media_objects_service
from api.storage import media_plane


def sea():
    key = ec.generate_private_key(ec.SECP384R1()).public_key().public_numbers()
    return ".".join(base64.urlsafe_b64encode(n.to_bytes(48, "big")).decode() for n in (key.x, key.y))


@pytest.fixture
def browser(monkeypatch):
    tenant, app, owner = uuid4(), FastAPI(), sea()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    issuer = "https://identity.invalid/realms/tenant"
    monkeypatch.setenv("KEYCLOAK_ISSUER", issuer)
    monkeypatch.setenv("S3RCH_SPANOPTICON_TENANT_ID", str(tenant))
    monkeypatch.setattr(storage_browser, "_key", AsyncMock(return_value=key.public_key()))
    monkeypatch.setattr(storage_session, "try_decode_api_key_session_jwt", lambda token: None)

    def request(path, scope, *, forwarded=tenant, method="GET", **extra):
        now = int(time())
        claims = dict(sub="subject", principal=owner, currentKey=sea(), iss=issuer, typ="Bearer",
                      aud="s3rch-web", azp="s3rch-web", scope=scope, iat=now, exp=now+60)
        token = jwt.encode({**claims, **extra}, key, algorithm="RS256", headers={"kid": "fixture"})
        return Request({"type": "http", "app": app, "path": "/api/v1/storage/" + path, "method": method,
                        "headers": [(b"authorization", ("Bearer " + token).encode()),
                                    (b"x-tenant-id", str(forwarded).encode())]})

    app.state.media_allocation_issuers = {str(tenant): SimpleNamespace(
        tenant=str(tenant), issuer=str(uuid4()), source=str(uuid4()), request_keys={}, registry=None)}
    return tenant, owner, request


@pytest.mark.asyncio
async def test_browser_ownership_scope_and_tenant(browser):
    tenant, owner, request = browser
    path = "objects/" + "a" * 64
    scope = "storage:objects:read"
    req = request(path, scope)
    assert await storage_session.authenticated_tenant(req) == tenant
    assert req.state.storage_principal == owner
    for change in (dict(forwarded=uuid4()), dict(tenant=str(uuid4())), dict(aud="another"),
                   dict(azp="agent"), dict(currentKey="bad"), dict(typ="ID"), dict(exp=1)):
        with pytest.raises(HTTPException):
            await storage_session.authenticated_tenant(request(path, scope, **change))
    for target, wrong in [(path, "storage:objects:write"), ("records/media/feed", "storage:records:read"),
                          ("records/vault/" + "a"*64, "storage:vault:read")]:
        with pytest.raises(HTTPException):
            await storage_session.authenticated_tenant(request(target, wrong))
    assert await storage_session.authenticated_tenant(request("records/media/feed", "storage:media:write", method="PUT")) == tenant
    identities = [None, owner, sea()]
    assert len({TenantObjects(tenant, None, principal=x)._key("a"*64) for x in identities}) == 3
    assert len({TenantRecords(tenant, None, principal=x)._key("media", "feed") for x in identities}) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("azure", [True, False])
async def test_plane_recovery_and_private_provider_selection(browser, monkeypatch, azure):
    tenant, owner, request = browser
    obj = "media_p_" + owner_key_hex(owner) + "_" + "a"*32
    req = request("media/payloads/" + obj + "/ciphertext", "storage:media:payload:read")
    assert await storage_session.authenticated_tenant(req) == tenant
    backend = (AzureTenantObjects(SimpleNamespace(url="https://fixture.blob.core.windows.net/media"))
               if azure else S3TenantObjects(SimpleNamespace(meta=SimpleNamespace(endpoint_url="https://s3.invalid")),
                                            "bucket", region="region", access_key="unit", secret_key="unit"))
    media = media_objects_service(req, TenantObjects(tenant, backend, principal=owner))
    assert isinstance(media, media_plane.PlaneMediaObjects)
    assert isinstance(media.backend, type(backend))
    data = b"opaque" * 10
    digest = sha256(data).hexdigest()
    ref = dict(kind="ciphertext", digest=digest, length=len(data))
    async def exchange(op, body):
        assert op in ("observe", "reference")
        assert body["owner"] == owner and body["object"] == obj and body["tenant"] == str(tenant)
        return dict(body, references=[ref], providerLocation=media.location, phase=0, command=None, quota={})

    async def chunks(*args):
        yield data

    monkeypatch.setattr(media_plane, "exchange", exchange)
    media.backend.put = AsyncMock(return_value=True)
    media.backend.head = AsyncMock(return_value=ObjectMetadata(len(data), digest))
    media.backend.read = chunks
    assert await media.put(object=obj, owner=owner, kind="ciphertext", digest=digest, size=len(data),
                           chunks=chunks(), guard=lambda: None)
    async with media.open(object=obj, kind="ciphertext", digest=digest, guard=lambda: None) as (body, meta):
        assert body.read() == data and meta.sha256 == digest
    with pytest.raises(AllocationRejected):
        await media.ciphertext_reference(object=obj.replace(owner_key_hex(owner), owner_key_hex(sea())), guard=lambda: None)
    with pytest.raises(AllocationRejected):
        await observe_media(media, object=obj, references=[dict(kind="wrap", digest="f"*64)], guard=lambda: None)
    media.backend.head.assert_awaited_once()
    with pytest.raises(ObjectInputError):
        await media.begin(b"", object="malformed", owner=owner, command="x", cancel=lambda: None)
    ref["length"] = 1 << 30
    with pytest.raises(ObjectUnavailable):
        await media.ciphertext_reference(object=obj, guard=lambda: None)


@pytest.mark.asyncio
async def test_plane_budget_precedes_provider_writes(browser, monkeypatch):
    tenant, owner, _ = browser
    backend = AzureTenantObjects(SimpleNamespace(url="https://fixture.blob.core.windows.net/media"))
    backend.put = AsyncMock(return_value=True)
    backend.replace = AsyncMock()
    backend.fetch = AsyncMock(return_value=None)
    budget = media_plane.BrowserBudget(tenant, owner, backend)
    objects = TenantObjects(tenant, backend, principal=owner, budget=budget)
    records = TenantRecords(tenant, backend, principal=owner, budget=budget)
    data = b"ciphertext"
    digest = sha256(data).hexdigest()

    async def chunks():
        yield data

    refused = AsyncMock(side_effect=AllocationRejected("quota"))
    monkeypatch.setattr(media_plane, "exchange", refused)
    with pytest.raises(media_plane.BrowserQuotaExceeded):
        await objects.put(digest, len(data), chunks())
    with pytest.raises(media_plane.BrowserQuotaExceeded):
        await records.put("cache", digest, data, None)
    backend.replace.assert_not_awaited()
    backend.put.assert_not_awaited()
    attempts = [call.args[1] for call in refused.await_args_list]
    assert attempts[0]["slot"] != attempts[1]["slot"]
    assert attempts[1]["length"] > len(data)
    assert all(item["owner"] == owner and item["tenant"] == str(tenant) for item in attempts)

    approved = AsyncMock(side_effect=lambda operation, payload: payload)
    monkeypatch.setattr(media_plane, "exchange", approved)
    await objects.put(digest, len(data), chunks())
    record = await records.put("cache", digest, data, None)
    backend.fetch.return_value = (backend.replace.await_args.args[1], '"etag"')
    await records.put("cache", digest, data, record.revision)
    slots = [call.args[1]["slot"] for call in approved.await_args_list]
    assert slots[:2] == [item["slot"] for item in attempts]
    assert slots[2] not in slots[:2]


@pytest.mark.asyncio
async def test_fail_fast_before_provider_and_hold_until_stream_completion(browser, monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    import httpx
    from api.interfaces.api_controllers import tenant_objects_endpoint as endpoint

    tenant, owner, request = browser
    path = "objects/" + "b"*64
    req = request(path, "storage:objects:read")
    req.app.include_router(endpoint.router, prefix="/api/v1")
    started, release = asyncio.Event(), asyncio.Event()
    opened = []
    monkeypatch.setattr(endpoint, "BROWSER_PER_PRINCIPAL", 1)

    async def read(*args):
        started.set()
        await release.wait()
        yield b"x"

    @asynccontextmanager
    async def provider(selected):
        assert tenant == selected and endpoint._active_browser_requests[owner] == 1
        opened.append(selected)
        backend = AzureTenantObjects(SimpleNamespace(url="https://fixture.blob.core.windows.net/media"))
        backend.head = AsyncMock(return_value=ObjectMetadata(1, "b"*64))
        backend.read = read
        yield backend

    monkeypatch.setattr(endpoint, "tenant_backend", provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=req.app), base_url="https://unit.invalid",
                                 headers=dict(req.headers)) as client:
        first = asyncio.create_task(client.get(req.url.path))
        try:
            await asyncio.wait_for(started.wait(), 5)
            assert (await client.head(req.url.path)).status_code == 429
            assert opened == [tenant]
        finally:
            release.set()
            result = await first
        assert result.content == b"x"
        assert (await client.head(req.url.path)).status_code == 200
        assert owner not in endpoint._active_browser_requests
        monkeypatch.setattr(endpoint, "BROWSER_TIMEOUT", 0.001)
        with pytest.raises(HTTPException) as caught:
            async with endpoint.browser_admission(owner):
                await asyncio.sleep(2)
        assert caught.value.status_code == 504
        assert owner not in endpoint._active_browser_requests
