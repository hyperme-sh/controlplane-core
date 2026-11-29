from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, call
from uuid import uuid4

import pytest

from api.domain.dtos.tenant_dto import CreateTenantDto
from api.domain.enum.role import RoleType
from api.interfaces.api_controllers import tenant_endpoint
from controlplane_api.exceptions import InvalidOperationException
from controlplane_api.utils import get_host_main_domain_name


@pytest.mark.asyncio
@pytest.mark.parametrize("admin_creation_fails", [False, True])
async def test_tenant_create_handles_credentials_in_the_request(monkeypatch, admin_creation_fails):
    state = []

    @asynccontextmanager
    async def transaction():
        state.append("begin")
        try:
            yield
        except Exception:
            state.append("rollback")
            raise
        else:
            state.append("complete")

    request_tenant, new_tenant, admin_role = uuid4(), uuid4(), uuid4()
    session = SimpleNamespace(begin_nested=transaction, scalar=AsyncMock(return_value=str(request_tenant)))
    service = SimpleNamespace(create_tenant=AsyncMock(return_value=new_tenant))
    scope = AsyncMock()
    queue = AsyncMock()
    monkeypatch.setattr(tenant_endpoint, "get_db_session", lambda: session)
    monkeypatch.setattr(tenant_endpoint, "set_current_tenant_id_guc", scope)
    monkeypatch.setattr(tenant_endpoint, "enqueue_job", queue)

    async def create_role(role):
        assert role.tenant_id == str(new_tenant)
        return admin_role if role.name == RoleType.ADMIN else uuid4()

    async def create_admin(admin):
        assert state == ["begin"]
        scope.assert_awaited_once_with(session, new_tenant)
        assert admin.tenant_id == str(new_tenant)
        assert admin.role_id == str(admin_role)
        assert admin.password == data.admin_password
        if admin_creation_fails:
            raise InvalidOperationException("Admin creation refused")

    roles = SimpleNamespace(create_role=create_role, update_role=AsyncMock())
    users = SimpleNamespace(create_user=AsyncMock(side_effect=create_admin))
    subdomain = f"example-tenant.{get_host_main_domain_name()}"
    data = CreateTenantDto(
        name="Example Tenant", subdomain=subdomain, admin_email="admin@example.org",
        admin_password="request-only-password", first_name="Example", last_name="Admin", gender="other",
    )

    if admin_creation_fails:
        with pytest.raises(InvalidOperationException, match="Admin creation refused"):
            await tenant_endpoint.create_tenant(data, service=service, roles=roles, users=users, _bool=True)
        assert state == ["begin", "rollback"]
        queue.assert_not_awaited()
    else:
        result = await tenant_endpoint.create_tenant(data, service=service, roles=roles, users=users, _bool=True)
        assert result.id == str(new_tenant)
        assert state == ["begin", "complete"]
        assert scope.await_args_list == [call(session, new_tenant), call(session, request_tenant)]
        queue.assert_awaited_once_with("add-domain", tenant_id=new_tenant, domain=subdomain)

    users.create_user.assert_awaited_once()
