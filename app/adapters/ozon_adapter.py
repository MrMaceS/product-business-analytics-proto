
from app.adapters.base import MarketplaceAdapter


class OzonAdapter(MarketplaceAdapter):
    """Mock-адаптер Ozon: возвращает фиксированные события вместо вызова API."""

    def fetch(self, since: str, until: str) -> list[dict]:
        return [
            {"external_id": "OZ-001", "type": "sale", "sku": "ozon_sku_A", "qty": 2, "price_kopecks": 150000, "date": "2026-12-05", "commission_kopecks": 30000, "logistics_kopecks": 10000, "ads_kopecks": 15000},
            {"external_id": "OZ-002", "type": "sale", "sku": "ozon_sku_B", "qty": 2, "price_kopecks": 120000, "date": "2026-12-07", "commission_kopecks": 24000, "logistics_kopecks": 12000, "ads_kopecks": 8000},
        ]
