"""Plane snapshots around provider observations and signed cleanup."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from api.domain.media_allocation_grant import AllocationRejected
from api.domain.media_retirement import MediaRetirement
from api.domain.tenant_objects import ObjectInputError, ObjectMetadata, ObjectUnavailable
from api.domain.tenant_records import RecordConflict
from api.infrastructure.externals.media_retirement_backend import AzureMediaObjects, RETIRED
from api.infrastructure.persistence.media_observation import observe_media, observation_request
from api.storage import media_plane
from test_media_allocation_grant import grant
from test_media_retirement_request import retirement

DIGEST = "c"*64
REF = dict(kind="ciphertext", digest=DIGEST)
OBJECT = "media_p_" + "a"*192 + "_" + "b"*32


@pytest.fixture
def media(retirement, monkeypatch):
    scope, key, *_ = retirement
    monkeypatch.setenv("S3RCH_SPANOPTICON_TENANT_ID", scope.tenant)
    settings = SimpleNamespace(tenant=scope.tenant, issuer=scope.issuer, source=scope.source,
                               request_keys={"source": key.public_key()}, registry=None)
    store = media_plane.PlaneRegistry(settings, None)
    backend = AzureMediaObjects(SimpleNamespace(url="https://fixture.invalid/media"))
    backend.head = AsyncMock(return_value=RETIRED)
    backend.retire = AsyncMock()
    objects = media_plane.PlaneMediaObjects(store, backend)
    row = dict(phase=1, command=scope.command, providerLocation=objects.location,
               quota=dict(ownerBytes=33, ownerObjects=1, tenantBytes=99),
               references=[dict(REF, length=33)], allocation=str(UUID(int=3)), ownerActive=1)
    calls = []

    async def exchange(operation, payload):
        calls.append(operation)
        if operation == "finish":
            row.update(phase=2, references=[])
        return dict(payload, **row)

    monkeypatch.setattr(media_plane, "exchange", exchange)
    return objects, scope, row, calls


@pytest.mark.parametrize("references", [None, {}, [REF]*9, [REF, REF], [dict(REF, kind="bad")],
                                         [dict(REF, digest="bad")], [dict(REF, url="invalid")]])
def test_reference_request_bounds(references):
    with pytest.raises(ObjectInputError):
        observation_request(OBJECT, references)


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata,state", [(None, "missing"), (RETIRED, "retired"),
                                            (ObjectMetadata(33, DIGEST), "present")])
async def test_snapshot_and_browser_scope(media, metadata, state):
    objects, scope, row, calls = media
    objects.backend.head.return_value = metadata
    args = dict(object=scope.object, references=[REF], guard=lambda: None)
    result = await observe_media(objects, **args, include_allocation=True)
    assert calls == ["observe", "observe"]
    assert result["observed"][0]["state"] == state
    assert result["quota"]["tenantBytes"] == 99
    assert len(result["allocation"]["digest"]) == 64
    assert row["allocation"] not in result["allocation"]["digest"]
    objects.store.principal = scope.owner
    result = await observe_media(objects, **args)
    assert result["quota"] == dict(ownerBytes=33, ownerObjects=1)
    assert "allocation" not in result
    objects.backend.retire.assert_not_awaited()


@pytest.mark.asyncio
async def test_reject_inconsistent_observation(media):
    objects, scope, row, _ = media
    args = dict(object=scope.object, references=[REF], guard=lambda: None)
    objects.backend.head.return_value = ObjectMetadata(33, "f"*64)
    with pytest.raises(ObjectUnavailable):
        await observe_media(objects, **args)

    async def changed(key):
        row.update(phase=2, references=[])
        return RETIRED

    objects.backend.head.side_effect = changed
    with pytest.raises(RecordConflict):
        await observe_media(objects, **args)


@pytest.mark.asyncio
async def test_signed_retirement_and_replay(media, retirement, monkeypatch):
    objects, scope, _, calls = media
    monkeypatch.setattr(media_plane, "time", lambda: 1000)
    service = MediaRetirement(objects, objects)
    args = dict(object=scope.object, owner=scope.owner, command=scope.command, cancel=lambda: None)
    with pytest.raises(AllocationRejected):
        await service.retire(b"{}", **args)
    assert not calls
    raw = retirement[3]()
    for _ in range(2):
        assert (await service.retire(raw, **args))["cleanup"] == "complete"
    assert calls == ["retire", "observe", "finish", "retire"]
    objects.backend.retire.assert_awaited_once()


@pytest.mark.asyncio
async def test_no_provider_read_without_location(media):
    objects, scope, row, _ = media
    row.update(references=[], providerLocation=None)
    with pytest.raises(RecordConflict):
        await observe_media(objects, object=scope.object, references=[REF], guard=lambda: None)
    objects.backend.head.assert_not_awaited()
