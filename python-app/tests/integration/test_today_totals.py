"""Logging and plain meal listings carry today's total, computed in code."""

import json

import pytest

from app.db.base import session_scope
from app.domain.agent_types import AgentContext, ToolCall
from app.repositories.food_user_repo import get_or_create_by_telegram_user_id
from app.services.journal_tool_executor import JournalToolExecutor


def _call(name: str, **arguments) -> ToolCall:
    return ToolCall(id=name, name=name, arguments=json.dumps(arguments))


@pytest.mark.asyncio
async def test_log_and_list_return_todays_total_and_target_gap():
    executor = JournalToolExecutor()
    async with session_scope() as session:
        user = await get_or_create_by_telegram_user_id(session, 701101, "Totals", "Asia/Muscat")
        await session.commit()
        context = AgentContext(user=user, chat_id="1", message="log")

        logged = await executor.execute(session, context, _call("apply_journal_actions", actions=[
            {"type": "CREATE", "description": "latte", "calories": 130},
            {"type": "CREATE", "description": "toast with eggs", "calories": 330},
        ]), [])
        await session.commit()
        assert logged.data["today"]["calories"] == 460
        assert logged.data["today"]["isToday"] is True
        assert logged.data["today"]["entries"] == 2
        assert logged.data["today"]["target"] == "unset"
        assert "targetMinusCalories" not in logged.data["today"]

        await executor.execute(session, context, _call("update_settings", calorieTarget=1600), [])
        await session.commit()

        listed = await executor.execute(session, context, _call("search_entries"), [])
        assert len(listed.data["entries"]) == 2
        assert listed.data["today"]["calories"] == 460
        assert listed.data["today"]["targetMinusCalories"] == 1140

        filtered = await executor.execute(session, context, _call("search_entries", query="latte"), [])
        assert "today" not in filtered.data

        failed = await executor.execute(session, context, _call("apply_journal_actions", actions=[{"type": "BOGUS"}]), [])
        assert "today" not in failed.data


@pytest.mark.asyncio
async def test_a_message_sent_yesterday_reports_yesterdays_total_not_today():
    from datetime import UTC, datetime, timedelta

    executor = JournalToolExecutor()
    async with session_scope() as session:
        user = await get_or_create_by_telegram_user_id(session, 701102, "Late", "Asia/Muscat")
        await session.commit()
        sent = datetime.now(UTC) - timedelta(days=1)
        context = AgentContext(user=user, chat_id="1", message="dinner", started_at=sent)
        logged = await executor.execute(session, context, _call("apply_journal_actions", actions=[
            {"type": "CREATE", "description": "biryani", "calories": 650},
        ]), [])
        await session.commit()
    assert logged.data["today"]["isToday"] is False
    assert logged.data["today"]["calories"] == 650
