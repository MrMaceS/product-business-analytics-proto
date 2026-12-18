"""Отчёты. Все суммы в копейках (INTEGER)."""

EXPENSE_TYPES = ("commission", "logistics", "ads")
_EXP_IN = "('commission','logistics','ads')"


def _range(col, from_date, to_date):
    """Возвращает (' AND col >= ? AND col <= ?', [params]) для заданных границ."""
    sql, params = "", []
    if from_date:
        sql += f" AND {col} >= ?"
        params.append(from_date)
    if to_date:
        sql += f" AND {col} <= ?"
        params.append(to_date)
    return sql, params


def _margin(profit, revenue):
    return round(profit * 100 / revenue, 2) if revenue > 0 else 0


def get_summary(conn, from_date=None, to_date=None):
    cur = conn.cursor()
    ds, ps = _range("s.date", from_date, to_date)
    df, pf = _range("fo.date", from_date, to_date)

    revenue = cur.execute(
        f"SELECT COALESCE(SUM(s.qty * s.price_kopecks), 0) FROM sales s WHERE 1=1{ds}", ps
    ).fetchone()[0]
    cogs = cur.execute(
        f"SELECT COALESCE(SUM(fa.cost_kopecks), 0) FROM fifo_allocations fa "
        f"JOIN sales s ON fa.sale_id = s.id WHERE 1=1{ds}", ps
    ).fetchone()[0]
    exp = cur.execute(
        f"SELECT "
        f"COALESCE(SUM(CASE WHEN fo.type = 'commission' THEN fo.amount_kopecks END), 0) AS commission, "
        f"COALESCE(SUM(CASE WHEN fo.type = 'logistics'  THEN fo.amount_kopecks END), 0) AS logistics, "
        f"COALESCE(SUM(CASE WHEN fo.type = 'ads'        THEN fo.amount_kopecks END), 0) AS ads "
        f"FROM financial_operations fo WHERE fo.type IN {_EXP_IN}{df}", pf
    ).fetchone()
    stock_value = cur.execute(
        "SELECT COALESCE(SUM(remaining_qty * price_kopecks), 0) FROM purchase_receipts WHERE remaining_qty > 0"
    ).fetchone()[0]

    total_exp = exp["commission"] + exp["logistics"] + exp["ads"]
    profit = revenue - cogs - total_exp
    return {
        "revenue_kopecks": revenue,
        "cogs_kopecks": cogs,
        "expenses_kopecks": total_exp,
        "profit_kopecks": profit,
        "margin_percent": _margin(profit, revenue),
        "stock_value_kopecks": stock_value,
        "commission_kopecks": exp["commission"],
        "logistics_kopecks": exp["logistics"],
        "ads_kopecks": exp["ads"],
    }


def get_products_report(conn, from_date=None, to_date=None):
    ds, ps = _range("s.date", from_date, to_date)
    df, pf = _range("fo.date", from_date, to_date)
    # Каждая метрика — отдельный подзапрос: так JOIN-ы не размножают строки.
    sql = f"""
        SELECT p.sku, p.name,
          COALESCE((SELECT SUM(s.qty * s.price_kopecks) FROM sales s
                    WHERE s.product_id = p.id{ds}), 0) AS revenue_kopecks,
          COALESCE((SELECT SUM(fa.cost_kopecks) FROM fifo_allocations fa
                    JOIN sales s ON fa.sale_id = s.id
                    WHERE s.product_id = p.id{ds}), 0) AS cogs_kopecks,
          COALESCE((SELECT SUM(fo.amount_kopecks) FROM financial_operations fo
                    WHERE fo.product_id = p.id AND fo.type IN {_EXP_IN}{df}), 0) AS expenses_kopecks,
          COALESCE((SELECT SUM(pr.remaining_qty) FROM purchase_receipts pr
                    WHERE pr.product_id = p.id), 0) AS stock_qty,
          COALESCE((SELECT SUM(pr.remaining_qty * pr.price_kopecks) FROM purchase_receipts pr
                    WHERE pr.product_id = p.id), 0) AS stock_value_kopecks
        FROM products p ORDER BY p.sku"""
    results = []
    for row in conn.execute(sql, ps + ps + pf).fetchall():
        profit = row["revenue_kopecks"] - row["cogs_kopecks"] - row["expenses_kopecks"]
        results.append({
            "sku": row["sku"], "name": row["name"],
            "revenue_kopecks": row["revenue_kopecks"],
            "cogs_kopecks": row["cogs_kopecks"],
            "expenses_kopecks": row["expenses_kopecks"],
            "profit_kopecks": profit,
            "margin_percent": _margin(profit, row["revenue_kopecks"]),
            "stock_qty": row["stock_qty"],
            "stock_value_kopecks": row["stock_value_kopecks"],
        })
    return results


def get_marketplaces_report(conn, from_date=None, to_date=None):
    ds, ps = _range("s.date", from_date, to_date)
    df, pf = _range("fo.date", from_date, to_date)
    sql = f"""
        SELECT m.code, m.name,
          COALESCE((SELECT SUM(s.qty * s.price_kopecks) FROM sales s
                    WHERE s.marketplace_id = m.id{ds}), 0) AS revenue_kopecks,
          COALESCE((SELECT SUM(fa.cost_kopecks) FROM fifo_allocations fa
                    JOIN sales s ON fa.sale_id = s.id
                    WHERE s.marketplace_id = m.id{ds}), 0) AS cogs_kopecks,
          COALESCE((SELECT SUM(fo.amount_kopecks) FROM financial_operations fo
                    WHERE fo.marketplace_id = m.id AND fo.type IN {_EXP_IN}{df}), 0) AS expenses_kopecks
        FROM marketplaces m"""
    results = []
    for row in conn.execute(sql, ps + ps + pf).fetchall():
        profit = row["revenue_kopecks"] - row["cogs_kopecks"] - row["expenses_kopecks"]
        results.append({
            "code": row["code"], "name": row["name"],
            "revenue_kopecks": row["revenue_kopecks"],
            "cogs_kopecks": row["cogs_kopecks"],
            "expenses_kopecks": row["expenses_kopecks"],
            "profit_kopecks": profit,
            "margin_percent": _margin(profit, row["revenue_kopecks"]),
        })
    results.sort(key=lambda r: (-r["revenue_kopecks"], r["code"]))
    return results


def get_drilldown(conn, metric, product_sku=None, marketplace_code=None,
                  from_date=None, to_date=None, expense_type=None):
    """Детализация метрики до строк: продажи, партии FIFO, операции расходов."""
    if expense_type and expense_type not in EXPENSE_TYPES:
        raise ValueError(f"Unknown expense type: {expense_type}")

    def where(date_col):
        conds, params = ["1=1"], []
        if product_sku:
            conds.append("p.sku = ?")
            params.append(product_sku)
        if marketplace_code:
            conds.append("m.code = ?")
            params.append(marketplace_code)
        ds, dp = _range(date_col, from_date, to_date)
        return " AND ".join(conds) + ds, params + dp

    def run(sql, params):
        return [dict(r) for r in conn.execute(sql, params).fetchall()]

    sales_join = ("JOIN products p ON s.product_id = p.id "
                  "JOIN marketplaces m ON s.marketplace_id = m.id")
    fo_join = ("LEFT JOIN products p ON fo.product_id = p.id "
               "LEFT JOIN marketplaces m ON fo.marketplace_id = m.id")
    fo_type = f"fo.type IN {_EXP_IN}" + (" AND fo.type = ?" if expense_type else "")
    fo_type_params = [expense_type] if expense_type else []

    if metric == "revenue":
        w, p = where("s.date")
        return run(
            f"SELECT s.id AS sale_id, s.date, p.sku AS product_sku, p.name AS product_name, "
            f"m.code AS marketplace_code, m.name AS marketplace_name, s.qty, s.price_kopecks, "
            f"s.qty * s.price_kopecks AS amount_kopecks "
            f"FROM sales s {sales_join} WHERE {w} ORDER BY s.date DESC, s.id DESC", p)

    if metric == "cogs":
        w, p = where("s.date")
        return run(
            f"SELECT s.id AS sale_id, s.date, p.sku AS product_sku, p.name AS product_name, "
            f"m.code AS marketplace_code, m.name AS marketplace_name, fa.qty, "
            f"pr.price_kopecks AS unit_cost_kopecks, fa.cost_kopecks AS amount_kopecks, "
            f"pr.id AS receipt_id, pr.date AS receipt_date "
            f"FROM fifo_allocations fa JOIN sales s ON fa.sale_id = s.id {sales_join} "
            f"JOIN purchase_receipts pr ON fa.receipt_id = pr.id "
            f"WHERE {w} ORDER BY s.date DESC, s.id DESC, fa.id ASC", p)

    if metric == "expenses":
        w, p = where("fo.date")
        return run(
            f"SELECT fo.id AS operation_id, fo.date, fo.type, p.sku AS product_sku, "
            f"p.name AS product_name, m.code AS marketplace_code, m.name AS marketplace_name, "
            f"fo.amount_kopecks AS amount_kopecks, fo.sale_id "
            f"FROM financial_operations fo {fo_join} "
            f"WHERE {fo_type} AND {w} ORDER BY fo.date DESC, fo.id DESC", fo_type_params + p)

    if metric == "profit":
        rows = []
        w, p = where("s.date")
        rows += run(
            f"SELECT 'revenue' AS type, s.id AS ref_id, s.date, p.sku AS product_sku, "
            f"p.name AS product_name, m.code AS marketplace_code, m.name AS marketplace_name, "
            f"s.qty * s.price_kopecks AS amount_kopecks, NULL AS expense_type "
            f"FROM sales s {sales_join} WHERE {w}", p)
        rows += run(
            f"SELECT 'cogs' AS type, fa.id AS ref_id, s.date, p.sku AS product_sku, "
            f"p.name AS product_name, m.code AS marketplace_code, m.name AS marketplace_name, "
            f"-fa.cost_kopecks AS amount_kopecks, NULL AS expense_type "
            f"FROM fifo_allocations fa JOIN sales s ON fa.sale_id = s.id {sales_join} WHERE {w}", p)
        w, p = where("fo.date")
        rows += run(
            f"SELECT 'expense' AS type, fo.id AS ref_id, fo.date, p.sku AS product_sku, "
            f"p.name AS product_name, m.code AS marketplace_code, m.name AS marketplace_name, "
            f"-fo.amount_kopecks AS amount_kopecks, fo.type AS expense_type "
            f"FROM financial_operations fo {fo_join} WHERE {fo_type} AND {w}", fo_type_params + p)
        rows.sort(key=lambda r: (r["date"] or "", r["type"]), reverse=True)
        return rows

    raise ValueError(f"Unknown metric: {metric}")
