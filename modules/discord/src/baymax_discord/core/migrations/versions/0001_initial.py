"""Initial schema: guild_configs and cog_toggles."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "guild_configs",
        sa.Column("guild_id", sa.String(32), primary_key=True),
        sa.Column("guild_name", sa.String(128), nullable=False, server_default=""),
        sa.Column("plan_tier", sa.String(32), nullable=False, server_default="unlocked"),
        sa.Column("locale", sa.String(16), nullable=False, server_default="en"),
        sa.Column("settings_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "cog_toggles",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("guild_id", sa.String(32), nullable=False, index=True),
        sa.Column("cog_name", sa.String(64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("config_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("guild_id", "cog_name", name="uq_guild_cog"),
    )


def downgrade() -> None:
    op.drop_table("cog_toggles")
    op.drop_table("guild_configs")
