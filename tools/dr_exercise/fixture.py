"""Run in the exercise backend image, with a separate empty seed database."""

from decimal import Decimal
import json
import sys
from uuid import UUID

from sqlalchemy import select, text

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.holding import Holding
from app.models.user import User


def main(action: str) -> None:
    settings = get_settings()
    expected = {"seed": "seed", "verify": "drill"}[action]
    if (
        settings.APP_ENV != "p1"
        or settings.DB_NAME != expected
        or settings.DB_USER != "drill"
    ):
        raise ValueError("Not a P1 database")
    ids = json.load(sys.stdin)
    if set(ids) != {"a@example.com", "b@example.com"} or len(set(ids.values())) != 2:
        raise ValueError("Expected both identities")
    with SessionLocal() as session:
        if action == "verify":
            session.execute(text("SET TRANSACTION READ ONLY"))
        for letter, value in (("a", 11), ("b", 22)):
            email = letter + "@example.com"
            uid = UUID(ids[email])
            name = "Exercise " + letter.upper()
            if action == "seed":
                session.add(
                    User(
                        id=uid,
                        auth_provider="supabase",
                        auth_subject=str(uid),
                        email=email,
                        status="active",
                        locale="en",
                        base_currency="USD",
                        report_cadence="mwf",
                    )
                )
                session.flush()
                session.add(
                    Holding(
                        user_id=uid,
                        name=name,
                        currency="USD",
                        pricing_mode="manual",
                        shares=Decimal(value),
                        current_value=Decimal(value * 10),
                        position=1,
                    )
                )
            else:
                user = session.get(User, uid)
                holding = session.scalars(
                    select(Holding).where(Holding.user_id == uid)
                ).one()
                if (
                    not user
                    or user.auth_subject != str(uid)
                    or holding.name != name
                    or holding.shares != value
                    or holding.current_value != value * 10
                ):
                    raise ValueError("Witness mismatch")
        if action == "seed":
            session.commit()
    print(action, "two witnesses OK")


if __name__ == "__main__":
    main(sys.argv[1])
