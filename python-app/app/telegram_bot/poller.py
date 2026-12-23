"""Telegram long polling, the alternative to webhooks for running without a
public HTTPS address (a laptop, or a server with no domain), and relay mode,
which collects messages that a Cloudflare Worker kept while the laptop was off.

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
            except Exception:  # network blips must not stop the bot
                logger.warning("Telegram getUpdates failed; retrying", exc_info=True)
                await asyncio.sleep(_RETRY_SECONDS)
                continue
            for raw in updates or []:
                try:
                    await handle_update(raw)
                except Exception:  # e.g. database briefly down; Telegram will resend
                    logger.exception("Telegram update could not be stored; will retry")
                    await asyncio.sleep(_RETRY_SECONDS)
                    break
                offset = int(raw["update_id"]) + 1
    finally:
        if http is None:
            await client.aclose()


RELAY_POLL_SECONDS = 5


async def run_relay(settings: Settings, stop_event: asyncio.Event, http: httpx.AsyncClient | None = None) -> None:
    """Collect messages from the Cloudflare relay (cloudflare/worker.js).

    Telegram delivers to the relay by webhook, so this points the webhook there
    on start. Each update is stored through the same idempotent ingress (keyed on
    update_id) before it is acknowledged, so a crash between the two can only
    re-fetch, never lose or double-log. Messages keep their Telegram send time."""
    token = settings.telegram_bot_token
    base = settings.relay_url.strip().rstrip("/")
    if not token or not base.startswith("https://") or not settings.relay_password or not settings.telegram_webhook_secret:
        logger.error("Relay mode needs TELEGRAM_BOT_TOKEN, an https RELAY_URL, RELAY_PASSWORD and TELEGRAM_WEBHOOK_SECRET")
        return
    client = http or httpx.AsyncClient(timeout=httpx.Timeout(connect=10.0, read=30.0, write=10.0, pool=10.0))
    auth = {"Authorization": f"Bearer {settings.relay_password}"}
    try:
        while not stop_event.is_set():
            try:
                await _call(
                    client, token, "setWebhook", url=f"{base}/telegram",
                    secret_token=settings.telegram_webhook_secret, allowed_updates=["message"],
                )
                break
            except Exception:  # offline at start; keep trying
                logger.warning("Could not point Telegram at the relay; retrying", exc_info=True)
                await asyncio.sleep(_RETRY_SECONDS)
        logger.info("Telegram relay collection started")
        while not stop_event.is_set():
            try:
                response = await client.get(f"{base}/updates", headers=auth)
                response.raise_for_status()
                updates = response.json().get("result") or []
            except Exception:  # network blips must not stop the bot
                logger.warning("Relay collect failed; retrying", exc_info=True)
                await asyncio.sleep(_RETRY_SECONDS)
                continue
            stored_up_to: int | None = None
            for raw in updates:
                try:
                    update_id = int(raw["update_id"])
                    await handle_update(raw)
                except Exception:  # keep it in the relay and retry later
                    logger.exception("Relay update could not be stored; will retry")
                    break
                stored_up_to = update_id
            if stored_up_to is not None:
                try:
                    (await client.post(f"{base}/ack", headers=auth, json={"up_to": stored_up_to})).raise_for_status()
                except Exception:  # re-fetched next time; ingress ignores duplicates
                    logger.warning("Relay acknowledge failed", exc_info=True)
            if len(updates) < 50:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=RELAY_POLL_SECONDS)
                except TimeoutError:
                    pass
    finally:
        if http is None:
            await client.aclose()
