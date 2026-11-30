"""Menu items (dishes).

Guardrails (database-enforced):
  * prices are whole paise, 0 .. ₹10,000; prep time 1..180 minutes
  * name unique (case-insensitive) and non-empty
  * items are never deleted (orders point at them); set is_active = false instead

Prices: `price_paise` is the walk-in (counter) price. Swiggy and Zomato may charge
differently, so each has an OPTIONAL price; when empty, the walk-in price is used.
(Founder question 1a is still open; this works for either answer.)
"""

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Identity, Index, Integer, Text, func
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, TimestampMixin

MAX_ITEM_PRICE_PAISE = 1_000_000  # ₹10,000 per item: anything above is a typo


class MenuItem(TimestampMixin, Base):
    __tablename__ = "menu_items"
    __table_args__ = (
        CheckConstraint("length(trim(name)) BETWEEN 1 AND 80", name="name_length"),
        CheckConstraint(
            f"price_paise BETWEEN 0 AND {MAX_ITEM_PRICE_PAISE}", name="price_paise_range"
        ),
        CheckConstraint(
            f"swiggy_price_paise IS NULL OR "
            f"swiggy_price_paise BETWEEN 0 AND {MAX_ITEM_PRICE_PAISE}",
            name="swiggy_price_paise_range",
        ),
        CheckConstraint(
            f"zomato_price_paise IS NULL OR "
            f"zomato_price_paise BETWEEN 0 AND {MAX_ITEM_PRICE_PAISE}",
            name="zomato_price_paise_range",
        ),
        CheckConstraint("prep_minutes BETWEEN 1 AND 180", name="prep_minutes_range"),
        Index("uq_menu_items_name_lower", func.lower(sql_text("name")), unique=True),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # Walk-in / counter price
    price_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    # Optional platform prices; NULL means "same as walk-in"
    swiggy_price_paise: Mapped[int | None] = mapped_column(Integer)
    zomato_price_paise: Mapped[int | None] = mapped_column(Integer)
    # Typical cooking time; later learned from real kitchen data
    prep_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sql_text("true")
    )

    def price_for(self, source: str) -> int:
        """The price charged for this dish on a given channel."""
        if source == "swiggy" and self.swiggy_price_paise is not None:
            return self.swiggy_price_paise
        if source == "zomato" and self.zomato_price_paise is not None:
            return self.zomato_price_paise
        return self.price_paise
