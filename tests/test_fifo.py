import sqlite3
from pathlib import Path

import pytest

from app.fifo import recalculate_fifo


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    schema_path = Path(__file__).parent.parent / "sql" / "schema.sql"
    with open(schema_path, encoding="utf-8") as f:
        conn.executescript(f.read())
    yield conn
    conn.close()


def seed_basic(db):
    cur = db.cursor()
    cur.execute("INSERT INTO products (id, sku, name) VALUES (1, 'A', 'Product A')")
    cur.execute("INSERT INTO products (id, sku, name) VALUES (2, 'B', 'Product B')")
    cur.execute("INSERT INTO marketplaces (id, code, name) VALUES (1, 'ozon', 'Ozon')")
    cur.execute("INSERT INTO marketplaces (id, code, name) VALUES (2, 'wb', 'Wildberries')")
    db.commit()


class TestFIFO:
    def test_fifo_basic_allocation(self, db):
        seed_basic(db)
        cur = db.cursor()
        cur.execute("INSERT INTO purchase_receipts (id, date, product_id, qty, price_kopecks, remaining_qty) VALUES (1, '2026-12-01', 1, 1, 80000, 1)")
        cur.execute("INSERT INTO purchase_receipts (id, date, product_id, qty, price_kopecks, remaining_qty) VALUES (2, '2026-12-03', 1, 3, 100000, 3)")
        cur.execute("INSERT INTO sales (id, date, marketplace_id, product_id, qty, price_kopecks) VALUES (1, '2026-12-05', 1, 1, 2, 150000)")
        db.commit()
        recalculate_fifo(db)
        cur.execute("SELECT * FROM fifo_allocations WHERE sale_id = 1 ORDER BY id")
        allocations = cur.fetchall()
        assert len(allocations) == 2
        assert allocations[0]["qty"] == 1 and allocations[0]["cost_kopecks"] == 80000
        assert allocations[1]["qty"] == 1 and allocations[1]["cost_kopecks"] == 100000
        assert sum(a["cost_kopecks"] for a in allocations) == 180000

    def test_fifo_recalculation_after_new_sale(self, db):
        seed_basic(db)
        cur = db.cursor()
        cur.execute("INSERT INTO purchase_receipts (id, date, product_id, qty, price_kopecks, remaining_qty) VALUES (1, '2026-12-01', 1, 3, 100000, 3)")
        cur.execute("INSERT INTO sales (id, date, marketplace_id, product_id, qty, price_kopecks) VALUES (1, '2026-12-05', 1, 1, 1, 150000)")
        db.commit()
        recalculate_fifo(db)
        cur.execute("SELECT remaining_qty FROM purchase_receipts WHERE id = 1")
        assert cur.fetchone()["remaining_qty"] == 2
        cur.execute("INSERT INTO sales (id, date, marketplace_id, product_id, qty, price_kopecks) VALUES (2, '2026-12-06', 1, 1, 2, 150000)")
        db.commit()
        recalculate_fifo(db)
        cur.execute("SELECT remaining_qty FROM purchase_receipts WHERE id = 1")
        assert cur.fetchone()["remaining_qty"] == 0

    def test_fifo_insufficient_stock_error(self, db):
        seed_basic(db)
        cur = db.cursor()
        cur.execute("INSERT INTO purchase_receipts (id, date, product_id, qty, price_kopecks, remaining_qty) VALUES (1, '2026-12-01', 1, 1, 80000, 1)")
        cur.execute("INSERT INTO sales (id, date, marketplace_id, product_id, qty, price_kopecks) VALUES (1, '2026-12-05', 1, 1, 2, 150000)")
        db.commit()
        with pytest.raises(ValueError):
            recalculate_fifo(db)

    def test_seed_control_numbers(self, db):
        seed_basic(db)
        cur = db.cursor()
        cur.execute("INSERT INTO purchase_receipts (id, date, product_id, qty, price_kopecks, remaining_qty) VALUES (1, '2026-12-01', 1, 1, 80000, 1), (2, '2026-12-03', 1, 3, 100000, 3), (3, '2026-12-04', 2, 5, 60000, 5)")
        cur.execute("INSERT INTO sales (id, date, marketplace_id, product_id, qty, price_kopecks) VALUES (1, '2026-12-05', 1, 1, 2, 150000), (2, '2026-12-06', 2, 1, 1, 150000), (3, '2026-12-07', 1, 2, 2, 120000)")
        cur.execute("INSERT INTO financial_operations (type, amount_kopecks, marketplace_id, product_id, sale_id, date) VALUES ('commission', 30000, 1, 1, 1, '2026-12-05'), ('logistics', 10000, 1, 1, 1, '2026-12-05'), ('ads', 15000, 1, 1, 1, '2026-12-05'), ('commission', 15000, 2, 1, 2, '2026-12-06'), ('logistics', 5000, 2, 1, 2, '2026-12-06'), ('ads', 10000, 2, 1, 2, '2026-12-06'), ('commission', 24000, 1, 2, 3, '2026-12-07'), ('logistics', 12000, 1, 2, 3, '2026-12-07'), ('ads', 8000, 1, 2, 3, '2026-12-07')")
        db.commit()
        recalculate_fifo(db)
        cur.execute("SELECT COALESCE(SUM(s.qty * s.price_kopecks), 0) AS revenue, COALESCE((SELECT SUM(cost_kopecks) FROM fifo_allocations), 0) AS cogs, COALESCE((SELECT SUM(amount_kopecks) FROM financial_operations WHERE type IN ('commission','logistics','ads')), 0) AS expenses FROM sales s")
        totals = cur.fetchone()
        assert totals["revenue"] == 690000
        assert totals["cogs"] == 400000
        assert totals["expenses"] == 129000
        assert (totals["revenue"] - totals["cogs"] - totals["expenses"]) == 161000
        cur.execute("SELECT COALESCE(SUM(remaining_qty * price_kopecks), 0) AS stock_value FROM purchase_receipts WHERE remaining_qty > 0")
        assert cur.fetchone()["stock_value"] == 280000
