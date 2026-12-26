"""Plane-backed group contracts use the same protected issuer and provider keys."""
from hashlib import sha256
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest

from api.domain.group_allocation_grant import AllocationRejected
from api.domain.tenant_objects import ObjectUnavailable
from api.domain.tenant_records import RecordConflict
from api.infrastructure.externals.tenant_object_azure import AzureTenantObjects
from api.infrastructure.security.group_allocation_settings import load_issuers
from api.interfaces.api_controllers.group_payload_endpoint import group_objects_service
from api.storage import group_plane, media_plane
from test_group_allocation_endpoint import configuration
from test_group_allocation_issuer import issuer
from test_group_allocation_grant import grant


@pytest.fixture
def settings(tmp_path, issuer, grant):
    scope, _, _, _, key, *_ = issuer
    path = tmp_path / "issuer.json"
    value = configuration(scope, key, grant[1])
    value["version"] = 3
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    env = {"STORAGE_GROUP_ALLOCATION_FILE": str(path)}
    loaded = load_issuers(env)[scope.tenant]
    assert "signing_key=" not in repr(loaded)
    value["bindings"][0]["registryFile"] = "/unavailable"
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        load_issuers(env)
    return loaded


@pytest.mark.asyncio
async def test_signed_reservation_and_replay(settings, issuer, monkeypatch):
    scope, _, _, _, _, _, _, issue = issuer
    binding = settings.bind(None, clock=lambda: 1100)
    assert isinstance(binding.store, group_plane.GroupRegistry)
    held = {}

    async def allocate(action, payload):
        assert action == "allocate" and payload["object"] == scope.set_id
        assert payload["bindingDigest"] == scope.creation_digest
        assert payload["predicate"] == scope.predicate
        if not held:
            held.update(payload, phase=0, references=[])
        return held

    monkeypatch.setattr(media_plane, "exchange", allocate)
    raw = await issue(instance=binding)
    assert await issue(instance=binding) == raw
    held["predicate"] = "named-circle"
    with pytest.raises(RecordConflict):
        await issue(instance=binding)
    held["tenant"] = "other"
    with pytest.raises(ObjectUnavailable):
        await issue(instance=binding)


@pytest.mark.asyncio
async def test_bound_wrap_and_retirement_during_read(settings, issuer, monkeypatch):
    scope = issuer[0]
    state = SimpleNamespace(group_allocation_issuers={scope.tenant: settings})
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    backend = AzureTenantObjects(SimpleNamespace(url="https://fixture.invalid/groups"))
    wraps = group_objects_service(request, SimpleNamespace(tenant=UUID(scope.tenant), backend=backend))
    assert isinstance(wraps, group_plane.GroupWraps)
    refs = []
    phase = 0

    async def exchange(action, payload):
        assert payload["location"] == wraps.location and payload["owner"] == scope.owner
        if action == "reference":
            refs.append({k: payload[k] for k in ("kind", "length", "digest")})
        else:
            assert action == "observe"
        return dict(payload, phase=phase, providerLocation=wraps.location, references=refs)

    monkeypatch.setattr(media_plane, "exchange", exchange)
    digest = sha256(b"wrap").hexdigest()

    async def chunks():
        yield b"wrap"

    async def put(key, body, metadata):
        assert refs == [dict(kind="wrap", digest=digest, length=4)]
        assert sha256(scope.set_id.encode()).hexdigest() in key
        assert body.read() == b"wrap"
        wraps.backend.head.return_value = metadata
        return True

    wraps.backend.put = put
    wraps.backend.head = AsyncMock(return_value=None)
    args = dict(object=scope.set_id, digest=digest, guard=lambda: None)
    with pytest.raises(AllocationRejected):
        await wraps.put(**args, owner="wrong", chunks=chunks(), size=4)
    wraps.backend.head.assert_not_called()
    assert await wraps.put(**args, owner=scope.owner, chunks=chunks(), size=4)
    wraps.backend.read = lambda *args: chunks()
    async with wraps.open(**args) as (body, _):
        assert body.read() == b"wrap"

    async def retire(*args):
        nonlocal phase
        yield b"wrap"
        phase = 1

    wraps.backend.read = retire
    with pytest.raises(RecordConflict):
        async with wraps.open(**args):
            pytest.fail("Retired bytes reached caller")


@pytest.mark.asyncio
async def test_observation_distinguishes_missing_from_denied(settings, issuer, monkeypatch):
    registry = group_plane.GroupRegistry(settings)
    monkeypatch.setenv("PLANE_STORAGE_URL", "https://plane.invalid")
    monkeypatch.setenv("PLANE_STORAGE_MEDIA_TOKEN", "fixture")
    responses = iter([httpx.Response(404, json={"detail": "Missing allocation"}),
                      httpx.Response(403), httpx.Response(404, json={"detail": "Not Found"})])
    original = httpx.AsyncClient
    transport = httpx.MockTransport(lambda req: next(responses))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=transport, **kw))
    for expected in (group_plane.MissingGroup, AllocationRejected, AllocationRejected):
        with pytest.raises(expected) as error:
            await registry.call("observe", issuer[0].set_id, location="0"*64)
        assert type(error.value) is expected
