from app.models.uploaded_file import UploadedFile
from app.repositories.base import BaseRepository


class UploadedFileRepository(BaseRepository):
    async def create(self, uploaded_file: UploadedFile) -> UploadedFile:
        self.session.add(uploaded_file)
        await self.session.flush()
        return uploaded_file
