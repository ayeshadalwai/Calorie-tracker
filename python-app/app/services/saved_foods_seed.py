"""One-time import of a personal saved-foods list into food aliases.

The list is a CSV with columns name,kcal,serving that lives outside git
(SAVED_FOODS_FILE, default personal/my_foods.csv). On startup every row is
added for each bootstrap admin, unless that admin already has a saved food
with the same name: values the user has since corrected in chat always win.
A serving of exactly "100 g" or "100 ml" is stored as calories per 100 g;
anything else is a fixed calorie value for that serving."""

import csv
import logging
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.constraints import MAX_CALORIES, MAX_CALORIES_PER_100G, MAX_TEXT_CHARS
from app.repositories import food_alias_repo
from app.repositories.food_user_repo import get_or_create_by_telegram_user_id

logger = logging.getLogger(__name__)

_PER_100 = {"100 g", "100g", "100 ml", "100ml"}


@dataclass(frozen=True)
class SavedFood:
    name: str
    canonical_name: str
    fixed_calories: int | None
    calories_per_100g: int | None


def parse(path: Path) -> list[SavedFood]:
    foods: list[SavedFood] = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for line_no, row in enumerate(csv.DictReader(handle), start=2):
            name = (row.get("name") or "").strip()
            serving = (row.get("serving") or "").strip()
            try:
                kcal = int((row.get("kcal") or "").strip())
            except ValueError:
                logger.warning("Saved foods line %d skipped: kcal is not a whole number", line_no)
                continue
            if not name or len(name) > MAX_TEXT_CHARS:
                logger.warning("Saved foods line %d skipped: missing or too long name", line_no)
                continue
            if serving.lower() in _PER_100:
                if not 0 <= kcal <= MAX_CALORIES_PER_100G:
                    logger.warning("Saved foods line %d skipped: kcal out of range", line_no)
                    continue
                foods.append(SavedFood(name, name, None, kcal))
            else:
                if not 0 <= kcal <= MAX_CALORIES:
                    logger.warning("Saved foods line %d skipped: kcal out of range", line_no)
                    continue
                canonical = f"{name} ({serving})" if serving else name
                foods.append(SavedFood(name, canonical[:MAX_TEXT_CHARS], kcal, None))
    return foods


async def seed_for_telegram_user(
    session: AsyncSession, telegram_user_id: int, foods: list[SavedFood], default_timezone: str
) -> int:
    user = await get_or_create_by_telegram_user_id(session, telegram_user_id, None, default_timezone)
    added = 0
    for food in foods:
        if await food_alias_repo.find_by_user_and_alias_ignore_case(session, user, food.name) is not None:
            continue
        await food_alias_repo.upsert(
            session, user, food.name, food.canonical_name,
            calories_per_100g=food.calories_per_100g, fixed_calories=food.fixed_calories,
        )
        added += 1
    return added


async def seed_from_settings(settings) -> None:
    path = Path(settings.saved_foods_file) if settings.saved_foods_file else None
    if path is None or not path.is_file():
        return
    foods = parse(path)
    if not foods:
        return
    from app.db.base import get_session_factory

    for raw_id in sorted(settings.admin_telegram_user_id_set()):
        try:
            telegram_user_id = int(raw_id)
        except ValueError:
            continue
        async with get_session_factory()() as session:
            added = await seed_for_telegram_user(session, telegram_user_id, foods, settings.default_timezone)
            await session.commit()
        logger.info("Saved foods: added %d of %d for one admin user", added, len(foods))
