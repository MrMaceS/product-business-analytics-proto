"""FIFO-движок: партии, порядок (date, id), откат, пересчёт задним числом, идемпотентность."""
import sqlite3

import pytest

from app.fifo import get_remaining_batches, get_stock_summary, recalculate_fifo

D1, D3, D4, D5, D6, D7 = (f"2026-12-0{i}" for i in (1, 3, 4, 5, 6, 7))


def test_single_batch_partial_consumption(db, ledger):
    r = ledger.receipt(D1, "A", 5, 10000)
    s = ledger.sale(D3, "ozon", "A", 2, 20000)
    ledger.recalc()
    assert ledger.allocs() == [(s, r, 2, 20000)]
    assert ledger.remaining() == {r: 3}


def test_first_batch_is_enough_second_untouched(db, ledger):
    r1 = ledger.receipt(D1, "A", 3, 10000)
    r2 = ledger.receipt(D3, "A", 3, 20000)
    s = ledger.sale(D5, "ozon", "A", 2, 30000)
    ledger.recalc()
    assert ledger.allocs() == [(s, r1, 2, 20000)]
    assert ledger.remaining() == {r1: 1, r2: 3}


def test_one_sale_spans_several_batches(db, ledger):
    r1 = ledger.receipt(D1, "A", 1, 80000)
    r2 = ledger.receipt(D3, "A", 3, 100000)
    r3 = ledger.receipt(D4, "A", 2, 120000)
    s = ledger.sale(D5, "ozon", "A", 5, 150000)
    ledger.recalc()
    assert ledger.allocs() == [(s, r1, 1, 80000), (s, r2, 3, 300000), (s, r3, 1, 120000)]
    assert ledger.remaining() == {r1: 0, r2: 0, r3: 1}


def test_several_sales_in_a_row_share_batches(db, ledger):
    r1 = ledger.receipt(D1, "A", 3, 100)
    r2 = ledger.receipt(D1, "A", 3, 200)
    s1 = ledger.sale(D5, "ozon", "A", 2, 999)
    s2 = ledger.sale(D6, "wb", "A", 2, 999)
    s3 = ledger.sale(D7, "ozon", "A", 2, 999)
    ledger.recalc()
    assert ledger.allocs() == [
        (s1, r1, 2, 200),
        (s2, r1, 1, 100), (s2, r2, 1, 200),
        (s3, r2, 2, 400),
    ]
    assert ledger.remaining() == {r1: 0, r2: 0}


def test_sales_processed_by_date_then_id_not_by_insertion(db, ledger):
    r1 = ledger.receipt(D1, "A", 1, 100)
    r2 = ledger.receipt(D1, "A", 1, 200)
    late = ledger.sale(D7, "ozon", "A", 1, 999)      # id меньше, дата позже
    early = ledger.sale(D5, "ozon", "A", 1, 999)     # id больше, дата раньше -> первая в очереди
    ledger.recalc()
    assert ledger.allocs() == [(late, r2, 1, 200), (early, r1, 1, 100)]


def test_same_date_sales_ordered_by_id(db, ledger):
    r1 = ledger.receipt(D1, "A", 1, 100)
    r2 = ledger.receipt(D1, "A", 1, 200)
    s1 = ledger.sale(D5, "ozon", "A", 1, 999)
    s2 = ledger.sale(D5, "wb", "A", 1, 999)
    ledger.recalc()
    assert ledger.allocs() == [(s1, r1, 1, 100), (s2, r2, 1, 200)]


def test_batches_ordered_by_date_then_id_not_by_insertion(db, ledger):
    r_late = ledger.receipt(D3, "A", 1, 300)
    new_id_old_date = ledger.receipt(D1, "A", 1, 100)   # id больше, дата раньше
    r_same_a = ledger.receipt(D4, "A", 1, 400)
    r_same_b = ledger.receipt(D4, "A", 1, 500)
    s = ledger.sale(D7, "ozon", "A", 4, 999)
    ledger.recalc()
    assert [(a[1], a[3]) for a in ledger.allocs_in_write_order()] == [
        (new_id_old_date, 100), (r_late, 300), (r_same_a, 400), (r_same_b, 500)]
    assert {a[0] for a in ledger.allocs()} == {s}


def test_sale_on_receipt_date_can_use_it(db, ledger):
    r = ledger.receipt(D5, "A", 1, 100)
    s = ledger.sale(D5, "ozon", "A", 1, 999)
    ledger.recalc()
    assert ledger.allocs() == [(s, r, 1, 100)]


def test_products_do_not_mix(db, ledger):
    ra = ledger.receipt(D1, "A", 1, 100)
    rb = ledger.receipt(D1, "B", 1, 700)
    sb = ledger.sale(D5, "ozon", "B", 1, 999)
    ledger.recalc()
    assert ledger.allocs() == [(sb, rb, 1, 700)]
    assert ledger.remaining() == {ra: 1, rb: 0}


def test_sale_before_receipt_raises(db, ledger):
    ledger.receipt(D5, "A", 5, 100)
    ledger.sale(D4, "ozon", "A", 1, 999)
    with pytest.raises(ValueError, match="Недостаточно остатка товара A"):
        recalculate_fifo(db)


def test_sale_over_stock_raises_and_rollback_restores_state(db, ledger):
    r = ledger.receipt(D1, "A", 2, 100)
    s = ledger.sale(D3, "ozon", "A", 2, 999)
    ledger.recalc()
    before = (ledger.allocs(), ledger.remaining())
    ledger.sale(D4, "ozon", "A", 1, 999)             # сверх остатка
    with pytest.raises(ValueError):
        recalculate_fifo(db)
    db.rollback()                                    # так делает API
    assert (ledger.allocs(), ledger.remaining()) == before
    assert before[0] == [(s, r, 2, 200)]


def test_backdated_receipt_recalculates_all_allocations(db, ledger):
    r_old = ledger.receipt(D3, "A", 2, 100000)
    s = ledger.sale(D5, "ozon", "A", 1, 150000)
    ledger.recalc()
    assert ledger.allocs() == [(s, r_old, 1, 100000)]
    # поступление задним числом, дешевле и раньше: теперь оно должно уйти первым
    r_new = ledger.receipt(D1, "A", 1, 80000)
    ledger.recalc()
    assert ledger.allocs() == [(s, r_new, 1, 80000)]
    assert ledger.remaining() == {r_old: 2, r_new: 0}


def test_backdated_receipt_can_make_earlier_sale_possible_and_shift_later_ones(db, ledger):
    r_late = ledger.receipt(D4, "A", 1, 400)
    s1 = ledger.sale(D5, "ozon", "A", 1, 999)
    s2 = ledger.sale(D7, "wb", "A", 1, 999)
    db.commit()
    with pytest.raises(ValueError):
        recalculate_fifo(db)                        # двум продажам одной партии мало
    db.rollback()
    r_early = ledger.receipt(D1, "A", 1, 100)
    ledger.recalc()
    assert ledger.allocs() == [(s1, r_early, 1, 100), (s2, r_late, 1, 400)]


def test_recalculation_is_idempotent(db, ledger):
    ledger.receipt(D1, "A", 2, 100)
    ledger.receipt(D3, "A", 3, 200)
    ledger.receipt(D4, "B", 5, 600)
    ledger.sale(D5, "ozon", "A", 3, 999, commission=5)
    ledger.sale(D6, "wb", "B", 2, 999)
    ledger.recalc()
    first = (ledger.allocs(), ledger.remaining())
    for _ in range(3):
        ledger.recalc()
        assert (ledger.allocs(), ledger.remaining()) == first


def test_remaining_never_negative_and_allocations_sum_to_sale_qty(db, ledger):
    ledger.receipt(D1, "A", 4, 100)
    ledger.receipt(D3, "A", 4, 150)
    sales = [ledger.sale(D5, "ozon", "A", 3, 999), ledger.sale(D6, "wb", "A", 4, 999), ledger.sale(D7, "ozon", "A", 1, 999)]
    ledger.recalc()
    assert all(v >= 0 for v in ledger.remaining().values())
    for sid in sales:
        qty = db.execute("SELECT qty FROM sales WHERE id = ?", (sid,)).fetchone()[0]
        got = db.execute("SELECT SUM(qty) FROM fifo_allocations WHERE sale_id = ?", (sid,)).fetchone()[0]
        assert got == qty


def test_schema_forbids_negative_remaining_and_zero_qty(db, ledger):
    r = ledger.receipt(D1, "A", 1, 100)
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE purchase_receipts SET remaining_qty = -1 WHERE id = ?", (r,))
    with pytest.raises(sqlite3.IntegrityError):
        ledger.receipt(D1, "A", 0, 100)
    with pytest.raises(sqlite3.IntegrityError):
        ledger.sale(D5, "ozon", "A", 0, 100)


def test_stock_summary_and_batches(db, ledger):
    ledger.receipt(D1, "A", 1, 80000)
    ledger.receipt(D3, "A", 3, 100000)
    ledger.receipt(D4, "B", 5, 60000)
    ledger.sale(D5, "ozon", "A", 2, 150000)
    ledger.sale(D6, "wb", "A", 1, 150000)
    ledger.sale(D7, "ozon", "B", 2, 120000)
    ledger.recalc()
    summary = {r["sku"]: r for r in get_stock_summary(db)}
    assert (summary["A"]["qty"], summary["A"]["value_kopecks"]) == (1, 100000)
    assert (summary["B"]["qty"], summary["B"]["value_kopecks"]) == (3, 180000)
    batches = get_remaining_batches(db)
    assert [(b["product_sku"], b["qty"], b["total_value_kopecks"]) for b in batches] == [("A", 1, 100000), ("B", 3, 180000)]
    only_b = get_remaining_batches(db, "B")
    assert [b["product_sku"] for b in only_b] == ["B"]
    assert get_remaining_batches(db, "нет-такого") == []


def test_stock_summary_for_product_without_receipts_is_zero(db, ledger):
    ledger.receipt(D1, "A", 1, 100)
    summary = {r["sku"]: r for r in get_stock_summary(db)}
    assert summary["B"]["qty"] == 0 and summary["B"]["value_kopecks"] == 0
