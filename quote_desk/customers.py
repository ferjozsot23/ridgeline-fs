"""Resolve the customer name the model extracted to a row in customers.csv."""

import csv
from functools import lru_cache
from pathlib import Path

from rapidfuzz import fuzz, process, utils

CUSTOMERS_CSV = Path(__file__).resolve().parent.parent / "customers.csv"
MIN_SCORE = 85


@lru_cache(maxsize=1)
def load_customers(path: Path = CUSTOMERS_CSV) -> dict[str, str]:
    """customer_id -> name"""
    with open(path, newline="", encoding="utf-8") as fh:
        return {row["customer_id"]: row["name"] for row in csv.DictReader(fh)}


def resolve_customer(name: str | None) -> tuple[str | None, str | None]:
    """Return (customer_id, canonical name), or (None, name) when nothing is close enough."""
    if not name:
        return None, None
    customers = load_customers()
    best = process.extractOne(
        name, customers, scorer=fuzz.token_set_ratio, processor=utils.default_process
    )
    if best and best[1] >= MIN_SCORE:
        canonical, _score, customer_id = best
        return customer_id, canonical
    return None, name
