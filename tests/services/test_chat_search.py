from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.models.chat import Chat
from app.services.chat import ChatService


@pytest.mark.asyncio
async def test_get_chats_passes_search_to_repository() -> None:
    repository = Mock()
    repository.get_all_for_user = AsyncMock(return_value=[])
    service = ChatService(repository=repository)
    user_id = uuid4()

    result = await service.get_chats(user_id=user_id, search="fastapi")

    assert result == []
    repository.get_all_for_user.assert_awaited_once_with(
        user_id=user_id, search="fastapi", limit=50, offset=0
    )


@pytest.mark.asyncio
async def test_get_chats_maps_search_results() -> None:
    repository = Mock()
    user_id = uuid4()
    now = datetime.now(timezone.utc)
    chat = Chat(
        id=uuid4(),
        user_id=user_id,
        title="FastAPI project",
        created_at=now,
        updated_at=now,
    )
    repository.get_all_for_user = AsyncMock(return_value=[chat])
    service = ChatService(repository=repository)

    result = await service.get_chats(user_id=user_id, search="fast")

    assert len(result) == 1
    assert result[0].title == "FastAPI project"
    repository.get_all_for_user.assert_awaited_once_with(
        user_id=user_id, search="fast", limit=50, offset=0
    )
