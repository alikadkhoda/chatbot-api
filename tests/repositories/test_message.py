from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.repositories.message import MessageRepository


@pytest.mark.asyncio
async def test_get_all_for_chat_applies_pagination_and_deterministic_ordering() -> None:
    session = Mock()
    result = Mock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)
    repository = MessageRepository(session=session)

    chat_id, user_id = uuid4(), uuid4()
    await repository.get_all_for_chat(
        chat_id=chat_id, user_id=user_id, limit=10, offset=20
    )

    stmt = session.execute.await_args.args[0]
    sql = str(stmt)
    params = set(stmt.compile().params.values())

    # ترتیب پایدار
    assert "messages.created_at ASC" in sql
    assert "messages.id ASC" in sql

    # صفحه‌بندی با مقادیر واقعی (نه فقط وجود کلمه)
    assert "LIMIT" in sql and "OFFSET" in sql
    assert 10 in params
    assert 20 in params

    # امنیت: فیلتر مالکیت
    assert "chats.user_id" in sql
    assert user_id in params
    assert chat_id in params


@pytest.mark.asyncio
async def test_get_all_for_chat_without_limit_remains_unpaginated() -> None:
    session = Mock()
    result = Mock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)
    repository = MessageRepository(session=session)

    await repository.get_all_for_chat(chat_id=uuid4(), user_id=uuid4())

    statement_text = str(session.execute.await_args.args[0])
    assert "LIMIT" not in statement_text
    assert "OFFSET" not in statement_text
