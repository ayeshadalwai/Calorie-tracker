"""Telegram long polling, the alternative to webhooks for running without a
public HTTPS address (a laptop, or a server with no domain).

Updates go through the same conversion and idempotent ingress as the
webhook, so a restart that re-reads unconfirmed updates cannot double-log."""

import asyncio
import logging

import httpx
from aiogram.types import Update

from app.config import Settings
from app.db.base import session_scope
from app.messaging import ingress
from app.telegram_bot.webhook_router import _to_inbound_message

logger = logging.getLogger(__name__)

LONG_POLL_SECONDS = 30
_RETRY_SECONDS = 5


async def _call(http: httpx.AsyncClient, token: str, method: str, **params) -> object:
    response = await http.post(f"https://api.telegram.org/bot{token}/{method}", json=params)
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram {method} failed")
    return payload.get("result")


async def handle_update(raw: dict) -> None:
    try:
        update = Update.model_validate(raw)
    except Exception:  # noqa: BLE001 -- untrusted update, must never stop polling
        logger.warning("Skipped malformed Telegram update")
        return
    inbound = _to_inbound_message(update)
    if inbound is None:
        return
    async with session_scope() as session:
        accepted = await ingress.accept(session, inbound, sent_at=update.message.date if update.message else None)
    logger.info("Telegram poll handled: event_id=%s accepted=%s", update.update_id, accepted)


async def run_forever(settings: Settings, stop_event: asyncio.Event, http: httpx.AsyncClient | None = None) -> None:
    token = settings.telegram_bot_token
    if not token:
        logger.warning("TELEGRAM_BOT_TOKEN is empty: Telegram polling not started")
        return
    client = http or httpx.AsyncClient(timeout=httpx.Timeout(connect=10.0, read=LONG_POLL_SECONDS + 15, write=10.0, pool=10.0))
    offset: int | None = None
    try:
        # A webhook and getUpdates cannot both be active; polling mode owns delivery.
        await _call(client, token, "deleteWebhook", drop_pending_updates=False)
        logger.info("Telegram polling started")
        while not stop_event.is_set():
            try:
                params: dict = {"timeout": LONG_POLL_SECONDS, "allowed_updates": ["message"]}
                if offset is not None:
                    params["offset"] = offset
                updates = await _call(client, token, "getUpdates", **params)
            except Exception:
                logger.warning("Telegram getUpdates failed; retrying", exc_info=True)
                await asyncio.sleep(_RETRY_SECONDS)
                continue
            for raw in updates or []:
                try:
                    await handle_update(raw)
                except Exception:
                    logger.exception("Telegram update could not be stored; will retry")
                    await asyncio.sleep(_RETRY_SECONDS)
                    break
                offset = int(raw["update_id"]) + 1
    finally:
        if http is None:
            await client.aclose()
