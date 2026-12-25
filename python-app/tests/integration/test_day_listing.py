"""25 Dec: "what did I eat on 24 Dec" listed only 10 of 14 meals and no total."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.db.base import session_scope
from app.db.models.entries import FoodEntry
from app.domain.agent_types import AgentContext
from app.repositories.food_user_repo import get_or_create_by_telegram_user_id
from app.services.journal_tool_executor import JournalToolExecutor
from app.tools.journal_actions import apply_journal_actions, search_entries

MUSCAT = ZoneInfo("Asia/Muscat")
MEALS_24_DEC = [150, 320, 31, 130, 150, 30, 100, 72, 2, 148, 495, 342, 175, 186]  # 2,331 kcal


async def _user_with_24_dec(telegram_id):
    async with session_scope() as session:
        user = await get_or_create_by_telegram_user_id(session, telegram_id, "Day", "Asia/Muscat")
        for i, kcal in enumerate(MEALS_24_DEC):
            when = datetime(2026, 12, 24, 7, 0, tzinfo=MUSCAT) + timedelta(minutes=50 * i)
            session.add(FoodEntry(user_id=user.id, original_message=f"meal {i}", calories=kcal,
                                  eaten_at=when.astimezone(UTC), created_at=datetime.now(UTC)))
        session.add(FoodEntry(user_id=user.id, original_message="today's oats", calories=216,
                              eaten_at=datetime(2026, 12, 25, 9, tzinfo=MUSCAT).astimezone(UTC), created_at=datetime.now(UTC)))
        await session.commit()
        return user


def _context(user):
    return AgentContext(user=user, chat_id=str(user.telegram_user_id), message="x",
                        started_at=datetime(2026, 12, 25, 11, 12, tzinfo=UTC))


@pytest.mark.asyncio
async def test_a_past_day_lists_every_meal_with_its_total():
    user = await _user_with_24_dec(703001)
    async with session_scope() as session:
        result = await search_entries(JournalToolExecutor(), session, _context(user), {"date": "2026-12-24"}, [])
    assert len(result.data["entries"]) == 14
    assert "notShown" not in result.data
    total = result.data["today"]
    assert (total["date"], total["isToday"], total["calories"], total["entries"]) == ("2026-12-24", False, 2331, 14)


@pytest.mark.asyncio
async def test_several_days_get_one_total_each():
    user = await _user_with_24_dec(703002)
    async with session_scope() as session:
        result = await search_entries(JournalToolExecutor(), session, _context(user),
                                      {"fromDate": "2026-12-24", "toDate": "2026-12-25"}, [])
    assert [(d["date"], d["calories"]) for d in result.data["dayTotals"]] == [("2026-12-24", 2331), ("2026-12-25", 216)]


@pytest.mark.asyncio
async def test_more_than_fifty_meals_says_some_are_not_shown():
    async with session_scope() as session:
        user = await get_or_create_by_telegram_user_id(session, 703003, "Many", "Asia/Muscat")
        for i in range(55):
            session.add(FoodEntry(user_id=user.id, original_message=f"snack {i}", calories=10,
                                  eaten_at=datetime(2026, 12, 24, 6, tzinfo=MUSCAT).astimezone(UTC) + timedelta(minutes=i),
                                  created_at=datetime.now(UTC)))
        await session.commit()
        result = await search_entries(JournalToolExecutor(), session, _context(user), {"date": "2026-12-24"}, [])
    assert len(result.data["entries"]) == 50 and result.data["notShown"] == 5
    assert result.data["today"]["calories"] == 550  # the total still counts all 55


@pytest.mark.asyncio
async def test_logging_to_yesterday_shows_yesterdays_total():
    user = await _user_with_24_dec(703004)
    async with session_scope() as session:
        result = await apply_journal_actions(JournalToolExecutor(), session, _context(user),
                                             {"actions": [{"type": "CREATE", "description": "karak tea", "calories": 100, "date": "2026-12-24"}]}, [])
    total = result.data["today"]
    assert (total["date"], total["isToday"], total["calories"]) == ("2026-12-24", False, 2431)
