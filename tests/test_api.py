"""Сквозные тесты через API на временной базе."""
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


def test_summary_matches_control_numbers(client):
    s = client.get("/api/summary").json()
    assert s["revenue_kopecks"] == 690000
    assert s["cogs_kopecks"] == 400000
    assert s["expenses_kopecks"] == 129000
    assert s["profit_kopecks"] == 161000
    assert s["margin_percent"] == 23.33
    assert s["stock_value_kopecks"] == 280000
    assert s["commission_kopecks"] == 69000


def test_products_and_marketplaces(client):
    prods = {p["sku"]: p for p in client.get("/api/products").json()}
    assert prods["A"]["profit_kopecks"] == 85000      # 650 + 200 ₽
    assert prods["B"]["profit_kopecks"] == 76000
    assert prods["A"]["stock_qty"] == 1 and prods["B"]["stock_qty"] == 3
    mps = {m["code"]: m for m in client.get("/api/marketplaces").json()}
    assert mps["ozon"]["revenue_kopecks"] == 540000 and mps["ozon"]["profit_kopecks"] == 141000
    assert mps["wb"]["revenue_kopecks"] == 150000 and mps["wb"]["profit_kopecks"] == 20000


def test_period_filter(client):
    s = client.get("/api/summary", params={"from": "2026-12-06", "to": "2026-12-06"}).json()
    assert s["revenue_kopecks"] == 150000          # только WB
    assert s["cogs_kopecks"] == 100000
    assert s["expenses_kopecks"] == 30000


def test_oversell_is_rejected_and_rolled_back(client):
    before = client.get("/api/summary").json()
    r = client.post("/api/sales", json={"date": "2026-12-10", "marketplace_code": "ozon",
                                        "product_sku": "B", "qty": 10, "price_kopecks": 120000})
    assert r.status_code == 422
    assert len(client.get("/api/sales").json()) == 3      # продажа не осталась в базе
    assert client.get("/api/summary").json() == before
    # и система продолжает работать
    ok = client.post("/api/sales", json={"date": "2026-12-10", "marketplace_code": "ozon",
                                         "product_sku": "B", "qty": 1, "price_kopecks": 120000,
                                         "commission_kopecks": 100})
    assert ok.status_code == 200


def test_add_receipt_then_sale(client):
    assert client.post("/api/receipts", json={"date": "2026-12-08", "product_sku": "A",
                                              "qty": 2, "price_kopecks": 90000}).status_code == 200
    r = client.post("/api/sales", json={"date": "2026-12-09", "marketplace_code": "wb",
                                        "product_sku": "A", "qty": 3, "price_kopecks": 150000})
    assert r.status_code == 200
    stock = {s["sku"]: s["qty"] for s in client.get("/api/stock").json()["summary"]}
    assert stock["A"] == 0


def test_bad_input(client):
    assert client.post("/api/receipts", json={"date": "вчера", "product_sku": "A", "qty": 1, "price_kopecks": 1}).status_code == 422
    assert client.post("/api/receipts", json={"date": "2026-12-08", "product_sku": "A", "qty": "x", "price_kopecks": 1}).status_code == 422
    assert client.post("/api/sales", json={"date": "2026-12-08", "marketplace_code": "zzz", "product_sku": "A", "qty": 1, "price_kopecks": 1}).status_code == 422


@pytest.mark.parametrize("metric,expected_rows", [("revenue", 3), ("cogs", 4), ("expenses", 9), ("profit", 16)])
def test_drilldown_with_period(client, metric, expected_rows):
    r = client.get("/api/drilldown", params={"metric": metric, "from": "2026-12-01", "to": "2026-12-31"})
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == expected_rows
    if metric == "profit":
        assert sum(x["amount_kopecks"] for x in rows) == 161000
        assert all(x["product_name"] and x["marketplace_name"] for x in rows)


def test_drilldown_filters_and_errors(client):
    rows = client.get("/api/drilldown", params={"metric": "expenses", "type": "commission"}).json()
    assert sum(r["amount_kopecks"] for r in rows) == 69000
    rows = client.get("/api/drilldown", params={"metric": "revenue", "product": "A", "marketplace": "wb"}).json()
    assert len(rows) == 1
    assert client.get("/api/drilldown", params={"metric": "nope"}).status_code == 422


def test_report_profit_sql_has_no_row_fanout(client, tmp_path):
    sql = (ROOT / "sql" / "report_profit.sql").read_text(encoding="utf-8")
    conn = sqlite3.connect(str(tmp_path / "test.db"))
    conn.row_factory = sqlite3.Row
    rows = {(r["product_sku"], r["marketplace_code"]): r
            for r in conn.execute(sql, {"from_date": None, "to_date": None})}
    conn.close()
    assert rows[("A", "ozon")]["revenue_kopecks"] == 300000
    assert rows[("A", "ozon")]["cogs_kopecks"] == 180000
    assert rows[("A", "ozon")]["expenses_kopecks"] == 55000
    assert rows[("A", "ozon")]["profit_kopecks"] == 65000
    assert rows[("A", "wb")]["profit_kopecks"] == 20000
    assert rows[("B", "ozon")]["profit_kopecks"] == 76000


def test_non_integer_values_rejected(client):
    base = {"date": "2026-12-08", "product_sku": "A", "price_kopecks": 100}
    assert client.post("/api/receipts", json={**base, "qty": 1.9}).status_code == 422
    assert client.post("/api/receipts", json={**base, "qty": True}).status_code == 422
    assert client.post("/api/receipts", json={**base, "qty": 1, "price_kopecks": 1.5}).status_code == 422
    assert len(client.get("/api/receipts").json()) == 3          # ничего не добавилось


@pytest.mark.parametrize("path", ["/api/summary", "/api/products", "/api/marketplaces"])
def test_bad_period_rejected(client, path):
    assert client.get(path, params={"from": "abc"}).status_code == 422
    assert client.get(path, params={"from": "2026-12-09", "to": "2026-12-01"}).status_code == 422


def test_sale_before_first_receipt_rejected(client):
    r = client.post("/api/sales", json={"date": "2026-11-30", "marketplace_code": "wb",
                                        "product_sku": "A", "qty": 1, "price_kopecks": 100})
    assert r.status_code == 422
    assert len(client.get("/api/sales").json()) == 3


def test_seed_expense_attaches_to_sale_by_date(tmp_path, monkeypatch):
    import json

    from app import db
    from app.reports import get_summary
    from app.seeding import load_seed
    monkeypatch.setattr("app.db.DB_PATH", tmp_path / "t.db")
    db.init_db()
    seed = {"products": [{"sku": "A", "name": "A"}], "marketplaces": [{"code": "ozon", "name": "Ozon"}],
            "receipts": [{"date": "2026-12-01", "product_sku": "A", "qty": 4, "price_kopecks": 100000}],
            "sales": [{"date": "2026-12-05", "marketplace_code": "ozon", "product_sku": "A", "qty": 1, "price_kopecks": 150000},
                      {"date": "2026-12-08", "marketplace_code": "ozon", "product_sku": "A", "qty": 1, "price_kopecks": 150000}],
            "expenses": [{"marketplace_code": "ozon", "product_sku": "A", "date": "2026-12-08",
                          "commission_kopecks": 30000, "logistics_kopecks": 0, "ads_kopecks": 0}]}
    p = tmp_path / "s.json"
    p.write_text(json.dumps(seed), encoding="utf-8")
    with db.connection() as conn:
        load_seed(conn, p)
        conn.commit()
        assert get_summary(conn, "2026-12-08", "2026-12-08")["expenses_kopecks"] == 30000
        assert get_summary(conn, "2026-12-05", "2026-12-05")["expenses_kopecks"] == 0


# ======================================================================
# Расширенные проверки API: валидация, период, сбои, reset, страница
# ======================================================================

RECEIPT = {"date": "2026-12-08", "product_sku": "A", "qty": 1, "price_kopecks": 100}
SALE = {"date": "2026-12-08", "marketplace_code": "ozon", "product_sku": "B", "qty": 1, "price_kopecks": 100}

BAD_QTY = [1.9, True, False, -1, 0, "", None, "abc", "--5", "²", "1e3", "1.5", [1], {"a": 1}, 10**30, 1_000_001]
BAD_MONEY = [1.5, True, -1, "", "abc", "--5", 10**30, 1_000_000_001]
BAD_DATES = ["", None, "вчера", "2026-13-01", "2026-02-30", "20261206", "2026-W50-1", "2026-12-6", "12.08.2026", 20261206]


def _state(client):
    return (client.get("/api/summary").json(), client.get("/api/receipts").json(), client.get("/api/sales").json())


@pytest.mark.parametrize("qty", BAD_QTY, ids=repr)
@pytest.mark.parametrize("path,body", [("/api/receipts", RECEIPT), ("/api/sales", SALE)])
def test_bad_qty_is_422_and_changes_nothing(client, path, body, qty):
    before = _state(client)
    assert client.post(path, json={**body, "qty": qty}).status_code == 422
    assert _state(client) == before


@pytest.mark.parametrize("price", BAD_MONEY, ids=repr)
@pytest.mark.parametrize("path,body", [("/api/receipts", RECEIPT), ("/api/sales", SALE)])
def test_bad_price_is_422_and_changes_nothing(client, path, body, price):
    before = _state(client)
    assert client.post(path, json={**body, "price_kopecks": price}).status_code == 422
    assert _state(client) == before


@pytest.mark.parametrize("field", ["commission_kopecks", "logistics_kopecks", "ads_kopecks"])
@pytest.mark.parametrize("value", [-1, 1.5, True, "x", 10**30])
def test_bad_expense_values_rejected(client, field, value):
    before = _state(client)
    assert client.post("/api/sales", json={**SALE, field: value}).status_code == 422
    assert _state(client) == before


@pytest.mark.parametrize("bad", BAD_DATES, ids=repr)
@pytest.mark.parametrize("path,body", [("/api/receipts", RECEIPT), ("/api/sales", SALE)])
def test_bad_date_is_422(client, path, body, bad):
    assert client.post(path, json={**body, "date": bad}).status_code == 422


@pytest.mark.parametrize("path,body", [("/api/receipts", RECEIPT), ("/api/sales", SALE)])
def test_missing_and_unknown_fields_rejected(client, path, body):
    assert client.post(path, json={}).status_code == 422
    assert client.post(path, json=[1, 2]).status_code == 422
    assert client.post(path, json={**body, "product_sku": "ZZZ"}).status_code == 422
    assert client.post(path, json={**body, "product_sku": ""}).status_code == 422
    for key in ("date", "product_sku", "qty"):
        assert client.post(path, json={k: v for k, v in body.items() if k != key}).status_code == 422
    assert client.post("/api/sales", json={**SALE, "marketplace_code": ""}).status_code == 422
    assert client.post("/api/sales", json={**SALE, "marketplace_code": None}).status_code == 422


def test_valid_numeric_strings_and_zero_price_are_accepted(client):
    r = client.post("/api/receipts", json={**RECEIPT, "qty": "3", "price_kopecks": " 250 "})
    assert r.status_code == 200
    assert client.get("/api/receipts").json()[0]["qty"] == 3
    assert client.post("/api/sales", json={**SALE, "qty": 1, "price_kopecks": 0}).status_code == 200


def test_limits_are_inclusive(client):
    assert client.post("/api/receipts", json={**RECEIPT, "qty": 1_000_000, "price_kopecks": 1_000_000_000}).status_code == 200
    assert client.get("/api/summary").status_code == 200           # отчёты не ломаются на предельных значениях


def test_zero_expenses_create_no_operations(client):
    before = len(client.get("/api/drilldown", params={"metric": "expenses"}).json())
    assert client.post("/api/sales", json=SALE).status_code == 200
    assert len(client.get("/api/drilldown", params={"metric": "expenses"}).json()) == before


def test_new_sale_expenses_are_linked_to_that_sale_only(client):
    sale_id = client.post("/api/sales", json={**SALE, "commission_kopecks": 500, "ads_kopecks": 70}).json()["sale_id"]
    rows = client.get("/api/drilldown", params={"metric": "expenses", "from": "2026-12-08", "to": "2026-12-08"}).json()
    assert sorted((r["sale_id"], r["type"], r["amount_kopecks"]) for r in rows) == [(sale_id, "ads", 70), (sale_id, "commission", 500)]
    assert sum(r["amount_kopecks"] for r in client.get("/api/drilldown", params={"metric": "expenses"}).json()) == 129000 + 570


# ---------- период ----------

PERIOD_PATHS = ["/api/summary", "/api/products", "/api/marketplaces", "/api/drilldown"]


def _p(path, **params):
    return (path, {"metric": "revenue", **params} if path == "/api/drilldown" else params)


@pytest.mark.parametrize("path", PERIOD_PATHS)
@pytest.mark.parametrize("params", [
    {"from": "abc"}, {"to": "abc"}, {"from": "2026-13-45"}, {"from": "20261206"}, {"to": "2026-W50-1"}, {"from": "2026-12-6"},
    {"from": "2026-12-09", "to": "2026-12-01"}], ids=str)
def test_bad_period_is_422_on_every_report(client, path, params):
    url, query = _p(path, **params)
    assert client.get(url, params=query).status_code == 422


def test_empty_period_params_mean_no_filter(client):
    assert client.get("/api/summary", params={"from": "", "to": ""}).json()["revenue_kopecks"] == 690000


def test_period_from_equals_to_is_allowed_and_inclusive(client):
    s = client.get("/api/summary", params={"from": "2026-12-07", "to": "2026-12-07"}).json()
    assert s["revenue_kopecks"] == 240000 and s["profit_kopecks"] == 76000


def test_report_stock_ignores_period(client):
    a = client.get("/api/summary").json()["stock_value_kopecks"]
    b = client.get("/api/summary", params={"from": "2030-01-01"}).json()["stock_value_kopecks"]
    assert a == b == 280000
    assert client.get("/api/stock").json()["summary"] == client.get("/api/stock").json()["summary"]


def test_drilldown_requires_metric_and_rejects_bad_type(client):
    assert client.get("/api/drilldown").status_code == 422
    assert client.get("/api/drilldown", params={"metric": "expenses", "type": "tax"}).status_code == 422


@pytest.mark.parametrize("metric", ["revenue", "cogs", "expenses", "profit"])
def test_api_drilldown_sums_match_summary_for_every_period_and_filter(client, metric):
    key = {"revenue": "revenue_kopecks", "cogs": "cogs_kopecks", "expenses": "expenses_kopecks", "profit": "profit_kopecks"}[metric]
    for f, t in [(None, None), ("2026-12-05", "2026-12-06"), ("2026-12-07", None), (None, "2026-12-05"), ("2027-01-01", None)]:
        q = {k: v for k, v in (("from", f), ("to", t)) if v}
        total = sum(r["amount_kopecks"] for r in client.get("/api/drilldown", params={"metric": metric, **q}).json())
        assert total == client.get("/api/summary", params=q).json()[key]
        for p in client.get("/api/products", params=q).json():
            rows = client.get("/api/drilldown", params={"metric": metric, "product": p["sku"], **q}).json()
            assert sum(r["amount_kopecks"] for r in rows) == p[key]
        for m in client.get("/api/marketplaces", params=q).json():
            rows = client.get("/api/drilldown", params={"metric": metric, "marketplace": m["code"], **q}).json()
            assert sum(r["amount_kopecks"] for r in rows) == m[key]


# ---------- пересчёт задним числом через API ----------

def test_backdated_receipt_changes_cost_of_already_sold_goods(client):
    assert client.get("/api/summary").json()["cogs_kopecks"] == 400000
    r = client.post("/api/receipts", json={"date": "2026-11-20", "product_sku": "A", "qty": 4, "price_kopecks": 50000})
    assert r.status_code == 200
    # теперь А продано дешёвыми партиями 11.20: 3 шт по 500 вместо 800/1000/1000
    s = client.get("/api/summary").json()
    assert s["cogs_kopecks"] == 3 * 50000 + 120000
    assert s["profit_kopecks"] == 690000 - s["cogs_kopecks"] - 129000
    stock = {r["sku"]: r["value_kopecks"] for r in client.get("/api/stock").json()["summary"]}
    assert stock == {"A": 80000 + 300000 + 50000, "B": 180000}       # 1 шт новой партии + старые партии А
    assert s["stock_value_kopecks"] == 610000
    purchases = sum(r["qty"] * r["price_kopecks"] for r in client.get("/api/receipts").json())
    assert s["cogs_kopecks"] + s["stock_value_kopecks"] == purchases


def test_sale_over_stock_via_backdated_sale_is_rejected(client):
    r = client.post("/api/sales", json={**SALE, "date": "2026-12-04", "product_sku": "B", "qty": 6, "price_kopecks": 100})
    assert r.status_code == 422 and "Недостаточно" in r.json()["detail"]


# ---------- сбои и откат ----------

@pytest.mark.parametrize("path,body", [("/api/receipts", RECEIPT), ("/api/sales", {**SALE, "commission_kopecks": 5})])
def test_unexpected_failure_rolls_back_and_returns_500(fail_client, monkeypatch, path, body):
    before = _state(fail_client)

    def boom(conn):
        raise RuntimeError("сбой при пересчёте")

    with monkeypatch.context() as m:
        m.setattr("app.main.recalculate_fifo", boom)
        assert fail_client.post(path, json=body).status_code == 500
    assert _state(fail_client) == before                      # ни строки не осталось
    assert fail_client.post(path, json=body).status_code == 200


def test_reset_returns_seed_after_changes(client):
    client.post("/api/receipts", json={**RECEIPT, "qty": 7})
    client.post("/api/sales", json={**SALE, "qty": 2, "commission_kopecks": 9})
    assert client.get("/api/summary").json()["revenue_kopecks"] != 690000
    assert client.post("/api/reset").status_code == 200
    s = client.get("/api/summary").json()
    assert (s["revenue_kopecks"], s["cogs_kopecks"], s["expenses_kopecks"], s["profit_kopecks"], s["stock_value_kopecks"]) \
        == (690000, 400000, 129000, 161000, 280000)
    assert len(client.get("/api/sales").json()) == 3 and len(client.get("/api/receipts").json()) == 3
    assert client.post("/api/reset").status_code == 200       # повторный сброс безопасен


def test_reset_reports_missing_seed_and_unexpected_errors(fail_client, monkeypatch):
    def no_file(conn):
        raise FileNotFoundError("Seed file not found: x")

    def broken(conn):
        raise RuntimeError("битый seed")

    monkeypatch.setattr("app.main.load_seed", no_file)
    r = fail_client.post("/api/reset")
    assert r.status_code == 500 and "Seed file not found" in r.json()["detail"]
    monkeypatch.setattr("app.main.load_seed", broken)
    r = fail_client.post("/api/reset")
    assert r.status_code == 500 and "битый seed" in r.json()["detail"]


# ---------- страница и справочники ----------

def test_root_serves_dashboard(client):
    r = client.get("/")
    assert r.status_code == 200 and "EXPIM" in r.text and "tab-sales" in r.text
    assert client.get("/static/index.html").status_code == 200


def test_root_fallback_when_frontend_missing(client, monkeypatch, tmp_path):
    monkeypatch.setattr("app.main.STATIC_DIR", tmp_path / "нет-такой-папки")
    assert "Frontend not found" in client.get("/").text


def test_lists_are_sorted_newest_first_and_expose_remaining_qty(client):
    receipts = client.get("/api/receipts").json()
    assert [r["date"] for r in receipts] == sorted((r["date"] for r in receipts), reverse=True)
    assert {r["sku"]: r["remaining_qty"] for r in receipts if r["date"] == "2026-12-03"} == {"A": 1}
    sales = client.get("/api/sales").json()
    assert [s["date"] for s in sales] == ["2026-12-07", "2026-12-06", "2026-12-05"]
    assert all(s["status"] == "completed" for s in sales)


def test_receipt_domain_error_from_recalculation_is_422_and_rolled_back(client, monkeypatch):
    """Защитная ветка: если пересчёт после поступления вдруг сообщает о нехватке остатка, поступление не сохраняется."""
    before = _state(client)

    def short(conn):
        raise ValueError("Недостаточно остатка (имитация)")

    with monkeypatch.context() as m:
        m.setattr("app.main.recalculate_fifo", short)
        r = client.post("/api/receipts", json=RECEIPT)
    assert r.status_code == 422 and "Недостаточно" in r.json()["detail"]
    assert _state(client) == before
