# Архитектура EXPIM — Прототип управленческой аналитики

## 1. Схема архитектуры (Mermaid)
```mermaid
graph TB
    subgraph Sources[Источники данных]
        OzonAPI[Ozon API mock]
        WBAPI[WB API mock]
        Manual[Ручной ввод]
    end
    subgraph Integration[Слой интеграции]
        Adapters[Коннекторы fetch]
        RawEvents[raw_events JSON+hash]
        Normalizer[Нормализация дедупликация]
    end
    subgraph Core[Ядро системы]
        Products[products SKU]
        Receipts[purchase_receipts FIFO]
        Sales[sales продажи]
        FinOps[financial_operations журнал]
        FIFOD[FIFO движок]
        Allocations[fifo_allocations связь]
    end
    subgraph Views[Витрины отчёты]
        SummaryView[summary KPI]
        ProductView[products_report]
        MPView[marketplaces_report]
        StockView[stock остатки]
        DrilldownView[drilldown детализация]
    end
    subgraph Interface[Интерфейс]
        UI[Dashboard HTML Chart.js]
        API[REST API FastAPI]
    end
    subgraph Extensions[Точки расширения]
        Procurement[Закупки]
        Warehouse[Склад]
        AI[ИИ агенты]
    end
    OzonAPI --> Adapters
    WBAPI --> Adapters
    Manual --> Core
    Adapters --> RawEvents
    RawEvents --> Normalizer
    Normalizer --> Core
    Products --> Receipts
    Products --> Sales
    Receipts --> FIFOD
    Sales --> FIFOD
    FIFOD --> Allocations
    Sales --> FinOps
    Allocations --> SummaryView
    Core --> Views
    Views --> API
    API --> UI
    Core -.-> Extensions
```

## 2. ER-диаграмма
```mermaid
erDiagram
    products ||--o{ purchase_receipts : has
    products ||--o{ sales : sold_in
    products ||--o{ financial_operations : related_to
    marketplaces ||--o{ sales : via
    marketplaces ||--o{ financial_operations : charged_by
    product_marketplace_ids }o--|| products : maps
    product_marketplace_ids }o--|| marketplaces : maps_to
    purchase_receipts ||--o{ fifo_allocations : allocated_from
    sales ||--o{ fifo_allocations : allocates
    sales ||--o{ financial_operations : generates
    sales ||--o{ returns : returned_via
```

## 3. Связи данных
Цепочка расчёта: **Поступление (партия) -> Аллокация FIFO <- Продажа -> Финансовые операции продажи -> Отчёт.**

- `purchase_receipts` хранит партии: дата, товар, количество, цена закупки, остаток партии (`remaining_qty`).
- `sales` хранит продажи по площадкам; площадка и товар заданы внешними ключами `marketplace_id`, `product_id`.
- `fifo_allocations` связывает продажу с партиями: сколько штук и на какую сумму списано из какой партии.
  Себестоимость продажи = сумма её аллокаций; остаток партии = количество - сумма её аллокаций.
- `financial_operations` — единый журнал расходов (комиссия, логистика, реклама); каждая операция ссылается на
  продажу (`sale_id`), товар и площадку. Новые типы операций добавляются значением `type`, без изменения схемы.
- Все сущности привязаны к единому `product_id`. Идентификаторы товара на площадках (артикул Ozon, nmID Wildberries)
  хранятся отдельно в `product_marketplace_ids` (уникальны в пределах площадки), а не в `products`.

## 4. Интеграции с Ozon и Wildberries
Поток: **Коннектор -> raw_events (сырой JSON + хэш) -> нормализация -> ядро (sales, financial_operations, returns) -> полный пересчёт FIFO.**

1. Коннектор реализует интерфейс `MarketplaceAdapter.fetch(since, until)` и скрывает различия API; результат каждого запуска
   фиксируется в `sync_runs` (период, статус, число записей, ошибка).
2. Сырые ответы сохраняются в `raw_events` до разбора: при ошибке нормализации ничего не теряется, разбор можно повторить.
3. Нормализация сопоставляет внешний идентификатор (`sku` Ozon, `nm_id` WB) с внутренним товаром через
   `product_marketplace_ids`; неизвестный идентификатор попадает в очередь «требует сопоставления», а не отбрасывается.
4. Идемпотентность: ключ события `(источник, external_id)` и хэш содержимого. Повторное получение того же события с тем
   же хэшем игнорируется; с другим хэшем — это исправление площадки, оно обновляет нормализованную запись.
5. Данные задним числом: коннектор каждый раз перечитывает скользящее окно (например, 30-60 дней) и сравнивает хэши.
   Любое реальное изменение продажи, возврата или расхода запускает полный пересчёт FIFO, поэтому отчёты за прошлые
   периоды остаются согласованными (так уже работает ручной ввод поступления задним числом).

## 5. Расширяемость
Новые модули (закупки, склад, ИИ-ассистенты) подключаются как отдельные пакеты, которые читают и пишут в те же таблицы
через общие правила (деньги в копейках, внешние ключи на `products`/`marketplaces`). Основа не переделывается:
новая площадка = новый адаптер и строка в `marketplaces`; новая статья расходов = новое значение `financial_operations.type`;
новый отчёт = новый запрос поверх существующих таблиц. Модуль закупок, например, создаёт `purchase_receipts`,
а модуль склада добавляет таблицу перемещений со ссылкой на `products`.

## 6. Обоснование решений
1. SQLite для прототипа — нулевая настройка; схема совместима с переходом на PostgreSQL.
2. Копейки как INTEGER — нет ошибок округления; тест проверяет, что в схеме нет столбцов REAL, а в ответах API все суммы `int`.
3. Полный пересчёт FIFO — простота и гарантированная согласованность при любых правках задним числом.
   Измерено (Python 3.12, SQLite 3.45): 20 000 продаж пересчитываются за 0,36 с, 50 000 — за 0,97 с.
4. Единый журнал `financial_operations` — гибкость типов расходов.
5. `fifo_allocations` — аудиторский след себестоимости: из любой цифры можно дойти до партии.
6. `raw_events` перед нормализацией — защита от потери данных (проектное решение).
7. Хэш содержимого — дешёвая идемпотентность (проектное решение).
8. REST API + статичный HTML — минимум зависимостей, запуск одной командой.
9. Без ORM — прозрачные SQL-запросы, их же можно приложить к отчётности (`sql/report_profit.sql`).
10. `reports.py` и `fifo.py` разделены: расчёт себестоимости и расчёт показателей меняются независимо.
11. Транзакционность: пересчёт FIFO выполняется до commit, поэтому продажа сверх остатка откатывается целиком.
12. Индекс `idx_finops_product`: без него отчёт по товарам делал полный просмотр журнала операций по каждому товару;
    на 50 000 продаж и 200 товарах время упало с 1,44 до 0,15 с.
13. Верхние границы количества и цен при вводе: защита целочисленной арифметики SQLite от переполнения.

## 7. Что реализовано, а что только спроектировано
| Часть | Статус |
|---|---|
| Таблицы ядра, FIFO-движок, отчёты, детализация, API, дашборд, SQL-отчёт | Реализовано и покрыто тестами |
| Ручной ввод поступлений и продаж с пересчётом, в том числе задним числом | Реализовано |
| Mock-адаптеры Ozon и WB (`app/adapters/`) | Реализовано как заглушки: возвращают фиксированные события, к БД не подключены |
| Загрузчик `raw_events` / `sync_runs`, нормализация, дедупликация по хэшу | Только схема таблиц и проект (раздел 4), кода нет |
| Уникальный ключ продажи `(marketplace_id, external_id)` | Не создан; колонка `sales.external_id` есть, ограничения нет |
| Возвраты (`returns`) | Только таблица; возврат товара в партию FIFO не реализован |
| Связь `raw_events` -> `sync_runs` | Не реализована (колонки-ссылки в схеме нет) |
