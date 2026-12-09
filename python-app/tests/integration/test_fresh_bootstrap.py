"""A brand-new empty database must reach Alembic head (first local run)."""

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

import asyncpg
import pytest

from app.config import get_settings
from app.db import fresh_bootstrap

APP_DIR = Path(__file__).resolve().parents[2]


def _dsn_for(database: str) -> str:
    base = get_settings().asyncpg_dsn
    return base.rsplit("/", 1)[0] + "/" + database


@pytest.mark.asyncio
async def test_empty_database_is_bootstrapped_then_migrates_to_head():
    name = f"fresh_{uuid.uuid4().hex[:10]}"
    admin = await asyncpg.connect(fresh_bootstrap._plain_dsn(get_settings().asyncpg_dsn))
    await admin.execute(f'CREATE DATABASE "{name}"')
    try:
        dsn = _dsn_for(name)
        assert await fresh_bootstrap.bootstrap_if_empty(dsn) is True
        assert await fresh_bootstrap.bootstrap_if_empty(dsn) is False  # second boot leaves it alone

        settings = get_settings()
        env = dict(os.environ, DATABASE_URL=settings.database_url.rsplit("/", 1)[0] + "/" + name)
        result = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=APP_DIR, env=env, capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, result.stderr[-2000:]

        conn = await asyncpg.connect(fresh_bootstrap._plain_dsn(dsn))
        try:
            assert await conn.fetchval("SELECT to_regclass('public.food_aliases') IS NOT NULL")
        finally:
            await conn.close()
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


@pytest.mark.asyncio
async def test_existing_database_is_left_untouched():
    assert await fresh_bootstrap.bootstrap_if_empty(get_settings().asyncpg_dsn) is False


def test_baseline_files_are_complete_and_ordered():
    names = [p.name.split("__")[0] for p in fresh_bootstrap._baseline_files()]
    assert names == [f"V{n}" for n in range(1, 18)]
