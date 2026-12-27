"""Storage never sends provider material outside the configured Plane origin."""
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from api.domain.dtos.storage_settings_dto import StorageSettingsDto
from api.infrastructure.persistence.repositories.storage_settings_repository_impl import StorageSettingsRepository
from api.storage import configure_provider, plane


@pytest.fixture
def peer(monkeypatch):
    monkeypatch.setenv("HYPERMESH_PLANE_URL", "https://plane.example")
    for role in ("ADMIN", "READ", "DEPLOY"):
        monkeypatch.setenv(f"PLANE_STORAGE_{role}_TOKEN", role)
    requests = []
    replies = []

    def respond(request):
        assert request.url.host == "plane.example"
        assert request.url.scheme == "https"
        requests.append(request)
        return replies.pop(0)

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    return requests, replies


@pytest.mark.asyncio
async def test_authenticated_tenant_and_role(peer):
    calls, replies = peer
    tenant, identifier = uuid4(), uuid4()
    row = {"id": str(identifier), "tenant_id": str(tenant), "provider": "s3", "is_enabled": True,
           "region": "us-east-1", "aws_secret_key": "private", "created_at": "today", "updated_at": "today"}
    repo = StorageSettingsRepository()
    replies.extend([httpx.Response(200, json=[row]), httpx.Response(200, json=[row])])
    assert (await repo.get_storages(tenant))[0].model_dump()["aws_secret_key"] == "****"
    assert (await repo.get_active_for_tenant(tenant)).aws_secret_key == "private"
    assert calls[0].headers["authorization"] == "Bearer ADMIN"
    assert calls[1].headers["authorization"] == "Bearer READ"
    assert calls[1].url.params["active"] == "true"
    assert all(c.url.path == f"/api/v1/hypermesh/internal/storage/{tenant}/providers" for c in calls)
    for invalid in ([dict(row, tenant_id=str(uuid4()))], [row, row], [dict(row, is_enabled=False)]):
        replies.append(httpx.Response(200, json=invalid))
        with pytest.raises(HTTPException):
            await repo.get_active_for_tenant(tenant)
    with pytest.raises(ValueError):
        await repo.get_storages()


@pytest.mark.asyncio
async def test_configure_and_reset(peer):
    calls, replies = peer
    tenant, identifier = uuid4(), uuid4()
    repo = StorageSettingsRepository()
    replies.extend([httpx.Response(200, json={"id": str(identifier)}) for _ in range(2)])
    setting = StorageSettingsDto(provider="s3", region="us-east-1", is_enabled=True,
                                 azure_connection_string="unrelated", updated_by_user_id="admin")
    assert await repo.configure_storage(setting, tenant) == identifier
    assert json.loads(calls[0].content)["azure_connection_string"] is None
    assert calls[0].url.path.endswith("/providers/configure")
    await repo.reset_storage(str(identifier), {"updated_by_user_id": "admin", "is_enabled": False}, tenant)
    assert calls[1].method == "DELETE"
    assert calls[1].url.path.endswith(f"/providers/{identifier}")
    assert calls[1].headers["x-storage-actor"] == "admin"
    with pytest.raises(ValueError):
        await repo.reset_storage(str(identifier), {"is_enabled": True}, tenant)


@pytest.mark.asyncio
async def test_deployment_probes_before_write_and_verifies_digest(peer):
    calls, replies = peer
    desired = dict.fromkeys(configure_provider.FIELDS)
    desired.update(tenant_id=str(uuid4()), provider="azure_blob", is_enabled=True, region="")
    with pytest.raises(RuntimeError):
        await configure_provider.configure(desired, None, AsyncMock(side_effect=RuntimeError()))
    assert not calls
    digest = configure_provider.fingerprint(desired)
    replies.append(httpx.Response(200, json={"changed": False, "sha256": digest}))
    result = await configure_provider.configure(desired, digest, AsyncMock())
    assert result == {"changed": False, "sha256": digest}
    assert calls[0].headers["authorization"] == "Bearer DEPLOY"
    assert calls[0].url.params["previous"] == digest
    assert "tenant_id" not in json.loads(calls[0].content)
    replies.append(httpx.Response(200, json={"changed": True, "sha256": "wrong"}))
    with pytest.raises(ValueError):
        await configure_provider.configure(desired, digest, AsyncMock())


@pytest.mark.asyncio
async def test_redirects_and_unconfigured_credentials_fail_closed(peer, monkeypatch):
    calls, replies = peer
    replies.append(httpx.Response(307, headers={"Location": "https://elsewhere.example"}))
    with pytest.raises(HTTPException):
        await plane.providers(uuid4(), "active")
    monkeypatch.delenv("PLANE_STORAGE_READ_TOKEN")
    with pytest.raises(HTTPException):
        await plane.providers(uuid4(), "active")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_storage_specific_https_origin_for_providers_and_recovery(peer, monkeypatch):
    from api.storage import media_plane

    calls, replies = peer
    monkeypatch.setenv("PLANE_STORAGE_MEDIA_TOKEN", "MEDIA")
    monkeypatch.setenv("HYPERMESH_PLANE_URL", "http://generic.invalid")
    monkeypatch.setenv("PLANE_STORAGE_URL", "https://plane.example")
    replies.extend([httpx.Response(200, json=[]), httpx.Response(200, json={"phase": 0})])
    assert await plane.providers(uuid4(), "active") == []
    assert await media_plane.exchange("observe", {}) == {"phase": 0}
    assert calls[-1].headers["authorization"] == "Bearer MEDIA"
    monkeypatch.setenv("PLANE_STORAGE_URL", "http://plain.invalid")
    with pytest.raises(media_plane.ObjectUnavailable):
        await media_plane.exchange("observe", {})
    with pytest.raises(HTTPException):
        await plane.providers(uuid4(), "active")
    assert len(calls) == 2
