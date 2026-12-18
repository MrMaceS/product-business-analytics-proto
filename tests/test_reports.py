"""Показатели, период, срезы по товарам/площадкам, детализация. Все суммы в копейках."""
import itertools

import pytest

from app.reports import (
    EXPENSE_TYPES,
    _margin,
    _range,
    get_drilldown,
    get_marketplaces_report,
    get_products_report,
    get_summary,
)

PERIODS = [(None, None), ("2026-12-05", "2026-12-05"), ("2026-12-06", None), (None, "2026-12-06"),
           ("2026-12-05", "2026-12-07"), ("2026-12-08", "2026-12-31"), ("2026-11-01", "2026-11-30")]


def reference(conn, sku=None, mp=None, f=None, t=None):
    """Независимый расчёт выручки/себестоимости/расходов прямо из таблиц (без app/reports.py)."""
    def ok(d, s_sku, s_mp):
        return ((sku is None or s_sku == sku) and (mp is None or s_mp == mp)
                and (f is None or d >= f) and (t is None or d <= t))
    sales = {r["id"]: r for r in conn.execute(
        "SELECT s.id, s.date, s.qty, s.price_kopecks, p.sku, m.code FROM sales s "
        "JOIN products p ON p.id = s.product_id JOIN marketplaces m ON m.id = s.marketplace_id")}
    revenue = sum(r["qty"] * r["price_kopecks"] for r in sales.values() if ok(r["date"], r["sku"], r["code"]))
    cogs = sum(a["cost_kopecks"] for a in conn.execute("SELECT sale_id, cost_kopecks FROM fifo_allocations")
               if ok(sales[a["sale_id"]]["date"], sales[a["sale_id"]]["sku"], sales[a["sale_id"]]["code"]))
    expenses = sum(o["amount_kopecks"] for o in conn.execute("SELECT sale_id, amount_kopecks FROM financial_operations")
                   if ok(sales[o["sale_id"]]["date"], sales[o["sale_id"]]["sku"], sales[o["sale_id"]]["code"]))
    return revenue, cogs, expenses


# ---------- контрольные цифры ----------

def test_summary_control_numbers(seeded):
    s = get_summary(seeded)
    assert (s["revenue_kopecks"], s["cogs_kopecks"], s["expenses_kopecks"], s["profit_kopecks"]) == (690000, 400000, 129000, 161000)
    assert s["margin_percent"] == 23.33
    assert s["stock_value_kopecks"] == 280000
    assert (s["commission_kopecks"], s["logistics_kopecks"], s["ads_kopecks"]) == (69000, 27000, 33000)


def test_products_and_marketplaces_control_numbers(seeded):
    prods = {p["sku"]: p for p in get_products_report(seeded)}
    assert (prods["A"]["revenue_kopecks"], prods["A"]["cogs_kopecks"], prods["A"]["expenses_kopecks"], prods["A"]["profit_kopecks"]) \
        == (450000, 280000, 85000, 85000)
    assert (prods["B"]["revenue_kopecks"], prods["B"]["cogs_kopecks"], prods["B"]["expenses_kopecks"], prods["B"]["profit_kopecks"]) \
        == (240000, 120000, 44000, 76000)
    assert (prods["A"]["stock_qty"], prods["A"]["stock_value_kopecks"]) == (1, 100000)
    assert (prods["B"]["stock_qty"], prods["B"]["stock_value_kopecks"]) == (3, 180000)
    mps = {m["code"]: m for m in get_marketplaces_report(seeded)}
    assert (mps["ozon"]["revenue_kopecks"], mps["ozon"]["cogs_kopecks"], mps["ozon"]["expenses_kopecks"], mps["ozon"]["profit_kopecks"]) \
        == (540000, 300000, 99000, 141000)
    assert (mps["wb"]["revenue_kopecks"], mps["wb"]["cogs_kopecks"], mps["wb"]["expenses_kopecks"], mps["wb"]["profit_kopecks"]) \
        == (150000, 100000, 30000, 20000)
    assert [m["code"] for m in get_marketplaces_report(seeded)] == ["ozon", "wb"]      # по убыванию выручки


@pytest.mark.parametrize("sku,mp,expected", [
    ("A", "ozon", (300000, 180000, 55000, 65000)),
    ("A", "wb", (150000, 100000, 30000, 20000)),
    ("B", "ozon", (240000, 120000, 44000, 76000)),
])
def test_pair_control_numbers_via_drilldown(seeded, sku, mp, expected):
    got = []
    for metric in ("revenue", "cogs", "expenses", "profit"):
        rows = get_drilldown(seeded, metric, sku, mp)
        got.append(sum(r["amount_kopecks"] for r in rows))
    assert tuple(got) == expected


# ---------- деньги и маржа ----------

def test_all_money_fields_are_integers(seeded):
    reports = [get_summary(seeded)] + get_products_report(seeded) + get_marketplaces_report(seeded)
    for report in reports:
        for key, value in report.items():
            if key.endswith("_kopecks") or key.endswith("_qty"):
                assert type(value) is int, (key, value)
    for metric in ("revenue", "cogs", "expenses", "profit"):
        for row in get_drilldown(seeded, metric):
            assert type(row["amount_kopecks"]) is int


@pytest.mark.parametrize("profit,revenue,expected", [
    (161000, 690000, 23.33), (0, 100, 0.0), (-5000, 10000, -50.0), (100, 0, 0), (-100, 0, 0), (5, -1, 0)])
def test_margin_function(profit, revenue, expected):
    assert _margin(profit, revenue) == expected


def test_range_helper():
    assert _range("s.date", None, None) == ("", [])
    assert _range("s.date", "2026-12-01", None) == (" AND s.date >= ?", ["2026-12-01"])
    assert _range("s.date", None, "2026-12-31") == (" AND s.date <= ?", ["2026-12-31"])
    assert _range("s.date", "2026-12-01", "2026-12-31") == (" AND s.date >= ? AND s.date <= ?", ["2026-12-01", "2026-12-31"])


def test_zero_revenue_with_positive_cost_gives_zero_margin_and_negative_profit(db, ledger):
    ledger.receipt("2026-12-01", "A", 1, 100000)
    ledger.sale("2026-12-02", "ozon", "A", 1, 0, commission=1000)
    ledger.recalc()
    s = get_summary(db)
    assert (s["revenue_kopecks"], s["cogs_kopecks"], s["expenses_kopecks"]) == (0, 100000, 1000)
    assert s["profit_kopecks"] == -101000 and s["margin_percent"] == 0
    assert get_products_report(db)[0]["margin_percent"] == 0
    assert get_marketplaces_report(db)[0]["margin_percent"] == 0


def test_loss_gives_negative_margin(db, ledger):
    ledger.receipt("2026-12-01", "A", 1, 20000)
    ledger.sale("2026-12-02", "ozon", "A", 1, 10000)
    ledger.recalc()
    assert get_summary(db)["margin_percent"] == -100.0


def test_empty_database_has_zero_everything(db):
    s = get_summary(db)
    assert all(v == 0 for v in s.values())
    assert get_products_report(db) == [] and get_marketplaces_report(db) == []
    for metric in ("revenue", "cogs", "expenses", "profit"):
        assert get_drilldown(db, metric) == []


def test_no_data_in_period_gives_zeros_but_keeps_rows(seeded):
    s = get_summary(seeded, "2027-01-01", "2027-01-31")
    assert (s["revenue_kopecks"], s["cogs_kopecks"], s["expenses_kopecks"], s["profit_kopecks"], s["margin_percent"]) == (0, 0, 0, 0, 0)
    assert s["stock_value_kopecks"] == 280000          # остатки от периода не зависят
    assert all(p["revenue_kopecks"] == 0 and p["profit_kopecks"] == 0 for p in get_products_report(seeded, "2027-01-01"))
    assert len(get_marketplaces_report(seeded, "2027-01-01")) == 2


# ---------- период ----------

@pytest.mark.parametrize("f,t,revenue", [
    ("2026-12-05", "2026-12-05", 300000),        # обе границы включительно, один день
    ("2026-12-06", "2026-12-06", 150000),
    ("2026-12-07", "2026-12-07", 240000),
    ("2026-12-05", "2026-12-06", 450000),
    ("2026-12-06", "2026-12-07", 390000),
    ("2026-12-04", "2026-12-08", 690000),
    (None, "2026-12-05", 300000),                # только верхняя
    ("2026-12-07", None, 240000),                # только нижняя
    ("2026-12-08", None, 0),                     # сразу после последней продажи
    (None, "2026-12-04", 0),                     # сразу перед первой
])
def test_period_boundaries_are_inclusive(seeded, f, t, revenue):
    s = get_summary(seeded, f, t)
    assert s["revenue_kopecks"] == revenue
    assert s["revenue_kopecks"] == sum(p["revenue_kopecks"] for p in get_products_report(seeded, f, t))
    assert s["revenue_kopecks"] == sum(m["revenue_kopecks"] for m in get_marketplaces_report(seeded, f, t))
    assert s["revenue_kopecks"] == sum(r["amount_kopecks"] for r in get_drilldown(seeded, "revenue", None, None, f, t))


@pytest.mark.parametrize("f,t", PERIODS)
def test_stock_does_not_depend_on_period(seeded, f, t):
    assert get_summary(seeded, f, t)["stock_value_kopecks"] == 280000
    prods = {p["sku"]: p for p in get_products_report(seeded, f, t)}
    assert (prods["A"]["stock_qty"], prods["B"]["stock_qty"]) == (1, 3)
    assert (prods["A"]["stock_value_kopecks"], prods["B"]["stock_value_kopecks"]) == (100000, 180000)


# ---------- привязка расходов к продаже ----------

def test_expenses_follow_their_own_sale_for_the_same_product_and_marketplace(db, ledger):
    ledger.receipt("2026-12-01", "A", 10, 1000)
    ledger.sale("2026-12-05", "ozon", "A", 1, 5000, commission=100, logistics=10)
    ledger.sale("2026-12-08", "ozon", "A", 1, 5000, commission=700)      # та же пара товар+площадка
    ledger.recalc()
    assert get_summary(db, "2026-12-05", "2026-12-05")["expenses_kopecks"] == 110
    assert get_summary(db, "2026-12-08", "2026-12-08")["expenses_kopecks"] == 700
    assert get_summary(db)["expenses_kopecks"] == 810
    rows = get_drilldown(db, "expenses", "A", "ozon")
    assert sorted((r["sale_id"], r["type"], r["amount_kopecks"]) for r in rows) == [
        (1, "commission", 100), (1, "logistics", 10), (2, "commission", 700)]
    assert get_drilldown(db, "expenses", None, None, "2026-12-06", "2026-12-31")[0]["sale_id"] == 2


def test_every_expense_operation_points_to_an_existing_sale(seeded):
    orphans = seeded.execute(
        "SELECT COUNT(*) FROM financial_operations fo LEFT JOIN sales s ON s.id = fo.sale_id WHERE s.id IS NULL").fetchone()[0]
    assert orphans == 0


# ---------- срезы сходятся с итогом ----------

def _scenario(db, ledger):
    ledger.receipt("2026-12-01", "A", 3, 1000)
    ledger.receipt("2026-12-02", "B", 4, 2500)
    ledger.receipt("2026-12-06", "A", 2, 1300)
    ledger.sale("2026-12-03", "ozon", "A", 2, 4000, commission=300, logistics=50)
    ledger.sale("2026-12-04", "wb", "B", 3, 6100, ads=700)
    ledger.sale("2026-12-07", "wb", "A", 3, 3900, commission=111, logistics=222, ads=333)
    ledger.sale("2026-12-07", "ozon", "B", 1, 0)
    ledger.recalc()


@pytest.mark.parametrize("f,t", PERIODS)
def test_slices_sum_to_summary(db, ledger, f, t):
    _scenario(db, ledger)
    s = get_summary(db, f, t)
    for rows in (get_products_report(db, f, t), get_marketplaces_report(db, f, t)):
        for key in ("revenue_kopecks", "cogs_kopecks", "expenses_kopecks", "profit_kopecks"):
            assert sum(r[key] for r in rows) == s[key], key
    assert s["profit_kopecks"] == s["revenue_kopecks"] - s["cogs_kopecks"] - s["expenses_kopecks"]
    assert s["expenses_kopecks"] == s["commission_kopecks"] + s["logistics_kopecks"] + s["ads_kopecks"]
    assert (s["revenue_kopecks"], s["cogs_kopecks"], s["expenses_kopecks"]) == reference(db, f=f, t=t)


# ---------- детализация ----------

@pytest.mark.parametrize("f,t", PERIODS)
@pytest.mark.parametrize("sku,mp", list(itertools.product([None, "A", "B"], [None, "ozon", "wb"])))
def test_drilldown_sums_equal_metrics_with_and_without_filters(db, ledger, sku, mp, f, t):
    _scenario(db, ledger)
    revenue, cogs, expenses = reference(db, sku, mp, f, t)
    sums = {m: sum(r["amount_kopecks"] for r in get_drilldown(db, m, sku, mp, f, t))
            for m in ("revenue", "cogs", "expenses", "profit")}
    assert sums == {"revenue": revenue, "cogs": cogs, "expenses": expenses, "profit": revenue - cogs - expenses}
    if sku is None and mp is None:
        s = get_summary(db, f, t)
        assert (s["revenue_kopecks"], s["cogs_kopecks"], s["expenses_kopecks"], s["profit_kopecks"]) \
            == (sums["revenue"], sums["cogs"], sums["expenses"], sums["profit"])
    if mp is None and sku is not None:
        row = {p["sku"]: p for p in get_products_report(db, f, t)}[sku]
        assert row["profit_kopecks"] == sums["profit"]
    if sku is None and mp is not None:
        row = {m["code"]: m for m in get_marketplaces_report(db, f, t)}[mp]
        assert row["profit_kopecks"] == sums["profit"]


@pytest.mark.parametrize("kind", EXPENSE_TYPES)
def test_drilldown_expense_type_filter_matches_summary(db, ledger, kind):
    _scenario(db, ledger)
    rows = get_drilldown(db, "expenses", expense_type=kind)
    assert rows and all(r["type"] == kind for r in rows)
    assert sum(r["amount_kopecks"] for r in rows) == get_summary(db)[f"{kind}_kopecks"]
    profit_rows = get_drilldown(db, "profit", expense_type=kind)
    assert {r["expense_type"] for r in profit_rows if r["type"] == "expense"} == {kind}


def test_drilldown_rows_carry_traceable_references(seeded):
    cogs = get_drilldown(seeded, "cogs", "A", "ozon")
    assert sorted((r["sale_id"], r["receipt_id"], r["qty"], r["unit_cost_kopecks"]) for r in cogs) == [(1, 1, 1, 80000), (1, 2, 1, 100000)]
    assert all(r["receipt_date"] and r["amount_kopecks"] == r["qty"] * r["unit_cost_kopecks"] for r in cogs)
    revenue = get_drilldown(seeded, "revenue")
    assert [r["sale_id"] for r in revenue] == [3, 2, 1]                  # новые сверху
    assert all(r["amount_kopecks"] == r["qty"] * r["price_kopecks"] for r in revenue)
    profit = get_drilldown(seeded, "profit")
    assert {r["type"] for r in profit} == {"revenue", "cogs", "expense"}
    assert all(r["product_name"] and r["marketplace_name"] for r in profit)
    assert [r["date"] for r in profit] == sorted((r["date"] for r in profit), reverse=True)


def test_drilldown_rejects_unknown_metric_and_type(seeded):
    with pytest.raises(ValueError, match="Unknown metric"):
        get_drilldown(seeded, "nope")
    with pytest.raises(ValueError, match="Unknown expense type"):
        get_drilldown(seeded, "expenses", expense_type="tax")
