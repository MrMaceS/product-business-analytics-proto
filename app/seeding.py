"""Загрузка seed.json в базу. Используется и seed.py, и POST /api/reset."""
import json
from pathlib import Path

from app.fifo import recalculate_fifo

SEED_PATH = Path(__file__).parent.parent / "data" / "seed.json"

# Порядок важен из-за внешних ключей: сначала зависимые таблицы.
CLEAR_ORDER = [
    "fifo_allocations", "financial_operations", "returns", "sales",
    "purchase_receipts", "product_marketplace_ids", "raw_events", "sync_runs",
    "marketplaces", "products",
]


def load_seed(conn, seed_path=SEED_PATH):
    """Очищает таблицы и заполняет их из seed.json. Commit делает вызывающий."""
    seed_path = Path(seed_path)
    if not seed_path.exists():
        raise FileNotFoundError(f"Seed file not found: {seed_path}")
    with open(seed_path, encoding="utf-8") as f:
        seed = json.load(f)

    cur = conn.cursor()
    for table in CLEAR_ORDER:
        cur.execute(f"DELETE FROM {table}")
    cur.execute("DELETE FROM sqlite_sequence")

    for prod in seed["products"]:
        cur.execute("INSERT INTO products (sku, name) VALUES (?, ?)", (prod["sku"], prod["name"]))
    for mp in seed["marketplaces"]:
        cur.execute("INSERT INTO marketplaces (code, name) VALUES (?, ?)", (mp["code"], mp["name"]))

    product_map = {r["sku"]: r["id"] for r in cur.execute("SELECT id, sku FROM products")}
    mp_map = {r["code"]: r["id"] for r in cur.execute("SELECT id, code FROM marketplaces")}

    for rec in seed["receipts"]:
        cur.execute(
            "INSERT INTO purchase_receipts (date, product_id, qty, price_kopecks, remaining_qty) VALUES (?, ?, ?, ?, ?)",
            (rec["date"], product_map[rec["product_sku"]], rec["qty"], rec["price_kopecks"], rec["qty"]),
        )
    for sale in seed["sales"]:
        cur.execute(
            "INSERT INTO sales (date, marketplace_id, product_id, qty, price_kopecks) VALUES (?, ?, ?, ?, ?)",
            (sale["date"], mp_map[sale["marketplace_code"]], product_map[sale["product_sku"]], sale["qty"], sale["price_kopecks"]),
        )

    # Расходы привязываются к продаже пары «товар + площадка», дата расхода — дата продажи.
    # Если в строке расходов указано "date", берётся продажа с этой датой, иначе первая по дате.
    for exp in seed["expenses"]:
        product_id = product_map[exp["product_sku"]]
        mp_id = mp_map[exp["marketplace_code"]]
        cur.execute(
            "SELECT id, date FROM sales WHERE product_id = ? AND marketplace_id = ? "
            "AND (? IS NULL OR date = ?) ORDER BY date ASC, id ASC LIMIT 1",
            (product_id, mp_id, exp.get("date"), exp.get("date")),
        )
        sale_row = cur.fetchone()
        if not sale_row:
            continue
        for exp_type in ("commission", "logistics", "ads"):
            amount = exp.get(f"{exp_type}_kopecks", 0)
            if amount > 0:
                cur.execute(
                    "INSERT INTO financial_operations (type, amount_kopecks, marketplace_id, product_id, sale_id, date) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (exp_type, amount, mp_id, product_id, sale_row["id"], sale_row["date"]),
                )

    recalculate_fifo(conn)
