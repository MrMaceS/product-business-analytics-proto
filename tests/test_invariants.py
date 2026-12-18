"""Инварианты после любой последовательности операций (детерминированные случайные сценарии).

Для каждого сида выполняется серия поступлений и продаж, в том числе задним числом
и заведомо невозможных (они должны давать 422 и ничего не менять). После КАЖДОЙ операции:

* выручка - себестоимость - расходы = прибыль (итог, по товарам, по площадкам);
* срезы по товарам и по площадкам в сумме равны итогу;
* остаток каждой партии = её количество - сумма аллокаций, остаток >= 0;
* остатки по товару = принято - продано; сумма аллокаций продажи = её количество;
* себестоимость продано + стоимость остатка = сумма всех закупок (деньги не теряются);
* результат совпадает с эталонным FIFO на чистом Python (conftest.reference_fifo);
* повторный пересчёт ничего не меняет.
"""
import random

import pytest

from app.db import connection
from app.fifo import recalculate_fifo
from tests.conftest import reference_fifo

SKUS = ["A", "B"]
MPS = ["ozon", "wb"]


def _dump_state():
    with connection() as conn:
        receipts = [tuple(r) for r in conn.execute(
            "SELECT pr.id, pr.date, p.sku, pr.qty, pr.price_kopecks FROM purchase_receipts pr JOIN products p ON p.id = pr.product_id")]
        sales = [tuple(r) for r in conn.execute(
            "SELECT s.id, s.date, p.sku, s.qty FROM sales s JOIN products p ON p.id = s.product_id")]
        allocs = sorted(tuple(r) for r in conn.execute("SELECT sale_id, receipt_id, qty, cost_kopecks FROM fifo_allocations"))
        remaining = {r[0]: r[1] for r in conn.execute("SELECT id, remaining_qty FROM purchase_receipts")}
        qty_by_receipt = {r[0]: r[3] for r in receipts}
        sale_qty = {s[0]: s[3] for s in sales}
        alloc_qty_by_receipt, alloc_qty_by_sale = {}, {}
        for sale_id, receipt_id, qty, _cost in allocs:
            alloc_qty_by_receipt[receipt_id] = alloc_qty_by_receipt.get(receipt_id, 0) + qty
            alloc_qty_by_sale[sale_id] = alloc_qty_by_sale.get(sale_id, 0) + qty
    return receipts, sales, allocs, remaining, qty_by_receipt, sale_qty, alloc_qty_by_receipt, alloc_qty_by_sale


def check_invariants(client):
    s = client.get("/api/summary").json()
    prods = client.get("/api/products").json()
    mps = client.get("/api/marketplaces").json()
    assert s["profit_kopecks"] == s["revenue_kopecks"] - s["cogs_kopecks"] - s["expenses_kopecks"]
    for rows in (prods, mps):
        for key in ("revenue_kopecks", "cogs_kopecks", "expenses_kopecks", "profit_kopecks"):
            assert sum(r[key] for r in rows) == s[key], key
        for r in rows:
            assert r["profit_kopecks"] == r["revenue_kopecks"] - r["cogs_kopecks"] - r["expenses_kopecks"]
    for metric, key in (("revenue", "revenue_kopecks"), ("cogs", "cogs_kopecks"), ("expenses", "expenses_kopecks"), ("profit", "profit_kopecks")):
        assert sum(r["amount_kopecks"] for r in client.get("/api/drilldown", params={"metric": metric}).json()) == s[key]

    receipts, sales, allocs, remaining, qty_by_receipt, sale_qty, a_by_receipt, a_by_sale = _dump_state()
    assert all(v >= 0 for v in remaining.values())
    for rid, qty in qty_by_receipt.items():
        assert remaining[rid] == qty - a_by_receipt.get(rid, 0)
    for sid, qty in sale_qty.items():
        assert a_by_sale.get(sid, 0) == qty
    for sku in SKUS:
        received = sum(r[3] for r in receipts if r[2] == sku)
        sold = sum(x[3] for x in sales if x[2] == sku)
        in_stock = sum(remaining[r[0]] for r in receipts if r[2] == sku)
        assert in_stock == received - sold
        assert {p["sku"]: p["stock_qty"] for p in prods}[sku] == in_stock
    purchases = sum(r[3] * r[4] for r in receipts)
    assert s["cogs_kopecks"] + s["stock_value_kopecks"] == purchases

    expected = reference_fifo(receipts, sales)
    assert expected is not None, "в базе оказалась продажа без остатка"
    assert allocs == expected[0]
    assert remaining == expected[1]


def _random_operation(rng, client):
    day = f"2026-12-{rng.randint(1, 20):02d}"
    if rng.random() < 0.45:
        body = {"date": day, "product_sku": rng.choice(SKUS), "qty": rng.randint(1, 6), "price_kopecks": rng.randint(1, 300) * 100}
        return "/api/receipts", body
    body = {"date": day, "marketplace_code": rng.choice(MPS), "product_sku": rng.choice(SKUS), "qty": rng.randint(1, 5),
            "price_kopecks": rng.randint(0, 400) * 100, "commission_kopecks": rng.choice([0, 0, rng.randint(1, 5000)]),
            "logistics_kopecks": rng.choice([0, rng.randint(1, 3000)]), "ads_kopecks": rng.choice([0, rng.randint(1, 2000)])}
    return "/api/sales", body


@pytest.mark.parametrize("seed", range(8))
def test_invariants_hold_after_every_operation(client, seed):
    rng = random.Random(seed)
    check_invariants(client)
    accepted = rejected = 0
    for _ in range(35):
        path, body = _random_operation(rng, client)
        before = (client.get("/api/summary").json(), client.get("/api/receipts").json(), client.get("/api/sales").json())
        status = client.post(path, json=body).status_code
        assert status in (200, 422)
        if status == 422:
            rejected += 1
            after = (client.get("/api/summary").json(), client.get("/api/receipts").json(), client.get("/api/sales").json())
            assert after == before, "отклонённая операция изменила данные"
        else:
            accepted += 1
        check_invariants(client)
    assert accepted > 10 and rejected > 0           # сценарий действительно проверяет и успехи, и отказы


def test_repeated_recalculation_changes_nothing(client):
    rng = random.Random(99)
    for _ in range(25):
        path, body = _random_operation(rng, client)
        client.post(path, json=body)
    first = _dump_state()[2:4]
    with connection() as conn:
        for _ in range(3):
            recalculate_fifo(conn)
            conn.commit()
    assert _dump_state()[2:4] == first
    check_invariants(client)
