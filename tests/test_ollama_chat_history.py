from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api.domain.dtos.ai_dto import AIHistoriesDto, AIHistoryDto
from api.infrastructure.externals.local_ai_model import OllamaChat


@pytest.mark.asyncio
async def test_typed_history_restores_the_exchange():
    row = AIHistoryDto(uid="1", query="question", response="answer", timestamp="now")
    service = SimpleNamespace(
        is_session_exists=AsyncMock(return_value=True),
        get_histories_by_session_id=AsyncMock(return_value=[AIHistoriesDto(id="1", histories=[row])]),
    )
    chat = SimpleNamespace(current_session="session", user_id="user", username="name", history=[])
    await OllamaChat.feed_previous_conversations(chat, service)
    assert [(msg.type, msg.content) for msg in chat.history] == [("human", "question"), ("ai", "answer")]
    service.get_histories_by_session_id.assert_awaited_once_with("user", "session")
