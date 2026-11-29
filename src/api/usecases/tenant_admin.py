from uuid import UUID

from api.common.seeder_utils import get_seed_roles
from api.domain.dtos.role_dto import CreateRoleDto, UpdateRoleDto
from api.domain.dtos.tenant_dto import CreateTenantDto
from api.domain.dtos.user_dto import CreateUserDto
from api.domain.enum.role import RoleType
from api.usecases.role_service import RoleService
from api.usecases.user_service import UserService


async def provision_tenant_admin(
    tenant_id: UUID,
    data: CreateTenantDto,
    *,
    roles: RoleService,
    users: UserService,
) -> None:
    """Seed the new tenant's roles and create its admin in the request transaction."""
    tenant = str(tenant_id)
    admin_role_id = None
    for role in get_seed_roles():
        role_data = CreateRoleDto(name=role.name, description=role.description, tenant_id=tenant)
        role_id = await roles.create_role(role_data)
        await roles.update_role(
            str(role_id), UpdateRoleDto(**role_data.model_dump(), permissions=role.permissions)
        )
        if role.name == RoleType.ADMIN:
            admin_role_id = str(role_id)

    if admin_role_id is None:
        raise RuntimeError("Tenant role defaults have no admin role")

    await users.create_user(CreateUserDto(
        email=data.admin_email,
        password=data.admin_password,
        first_name=data.first_name,
        last_name=data.last_name,
        gender=data.gender,
        tenant_id=tenant,
        role_id=admin_role_id,
    ))
