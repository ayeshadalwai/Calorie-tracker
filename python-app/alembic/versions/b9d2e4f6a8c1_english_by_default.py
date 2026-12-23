"""Make English the default language for fixed-text replies (slash commands, fallbacks).

The upstream bot defaulted every user to Romanian and never changed it, so
commands such as /help or /today answered in Romanian."""

from alembic import op

revision = "b9d2e4f6a8c1"
down_revision = "f1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE user_settings ALTER COLUMN preferred_language SET DEFAULT 'en'")
    op.execute("UPDATE user_settings SET preferred_language = 'en' WHERE preferred_language = 'ro'")


def downgrade() -> None:
    op.execute("ALTER TABLE user_settings ALTER COLUMN preferred_language SET DEFAULT 'ro'")
