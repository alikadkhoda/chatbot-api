import codecs
from contextlib import suppress
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import UploadFile

from app.core.config import settings
from app.exceptions.chat import ChatNotFoundError
from app.exceptions.file_upload import (
    FileTooLargeError,
    InvalidUploadedFileError,
    UnsupportedFileTypeError,
)
from app.models.uploaded_file import UploadedFile
from app.repositories.chat import ChatRepository
from app.repositories.uploaded_file import UploadedFileRepository
from app.schemas.uploaded_file import UploadedFileRead

ALLOWED_CONTENT_TYPES = {
    "application/pdf",
    "image/jpeg",
    "image/png",
    "text/plain",
}
CHUNK_SIZE = 64 * 1024


def _sanitize_filename(filename: str | None) -> str:
    if not filename:
        raise InvalidUploadedFileError("A filename is required.")

    basename = filename.replace("\\", "/").rsplit("/", maxsplit=1)[-1]
    sanitized = "".join(char for char in basename if char.isprintable()).strip(" .")
    if not sanitized or sanitized in {".", ".."}:
        raise InvalidUploadedFileError("A valid filename is required.")

    return sanitized[:255]


def _validate_file_content(path: Path, content_type: str) -> None:
    with path.open("rb") as uploaded:
        first_bytes = uploaded.read(16)
        if not first_bytes:
            raise InvalidUploadedFileError("Empty files are not allowed.")

        if content_type == "application/pdf" and not first_bytes.startswith(b"%PDF-"):
            raise InvalidUploadedFileError()
        if content_type == "image/png" and not first_bytes.startswith(
            b"\x89PNG\r\n\x1a\n"
        ):
            raise InvalidUploadedFileError()
        if content_type == "image/jpeg" and not first_bytes.startswith(b"\xff\xd8\xff"):
            raise InvalidUploadedFileError()

        if content_type == "text/plain":
            decoder = codecs.getincrementaldecoder("utf-8")()
            if b"\x00" in first_bytes:
                raise InvalidUploadedFileError()
            try:
                decoder.decode(first_bytes)
                while chunk := uploaded.read(CHUNK_SIZE):
                    if b"\x00" in chunk:
                        raise InvalidUploadedFileError()
                    decoder.decode(chunk)
                decoder.decode(b"", final=True)
            except UnicodeDecodeError as exc:
                raise InvalidUploadedFileError() from exc


class FileUploadService:
    def __init__(
        self,
        chat_repository: ChatRepository,
        file_repository: UploadedFileRepository,
        storage_dir: Path | None = None,
        max_size_bytes: int | None = None,
    ) -> None:
        self.chat_repository = chat_repository
        self.file_repository = file_repository
        self.storage_dir = (storage_dir or settings.upload_dir).expanduser().resolve()
        self.max_size_bytes = max_size_bytes or settings.max_upload_size_bytes

    async def upload_file(
        self, *, chat_id: UUID, user_id: UUID, file: UploadFile
    ) -> UploadedFileRead:
        try:
            return await self._upload_file(chat_id=chat_id, user_id=user_id, file=file)
        finally:
            await file.close()

    async def _upload_file(
        self, *, chat_id: UUID, user_id: UUID, file: UploadFile
    ) -> UploadedFileRead:
        chat = await self.chat_repository.get_by_id_for_user(
            chat_id=chat_id, user_id=user_id
        )
        if chat is None:
            raise ChatNotFoundError()

        original_filename = _sanitize_filename(file.filename)
        content_type = (
            (file.content_type or "").split(";", maxsplit=1)[0].strip().lower()
        )
        if content_type not in ALLOWED_CONTENT_TYPES:
            raise UnsupportedFileTypeError()

        file_id = uuid4()
        relative_key = Path(str(user_id)) / str(chat_id) / str(file_id)
        target_path = (self.storage_dir / relative_key).resolve()
        if not target_path.is_relative_to(self.storage_dir):
            raise InvalidUploadedFileError()

        target_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = target_path.with_name(f".{file_id}.part")
        size_bytes = 0

        try:
            with temporary_path.open("xb") as destination:
                while chunk := await file.read(CHUNK_SIZE):
                    size_bytes += len(chunk)
                    if size_bytes > self.max_size_bytes:
                        raise FileTooLargeError()
                    destination.write(chunk)

            _validate_file_content(temporary_path, content_type)
            temporary_path.replace(target_path)

            record = UploadedFile(
                id=file_id,
                chat_id=chat_id,
                original_filename=original_filename,
                content_type=content_type,
                size_bytes=size_bytes,
                storage_key=relative_key.as_posix(),
            )
            await self.file_repository.create(record)
            await self.file_repository.commit()
            await self.file_repository.refresh(record)
            return UploadedFileRead.model_validate(record)
        except BaseException:
            with suppress(FileNotFoundError):
                temporary_path.unlink()
            with suppress(FileNotFoundError):
                target_path.unlink()
            with suppress(Exception):
                await self.file_repository.rollback()
            raise
