from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import UploadFile
from starlette.datastructures import Headers

from app.exceptions.chat import ChatNotFoundError
from app.exceptions.file_upload import (
    FileTooLargeError,
    InvalidUploadedFileError,
    UnsupportedFileTypeError,
)
from app.services.file_upload import FileUploadService


def make_upload(
    filename: str = "notes.txt",
    content_type: str = "text/plain",
    data: bytes = b"hello",
) -> UploadFile:
    headers = Headers({"content-type": content_type})
    return UploadFile(
        filename=filename,
        file=BytesIO(data),
        headers=headers,
    )


def make_service(tmp_path: Path, *, max_size: int = 1024, chat_exists: bool = True):
    chat_repository = Mock()
    chat_repository.get_by_id_for_user = AsyncMock(
        return_value=object() if chat_exists else None
    )
    file_repository = Mock()
    file_repository.create = AsyncMock(side_effect=lambda item: item)
    file_repository.commit = AsyncMock()

    async def refresh(record):
        now = datetime.now(timezone.utc)
        record.created_at = now
        record.updated_at = now

    file_repository.refresh = AsyncMock(side_effect=refresh)
    file_repository.rollback = AsyncMock()
    service = FileUploadService(
        chat_repository=chat_repository,
        file_repository=file_repository,
        storage_dir=tmp_path,
        max_size_bytes=max_size,
    )
    return service, chat_repository, file_repository


@pytest.mark.asyncio
async def test_upload_persists_metadata_and_uses_server_generated_storage_key(tmp_path):
    service, chat_repository, file_repository = make_service(tmp_path)
    chat_id, user_id = uuid4(), uuid4()
    upload = make_upload(filename="../../notes.txt", data=b"hello file")

    result = await service.upload_file(chat_id=chat_id, user_id=user_id, file=upload)

    assert result.original_filename == "notes.txt"
    assert result.content_type == "text/plain"
    assert result.size_bytes == 10
    chat_repository.get_by_id_for_user.assert_awaited_once_with(
        chat_id=chat_id, user_id=user_id
    )
    file_repository.create.assert_awaited_once()
    record = file_repository.create.await_args.args[0]
    stored_path = tmp_path / record.storage_key
    assert stored_path.is_file()
    assert stored_path.read_bytes() == b"hello file"
    assert ".." not in record.storage_key
    file_repository.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_upload_rejects_unsupported_mime_type(tmp_path):
    service, _, file_repository = make_service(tmp_path)

    with pytest.raises(UnsupportedFileTypeError):
        await service.upload_file(
            chat_id=uuid4(),
            user_id=uuid4(),
            file=make_upload(content_type="application/x-msdownload"),
        )

    file_repository.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_upload_rejects_file_over_limit_and_cleans_partial_file(tmp_path):
    service, _, file_repository = make_service(tmp_path, max_size=4)

    with pytest.raises(FileTooLargeError):
        await service.upload_file(
            chat_id=uuid4(), user_id=uuid4(), file=make_upload(data=b"12345")
        )

    assert list(tmp_path.rglob("*.part")) == []
    assert not any(path.is_file() for path in tmp_path.rglob("*"))
    file_repository.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_upload_rejects_mismatched_file_signature(tmp_path):
    service, _, file_repository = make_service(tmp_path)

    with pytest.raises(InvalidUploadedFileError):
        await service.upload_file(
            chat_id=uuid4(),
            user_id=uuid4(),
            file=make_upload(
                filename="fake.pdf",
                content_type="application/pdf",
                data=b"not a pdf",
            ),
        )

    assert not any(path.is_file() for path in tmp_path.rglob("*"))
    file_repository.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_upload_rejects_chat_not_owned_by_user(tmp_path):
    service, _, file_repository = make_service(tmp_path, chat_exists=False)

    with pytest.raises(ChatNotFoundError):
        await service.upload_file(chat_id=uuid4(), user_id=uuid4(), file=make_upload())

    file_repository.create.assert_not_awaited()
    assert not any(path.is_file() for path in tmp_path.rglob("*"))


@pytest.mark.asyncio
async def test_upload_cleans_stored_file_when_database_commit_fails(tmp_path):
    service, _, file_repository = make_service(tmp_path)
    file_repository.commit.side_effect = RuntimeError("database unavailable")

    with pytest.raises(RuntimeError, match="database unavailable"):
        await service.upload_file(
            chat_id=uuid4(), user_id=uuid4(), file=make_upload(data=b"hello")
        )

    assert not any(path.is_file() for path in tmp_path.rglob("*"))
    file_repository.rollback.assert_awaited_once()
