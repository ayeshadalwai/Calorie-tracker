"""Short meal names (2-4 words) for the weekly summary's top sources.

The full description stays in original_message; this is only a label."""

from alembic import op

revision = "c4d6e8f0a2b3"
down_revision = "b9d2e4f6a8c1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE food_entries ADD COLUMN IF NOT EXISTS short_name VARCHAR(60)")


def downgrade() -> None:
    op.execute("ALTER TABLE food_entries DROP COLUMN IF EXISTS short_name")
