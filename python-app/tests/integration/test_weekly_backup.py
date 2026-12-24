"""Weekly CSV backup: content, summary, Sunday-10am-or-next-run timing, once only."""

import csv
import io
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.config import get_settings
from app.db.base import session_scope
from app.db.models.entries import FoodEntry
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

    async def send_document(self, conversation_id, filename, data, caption=None, silent=False, html=False):
        if self.fail:
            raise RuntimeError("telegram down")
        self.sent.append({"chat": conversation_id, "filename": filename, "data": data, "caption": caption, "silent": silent})


async def _user_with_meals(telegram_id):
    async with session_scope() as session:
        user = await get_or_create_by_telegram_user_id(session, telegram_id, "Weekly", "Asia/Muscat")
        await messaging_identity_repo.ensure_route(session, user, "telegram", str(telegram_id))
        session.add(_entry(user.id, _local(2026, 12, 14, 8), 300, "Latte and toast"))
        lattes = _entry(user.id, _local(2026, 12, 15, 9), 130, "two small lattes")
        lattes.short_name = "Lattes"
        session.add(lattes)
        latte = _entry(user.id, _local(2026, 12, 16, 22), 140, "latte, oat milk")
        latte.short_name = "latte"
        session.add(latte)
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

    caption = mine[0]["caption"]
    assert caption == (
        "<b>Your week: 13 to 19 Dec</b>\n"
        "<b>Logged:</b> 3 of 7 days\n"
        "<b>Average:</b> 590 kcal a day\n"
        "<b>Ate the most:</b> evening (4pm to 9pm)\n\n"
        "<b>Top sources</b>\n"
        "1. =chicken kottu\n"
        "2. Shawarma\n"
        "3. Latte and toast\n\n"
        "<i>The file has all your meals so far.</i>"
    )
    assert len(rows) == 7  # header + every meal, including ones after the week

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
    assert frontend.sent[0]["caption"].startswith("<b>Your week:")


def test_fallback_name_is_short():
    from app.services.meal_names import fallback_name
    assert fallback_name("lunch: medium plate with half cucumber, rice") == "Medium plate with half"
    assert fallback_name("chicken pasta, large serving (no cream)") == "Chicken pasta"


@pytest.mark.asyncio
async def test_top_sources_group_the_same_dish():
    entries = [FoodEntry(original_message="x", short_name=n, calories=c) for n, c in
               (("Latte", 130), ("lattes", 140), ("Rice and curry", 250), ("Egg toast", 200))]
    assert weekly_backup.top_sources(entries) == [("Latte", 270), ("Rice and curry", 250), ("Egg toast", 200)]


@pytest.mark.asyncio
async def test_old_meals_get_short_names_in_one_call(monkeypatch):
    import httpx

    from app.services import meal_names
    settings = get_settings()
    monkeypatch.setattr(settings, "openai_api_key", "test-key")
    async with session_scope() as session:
        user = await get_or_create_by_telegram_user_id(session, 701404, "Names", "Asia/Muscat")
        entry = _entry(user.id, _local(2026, 12, 23, 13), 600, "lunch: medium plate with half cucumber and rice and mom's chicken curry")
        session.add(entry)
        await session.flush()
        seen = []

        def reply(request):
            seen.append(request)
            import json as _json
            content = _json.dumps({"names": {str(entry.id): "Rice and chicken curry"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

        async with httpx.AsyncClient(base_url="https://api.test", transport=httpx.MockTransport(reply)) as http:
            assert await meal_names.fill_missing(session, user.id, http=http) == 1
        assert len(seen) == 1
        assert entry.short_name == "Rice and chicken curry"
        assert entry.calories == 600 and entry.original_message.startswith("lunch: medium plate")
