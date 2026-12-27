"""Create the tables and load data/ into them. Run with: python -m app.seed"""

import json
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema

from app.db import transaction
from app.models import SCHEMA, Base, Dish, Restaurant

DATA_DIR = Path(__file__).parent.parent / "data"


def upsert(session: Session, model: type[Base], filename: str) -> None:
    rows = json.loads((DATA_DIR / filename).read_text(encoding="utf-8"))
    table = model.__table__
    stmt = insert(table)
    new_values = {c.name: stmt.excluded[c.name] for c in table.columns if c.name != "id"}
    session.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=new_values), rows)


def seed() -> dict[str, int]:
    """Create missing tables, upsert the dataset, and return the row counts."""
    with transaction() as session:
        session.execute(CreateSchema(SCHEMA, if_not_exists=True))
        Base.metadata.create_all(session.connection())
        upsert(session, Restaurant, "restaurants.json")
        upsert(session, Dish, "dishes.json")
        return {
            model.__tablename__: session.scalar(select(func.count()).select_from(model))
            for model in (Restaurant, Dish)
        }


if __name__ == "__main__":
    for table_name, count in seed().items():
        print(f"{table_name}: {count}")
