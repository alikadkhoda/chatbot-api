from uuid import UUID

from fastapi import APIRouter, Depends, File, UploadFile, status

from app.dependencies.auth import get_current_active_user
from app.dependencies.services import get_file_upload_service
from app.models.user import User
from app.schemas.uploaded_file import UploadedFileRead
from app.services.file_upload import FileUploadService

router = APIRouter(prefix="/chats/{chat_id}/files", tags=["Files"])


@router.post("", response_model=UploadedFileRead, status_code=status.HTTP_201_CREATED)
async def upload_file(
    chat_id: UUID,
    file: UploadFile = File(...),
    service: FileUploadService = Depends(get_file_upload_service),
    current_user: User = Depends(get_current_active_user),
) -> UploadedFileRead:
    return await service.upload_file(
        chat_id=chat_id, user_id=current_user.id, file=file
    )
