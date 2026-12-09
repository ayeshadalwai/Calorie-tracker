"""Saved-foods import (personal CSV -> food aliases) and its use in the agent prompt."""

from pathlib import Path

import pytest

from app.agent.journal_agent import JournalAgent
from app.agent.openai_model_client import saved_foods_message
from app.db.base import session_scope
from app.domain.agent_types import AgentContext, AgentReply
from app.repositories import food_alias_repo
from app.repositories.food_user_repo import get_or_create_by_telegram_user_id
from app.services import saved_foods_seed
from app.services.journal_tool_executor import JournalToolExecutor


def _write_csv(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "my_foods.csv"
    path.write_text(body, encoding="utf-8")
    return path


def test_parse_fixed_per_100_and_bad_rows(tmp_path):
    path = _write_csv(
        tmp_path,
        "name,kcal,serving\n"
        "latte,130,210 ml lactose-free milk\n"
        "strawberries,32,100 g\n"
        "stevia,0,\n"
        "broken,abc,1 cup\n"
        ",50,no name\n"
        "too much,20000,1 bowl\n",
    )
    foods = saved_foods_seed.parse(path)
    assert [f.name for f in foods] == ["latte", "strawberries", "stevia"]
    latte, strawberries, stevia = foods
    assert latte.fixed_calories == 130 and latte.calories_per_100g is None
    assert latte.canonical_name == "latte (210 ml lactose-free milk)"
    assert strawberries.calories_per_100g == 32 and strawberries.fixed_calories is None
    assert stevia.fixed_calories == 0 and stevia.canonical_name == "stevia"


@pytest.mark.asyncio
async def test_seed_adds_missing_foods_and_never_overwrites_chat_corrections(tmp_path):
    foods = saved_foods_seed.parse(_write_csv(tmp_path, "name,kcal,serving\nlatte,130,1 cup\nroti,150,1 medium\n"))
    async with session_scope() as session:
        user = await get_or_create_by_telegram_user_id(session, 700901, "Seed", "Asia/Muscat")
        await food_alias_repo.upsert(session, user, "Roti", "my roti", fixed_calories=140)
        await session.commit()

        added = await saved_foods_seed.seed_for_telegram_user(session, 700901, foods, "Asia/Muscat")
        await session.commit()
        assert added == 1
        again = await saved_foods_seed.seed_for_telegram_user(session, 700901, foods, "Asia/Muscat")
        await session.commit()
        assert again == 0

        saved = {a.alias_lower: a for a in await food_alias_repo.list_by_user(session, user)}
    assert saved["latte"].fixed_calories == 130
    assert saved["roti"].fixed_calories == 140  # the value corrected in chat wins


def test_saved_foods_message_lists_values():
    class Food:
        def __init__(self, alias, canonical, fixed=None, per100=None):
            self.alias, self.canonical_name, self.fixed_calories, self.calories_per_100g = alias, canonical, fixed, per100

    text = saved_foods_message([Food("latte", "latte (1 cup)", fixed=130), Food("strawberries", "strawberries", per100=32)])
    assert "- latte = latte (1 cup): 130 kcal" in text
    assert "- strawberries: 32 kcal per 100 g/ml" in text
    assert "trusted nutrition" in text


@pytest.mark.asyncio
async def test_agent_passes_saved_foods_to_the_model():
    seen = {}

    class RecordingModel:
        async def next(self, context, memory, exchanges, feedback=None, saved_foods=None):
            seen["saved_foods"] = saved_foods
            return AgentReply("ok", [])

    async def saved(session, user):
        return ["latte"]

    agent = JournalAgent(RecordingModel(), JournalToolExecutor(), 5, saved_foods=saved)
    async with session_scope() as session:
        user = await get_or_create_by_telegram_user_id(session, 700902, "Seed", "Asia/Muscat")
        await session.commit()
        await agent.run(session, AgentContext(user=user, chat_id="1", message="hi"))
    assert seen["saved_foods"] == ["latte"]


@pytest.mark.asyncio
async def test_seed_from_settings_imports_for_each_admin(tmp_path):
    from app.config import Settings

    path = _write_csv(tmp_path, "name,kcal,serving\nkarak,185,1 large cup\n")
    settings = Settings(SAVED_FOODS_FILE=str(path), ADMIN_TELEGRAM_USER_IDS="700903, 700904")
    await saved_foods_seed.seed_from_settings(settings)
    async with session_scope() as session:
        for telegram_id in (700903, 700904):
            user = await get_or_create_by_telegram_user_id(session, telegram_id, None, "Asia/Muscat")
            names = [a.alias for a in await food_alias_repo.list_by_user(session, user)]
            assert names == ["karak"]


@pytest.mark.asyncio
async def test_seed_from_settings_ignores_a_missing_file(tmp_path):
    from app.config import Settings

    await saved_foods_seed.seed_from_settings(Settings(SAVED_FOODS_FILE=str(tmp_path / "nope.csv"), ADMIN_TELEGRAM_USER_IDS="1"))
