"""Provider settings are stored and audited atomically by Plane."""
from uuid import UUID

from api.domain.dtos.storage_settings_dto import AvailableStorageProviderDto
from api.domain.entities.storage_settings import StorageSettings
from api.domain.storage_scope import storage_tenant
from api.storage.plane import providers


class StorageSettingsRepository:
    async def configure_storage(self, setting, tenant_id=None):
        tenant = storage_tenant(tenant_id)
        payload = setting.model_dump(mode="json")
        if setting.provider == "s3":
            payload.update(azure_connection_string=None, azure_container_name=None)
        else:
            payload.update(aws_access_key=None, aws_secret_key=None, aws_bucket_name=None)
        result = await providers(tenant, "configure", body=payload)
        return UUID(result["id"])

    async def get_storages(self, tenant_id=None):
        rows = await providers(storage_tenant(tenant_id), "list")
        return [AvailableStorageProviderDto.model_validate(row) for row in rows]

    async def get_active_for_tenant(self, tenant_id):
        tenant = storage_tenant(tenant_id)
        rows = await providers(tenant, "active")
        if not rows:
            return None
        row = AvailableStorageProviderDto.model_validate(rows[0])
        return StorageSettings(id=UUID(row.id), tenant_id=tenant, provider=row.provider,
                               is_enabled=True, region=row.region, aws_access_key=row.aws_access_key,
                               aws_secret_key=row.aws_secret_key, aws_bucket_name=row.aws_bucket_name,
                               azure_connection_string=row.azure_connection_string,
                               azure_container_name=row.azure_container_name)

    async def single_or_none(self, *, tenant_id=None, id=None, provider=None, is_enabled=None):
        tenant = storage_tenant(tenant_id)
        if is_enabled is True:
            active = await self.get_active_for_tenant(tenant)
            if active is None or (id is not None and active.id != id):
                return None
            return active if provider is None or active.provider == provider else None
        for row in await self.get_storages(tenant):
            if (id is None or UUID(row.id) == id) and (provider is None or row.provider == provider):
                return StorageSettings(id=UUID(row.id), tenant_id=tenant, provider=row.provider,
                                       is_enabled=row.is_enabled, region=row.region)
        return None

    async def get_storage_by_provider(self, provider, tenant_id=None):
        return await self.single_or_none(provider=provider.value, tenant_id=storage_tenant(tenant_id))

    async def reset_storage(self, id, data, tenant_id=None):
        allowed = {"is_enabled", "updated_by_user_id", "aws_access_key", "aws_secret_key",
                   "aws_bucket_name", "azure_connection_string", "azure_container_name"}
        if set(data) - allowed or data.get("is_enabled") is not False or not data.get("updated_by_user_id"):
            raise ValueError("Invalid storage reset")
        await providers(storage_tenant(tenant_id), "reset", identifier=id, actor=data["updated_by_user_id"])
