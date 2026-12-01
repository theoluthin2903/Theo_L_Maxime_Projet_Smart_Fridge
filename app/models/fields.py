"""Bornes communes des valeurs reçues dans les formulaires et les URL."""
from datetime import date
from typing import Annotated

from fastapi import Form, Path

# Limite d'une colonne INTEGER PostgreSQL (SQLite accepte plus, mais pas 2^63).
MAX_DB_INT = 2_147_483_647

PathId = Annotated[int, Path(ge=1, le=MAX_DB_INT)]
FormId = Annotated[int, Form(ge=1, le=MAX_DB_INT)]

ConsumedPercent = Annotated[float, Form(gt=0, le=100, allow_inf_nan=False)]
# Clé aléatoire d'un formulaire (uuid4().hex), pour ignorer un double envoi.
RequestKey = Annotated[str, Form(pattern="^[0-9a-f]{32}$")]

MIN_YEAR = 2000
MAX_YEAR = 2100


def parse_app_date(value: str | None) -> date | None:
    """Date AAAA-MM-JJ entre 2000 et 2100, sinon None."""
    try:
        parsed = date.fromisoformat(value or "")
    except ValueError:
        return None
    # fromisoformat accepte aussi 20260102 ou 2026-W01-5 : un seul format est gardé.
    if parsed.isoformat() != value or not MIN_YEAR <= parsed.year <= MAX_YEAR:
        return None
    return parsed
