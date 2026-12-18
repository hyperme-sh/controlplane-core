"""Isolated storage tenant-boundary contracts; no provider or database calls."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from api.domain.storage_scope import storage_tenant
from api.domain.dtos.storage_settings_dto import StorageSettingsDto
from api.domain.entities.storage_settings import StorageProvider, StorageSettings
from api.infrastructure.persistence.repositories.storage_settings_repository_impl import StorageSettingsRepository
from api.usecases.storage_settings_service import StorageSettingsService


@pytest.mark.parametrize("value", [None, "", "not-a-tenant", UUID(int=0)])
def test_missing_tenant_never_selects_platform_storage(value):
    with pytest.raises(ValueError, match="tenant storage scope"):
        storage_tenant(value)


@pytest.mark.asyncio
async def test_foreign_reset_is_not_found_before_any_write():
    from controlplane_api.exceptions import NotFoundException
    tenant, foreign = uuid4(), uuid4()
    repo = SimpleNamespace(single_or_none=AsyncMock(return_value=None), reset_storage=AsyncMock())
    service = StorageSettingsService(repo)
    with pytest.raises(NotFoundException):
        await service.reset_storage(str(foreign), "operator", tenant)
    repo.single_or_none.assert_awaited_once_with(id=foreign, tenant_id=tenant)
    repo.reset_storage.assert_not_awaited()


@pytest.mark.asyncio
async def test_controller_uses_authenticated_tenant_and_never_logs_credentials(caplog):
    from api.interfaces.api_controllers import storage_endpoint as endpoint
    tenant = uuid4()
    user = SimpleNamespace(id="operator", tenant_id=str(tenant))
    service = SimpleNamespace(configure_storage=AsyncMock(), get_storages=AsyncMock(return_value=[]), reset_storage=AsyncMock())
    configuration = StorageSettingsDto(provider="s3", is_enabled=True, region="here", aws_secret_key="never-log-this-secret")
    with caplog.at_level("DEBUG"):
        assert await endpoint.configure_storage(configuration, user, service) == 201
    service.configure_storage.assert_awaited_once_with(setting=configuration, tenant_id=tenant)
    assert configuration.updated_by_user_id == "operator"
    assert "never-log-this-secret" not in caplog.text
    assert await endpoint.get_storage_settings(user, service) == []
    service.get_storages.assert_awaited_once_with(tenant)
    assert (await endpoint.reset_storage(str(uuid4()), user, service)).status_code == 204
    user.tenant_id = None
    with pytest.raises(HTTPException) as exc:
        await endpoint.get_storage_settings(user, service)
    assert exc.value.status_code == 403
    assert service.get_storages.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("provider,keys", [("s3", ["aws_access_key", "aws_secret_key", "aws_bucket_name"]),
    ("azure_blob", ["azure_connection_string", "azure_container_name"])])
async def test_service_reset_clears_provider_credentials_in_authenticated_scope(provider, keys):
    tenant, row_id = uuid4(), uuid4()
    row = SimpleNamespace(id=row_id, tenant_id=tenant, provider=provider)
    repo = SimpleNamespace(single_or_none=AsyncMock(return_value=row), reset_storage=AsyncMock())
    service = StorageSettingsService(repo)
    await service.reset_storage(str(row_id), "operator", str(tenant))
    args = repo.reset_storage.await_args.args
    assert args[0] == str(row_id) and args[2] == tenant
    assert args[1] == {"is_enabled": False, "updated_by_user_id": "operator", **dict.fromkeys(keys)}
    row.tenant_id = uuid4()
    from controlplane_api.exceptions import NotFoundException
    with pytest.raises(NotFoundException):
        await service.reset_storage(str(row_id), "operator", tenant)
    assert repo.reset_storage.await_count == 1
