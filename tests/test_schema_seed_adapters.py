"""Схема БД, загрузка seed, mock-адаптеры, скрипт seed.py, подключение к БД."""
import json
import sqlite3

import pytest

import seed as seed_script
from app import db as app_db
from app.adapters import MarketplaceAdapter, OzonAdapter, WBAdapter
from app.reports import get_summary
from app.seeding import CLEAR_ORDER, load_seed

EXPECTED_TABLES = {"products", "marketplaces", "product_marketplace_ids", "purchase_receipts", "sales", "returns",
                   "fifo_allocations", "financial_operations", "raw_events", "sync_runs"}
MONEY_COLUMNS = {("purchase_receipts", "price_kopecks"), ("sales", "price_kopecks"), ("fifo_allocations", "cost_kopecks"),
                 ("financial_operations", "amount_kopecks")}
EXPECTED_FKS = {("fifo_allocations", "sales"), ("fifo_allocations", "purchase_receipts"), ("financial_operations", "sales"),
                ("financial_operations", "marketplaces"), ("financial_operations", "products"), ("purchase_receipts", "products"),
                ("sales", "products"), ("sales", "marketplaces"), ("returns", "sales"), ("product_marketplace_ids", "products"),
                ("product_marketplace_ids", "marketplaces")}


# ---------- схема ----------

def _tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def test_schema_has_documented_tables(db):
    assert _tables(db) == EXPECTED_TABLES


def test_money_columns_are_integers_and_no_real_columns_exist(db):
    for table in EXPECTED_TABLES:
        for col in db.execute(f"PRAGMA table_info({table})"):
            assert col["type"].upper() != "REAL", (table, col["name"])
            if (table, col["name"]) in MONEY_COLUMNS:
                assert col["type"].upper() == "INTEGER"


def test_documented_foreign_keys_exist(db):
    found = {(t, fk["table"]) for t in EXPECTED_TABLES for fk in db.execute(f"PRAGMA foreign_key_list({t})")}
    assert EXPECTED_FKS <= found


def test_foreign_keys_are_enforced(db, ledger):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO sales (date, marketplace_id, product_id, qty, price_kopecks) VALUES ('2026-12-01', 99, 1, 1, 1)")


def test_report_indexes_exist_and_are_used(db):
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"idx_sales_date", "idx_sales_product_date", "idx_fifo_sale", "idx_finops_date", "idx_finops_sale", "idx_finops_product"} <= names
    plan = db.execute(
        "EXPLAIN QUERY PLAN SELECT SUM(amount_kopecks) FROM financial_operations WHERE product_id = 1 AND type IN ('commission')"
    ).fetchall()
    assert any("idx_finops_product" in row[3] for row in plan)       # без индекса был бы полный просмотр таблицы


def test_marketplace_ids_are_unique_per_marketplace(db, ledger):
    db.execute("INSERT INTO product_marketplace_ids (product_id, marketplace_id, external_sku) VALUES (1, 1, 'oz-1')")
    db.execute("INSERT INTO product_marketplace_ids (product_id, marketplace_id, external_sku) VALUES (1, 2, 'oz-1')")   # другая площадка
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO product_marketplace_ids (product_id, marketplace_id, external_sku) VALUES (2, 1, 'oz-1')")


# ---------- seed ----------

def test_clear_order_covers_every_table(db):
    """Добавили таблицу в схему и забыли про seeding.CLEAR_ORDER: этот тест упадёт."""
    assert set(CLEAR_ORDER) == _tables(db)


def test_load_seed_is_repeatable(seeded):
    first = get_summary(seeded)
    load_seed(seeded)
    seeded.commit()
    assert get_summary(seeded) == first
    assert seeded.execute("SELECT COUNT(*) FROM sales").fetchone()[0] == 3
    assert seeded.execute("SELECT COUNT(*) FROM financial_operations").fetchone()[0] == 9


def test_load_seed_missing_file(db, tmp_path):
    with pytest.raises(FileNotFoundError):
        load_seed(db, tmp_path / "nope.json")


def _write_seed(tmp_path, **override):
    data = {"products": [{"sku": "A", "name": "A"}], "marketplaces": [{"code": "ozon", "name": "Ozon"}, {"code": "wb", "name": "WB"}],
            "receipts": [{"date": "2026-12-01", "product_sku": "A", "qty": 4, "price_kopecks": 100}], "sales": [], "expenses": []}
    data.update(override)
    path = tmp_path / "s.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_seed_expense_without_matching_sale_is_skipped(db, tmp_path):
    path = _write_seed(tmp_path, expenses=[{"marketplace_code": "wb", "product_sku": "A", "commission_kopecks": 500}])
    load_seed(db, path)
    assert db.execute("SELECT COUNT(*) FROM financial_operations").fetchone()[0] == 0


def test_seed_expense_without_date_attaches_to_first_sale_of_pair(db, tmp_path):
    sales = [{"date": "2026-12-09", "marketplace_code": "ozon", "product_sku": "A", "qty": 1, "price_kopecks": 1000},
             {"date": "2026-12-05", "marketplace_code": "ozon", "product_sku": "A", "qty": 1, "price_kopecks": 1000}]
    path = _write_seed(tmp_path, sales=sales, expenses=[{"marketplace_code": "ozon", "product_sku": "A", "ads_kopecks": 40}])
    load_seed(db, path)
    row = db.execute("SELECT fo.date, fo.amount_kopecks, s.date AS sale_date FROM financial_operations fo JOIN sales s ON s.id = fo.sale_id").fetchone()
    assert (row["date"], row["sale_date"], row["amount_kopecks"]) == ("2026-12-05", "2026-12-05", 40)


# ---------- адаптеры (mock) ----------

@pytest.mark.parametrize("adapter,prefix,id_key", [(OzonAdapter(), "OZ-", "sku"), (WBAdapter(), "WB-", "nm_id")])
def test_mock_adapters_return_well_formed_events(adapter, prefix, id_key):
    events = adapter.fetch("2026-12-01", "2026-12-31")
    assert events and isinstance(adapter, MarketplaceAdapter)
    assert len({e["external_id"] for e in events}) == len(events)              # внешние id уникальны
    for e in events:
        assert e["external_id"].startswith(prefix) and e["type"] == "sale" and id_key in e
        for key in ("qty", "price_kopecks", "commission_kopecks", "logistics_kopecks", "ads_kopecks"):
            assert type(e[key]) is int and e[key] >= 0
        assert "2026-12-01" <= e["date"] <= "2026-12-31"


def test_mock_adapters_reproduce_expected_marketplace_revenue():
    ozon = sum(e["qty"] * e["price_kopecks"] for e in OzonAdapter().fetch("", ""))
    wb = sum(e["qty"] * e["price_kopecks"] for e in WBAdapter().fetch("", ""))
    assert (ozon, wb) == (540000, 150000)


def test_adapter_interface_is_abstract():
    with pytest.raises(TypeError):
        MarketplaceAdapter()


# ---------- db.py и seed.py ----------

def test_db_reset_recreates_empty_schema(tmp_path, monkeypatch):
    monkeypatch.setattr("app.db.DB_PATH", tmp_path / "x.db")
    app_db.init_db()
    with app_db.connection() as conn:
        conn.execute("INSERT INTO products (sku, name) VALUES ('Z', 'Z')")
        conn.commit()
    app_db.reset_db()
    with app_db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_db_reset_works_when_file_does_not_exist_yet(tmp_path, monkeypatch):
    monkeypatch.setattr("app.db.DB_PATH", tmp_path / "fresh.db")
    assert not (tmp_path / "fresh.db").exists()
    app_db.reset_db()
    assert (tmp_path / "fresh.db").exists()


def test_seed_script_fills_database(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("app.db.DB_PATH", tmp_path / "seed.db")
    seed_script.seed_database()
    assert "seeded successfully" in capsys.readouterr().out
    with app_db.connection() as conn:
        assert get_summary(conn)["profit_kopecks"] == 161000


def test_seed_script_rolls_back_on_failure(tmp_path, monkeypatch):
    monkeypatch.setattr("app.db.DB_PATH", tmp_path / "seed.db")

    def broken(conn):
        raise RuntimeError("упало")

    monkeypatch.setattr(seed_script, "load_seed", broken)
    with pytest.raises(RuntimeError):
        seed_script.seed_database()
    with app_db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0
