from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.repositories.chat import ChatRepository


@pytest.mark.asyncio
async def test_get_all_for_user_applies_case_insensitive_title_search() -> None:
    session = Mock()
    result = Mock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)
    repository = ChatRepository(session=session)
    user_id = uuid4()

    await repository.get_all_for_user(user_id=user_id, search="FastAPI")

    statement = session.execute.await_args.args[0]
    statement_text = str(statement)

    assert "lower(chats.title) LIKE lower" in statement_text
    assert "chats.user_id" in statement_text
    assert "chats.created_at DESC" in statement_text
    assert "chats.id DESC" in statement_text


@pytest.mark.asyncio
async def test_get_all_for_user_without_search_keeps_list_behavior() -> None:
    session = Mock()
    result = Mock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)
    repository = ChatRepository(session=session)

    await repository.get_all_for_user(user_id=uuid4())

    statement_text = str(session.execute.await_args.args[0])

    assert "lower(chats.title) LIKE lower" not in statement_text
    assert "chats.user_id" in statement_text
    assert "chats.created_at DESC" in statement_text
    assert "chats.id DESC" in statement_text


@pytest.mark.asyncio
async def test_get_all_for_user_applies_limit_and_offset() -> None:
    session = Mock()
    result = Mock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)
    repository = ChatRepository(session=session)

    await repository.get_all_for_user(user_id=uuid4(), limit=10, offset=20)

    statement_text = str(session.execute.await_args.args[0])
    assert "LIMIT" in statement_text
    assert "OFFSET" in statement_text
