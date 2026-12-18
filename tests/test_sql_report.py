"""sql/report_profit.sql возвращает те же цифры, что и app/reports.py (кросс-проверка двух независимых путей)."""
import random

import pytest

from app.reports import get_drilldown, get_summary
from tests.conftest import ROOT

SQL = (ROOT / "sql" / "report_profit.sql").read_text(encoding="utf-8")
CONTROL = {("A", "ozon"): (300000, 180000, 55000, 65000), ("A", "wb"): (150000, 100000, 30000, 20000),
           ("B", "ozon"): (240000, 120000, 44000, 76000)}


def run_sql(conn, f=None, t=None):
    return {(r["product_sku"], r["marketplace_code"]): r for r in conn.execute(SQL, {"from_date": f, "to_date": t})}


def test_sql_returns_control_numbers_on_seed(seeded):
    rows = run_sql(seeded)
    assert set(rows) == set(CONTROL)
    for key, (revenue, cogs, expenses, profit) in CONTROL.items():
        r = rows[key]
        assert (r["revenue_kopecks"], r["cogs_kopecks"], r["expenses_kopecks"], r["profit_kopecks"]) == (revenue, cogs, expenses, profit)
    assert {k: v["margin_percent"] for k, v in rows.items()} == {("A", "ozon"): 21.67, ("A", "wb"): 13.33, ("B", "ozon"): 31.67}
    assert list(rows.values())[0]["profit_kopecks"] >= list(rows.values())[-1]["profit_kopecks"]     # ORDER BY profit DESC


def test_sql_totals_equal_python_summary_on_seed(seeded):
    rows = run_sql(seeded).values()
    s = get_summary(seeded)
    for key in ("revenue", "cogs", "expenses", "profit"):
        assert sum(r[f"{key}_kopecks"] for r in rows) == s[f"{key}_kopecks"]


@pytest.mark.parametrize("f,t", [(None, None), ("2026-12-06", "2026-12-06"), ("2026-12-05", "2026-12-06"), ("2026-12-07", None), (None, "2026-12-05"), ("2027-01-01", None)])
def test_sql_matches_reports_for_periods(seeded, f, t):
    rows = run_sql(seeded, f, t)
    for (sku, mp), r in rows.items():
        for metric in ("revenue", "cogs", "expenses"):
            assert r[f"{metric}_kopecks"] == sum(x["amount_kopecks"] for x in get_drilldown(seeded, metric, sku, mp, f, t))
    s = get_summary(seeded, f, t)
    assert sum(r["revenue_kopecks"] for r in rows.values()) == s["revenue_kopecks"]
    assert sum(r["profit_kopecks"] for r in rows.values()) == s["profit_kopecks"]


def test_sql_period_without_data_returns_no_rows(seeded):
    assert run_sql(seeded, "2027-01-01", "2027-01-31") == {}


@pytest.mark.parametrize("seed", range(5))
def test_sql_matches_reports_on_random_data(db, ledger, seed):
    rng = random.Random(seed)
    ledger.receipt("2026-12-01", "A", 40, 1000 + seed)
    ledger.receipt("2026-12-01", "B", 40, 700 + seed)
    for _ in range(25):
        ledger.sale(f"2026-12-{rng.randint(2, 20):02d}", rng.choice(["ozon", "wb"]), rng.choice(["A", "B"]), rng.randint(1, 2),
                    rng.choice([0, 1500, 2300]), commission=rng.choice([0, 100, 333]), ads=rng.choice([0, 77]))
    ledger.recalc()
    for f, t in [(None, None), ("2026-12-05", "2026-12-12"), ("2026-12-15", None)]:
        rows = run_sql(db, f, t)
        for (sku, mp), r in rows.items():
            for metric in ("revenue", "cogs", "expenses"):
                assert r[f"{metric}_kopecks"] == sum(x["amount_kopecks"] for x in get_drilldown(db, metric, sku, mp, f, t))
            assert r["profit_kopecks"] == r["revenue_kopecks"] - r["cogs_kopecks"] - r["expenses_kopecks"]
            expected_margin = r["profit_kopecks"] * 100 / r["revenue_kopecks"] if r["revenue_kopecks"] else 0
            assert abs(r["margin_percent"] - expected_margin) <= 0.0051        # SQL ROUND vs точное значение
        s = get_summary(db, f, t)
        assert sum(r["profit_kopecks"] for r in rows.values()) == s["profit_kopecks"]
