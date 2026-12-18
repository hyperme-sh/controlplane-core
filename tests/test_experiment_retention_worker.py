"""SDK pagination and worker provider contracts; no provider connections."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest

from api import experiment_retention as worker
from api.infrastructure.externals.tenant_object_azure import AzureTenantObjects
from api.infrastructure.externals.tenant_object_s3 import S3TenantObjects


@pytest.mark.asyncio
async def test_azure_listing_uses_exact_prefix_and_resumes_provider_cursor():
    class Pages:
        continuation_token = "next"
        async def __anext__(self):
            async def rows():
                yield SimpleNamespace(name="prefix/name")
            return rows()
    pages = Pages()
    by_page = Mock(return_value=pages)
    container = SimpleNamespace(list_blobs=Mock(return_value=SimpleNamespace(by_page=by_page)))
    _records, page = worker.listing(AzureTenantObjects(container))
    assert await page("prefix/", "before") == (["prefix/name"], "next")
    container.list_blobs.assert_called_once_with(name_starts_with="prefix/", results_per_page=32)
    by_page.assert_called_once_with(continuation_token="before")


@pytest.mark.asyncio
async def test_s3_listing_requires_a_continuation_for_truncated_results():
    client = SimpleNamespace(list_objects_v2=Mock(return_value={"Contents": [{"Key": "prefix/name"}], "IsTruncated": True, "NextContinuationToken": "next"}))
    _records, page = worker.listing(S3TenantObjects(client, "private-bucket"))
    assert await page("prefix/", "before") == (["prefix/name"], "next")
    client.list_objects_v2.assert_called_once_with(Bucket="private-bucket", Prefix="prefix/", MaxKeys=32, ContinuationToken="before")
    client.list_objects_v2.return_value = {"IsTruncated": True}
    with pytest.raises(ValueError):
        await page("prefix/", None)
    client.list_objects_v2.return_value = {"IsTruncated": False}
    assert await page("prefix/", None) == ([], None)


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_retention_scopes_and_closes_provider(scoped_provider, monkeypatch, failed):
    tenant = UUID("12345678-1234-4234-8234-123456789abc")
    scoped_provider(worker, tenant, "objects")
    sweep = AsyncMock(return_value={"scanned": 1, "removed": 1, "more": False})
    if failed:
        sweep.side_effect = RuntimeError("provider private value")
    monkeypatch.setattr(worker, "listing", lambda _: ("records", "page"))
    monkeypatch.setattr(worker, "sweep_page", sweep)
    if failed:
        with pytest.raises(RuntimeError):
            await worker.tick(tenant, "hypermesh", 1000)
    else:
        assert (await worker.tick(tenant, "hypermesh", 1000))["removed"] == 1


@pytest.mark.asyncio
async def test_http_outbox_limit_refuses_body_before_consumption():
    from fastapi import Request, HTTPException
    from api.interfaces.api_controllers.tenant_records_endpoint import put_record
    async def receive():
        pytest.fail("Oversized outbox must not be read")
    request = Request({"type": "http", "method": "PUT", "path": "/", "headers": [
        (b"content-type", b"application/octet-stream"), (b"content-length", b"65537"), (b"if-none-match", b"*")]}, receive)
    store = SimpleNamespace(put=AsyncMock())
    with pytest.raises(HTTPException) as error:
        await put_record("experiments", "hypermesh-outbox-" + "a" * 64, request, store)
    assert error.value.status_code == 413
    store.put.assert_not_awaited()
