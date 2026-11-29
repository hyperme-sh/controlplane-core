import asyncio
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from typing import List, Optional

from fastapi import UploadFile
from api.common.audit_logs_repository import AuditLogRepository
from controlplane_api.utils import get_logger
from controlplane_api.dtos.audit import AuditActionType, AuditLogDto, AuditLogListDto
from api.domain.interfaces.email_service import IEmailService
from api.interfaces.email_templates.download_template_html import download_template

logger = get_logger(__name__)
_report_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="core-audit-report")

class AuditLogsService:
    def __init__(self, audit_log_repository: AuditLogRepository, email_service: IEmailService):
        self.audit_log_repository: AuditLogRepository = audit_log_repository
        self.email_service: IEmailService = email_service

    async def read_audit_logs(self, tenant_id: Optional[str] = None, limit: int = 10, skip: int = 0, action: Optional[AuditActionType] = None) -> AuditLogListDto:
        return await self.audit_log_repository.list_audit_logs(tenant_id=tenant_id, limit=limit, skip=skip, action=action)


    async def generate_audit_logs_download(self, action: Optional[AuditActionType] = None, tenant_id: Optional[str] = None) -> List[AuditLogDto]:
        return await self.audit_log_repository.return_all_audit_logs(action=action, tenant_id=tenant_id)

    async def build_audit_workbook(self, action: AuditActionType | None, tenant_id: str | None) -> BytesIO:
        return await asyncio.get_running_loop().run_in_executor(
            _report_executor, self._build_audit_workbook, action, tenant_id,
        )

    def _build_audit_workbook(self, action: AuditActionType | None, tenant_id: str | None) -> BytesIO:
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell

        logs = self.audit_log_repository.read_all_audit_logs(action, tenant_id)
        workbook = Workbook(write_only=True)
        sheet = workbook.create_sheet("Audit Logs")
        sheet.append(["Timestamp", "Tenant", "User", "Action", "Entity", "Changes"])
        for log in logs:
            cells = []
            for value in (log.timestamp, log.tenant_id or "host", log.user_id, log.action, log.entity, str(log.changes)):
                cell = WriteOnlyCell(sheet, value=value)
                if isinstance(value, str):
                    cell.data_type = "s"
                cells.append(cell)
            sheet.append(cells)

        attachment = BytesIO()
        workbook.save(attachment)
        attachment.seek(0)
        return attachment

    async def create_audit_log(self, audit_log: AuditLogDto) -> None:
        await self.audit_log_repository.add_audit_log(audit_log)

    async def send_audit_log_report_via_email(self, to_email: str, first_name: str, attachment_data: BytesIO, attachment_filename: str) -> None:
        await self.email_service.send_email(
          to=to_email,
          subject="Audit Logs Report",
          body=download_template(user_first_name=first_name),
          type="html",
          attachments=[UploadFile(file=attachment_data, filename=attachment_filename)]
        )
