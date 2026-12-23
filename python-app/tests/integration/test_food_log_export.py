"""/export sends the user's own food log as an HTML file, without the model."""

from datetime import UTC, datetime, timedelta

import pytest

from app.config import get_settings
from app.db.base import session_scope
from app.db.models.entries import FoodEntry
from app.messaging import inbox_worker, ingress
from app.messaging.frontend_registry import FrontendRegistry
from app.messaging.inbound_message import InboundMessage
from app.repositories.food_user_repo import get_or_create_by_telegram_user_id
from app.repositories.food_user_repo import get_settings as get_user_settings
from app.services import food_log_export


def _entry(user_id: int, when: datetime, calories: int, text: str, deleted: bool = False) -> FoodEntry:
    now = datetime.now(UTC)
    return FoodEntry(
        user_id=user_id, original_message=text, eaten_at=when, calories=calories,
        nutrition_source="manual", confidence="high", created_at=now, deleted_at=now if deleted else None,
    )


@pytest.mark.asyncio
async def test_build_lists_daily_totals_and_meals_for_this_user_only():
    now = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
    async with session_scope() as session:
        user = await get_or_create_by_telegram_user_id(session, 701201, "Export", "Asia/Muscat")
        other = await get_or_create_by_telegram_user_id(session, 701202, "Other", "Asia/Muscat")
        settings = await get_user_settings(session, user.id)
        settings.calorie_target = 1600
        session.add(_entry(user.id, now - timedelta(hours=2), 130, "Latte"))
        session.add(_entry(user.id, now - timedelta(hours=1), 330, "Toast <b>with</b> eggs"))
        session.add(_entry(user.id, now - timedelta(days=1), 1800, "Biryani"))
        session.add(_entry(user.id, now - timedelta(hours=3), 999, "Deleted cake", deleted=True))
        session.add(_entry(other.id, now - timedelta(hours=1), 777, "Someone else's pizza"))
        await session.commit()

        filename, data = await food_log_export.build(session, user, now=now)
    html = data.decode("utf-8")
    assert filename == "food-log-2026-12-23.html"
    assert ">460<" in html and "1140 left" in html
    assert ">1800<" in html and "200 over" in html
    assert "Toast &lt;b&gt;with&lt;/b&gt; eggs" in html  # food text is escaped
    assert "Deleted cake" not in html
    assert "pizza" not in html
    assert "2 days logged, average 1130 kcal" in html


class FakeTelegram:
    def __init__(self):
        self.documents = []
        self.texts = []

    def provider(self):
        return "telegram"

    def enabled(self):
        return True

    def message_limit(self):
        return 4096

    async def send(self, conversation_id, text):
        self.texts.append(text)
        return "1"

    async def send_document(self, conversation_id, filename, data, caption=None):
        self.documents.append((conversation_id, filename, data))


@pytest.mark.asyncio
async def test_export_command_sends_a_file_without_calling_the_journal(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(type(settings), "allowed_telegram_user_id_set", property(lambda self: {"701203"}))

    class NoJournal:
        default_timezone = "Asia/Muscat"

        async def handle(self, *args, **kwargs):
            raise AssertionError("the model must not be called for /export")

    frontend = FakeTelegram()
    inbound = InboundMessage(
        provider="telegram", event_id="evt-export", user_id="701203", conversation_id="701203",
        display_name="Export", language_code="en", text="/export", caption=None,
    )
    async with session_scope() as session:
        await ingress.accept(session, inbound)
    assert await inbox_worker.process_one(inbox_worker.InboxWorkerDeps(journal=NoJournal(), frontends=FrontendRegistry([frontend])))
    assert len(frontend.documents) == 1
    conversation_id, filename, data = frontend.documents[0]
    assert conversation_id == "701203"
    assert filename.startswith("food-log-") and b"Food log" in data
