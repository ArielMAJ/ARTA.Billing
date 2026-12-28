"""dollars and one trial"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c3f1a7d20b46"
down_revision = "fefb650d902e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("subscriptions", "payments"):
        op.add_column(
            table,
            sa.Column("currency", sa.String(3), server_default="BRL", nullable=False),
        )
    op.add_column(
        "owners",
        sa.Column(
            "looks", postgresql.JSONB(), server_default=sa.text("'[]'"), nullable=False
        ),
    )
    op.create_table(
        "refused_trials",
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(length=16), nullable=False),
        sa.Column("plan", sa.String(length=40), nullable=True),
        sa.Column("refused_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["owners.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "reason"),
    )
    op.create_index("ix_refused_trials_owner_id", "refused_trials", ["owner_id"])


def downgrade() -> None:
    op.drop_table("refused_trials")
    op.drop_column("owners", "looks")
    for table in ("payments", "subscriptions"):
        op.drop_column(table, "currency")
