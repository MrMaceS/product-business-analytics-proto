"""FIFO-движок.

recalculate_fifo НЕ делает commit: вызывающий код сам решает, фиксировать
изменения или откатить их (например, при нехватке остатка).
"""


def recalculate_fifo(conn):
    cur = conn.cursor()
    cur.execute("UPDATE purchase_receipts SET remaining_qty = qty")
    cur.execute("DELETE FROM fifo_allocations")
    cur.execute(
        "SELECT s.id, s.date, s.product_id, s.qty, p.sku "
        "FROM sales s JOIN products p ON p.id = s.product_id "
        "ORDER BY s.date ASC, s.id ASC"
    )
    sales = cur.fetchall()

    for sale in sales:
        sale_id, sale_date, product_id = sale["id"], sale["date"], sale["product_id"]
        qty_needed = sale["qty"]
        cur.execute(
            "SELECT id, price_kopecks, remaining_qty FROM purchase_receipts "
            "WHERE product_id = ? AND remaining_qty > 0 AND date <= ? "
            "ORDER BY date ASC, id ASC",
            (product_id, sale_date),
        )
        allocated_total = 0
        for receipt in cur.fetchall():
            if allocated_total >= qty_needed:
                break
            # Здесь qty_needed - allocated_total > 0 (иначе сработал break), remaining_qty > 0 (фильтр SQL).
            alloc_qty = min(qty_needed - allocated_total, receipt["remaining_qty"])
            cost = alloc_qty * receipt["price_kopecks"]
            cur.execute(
                "INSERT INTO fifo_allocations (sale_id, receipt_id, qty, cost_kopecks) VALUES (?, ?, ?, ?)",
                (sale_id, receipt["id"], alloc_qty, cost),
            )
            cur.execute(
                "UPDATE purchase_receipts SET remaining_qty = ? WHERE id = ?",
                (receipt["remaining_qty"] - alloc_qty, receipt["id"]),
            )
            allocated_total += alloc_qty

        if allocated_total < qty_needed:
            raise ValueError(
                f"Недостаточно остатка товара {sale['sku']} на дату {sale_date}: "
                f"нужно {qty_needed}, доступно {allocated_total}"
            )


def get_stock_summary(conn):
    cur = conn.cursor()
    cur.execute(
        "SELECT p.sku, p.name, COALESCE(SUM(pr.remaining_qty), 0) AS qty, "
        "COALESCE(SUM(pr.remaining_qty * pr.price_kopecks), 0) AS value_kopecks "
        "FROM products p LEFT JOIN purchase_receipts pr ON p.id = pr.product_id AND pr.remaining_qty > 0 "
        "GROUP BY p.id, p.sku, p.name ORDER BY p.sku"
    )
    return [dict(row) for row in cur.fetchall()]


def get_remaining_batches(conn, product_sku=None):
    cur = conn.cursor()
    query = (
        "SELECT pr.id, pr.date, p.sku AS product_sku, p.name AS product_name, "
        "pr.remaining_qty AS qty, pr.price_kopecks AS unit_price_kopecks, "
        "pr.remaining_qty * pr.price_kopecks AS total_value_kopecks "
        "FROM purchase_receipts pr JOIN products p ON pr.product_id = p.id WHERE pr.remaining_qty > 0"
    )
    params = []
    if product_sku:
        query += " AND p.sku = ?"
        params.append(product_sku)
    query += " ORDER BY pr.date ASC, pr.id ASC"
    cur.execute(query, params)
    return [dict(row) for row in cur.fetchall()]
