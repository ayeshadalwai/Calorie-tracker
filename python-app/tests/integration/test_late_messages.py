"""Messages picked up late (bot was off) are dated by when they were sent."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.db.base import session_scope
from app.db.models.messaging import MessagingInboxMessage
from app.messaging import ingress
from app.messaging.inbound_message import InboundMessage


def _inbound(event_id: str) -> InboundMessage:
    return InboundMessage(
        provider="telegram", event_id=event_id, user_id="701301", conversation_id="701301",
        display_name="Late", language_code="en", text="dinner was biryani", caption=None,
    )


def test_received_at_uses_send_time_only_when_plausible():
    now = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
    evening = now - timedelta(hours=13)
    assert ingress._received_at(evening, now) == evening
    assert ingress._received_at(evening.replace(tzinfo=None), now) == evening
    assert ingress._received_at(None, now) == now
    assert ingress._received_at(now + timedelta(minutes=5), now) == now  # future: distrust
    assert ingress._received_at(now - timedelta(days=4), now) == now - timedelta(days=4)  # kept by the relay over a weekend
    assert ingress._received_at(now - timedelta(days=11), now) == now  # implausibly old


@pytest.mark.asyncio
async def test_accept_stores_send_time_but_processes_now():
    sent = datetime.now(UTC) - timedelta(hours=13)
    async with session_scope() as session:
        assert await ingress.accept(session, _inbound("late-1"), sent_at=sent)
    async with session_scope() as session:
        row = (await session.execute(select(MessagingInboxMessage).where(MessagingInboxMessage.event_id == "late-1"))).scalar_one()
    assert abs((row.received_at - sent).total_seconds()) < 1
    assert row.next_attempt_at > sent + timedelta(hours=12)
