"""Normalize the unit words customers write into Ridgeline's unit codes.

Catalog units (products.csv): EA, BX, PK, CS, RL, PR, FT. Units the catalog
doesn't use (PAIL, GAL...) are kept as upper-case codes; deciding whether a
pail of oil is "1 EA" depends on the product and belongs to the matching step.
"""

import re

_SYNONYMS = {
    "EA": ("ea", "each", "pc", "pcs", "piece", "pieces", "unit", "units", "ct", "count"),
    "BX": ("bx", "box", "boxes"),
    "PK": ("pk", "pkg", "pack", "packs", "package", "packages"),
    "CS": ("cs", "case", "cases"),
    "RL": ("rl", "roll", "rolls"),
    "PR": ("pr", "pair", "pairs"),
    "FT": ("ft", "foot", "feet", "lf"),
    "PAIL": ("pail", "pails"),
    "GAL": ("gal", "gals", "gallon", "gallons"),
}
_LOOKUP = {word: code for code, words in _SYNONYMS.items() for word in words}


def normalize_unit(raw: str | None) -> str | None:
    """'boxes' -> 'BX', 'Each' -> 'EA', None/'' -> None, unknown -> upper-cased as is."""
    if raw is None:
        return None
    key = re.sub(r"[^a-z]", "", raw.lower())
    if not key:
        return None
    return _LOOKUP.get(key, key.upper())
