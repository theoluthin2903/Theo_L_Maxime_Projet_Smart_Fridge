"""Compteurs enregistrés en base : partagés entre les processus et conservés après
un redémarrage.

Une fenêtre commence au premier appel et dure un temps fixe. Autour d'un changement
de fenêtre, on peut donc atteindre deux fois la limite sur une même durée glissante."""
import hashlib
import hmac
import math
import time
from dataclasses import dataclass

from sqlalchemy import case, delete, or_, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import SQLAlchemyError

from app.core.jwt import SECRET_KEY
from app.db.database import engine
from app.db.models import RateCounterDB

CLEANUP_SECONDS = 3600

_now = time.time  # heure commune à tous les processus
_last_cleanup = 0.0
_counters = RateCounterDB.__table__
_insert = postgresql.insert if engine.dialect.name == "postgresql" else sqlite.insert


class LimitReached(Exception):
    def __init__(self, retry_after: int):
        super().__init__("Limite atteinte")
        self.retry_after = retry_after


@dataclass(frozen=True)
class Reservation:
    # (clé enregistrée, fin de la fenêtre)
    counters: tuple[tuple[str, float], ...]
    amount: int


def _stored_key(key: str) -> str:
    """Les clés contiennent des emails et des adresses IP : seule leur empreinte est gardée."""
    return hmac.new(SECRET_KEY.encode(), f"limit:{key}".encode(), hashlib.sha256).hexdigest()


def reserve(limits: list[tuple[str, int]], window: int, amount: int = 1) -> Reservation:
    """Ajoute amount à tous les compteurs, ou à aucun si une limite serait dépassée.

    La vérification et l'ajout se font dans la même instruction SQL : des requêtes
    simultanées, même dans plusieurs processus, ne peuvent pas dépasser la limite."""
    now = _now()
    reserved = []
    with engine.begin() as conn:  # une exception annule tous les ajouts
        # Toujours dans le même ordre, pour éviter les blocages mutuels.
        for key, limit in sorted((_stored_key(key), limit) for key, limit in limits):
            if amount > limit:
                raise LimitReached(window)
            expired = _counters.c.window_end <= now
            statement = _insert(_counters).values(key=key, used=amount, window_end=now + window)
            statement = statement.on_conflict_do_update(
                index_elements=[_counters.c.key],
                set_={
                    "used": case((expired, amount), else_=_counters.c.used + amount),
                    "window_end": case((expired, now + window), else_=_counters.c.window_end),
                },
                where=or_(expired, _counters.c.used + amount <= limit),
            ).returning(_counters.c.window_end)
            window_end = conn.execute(statement).scalar()
            if window_end is None:
                window_end = conn.execute(
                    select(_counters.c.window_end).where(_counters.c.key == key)
                ).scalar()
                raise LimitReached(max(1, math.ceil((window_end or now) - now)))
            reserved.append((key, window_end))
    _cleanup(now)
    return Reservation(tuple(reserved), amount)


def release(reservation: Reservation, reset: str | None = None) -> None:
    """Annule une réservation. Le compteur indiqué dans reset est remis à zéro."""
    reset_key = _stored_key(reset) if reset else None
    with engine.begin() as conn:
        for key, window_end in reservation.counters:
            if key == reset_key:
                conn.execute(delete(_counters).where(_counters.c.key == key))
                continue
            conn.execute(
                update(_counters)
                # Si la fenêtre a changé, cette réservation n'y est plus comptée.
                .where(_counters.c.key == key, _counters.c.window_end == window_end,
                       _counters.c.used >= reservation.amount)
                .values(used=_counters.c.used - reservation.amount)
            )


def _cleanup(now: float) -> None:
    """Supprime de temps en temps les compteurs expirés."""
    global _last_cleanup
    if now - _last_cleanup < CLEANUP_SECONDS:
        return
    _last_cleanup = now
    try:
        with engine.begin() as conn:
            conn.execute(delete(_counters).where(_counters.c.window_end <= now))
    except SQLAlchemyError as exc:
        # La réservation est déjà enregistrée : le nettoyage peut attendre.
        print(f"[Limites] Nettoyage reporté : {type(exc).__name__}")


def clear_all() -> None:
    """Remet tous les compteurs à zéro (tests)."""
    with engine.begin() as conn:
        conn.execute(delete(_counters))
