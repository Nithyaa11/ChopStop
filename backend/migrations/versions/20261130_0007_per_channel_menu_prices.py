"""per-channel menu prices (optional Swiggy and Zomato prices)

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-30

NULL means "same as the walk-in price". Same typo limits as price_paise.
Note: Alembic autogenerate does NOT detect CHECK constraints on existing tables, so
they are written here by hand (a test checks the limits are enforced).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAX_PRICE = 1_000_000  # ₹10,000, frozen copy (migrations never import app code)


def upgrade() -> None:
    for col in ("swiggy_price_paise", "zomato_price_paise"):
        op.add_column("menu_items", sa.Column(col, sa.Integer(), nullable=True))
        op.create_check_constraint(
            op.f(f"ck_menu_items_{col}_range"),
            "menu_items",
            f"{col} IS NULL OR {col} BETWEEN 0 AND {MAX_PRICE}",
        )


def downgrade() -> None:
    for col in ("zomato_price_paise", "swiggy_price_paise"):
        op.drop_constraint(op.f(f"ck_menu_items_{col}_range"), "menu_items", type_="check")
        op.drop_column("menu_items", col)
