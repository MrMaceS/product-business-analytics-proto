-- Прибыль по товарам и площадкам за период.
-- Параметры: :from_date, :to_date (любой можно передать NULL — граница не применяется).
-- COGS и расходы сначала агрегируются по продаже (CTE), и только потом
-- присоединяются: прямой JOIN fifo_allocations + financial_operations размножает
-- строки и завышает выручку/расходы.
-- Учитываются расходы, привязанные к продаже (sale_id).
WITH cogs AS (
    SELECT sale_id, SUM(cost_kopecks) AS cogs_kopecks
    FROM fifo_allocations
    GROUP BY sale_id
),
exp AS (
    SELECT sale_id, SUM(amount_kopecks) AS expenses_kopecks
    FROM financial_operations
    WHERE type IN ('commission', 'logistics', 'ads') AND sale_id IS NOT NULL
    GROUP BY sale_id
)
SELECT
    p.sku  AS product_sku,  p.name AS product_name,
    m.code AS marketplace_code, m.name AS marketplace_name,
    SUM(s.qty * s.price_kopecks)                         AS revenue_kopecks,
    COALESCE(SUM(c.cogs_kopecks), 0)                     AS cogs_kopecks,
    COALESCE(SUM(e.expenses_kopecks), 0)                 AS expenses_kopecks,
    SUM(s.qty * s.price_kopecks) - COALESCE(SUM(c.cogs_kopecks), 0) - COALESCE(SUM(e.expenses_kopecks), 0)
                                                         AS profit_kopecks,
    CASE WHEN SUM(s.qty * s.price_kopecks) > 0
         THEN ROUND((SUM(s.qty * s.price_kopecks) - COALESCE(SUM(c.cogs_kopecks), 0) - COALESCE(SUM(e.expenses_kopecks), 0))
                    * 100.0 / SUM(s.qty * s.price_kopecks), 2)
         ELSE 0 END                                      AS margin_percent
FROM sales s
JOIN products p     ON s.product_id = p.id
JOIN marketplaces m ON s.marketplace_id = m.id
LEFT JOIN cogs c ON c.sale_id = s.id
LEFT JOIN exp  e ON e.sale_id = s.id
WHERE (:from_date IS NULL OR s.date >= :from_date)
  AND (:to_date   IS NULL OR s.date <= :to_date)
GROUP BY p.sku, p.name, m.code, m.name
ORDER BY profit_kopecks DESC;
