from io import BytesIO
from typing import Literal

from openpyxl import Workbook
from sqlalchemy import or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.core.container import get_audit_logs_service, get_coolify_app_service, get_dns_resolver, get_user_service
from api.core.exceptions import InvalidCustomDomainException, UserNotFoundException
from api.domain.dtos.coolify_app_dto import UpdateDomainDto
from api.domain.dtos.user_dto import user_from_row
from api.domain.entities.tenant import Tenant
from api.infrastructure.messaging.core_jobs import Job
from api.infrastructure.persistence.tenant_guc import set_current_tenant_id_guc
from controlplane_api.config import settings
from controlplane_api.utils import get_host_main_domain_name, get_utc_now


async def _update_domain(domain: str, mode: Literal["add", "remove"]) -> None:
    if settings.coolify_enabled:
        service = get_coolify_app_service()
        if not await service.update_domain(UpdateDomainDto(domain=f"https://{domain}", mode=mode)):
            raise RuntimeError("Domain update failed")
        if not await service.restart_app():
            raise RuntimeError("Domain update restart failed")


async def handle_job(session: AsyncSession, job: Job) -> None:
    if job.kind == "audit-report":
        await _send_audit_report(job)
        return

    # Coolify replaces one application-wide list. Serialize its updates across replicas.
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext('controlplane_core.domains'))"))
    if job.kind == "remove-domain":
        await set_current_tenant_id_guc(session, None)
        current_owner = await session.scalar(select(Tenant.id).where(or_(
            Tenant.subdomain == job.domain,
            Tenant.custom_domain == job.domain,
        )).limit(1))
        if current_owner is None:
            await _update_domain(job.domain, "remove")
        return

    tenant = await session.scalar(select(Tenant).where(Tenant.id == job.tenant_id).with_for_update())
    if tenant is None:
        return
    if job.kind == "add-domain" and tenant.subdomain == job.domain:
        await _update_domain(job.domain, "add")
    if job.kind == "verify-dns" and tenant.custom_domain == job.domain and tenant.custom_domain_status != "active":
        await _verify_dns(session, tenant, job)


async def _verify_dns(session: AsyncSession, tenant: Tenant, job: Job) -> None:
    resolver = get_dns_resolver()
    target = get_host_main_domain_name()
    try:
        resolved = await resolver.resolve(hostname=job.domain, expected_target=target)
    except InvalidCustomDomainException:
        resolved = False
    if not resolved:
        tenant.custom_domain_status = "failed"
        return

    await _update_domain(job.domain, "add")
    tenant.custom_domain_status = "active"
    await session.flush()
    await set_current_tenant_id_guc(session, job.requester_tenant_id)
    try:
        requester = await get_user_service().get_user_by_id(str(job.requester_id))
    except UserNotFoundException:
        return
    await resolver.notify_dns_status(
        user_info=user_from_row(requester), hostname=job.domain, is_success=True,
        message=f"DNS for {job.domain} is pointing to {target}.",
    )


async def mark_terminal_failure(session: AsyncSession, job: Job) -> None:
    await set_current_tenant_id_guc(session, job.tenant_id)
    await session.execute(update(Tenant).where(
        Tenant.id == job.tenant_id,
        Tenant.custom_domain == job.domain,
        Tenant.custom_domain_status == "activation-progress",
    ).values(custom_domain_status="failed"))


async def _send_audit_report(job: Job) -> None:
    try:
        requester = await get_user_service().get_user_by_id(str(job.requester_id))
    except UserNotFoundException:
        return

    tenant = str(job.tenant_id) if job.tenant_id else None
    service = get_audit_logs_service()
    logs = await service.generate_audit_logs_download(action=job.audit_action, tenant_id=tenant)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Audit Logs"
    sheet.append(["Timestamp", "Tenant", "User", "Action", "Entity", "Changes"])
    for log in logs:
        sheet.append([log.timestamp, log.tenant_id or "host", log.user_id, log.action, log.entity, str(log.changes)])
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"

    with BytesIO() as attachment:
        workbook.save(attachment)
        attachment.seek(0)
        timestamp = get_utc_now().strftime("%Y-%m-%d_%H-%M-%S")
        await service.send_audit_log_report_via_email(
            to_email=requester.email, first_name=requester.first_name,
            attachment_data=attachment,
            attachment_filename=f"audit_logs_report_{tenant or 'host'}_{timestamp}.xlsx",
        )
