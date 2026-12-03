"""Lectura de la calificación global orientativa escrita en el LaTeX de una corrección."""
from __future__ import annotations

import re

_SCORE = r"(10(?:[.,]0+)?|[0-9](?:[.,][0-9]+)?)"
_MARKER_RE = re.compile(rf"(?im)^\s*%\s*NOTA_GLOBAL\s*:\s*{_SCORE}\s*/\s*10\s*$")
_LEGACY_RE = re.compile(
    rf"(?:nota|calificaci[oó]n)\s+global(?:\s+orientativa)?[\s\S]{{0,180}}?{_SCORE}\s*(?:/\s*10|sobre\s*10)",
    re.IGNORECASE,
)


def extract_global_score(tex: str | None) -> float | None:
    """Extrae una nota entre 0 y 10; acepta el marcador nuevo y correcciones anteriores."""
    if not tex:
        return None
    match = _MARKER_RE.search(tex) or _LEGACY_RE.search(tex)
    if not match:
        return None
    score = float(match.group(1).replace(",", "."))
    return round(score, 2) if 0 <= score <= 10 else None
