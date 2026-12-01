"""Limite les appels aux services externes (TheMealDB, USDA, MyMemory).

On compte les vrais appels, pas les pages affichées : une réponse en cache est
gratuite. Les plafonds sont en base, partagés entre les processus. Les caches et les
places pour les traitements lents restent propres à chaque processus."""
import time
from collections import OrderedDict
from contextlib import contextmanager
from threading import BoundedSemaphore, Lock

from app.core import shared_limits

WINDOW_SECONDS = 3600

# Appels par fenêtre d'une heure : (total, par utilisateur).
# L'USDA accepte 1 000 appels par heure et par clé. Avec 500 par fenêtre, on n'en
# dépasse jamais 1 000 sur une heure, même à cheval sur deux fenêtres.
HOURLY_LIMITS: dict[str, tuple[int, int]] = {
    "usda": (500, 250),
    "mealdb": (3000, 600),
    "mymemory": (300, 100),
    "catalogue": (120, 120),
}

# Traitements lents simultanés. Chaque usage a ses propres places : une traduction
# bloquée ne doit pas empêcher d'afficher les recettes.
MAX_CONCURRENT: dict[str, int] = {"recipes": 4, "instructions": 2, "next_day": 4}

_now = time.monotonic
_slots = {name: BoundedSemaphore(size) for name, size in MAX_CONCURRENT.items()}


class ExternalLimitError(Exception):
    """Plafond d'appels atteint ou trop de traitements simultanés."""


def spend(service: str, user_id: int | None = None, count: int = 1) -> None:
    """À appeler juste avant un appel externe. Un refus ne consomme rien.

    Écrit en base : à lancer dans un thread depuis du code async."""
    total_limit, user_limit = HOURLY_LIMITS[service]
    limits = [(f"external:{service}", total_limit)]
    if user_id is not None:
        limits.append((f"external:{service}:{user_id}", user_limit))
    try:
        shared_limits.reserve(limits, WINDOW_SECONDS, amount=count)
    except shared_limits.LimitReached:
        raise ExternalLimitError(f"Plafond d'appels atteint : {service}") from None


@contextmanager
def slot(name: str):
    """Réserve une place, ou refuse tout de suite au lieu de bloquer un thread."""
    if not _slots[name].acquire(blocking=False):
        raise ExternalLimitError(f"Trop de traitements simultanés : {name}")
    try:
        yield
    finally:
        _slots[name].release()


class TTLCache:
    """Cache en mémoire, borné et utilisable par plusieurs threads."""

    def __init__(self, max_entries: int):
        self._max_entries = max_entries
        self._entries: OrderedDict = OrderedDict()
        self._lock = Lock()

    def get(self, key, default=None):
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return default
            expires_at, value = entry
            if _now() >= expires_at:
                del self._entries[key]
                return default
            return value

    def set(self, key, value, ttl: float) -> None:
        with self._lock:
            self._entries.pop(key, None)
            self._entries[key] = (_now() + ttl, value)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
