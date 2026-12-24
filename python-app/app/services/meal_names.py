"""Short names for meals logged before the model gave one (or whose
description changed). One small batched model call per run, only for meals
that have no name yet; calories and descriptions are never touched."""

import json
import logging
import re

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models.entries import FoodEntry
from app.integrations.http_response import request_bounded_json

logger = logging.getLogger(__name__)

BATCH = 40
PROMPT = (
    "Give each meal a short English name of 2-4 words naming the main dish, like 'Chicken pasta' or "
    "'Egg toast'. The same dish must always get the same name: reuse a name from the existing list when it fits. Leave out amounts, sizes, sides like cucumber, and meal times like lunch. "
    'Reply with JSON only: {"names": {"<id>": "<name>"}}.'
)


def fallback_name(description: str) -> str:
    """Used for display when a meal has no short name yet (no key, or the call failed)."""
    text = re.sub(r"^\s*(breakfast|lunch|dinner|snack|brunch)\s*[:\-]\s*", "", description or "", flags=re.IGNORECASE)
    text = re.split(r"[,;(:]", text, maxsplit=1)[0]
    words = text.split()[:4]
    return " ".join(words).capitalize() or "Meal"


async def fill_missing(session: AsyncSession, user_id: int, http: httpx.AsyncClient | None = None) -> int:
    settings = get_settings()
    if not settings.openai_api_key:
        return 0
    stmt = (
        select(FoodEntry)
        .where(FoodEntry.user_id == user_id, FoodEntry.short_name.is_(None), FoodEntry.deleted_at.is_(None))
        .order_by(FoodEntry.id)
        .limit(BATCH)
    )
    entries = list((await session.execute(stmt)).scalars().all())
    if not entries:
        return 0
    known = (await session.execute(
        select(FoodEntry.short_name).where(FoodEntry.user_id == user_id, FoodEntry.short_name.is_not(None)).distinct().limit(200)
    )).scalars().all()
    meals = "Existing names: " + (", ".join(known) or "none") + "\n\nMeals:\n" + "\n".join(f"{e.id}: {' '.join((e.original_message or '').split())[:300]}" for e in entries)
    body = {
        "model": settings.openai_model,
        "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": meals}],
        "response_format": {"type": "json_object"},
    }
    if settings.openai_reasoning_effort:
        body["reasoning_effort"] = settings.openai_reasoning_effort
    client = http or httpx.AsyncClient(base_url=settings.openai_base_url, timeout=30.0)
    try:
        payload = await request_bounded_json(
            client, "POST", "/chat/completions",
            headers={"Authorization": f"Bearer {settings.openai_api_key}"}, json=body,
        )
        names = json.loads(payload["choices"][0]["message"]["content"]).get("names", {})
    except Exception:
        logger.warning("Could not name meals; using a short form of the description", exc_info=True)
        return 0
    finally:
        if http is None:
            await client.aclose()
    named = 0
    for entry in entries:
        name = names.get(str(entry.id))
        if isinstance(name, str) and name.strip():
            entry.short_name = " ".join(name.split())[:60]
            named += 1
    await session.flush()
    return named
