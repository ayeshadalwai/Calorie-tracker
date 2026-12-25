"""25 Dec: a five-food message stopped at "tell me if you want to log it",
failed GPT calls dropped messages, and one reply came back doubled."""

import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.agent.journal_agent import JournalAgent, _drop_repeated_list
from app.agent.openai_model_client import AgentRetryLater
from app.db.base import session_scope
from app.db.models.entries import FoodEntry
from app.db.models.messaging import MessagingInboxMessage, MessagingOutboundMessage
from app.domain.agent_types import AgentContext, AgentReply, ToolCall
from app.messaging import inbox_worker, ingress
from app.messaging.frontend_registry import FrontendRegistry
from app.messaging.inbound_message import InboundMessage
from app.repositories.food_user_repo import get_or_create_by_telegram_user_id
from app.services.journal_tool_executor import JournalToolExecutor

FOODS = [("Chicken ramen, 1 bowl", 550, 90), ("Tempura sushi, 6 pieces", 180, 190),
         ("Chicken burger, a few bites", 80, 220), ("Large karak tea", 350, 53)]


def _call(i, tool, **args):
    return ToolCall(id=f"c{i}", name=tool, arguments=json.dumps(args))


class WastefulModel:
    """Searches (unavailable), estimates, and retries searches until the step
    limit, the way the bot behaved with web search missing. In the final
    save-only turn it logs everything with the estimates' quoteIds."""

    def __init__(self):
        plan = [_call(0, "find_past_foods", names=[f[0] for f in FOODS])]
        for i, (name, grams, per100) in enumerate(FOODS):
            plan.append(_call(10 + i, "search_web", query=f"{name} calories"))
            plan.append(_call(20 + i, "estimate_food", name=name, grams=grams, caloriesPer100g=per100))
        plan += [_call(30 + i, "search_web", query="retry") for i in range(5)]
        self.plan = plan
        self.final_calls = 0

    async def next(self, context, memory, exchanges, feedback=None, final_save=False, **kwargs):
        if final_save:
            self.final_calls += 1
            quotes = [e.result.data["quoteId"] for e in exchanges if e.call.name == "estimate_food" and e.result.ok]
            actions = [{"type": "CREATE", "quoteId": q, "date": "2026-12-24"} for q in quotes]
            return AgentReply(None, [_call(99, "apply_journal_actions", actions=actions)])
        step = len(exchanges)
        return AgentReply(None, [self.plan[step]]) if step < len(self.plan) else AgentReply("done", [])


@pytest.mark.asyncio
async def test_running_out_of_steps_still_logs_every_food_once_on_the_right_day():
    model = WastefulModel()
    agent = JournalAgent(model, JournalToolExecutor(), max_tool_calls=10)
    async with session_scope() as session:
        user = await get_or_create_by_telegram_user_id(session, 702001, "Missed", "Asia/Muscat")
        await session.commit()
        context = AgentContext(user=user, chat_id="702001", message="For yesterday (24 Dec), add ramen, sushi, burger, karak tea",
                               started_at=datetime(2026, 12, 25, 10, 6, tzinfo=UTC))
        reply = await agent.run(session, context)
        await session.commit()

    assert model.final_calls == 1
    assert "Tell me if you want to log it" not in reply
    assert reply.count("Logged:") == 4
    async with session_scope() as session:
        rows = (await session.execute(select(FoodEntry).where(FoodEntry.user_id == user.id))).scalars().all()
    assert len(rows) == 4
    muscat = ZoneInfo("Asia/Muscat")
    assert {r.eaten_at.astimezone(muscat).date().isoformat() for r in rows} == {"2026-12-24"}


def test_a_receipt_written_twice_is_sent_once():
    doubled = ("Strawberries: 24 kcal\nLatte: 159 kcal\nToday: 381 kcal. I used your saved values.\n"
               "Strawberries: 24 kcal (using your saved value)\nLatte: 159 kcal\nToday: 381 kcal")
    assert _drop_repeated_list(doubled) == "Strawberries: 24 kcal\nLatte: 159 kcal\nToday: 381 kcal. I used your saved values."
    single = "Latte: 130 kcal\nLatte: 130 kcal\nToday: 260 kcal"
    assert _drop_repeated_list(single) == single  # two real lattes stay


@pytest.mark.asyncio
async def test_find_past_foods_returns_earlier_calories():
    from app.tools.journal_actions import find_past_foods

    async with session_scope() as session:
        user = await get_or_create_by_telegram_user_id(session, 702002, "Past", "Asia/Muscat")
        session.add(FoodEntry(user_id=user.id, original_message="Large karak tea", calories=180,
                              eaten_at=datetime(2026, 12, 20, 8, tzinfo=UTC), created_at=datetime.now(UTC)))
        await session.flush()
        context = AgentContext(user=user, chat_id="702002", message="x")
        result = await find_past_foods(JournalToolExecutor(), session, context, {"names": ["karak tea", "ramen"]}, [])
    foods = {f["name"]: f["matches"] for f in result.data["foods"]}
    assert foods["karak tea"][0]["calories"] == 180
    assert foods["ramen"] == []


class Unreachable:
    default_timezone = "Asia/Muscat"

    async def handle(self, *args, **kwargs):
        raise AgentRetryLater("GPT down")


class FakeTelegram:
    def provider(self):
        return "telegram"

    def enabled(self):
        return True


@pytest.mark.asyncio
async def test_message_is_kept_and_retried_when_gpt_is_unreachable(monkeypatch):
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(type(settings), "allowed_telegram_user_id_set", property(lambda self: {"702003"}))
    deps = inbox_worker.InboxWorkerDeps(journal=Unreachable(), frontends=FrontendRegistry([FakeTelegram()]))
    inbound = InboundMessage(provider="telegram", event_id="evt-retry-702003", user_id="702003", conversation_id="702003",
                             display_name="R", language_code="en", text="i had ramen", caption=None)
    async with session_scope() as session:
        await ingress.accept(session, inbound)

    async def row():
        async with session_scope() as session:
            return (await session.execute(select(MessagingInboxMessage).where(MessagingInboxMessage.event_id == "evt-retry-702003"))).scalar_one()

    async def replies():
        async with session_scope() as session:
            rows = (await session.execute(select(MessagingOutboundMessage).where(MessagingOutboundMessage.conversation_id == "702003"))).scalars().all()
            return [r.text for r in rows]

    assert await inbox_worker.process_one(deps)
    first = await row()
    assert first.status == "PENDING" and first.attempts == 1
    wait = first.next_attempt_at.replace(tzinfo=UTC) - datetime.now(UTC).replace(tzinfo=UTC)
    assert timedelta(minutes=4) < wait <= timedelta(minutes=5)
    assert await replies() == []  # no "cannot process" reply

    for _ in range(2):  # pretend the waits have passed
        async with session_scope() as session:
            r = await session.get(MessagingInboxMessage, first.id)
            r.next_attempt_at = r.next_attempt_at - timedelta(hours=1)
            await session.commit()
        assert await inbox_worker.process_one(deps)
    last = await row()
    assert last.status == "COMPLETED"
    assert await replies() == [inbox_worker.NOT_LOGGED_REPLY]
