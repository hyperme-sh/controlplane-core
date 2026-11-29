"""PostgreSQL queue for Core's credential-free background jobs."""

import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.infrastructure.persistence.db_session import get_db_session, reset_db_session, set_db_session
from api.infrastructure.persistence.tenant_guc import set_current_tenant_id_guc
from controlplane_api.dtos.audit import AuditActionType
from controlplane_api.utils import get_logger


logger = get_logger(__name__)
JobKind = Literal["add-domain", "remove-domain", "verify-dns", "audit-report"]


@dataclass(frozen=True)
class Job:
    id: UUID
    kind: JobKind
    tenant_id: UUID | None
    domain: str | None
    requester_id: UUID | None
    requester_tenant_id: UUID | None
    audit_action: AuditActionType | None
    attempts: int


async def enqueue_job(
    kind: JobKind, *, tenant_id: UUID | None, domain: str | None = None,
    requester_id: UUID | None = None, requester_tenant_id: UUID | None = None,
    audit_action: AuditActionType | None = None,
) -> None:
    await get_db_session().execute(text("""
        INSERT INTO controlplane_core.jobs
            (id, kind, tenant_id, domain, requester_id, requester_tenant_id, audit_action)
        VALUES (:id, :kind, :tenant_id, :domain, :requester_id, :requester_tenant_id, :audit_action)
    """), {
        "id": uuid4(), "kind": kind, "tenant_id": tenant_id, "domain": domain,
        "requester_id": requester_id, "requester_tenant_id": requester_tenant_id,
        "audit_action": audit_action,
    })


async def run_one_job(maker: async_sessionmaker[AsyncSession]) -> bool:
    from api.infrastructure.messaging.core_job_handlers import handle_job, mark_terminal_failure

    async with maker.begin() as session:
        result = await session.execute(text("""
            SELECT id, kind, tenant_id, domain, requester_id, requester_tenant_id, audit_action, attempts
            FROM controlplane_core.jobs
            WHERE attempts < 5 AND available_at <= statement_timestamp()
            ORDER BY available_at, created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
        """))
        row = result.mappings().first()
        if row is None:
            return False
        job = Job(**row)
        token = set_db_session(session)
        try:
            async with session.begin_nested(), asyncio.timeout(45):
                await set_current_tenant_id_guc(session, job.tenant_id)
                await handle_job(session, job)
        except Exception:
            logger.warning("Core job %s (%s) failed", job.id, job.kind)
            if job.attempts == 4 and job.kind == "verify-dns":
                await mark_terminal_failure(session, job)
            await session.execute(text("""
                UPDATE controlplane_core.jobs
                SET attempts = attempts + 1,
                    available_at = statement_timestamp() + interval '1 minute'
                WHERE id = :id
            """), {"id": job.id})
        else:
            await session.execute(text("DELETE FROM controlplane_core.jobs WHERE id = :id"), {"id": job.id})
        finally:
            reset_db_session(token)
    return True


async def _poll(maker: async_sessionmaker[AsyncSession]) -> None:
    while True:
        try:
            if await run_one_job(maker):
                continue
        except Exception:
            logger.warning("Unable to claim a Core job")
            await asyncio.sleep(10)
            continue
        await asyncio.sleep(1)


@asynccontextmanager
async def core_job_worker(maker: async_sessionmaker[AsyncSession]):
    task = asyncio.create_task(_poll(maker))
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
