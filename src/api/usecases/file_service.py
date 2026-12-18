from api.infrastructure.externals.file_retrieval import FileRetrieval
from api.infrastructure.externals.file_upload import FileUpload


class FileService(FileUpload, FileRetrieval):


    async def get_file_url(self, file_key: str, *, tenant_id) -> str:
        return await self.generate_read_url(file_key, tenant_id=tenant_id)