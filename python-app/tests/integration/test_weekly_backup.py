"""Weekly CSV backup: content, summary, Sunday-10am-or-next-run timing, once only."""

import csv
import io
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.config import get_settings
from app.db.base import session_scope
from app.db.models.entries import FoodEntry, FoodItem
from app.messaging import inbox_worker, ingress
from app.messaging.frontend_registry import FrontendRegistry
from app.messaging.inbound_message import InboundMessage
from app.repositories import messaging_identity_repo
from app.repositories.food_user_repo import get_or_create_by_telegram_user_id
from app.services import weekly_backup

MUSCAT = ZoneInfo("Asia/Muscat")


def _local(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=MUSCAT)


def _entry(user_id, when, calories, text):
    return FoodEntry(user_id=user_id, original_message=text, eaten_at=when.astimezone(UTC), calories=calories,
                     nutrition_source="manual", confidence="high", created_at=datetime.now(UTC))


def test_latest_send_date_is_the_last_sunday_10am_that_has_passed():
    assert weekly_backup.latest_send_date(_local(2026, 12, 20, 9, 59)) == _local(2026, 12, 13, 0).date()
    assert weekly_backup.latest_send_date(_local(2026, 12, 20, 10, 0)) == _local(2026, 12, 20, 0).date()
    assert weekly_backup.latest_send_date(_local(2026, 12, 24, 9, 0)) == _local(2026, 12, 20, 0).date()


def test_time_of_day_periods():
    assert [weekly_backup._period(h) for h in (5, 10, 11, 15, 16, 20, 21, 23, 0, 4)] == [
        "morning", "morning", "midday", "midday", "evening", "evening", "night", "night", "night", "night"]


class FakeTelegram:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    def provider(self):
        return "telegram"

    def enabled(self):
        return True

    def message_limit(self):
        return 4096

    async def send(self, conversation_id, text):
        return "1"

    async def send_document(self, conversation_id, filename, data, caption=None, silent=False):
        if self.fail:
            raise RuntimeError("telegram down")
        self.sent.append({"chat": conversation_id, "filename": filename, "data": data, "caption": caption, "silent": silent})


async def _user_with_meals(telegram_id):
    async with session_scope() as session:
        user = await get_or_create_by_telegram_user_id(session, telegram_id, "Weekly", "Asia/Muscat")
        await messaging_identity_repo.ensure_route(session, user, "telegram", str(telegram_id))
        meal = _entry(user.id, _local(2026, 12, 14, 8), 300, "Latte and toast")
        meal.items = [FoodItem(name="Latte", calories=130), FoodItem(name="toast", calories=170)]
        session.add(meal)
        session.add(_entry(user.id, _local(2026, 12, 15, 9), 130, "lattes"))
        session.add(_entry(user.id, _local(2026, 12, 14, 19), 700, "=chicken kottu"))
        session.add(_entry(user.id, _local(2026, 12, 16, 13), 500, "Shawarma"))
        session.add(_entry(user.id, _local(2026, 12, 21, 9), 999, "After the week"))
        await session.commit()
        return user


@pytest.mark.asyncio
async def test_scheduled_backup_sends_once_silently_with_csv_and_summary():
    await _user_with_meals(701401)
    frontend = FakeTelegram()
    sunday_late = _local(2026, 12, 20, 18).astimezone(UTC)

    assert await weekly_backup.run_once(frontend, now=sunday_late) >= 1
    mine = [s for s in frontend.sent if s["chat"] == "701401"]
    assert len(mine) == 1 and mine[0]["silent"] is True
    assert mine[0]["filename"] == "calorie-log-2026-12-20.csv"

    rows = list(csv.reader(io.StringIO(mine[0]["data"].decode("utf-8-sig"))))
    assert rows[0] == ["date", "time", "food", "kcal"]
    assert ["2026-12-14", "19:00", "'=chicken kottu", "700"] in rows  # formula-safe
    assert len(rows) == 6  # header + every meal, including ones after the week

    caption = mine[0]["caption"]
    assert "13 Dec to 19 Dec: 3 of 7 days logged, average 543 kcal per logged day." in caption
    assert "the evening (4-9pm): 700 kcal, 43% of the week" in caption
    assert "Top sources: =chicken kottu 700, shawarma 500, latte 260 kcal." in caption

    await weekly_backup.run_once(frontend, now=sunday_late + timedelta(hours=1))
    assert len([s for s in frontend.sent if s["chat"] == "701401"]) == 1  # once per week


@pytest.mark.asyncio
async def test_failed_send_is_retried_next_tick():
    await _user_with_meals(701402)
    now = _local(2026, 12, 27, 11).astimezone(UTC)
    await weekly_backup.run_once(FakeTelegram(fail=True), now=now)
    working = FakeTelegram()
    await weekly_backup.run_once(working, now=now + timedelta(minutes=1))
    assert len([s for s in working.sent if s["chat"] == "701402"]) == 1


@pytest.mark.asyncio
async def test_weekly_command_sends_now_without_the_model(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(type(settings), "allowed_telegram_user_id_set", property(lambda self: {"701403"}))
    await _user_with_meals(701403)

    class NoJournal:
        default_timezone = "Asia/Muscat"

        async def handle(self, *args, **kwargs):
            raise AssertionError("no model call for /weekly")

    frontend = FakeTelegram()
    inbound = InboundMessage(provider="telegram", event_id="evt-weekly", user_id="701403", conversation_id="701403",
                             display_name="W", language_code="en", text="/weekly", caption=None)
    async with session_scope() as session:
        await ingress.accept(session, inbound)
    assert await inbox_worker.process_one(inbox_worker.InboxWorkerDeps(journal=NoJournal(), frontends=FrontendRegistry([frontend])))
    assert len(frontend.sent) == 1 and frontend.sent[0]["silent"] is False
    assert frontend.sent[0]["caption"].startswith("Backup: all your meals so far.")
