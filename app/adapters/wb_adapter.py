
from app.adapters.base import MarketplaceAdapter


class WBAdapter(MarketplaceAdapter):
    """Mock-адаптер Wildberries: возвращает фиксированные события вместо вызова API."""

    def fetch(self, since: str, until: str) -> list[dict]:
        return [
            {"external_id": "WB-001", "type": "sale", "nm_id": "wb_nm_A", "qty": 1, "price_kopecks": 150000, "date": "2026-12-06", "commission_kopecks": 15000, "logistics_kopecks": 5000, "ads_kopecks": 10000},
        ]
