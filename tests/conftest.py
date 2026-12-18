"""Общие фикстуры и помощники для тестов.

Деньги везде в копейках (int). Помощники пишут прямо в таблицы, поэтому
FIFO пересчитывается только когда тест сам вызывает ``ledger.recalc()``.
"""
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.fifo import recalculate_fifo
from app.main import app
from app.seeding import load_seed

ROOT = Path(__file__).parent.parent
SCHEMA = ROOT / "sql" / "schema.sql"


def _new_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    return conn


@pytest.fixture
def db():
    conn = _new_conn()
    yield conn
    conn.close()


@pytest.fixture
def seeded(db):
    """Пустая схема + seed.json (все значения как в задании)."""
    load_seed(db)
    db.commit()
    return db


class Ledger:
    """Короткие конструкторы данных для сценариев FIFO и отчётов."""

    def __init__(self, conn):
        self.conn = conn
        conn.execute("INSERT INTO products (id, sku, name) VALUES (1, 'A', 'Товар А'), (2, 'B', 'Товар Б')")
        conn.execute("INSERT INTO marketplaces (id, code, name) VALUES (1, 'ozon', 'Ozon'), (2, 'wb', 'Wildberries')")
        conn.commit()
        self.pid = {"A": 1, "B": 2}
        self.mid = {"ozon": 1, "wb": 2}

    def receipt(self, date, sku, qty, price):
        cur = self.conn.execute(
            "INSERT INTO purchase_receipts (date, product_id, qty, price_kopecks, remaining_qty) VALUES (?,?,?,?,?)",
            (date, self.pid[sku], qty, price, qty))
        return cur.lastrowid

    def sale(self, date, mp, sku, qty, price, commission=0, logistics=0, ads=0):
        cur = self.conn.execute(
            "INSERT INTO sales (date, marketplace_id, product_id, qty, price_kopecks) VALUES (?,?,?,?,?)",
            (date, self.mid[mp], self.pid[sku], qty, price))
        sale_id = cur.lastrowid
        for kind, amount in (("commission", commission), ("logistics", logistics), ("ads", ads)):
            if amount:
                self.conn.execute(
                    "INSERT INTO financial_operations (type, amount_kopecks, marketplace_id, product_id, sale_id, date) "
                    "VALUES (?,?,?,?,?,?)", (kind, amount, self.mid[mp], self.pid[sku], sale_id, date))
        return sale_id

    def recalc(self):
        recalculate_fifo(self.conn)
        self.conn.commit()

    def allocs(self):
        """[(sale_id, receipt_id, qty, cost)] в порядке (sale_id, receipt_id)."""
        rows = self.conn.execute(
            "SELECT sale_id, receipt_id, qty, cost_kopecks FROM fifo_allocations ORDER BY sale_id, receipt_id")
        return [tuple(r) for r in rows]

    def allocs_in_write_order(self):
        """Аллокации в порядке записи движком, то есть в порядке списания партий."""
        rows = self.conn.execute("SELECT sale_id, receipt_id, qty, cost_kopecks FROM fifo_allocations ORDER BY id")
        return [tuple(r) for r in rows]

    def remaining(self):
        return {r["id"]: r["remaining_qty"] for r in self.conn.execute("SELECT id, remaining_qty FROM purchase_receipts")}


@pytest.fixture
def ledger(db):
    return Ledger(db)


def reference_fifo(receipts, sales):
    """Эталонный FIFO на чистом Python, независимый от app/fifo.py.

    receipts: [(id, date, sku, qty, price)], sales: [(id, date, sku, qty)].
    Возвращает (множество (sale_id, receipt_id, qty, cost), {receipt_id: remaining}) либо None,
    если какой-то продаже не хватило остатка.
    """
    remaining = {r[0]: r[3] for r in receipts}
    out = []
    for sale_id, sdate, sku, qty in sorted(sales, key=lambda s: (s[1], s[0])):
        need = qty
        for rid, rdate, rsku, _rqty, price in sorted(receipts, key=lambda r: (r[1], r[0])):
            if need == 0:
                break
            if rsku != sku or rdate > sdate or remaining[rid] == 0:
                continue
            take = min(need, remaining[rid])
            remaining[rid] -= take
            need -= take
            out.append((sale_id, rid, take, take * price))
        if need:
            return None
    return sorted(out), remaining


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Приложение на временной базе, уже заполненной seed."""
    monkeypatch.setattr("app.db.DB_PATH", tmp_path / "test.db")
    with TestClient(app) as c:
        assert c.post("/api/reset").status_code == 200
        yield c


@pytest.fixture
def fail_client(tmp_path, monkeypatch):
    """То же, но необработанные исключения превращаются в ответ 500, а не падают в тесте."""
    monkeypatch.setattr("app.db.DB_PATH", tmp_path / "test.db")
    with TestClient(app, raise_server_exceptions=False) as c:
        assert c.post("/api/reset").status_code == 200
        yield c
