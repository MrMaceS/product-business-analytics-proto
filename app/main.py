import re
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.db import connection, init_db, reset_db
from app.fifo import get_remaining_batches, get_stock_summary, recalculate_fifo
from app.reports import get_drilldown, get_marketplaces_report, get_products_report, get_summary
from app.seeding import load_seed

BASE_DIR = Path(__file__).parent.parent
STATIC_DIR = BASE_DIR / "static"

# Верхние границы защищают целочисленную арифметику SQLite (64 бита) от переполнения.
MAX_QTY = 1_000_000
MAX_KOPECKS = 1_000_000_000  # 10 млн ₽ за единицу / за статью расходов
_INT_RE = re.compile(r"-?[0-9]+", re.ASCII)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="EXPIM Analytics Prototype", lifespan=lifespan)
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ---------- валидация ----------

def _as_int(data: dict, key: str, default: int = 0, maximum: int = MAX_KOPECKS) -> int:
    """Строго целое: 1.9, true, «abc», «--5» отклоняются, а не обрезаются молча."""
    v = data.get(key, default)
    if v is None:
        v = default
    if isinstance(v, str) and _INT_RE.fullmatch(v.strip()):
        v = int(v)
    if isinstance(v, bool) or not isinstance(v, int):
        raise HTTPException(status_code=422, detail=f"Поле {key} должно быть целым числом")
    if abs(v) > maximum:
        raise HTTPException(status_code=422, detail=f"Поле {key} слишком большое (максимум {maximum})")
    return v


def _as_date(data: dict, key: str = "date") -> str:
    return _iso_date(data.get(key), "Дата должна быть в формате ГГГГ-ММ-ДД")


def _iso_date(value, message: str) -> str:
    """Принимает только ГГГГ-ММ-ДД. fromisoformat в Python 3.11+ понимает ещё и 20261206,
    и 2026-W50-1; такие строки нельзя сравнивать с датами в базе как текст."""
    text = str(value)
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        raise HTTPException(status_code=422, detail=message)
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise HTTPException(status_code=422, detail=message) from None


def _validate_period(from_date: str | None, to_date: str | None) -> tuple[str | None, str | None]:
    """Возвращает нормализованные границы периода (или None, если граница не задана)."""
    msg = "Период задаётся датами ГГГГ-ММ-ДД"
    f = _iso_date(from_date, msg) if from_date else None
    t = _iso_date(to_date, msg) if to_date else None
    if f and t and f > t:
        raise HTTPException(status_code=422, detail="Дата «с» позже даты «по»")
    return f, t


# ---------- страницы ----------

@app.get("/", response_class=HTMLResponse)
def read_root():
    html_path = STATIC_DIR / "index.html"
    if html_path.exists():
        return html_path.read_text(encoding="utf-8")
    return "<h1>EXPIM Analytics</h1><p>Frontend not found.</p>"


# ---------- отчёты ----------

@app.get("/api/summary")
def api_summary(from_date: str | None = Query(None, alias="from"),
                to_date: str | None = Query(None, alias="to")):
    from_date, to_date = _validate_period(from_date, to_date)
    with connection() as conn:
        return get_summary(conn, from_date, to_date)


@app.get("/api/products")
def api_products(from_date: str | None = Query(None, alias="from"),
                 to_date: str | None = Query(None, alias="to")):
    from_date, to_date = _validate_period(from_date, to_date)
    with connection() as conn:
        return get_products_report(conn, from_date, to_date)


@app.get("/api/marketplaces")
def api_marketplaces(from_date: str | None = Query(None, alias="from"),
                     to_date: str | None = Query(None, alias="to")):
    from_date, to_date = _validate_period(from_date, to_date)
    with connection() as conn:
        return get_marketplaces_report(conn, from_date, to_date)


@app.get("/api/stock")
def api_stock():
    with connection() as conn:
        return {"summary": get_stock_summary(conn), "batches": get_remaining_batches(conn)}


@app.get("/api/drilldown")
def api_drilldown(metric: str = Query(...),
                  product: str | None = Query(None),
                  marketplace: str | None = Query(None),
                  expense_type: str | None = Query(None, alias="type"),
                  from_date: str | None = Query(None, alias="from"),
                  to_date: str | None = Query(None, alias="to")):
    from_date, to_date = _validate_period(from_date, to_date)
    with connection() as conn:
        try:
            return get_drilldown(conn, metric, product, marketplace, from_date, to_date, expense_type)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e


# ---------- поступления ----------

@app.get("/api/receipts")
def api_receipts():
    with connection() as conn:
        rows = conn.execute(
            "SELECT pr.id, pr.date, p.sku, p.name, pr.qty, pr.price_kopecks, pr.remaining_qty "
            "FROM purchase_receipts pr JOIN products p ON pr.product_id = p.id "
            "ORDER BY pr.date DESC, pr.id DESC"
        ).fetchall()
        return [dict(r) for r in rows]


@app.post("/api/receipts")
def api_add_receipt(data: Annotated[dict, Body()]):
    sku = data.get("product_sku")
    date_str = _as_date(data)
    qty = _as_int(data, "qty", maximum=MAX_QTY)
    price = _as_int(data, "price_kopecks")
    if not sku or qty <= 0 or price < 0:
        raise HTTPException(status_code=422, detail="Некорректные данные поступления")

    with connection() as conn:
        product = conn.execute("SELECT id FROM products WHERE sku = ?", (sku,)).fetchone()
        if not product:
            raise HTTPException(status_code=422, detail=f"Товар {sku} не найден")
        try:
            conn.execute(
                "INSERT INTO purchase_receipts (date, product_id, qty, price_kopecks, remaining_qty) VALUES (?, ?, ?, ?, ?)",
                (date_str, product["id"], qty, price, qty),
            )
            recalculate_fifo(conn)
            conn.commit()
        except ValueError as e:
            conn.rollback()
            raise HTTPException(status_code=422, detail=str(e)) from e
        except Exception:
            conn.rollback()
            raise
    return {"status": "ok", "message": "Поступление добавлено"}


# ---------- продажи ----------

@app.get("/api/sales")
def api_sales():
    with connection() as conn:
        rows = conn.execute(
            "SELECT s.id, s.date, m.code AS marketplace_code, m.name AS marketplace_name, "
            "p.sku, p.name AS product_name, s.qty, s.price_kopecks, s.status "
            "FROM sales s JOIN marketplaces m ON s.marketplace_id = m.id "
            "JOIN products p ON s.product_id = p.id ORDER BY s.date DESC, s.id DESC"
        ).fetchall()
        return [dict(r) for r in rows]


@app.post("/api/sales")
def api_add_sale(data: Annotated[dict, Body()]):
    date_str = _as_date(data)
    marketplace_code = data.get("marketplace_code")
    sku = data.get("product_sku")
    qty = _as_int(data, "qty", maximum=MAX_QTY)
    price = _as_int(data, "price_kopecks")
    expenses = {t: _as_int(data, f"{t}_kopecks") for t in ("commission", "logistics", "ads")}
    if not marketplace_code or not sku or qty <= 0 or price < 0 or any(v < 0 for v in expenses.values()):
        raise HTTPException(status_code=422, detail="Некорректные данные продажи")

    with connection() as conn:
        product = conn.execute("SELECT id FROM products WHERE sku = ?", (sku,)).fetchone()
        if not product:
            raise HTTPException(status_code=422, detail=f"Товар {sku} не найден")
        mp = conn.execute("SELECT id FROM marketplaces WHERE code = ?", (marketplace_code,)).fetchone()
        if not mp:
            raise HTTPException(status_code=422, detail=f"Площадка {marketplace_code} не найдена")
        try:
            cur = conn.execute(
                "INSERT INTO sales (date, marketplace_id, product_id, qty, price_kopecks) VALUES (?, ?, ?, ?, ?)",
                (date_str, mp["id"], product["id"], qty, price),
            )
            sale_id = cur.lastrowid
            for exp_type, amount in expenses.items():
                if amount > 0:
                    conn.execute(
                        "INSERT INTO financial_operations (type, amount_kopecks, marketplace_id, product_id, sale_id, date) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (exp_type, amount, mp["id"], product["id"], sale_id, date_str),
                    )
            # Пересчёт FIFO до commit: при нехватке остатка откатывается и сама продажа.
            recalculate_fifo(conn)
            conn.commit()
        except ValueError as e:
            conn.rollback()
            raise HTTPException(status_code=422, detail=str(e)) from e
        except Exception:
            conn.rollback()
            raise
    return {"status": "ok", "message": "Продажа добавлена", "sale_id": sale_id}


# ---------- сброс ----------

@app.post("/api/reset")
def api_reset():
    reset_db()
    with connection() as conn:
        try:
            load_seed(conn)
            conn.commit()
        except FileNotFoundError as e:
            raise HTTPException(status_code=500, detail=str(e)) from e
        except Exception as e:
            conn.rollback()
            raise HTTPException(status_code=500, detail=str(e)) from e
    return {"status": "ok", "message": "Данные сброшены к seed"}
