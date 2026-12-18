from abc import ABC, abstractmethod


class MarketplaceAdapter(ABC):
    """Общий интерфейс коннектора площадки: fetch(since, until) -> список событий."""

    @abstractmethod
    def fetch(self, since: str, until: str) -> list[dict]:
        ...
