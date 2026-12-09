"""Create the pre-Alembic baseline schema on a brand-new, empty database.

The first Alembic revision only stamps the schema that the old Flyway
migrations V1..V17 created, so `alembic upgrade head` on an empty database
fails. On an empty database (no food_users and no alembic_version table)
this replays those baseline SQL files once, in one transaction, before
Alembic runs. Any existing database is left untouched."""

import logging
import re
from pathlib import Path

import asyncpg

logger = logging.getLogger(__name__)

BASELINE_DIR = Path(__file__).resolve().parents[2] / "alembic" / "flyway_baseline"


def _baseline_files(directory: Path = BASELINE_DIR) -> list[Path]:
    def version(path: Path) -> int:
        match = re.match(r"V(\d+)__", path.name)
        return int(match.group(1)) if match else -1

    files = sorted((p for p in directory.glob("V*__*.sql") if version(p) > 0), key=version)
    if [version(p) for p in files] != list(range(1, len(files) + 1)) or not files:
        raise RuntimeError(f"Baseline SQL files in {directory} are missing or out of sequence")
    return files


def _plain_dsn(asyncpg_dsn: str) -> str:
    return asyncpg_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)


async def bootstrap_if_empty(asyncpg_dsn: str, directory: Path = BASELINE_DIR) -> bool:
    """Return True when the baseline was applied, False when the database already had a schema."""
    connection = await asyncpg.connect(_plain_dsn(asyncpg_dsn))
    try:
        has_schema = await connection.fetchval(
            "SELECT to_regclass('public.food_users') IS NOT NULL OR to_regclass('public.alembic_version') IS NOT NULL"
        )
        if has_schema:
            return False
        files = _baseline_files(directory)
        async with connection.transaction():
            for path in files:
                await connection.execute(path.read_text(encoding="utf-8"))
        logger.info("Empty database: created the baseline schema from %d SQL files", len(files))
        return True
    finally:
        await connection.close()
