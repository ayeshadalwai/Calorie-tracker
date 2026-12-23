"""Old or failed turns must not leak into a new conversation.

Regression: a "I drank tea today" message that failed on one day was still in
memory, with the reply "please try again", two weeks later. The model then
logged the tea as today's meal alongside the user's new message."""

from datetime import UTC, datetime, timedelta

import pytest

from app.agent.journal_agent import JournalAgent
from app.db.base import session_scope
from app.db.models.conversation import ConversationMemory
from app.domain.agent_types import AgentExchange, AgentToolResult, ToolCall
from app.repositories import conversation_memory_repo
from app.repositories.food_user_repo import get_or_create_by_telegram_user_id
from app.services.conversation_memory_service import record_turn
from app.services.journal_application_service import unavailable
from app.services.journal_tool_executor import JournalToolExecutor


@pytest.mark.asyncio
async def test_memory_older_than_the_window_is_not_returned():
    async with session_scope() as session:
        user = await get_or_create_by_telegram_user_id(session, 701001, "Mem", "Asia/Muscat")
        old = datetime.now(UTC) - conversation_memory_repo.MAX_AGE - timedelta(minutes=5)
        session.add(ConversationMemory(user_id=user.id, role="user", content="I drank tea today", created_at=old))
        session.add(ConversationMemory(user_id=user.id, role="assistant", content="ok", created_at=old))
        await record_turn(session, user, "hello", "hi there")
        await session.commit()

        rows = await conversation_memory_repo.recent(session, user)
    assert [r.content for r in rows] == ["hello", "hi there"]


@pytest.mark.asyncio
async def test_failed_turns_are_not_recorded():
    async with session_scope() as session:
        user = await get_or_create_by_telegram_user_id(session, 701002, "Mem", "Asia/Muscat")
        await record_turn(session, user, "I drank one qatari tea today", unavailable(False))
        await record_turn(session, user, "ceai", unavailable(True))
        await session.commit()
        assert await conversation_memory_repo.recent(session, user) == []


def _exchange(name: str, data: dict) -> AgentExchange:
    return AgentExchange(ToolCall(id=name, name=name, arguments="{}"), AgentToolResult(True, "OK", data, None))


def test_fallback_receipt_does_not_offer_to_log_an_estimate_already_logged():
    agent = JournalAgent(model=None, tools=JournalToolExecutor(), max_tool_calls=10)
    exchanges = [
        _exchange("estimate_food", {"item": {"name": "Qatari tea", "totalCalories": 80}}),
        _exchange("apply_journal_actions", {
            "successful": 1, "undoAvailable": True,
            "results": [{"ok": True, "type": "CREATE", "description": "Qatari tea", "calories": 80}],
        }),
    ]
    receipt = agent._fallback_receipt(exchanges)
    assert "Logged: Qatari tea — 80 kcal." in receipt
    assert "Tell me if you want to log it" not in receipt

    only_estimate = agent._fallback_receipt(exchanges[:1])
    assert "Tell me if you want to log it" in only_estimate
