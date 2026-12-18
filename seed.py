"""Заполняет базу начальными данными из data/seed.json."""
from app.db import connection, init_db
from app.seeding import load_seed


def seed_database():
    init_db()
    with connection() as conn:
        try:
            load_seed(conn)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    print("Database seeded successfully!")


if __name__ == "__main__":
    seed_database()
