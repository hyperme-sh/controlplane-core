from contextlib import asynccontextmanager
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.interfaces.api_controllers import audit_logs_endpoint, tenant_endpoint
from api.infrastructure.messaging import core_job_handlers, core_jobs
from api.domain.dtos.tenant_dto import UpdateTenantDto
from api.usecases.audit_logs_service import AuditLogsService
from controlplane_api.dtos.audit import AuditLogDto, DownloadAuditRequestDto
from controlplane_api.exceptions import InvalidOperationException


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_worker_claims_and_finishes_or_retries_in_its_transaction(monkeypatch, fails):
    row = dict(id=uuid4(), kind="audit-report", tenant_id=None, domain=None,
               requester_id=uuid4(), requester_tenant_id=None, audit_action="read", attempts=0)
    result = SimpleNamespace(mappings=lambda: SimpleNamespace(first=lambda: row))

    @asynccontextmanager
    async def transaction():
        yield session

    session = SimpleNamespace(begin_nested=transaction, execute=AsyncMock(side_effect=[result, None]))
    maker = SimpleNamespace(begin=transaction)
    execute_job = AsyncMock(side_effect=RuntimeError("report failure") if fails else None)
    monkeypatch.setattr(core_job_handlers, "handle_job", execute_job)
    scope = AsyncMock()
    monkeypatch.setattr(core_jobs, "set_current_tenant_id_guc", scope)

    assert await core_jobs.run_one_job(maker)
    assert "FOR UPDATE SKIP LOCKED" in str(session.execute.await_args_list[0].args[0])
    sql, arguments = session.execute.await_args_list[1].args
    assert ("UPDATE" if fails else "DELETE") in str(sql)
    assert arguments == {"id": row["id"]}
    scope.assert_awaited_once_with(session, None)
    execute_job.assert_awaited_once_with(session, core_jobs.Job(**row))


@pytest.mark.asyncio
async def test_delete_enqueues_both_domain_names_after_removing_tenant(monkeypatch):
    tenant = SimpleNamespace(id=uuid4(), subdomain="tenant.example", custom_domain="custom.example")
    service = SimpleNamespace(get_tenant_by_id=AsyncMock(return_value=tenant), delete_tenant=AsyncMock())

    @asynccontextmanager
    async def transaction():
        yield

    async def enqueue(kind, *, tenant_id, domain):
        service.delete_tenant.assert_awaited_once_with(tenant_id=str(tenant.id))
        assert kind == "remove-domain" and tenant_id == tenant.id
        assert domain in (tenant.subdomain, tenant.custom_domain)

    queue = AsyncMock(side_effect=enqueue)
    monkeypatch.setattr(tenant_endpoint, "get_db_session", lambda: SimpleNamespace(begin_nested=transaction))
    monkeypatch.setattr(tenant_endpoint, "enqueue_job", queue)
    assert await tenant_endpoint.delete_tenant(str(tenant.id), service=service, _bool=True) == 202
    assert queue.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("tenant_id", [None, uuid4()])
async def test_audit_report_enqueues_only_the_authenticated_scope(monkeypatch, tenant_id):
    user = SimpleNamespace(id=uuid4(), tenant_id=tenant_id)
    queue = AsyncMock()
    monkeypatch.setattr(audit_logs_endpoint, "enqueue_job", queue)
    await audit_logs_endpoint.download_audit_logs(
        DownloadAuditRequestDto(total_records=1, action="read"), user, _bool=True,
    )
    queue.assert_awaited_once_with("audit-report", tenant_id=tenant_id, requester_id=user.id, audit_action="read")


@pytest.mark.asyncio
async def test_audit_workbook_reads_off_the_http_loop_and_writes_literal_cells():
    from openpyxl import load_workbook

    http_thread = get_ident()

    def read(action, tenant_id):
        assert get_ident() != http_thread
        assert (action, tenant_id) == ("read", None)
        return [AuditLogDto(action="read", entity="=1+1")]

    service = AuditLogsService(SimpleNamespace(read_all_audit_logs=read), AsyncMock())
    with await service.build_audit_workbook("read", None) as attachment:
        workbook = load_workbook(attachment)
        try:
            entity = workbook["Audit Logs"]["E2"]
            assert entity.value == "=1+1" and entity.data_type == "s"
        finally:
            workbook.close()


@pytest.mark.asyncio
async def test_dns_verification_rejects_an_empty_domain_without_writing(monkeypatch):
    service = SimpleNamespace(
        get_tenant_by_id=AsyncMock(return_value=SimpleNamespace(custom_domain_status="failed")),
        update_tenant_fields=AsyncMock(),
    )
    queue = AsyncMock()
    monkeypatch.setattr(tenant_endpoint, "enqueue_job", queue)
    with pytest.raises(InvalidOperationException, match="custom domain is required"):
        await tenant_endpoint.update_tenant_dns_record(
            str(uuid4()), UpdateTenantDto(custom_domain=None), SimpleNamespace(id=uuid4()),
            tenant_service=service, _bool=True,
        )
    service.update_tenant_fields.assert_not_awaited()
    queue.assert_not_awaited()
