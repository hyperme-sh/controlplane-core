from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.interfaces.api_controllers import audit_logs_endpoint, tenant_endpoint
from api.infrastructure.messaging import core_job_handlers, core_jobs
from controlplane_api.dtos.audit import DownloadAuditRequestDto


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
