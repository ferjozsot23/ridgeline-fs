"""Matching step: one extracted line -> a Ridgeline part number, or null with a flag.

Order of attempts:
  1. The customer already gave a Ridgeline part number (RL + 6 digits).
  2. The customer's part number is in cross_reference.csv.
  3. Fuzzy match of the description against products.csv (rapidfuzz).

Discontinued parts are swapped for their replaced_by part and flagged. When no
candidate is clearly right, the part number stays null and the line gets a flag;
the closest candidate is only mentioned in the note, never picked.
"""

import csv
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from rapidfuzz import fuzz

from quote_desk.extract import ExtractedLine

ROOT = Path(__file__).resolve().parent.parent

# Description matching thresholds (scores are 0-1).
MIN_DESCRIPTION_SCORE = 0.85  # best candidate must score at least this
MIN_MARGIN = 0.05  # ...and beat the runner-up by at least this much
DESCRIPTION_CAP = 0.9  # a fuzzy match is never as certain as a part number
REVIEW_BELOW = 0.8  # needs_review when confidence is under this (or any flag is set)

# Confidence by route.
CONF_RIDGELINE_PN = 1.0
CONF_XREF = 0.95
CONF_REPLACED = 0.85  # a substitution a human should glance at
XREF_NOTE_FLAGS = {  # cross_reference.csv notes -> (flag, confidence)
    "pkg qty differs": ("package_qty_differs", 0.85),
    "close sub": ("close_substitute", 0.8),
}
XREF_OTHER_NOTE = ("xref_note", 0.75)

RL_PN = re.compile(r"\bRL\d{6}\b", re.I)
# Supplier-style part numbers ("APX-FL-HE10", "NF-778812"), as opposed to specs the
# customer typed in the part column ("6204-2RS", "A42"), which do help matching.
SUPPLIER_PN = re.compile(r"^[A-Z]{2,4}-[A-Z0-9-]+$", re.I)
PREVIOUS_ORDER = re.compile(r"\b(last|previous|prior|usual)\s+(order|time)\b|\bas usual\b", re.I)


# --- Data ----------------------------------------------------------------------


@dataclass(frozen=True)
class Product:
    part_number: str
    description: str
    unit: str
    status: str
    replaced_by: str | None


@lru_cache(maxsize=1)
def load_products() -> dict[str, Product]:
    with open(ROOT / "products.csv", newline="", encoding="utf-8") as fh:
        return {
            r["part_number"]: Product(
                r["part_number"], r["description"], r["unit"], r["status"], r["replaced_by"] or None
            )
            for r in csv.DictReader(fh)
        }


def _key(part_number: str) -> str:
    return re.sub(r"[\s]", "", part_number).upper()


@lru_cache(maxsize=1)
def load_cross_reference() -> dict[str, list[dict]]:
    """competitor part number -> rows (a part can appear more than once)."""
    xref: dict[str, list[dict]] = {}
    with open(ROOT / "cross_reference.csv", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            xref.setdefault(_key(row["competitor_part_number"]), []).append(row)
    return xref


# --- Result --------------------------------------------------------------------


@dataclass
class MatchResult:
    ridgeline_part_number: str | None
    match_method: str | None
    confidence: float | None
    flags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def needs_review(self) -> bool:
        return (
            self.ridgeline_part_number is None
            or bool(self.flags)
            or (self.confidence or 0) < REVIEW_BELOW
        )

    @property
    def note(self) -> str | None:
        return " ".join(self.notes) or None


def _no_match(flag: str, note: str, flags=(), notes=()) -> MatchResult:
    return MatchResult(None, None, None, [*flags, flag], [*notes, note])


def _resolve_status(pn: str, method: str, confidence: float, flags, notes) -> MatchResult:
    """Follow replaced_by for discontinued parts."""
    products = load_products()
    product = products[pn]
    if product.status == "discontinued":
        new = product.replaced_by
        if new and new in products and products[new].status == "active":
            return MatchResult(
                new,
                method,
                min(confidence, CONF_REPLACED),
                [*flags, "discontinued_replaced"],
                [*notes, f"{pn} is discontinued; substituted its replacement {new}."],
            )
        return _no_match("discontinued_no_replacement", f"{pn} is discontinued with no active replacement.", flags, notes)
    return MatchResult(pn, method, confidence, list(flags), list(notes))


# --- 1. Ridgeline part number ----------------------------------------------------


def _ridgeline_pn(line: ExtractedLine) -> str | None:
    for text in (line.part_number, line.as_written):
        if text and (m := RL_PN.search(text)):
            return m.group(0).upper()
    return None


# --- 2. Cross reference ----------------------------------------------------------


def _cross_reference(line: ExtractedLine) -> MatchResult | None:
    if not line.part_number:
        return None
    rows = load_cross_reference().get(_key(line.part_number))
    if not rows:
        return None
    targets = sorted({r["ridgeline_part_number"] for r in rows})
    if len(targets) > 1:
        return _no_match(
            "xref_conflict",
            f"{line.part_number} maps to several Ridgeline parts in the cross-reference: {', '.join(targets)}.",
        )
    row = rows[0]
    confidence, flags, notes = CONF_XREF, [], []
    xref_note = (row.get("notes") or "").strip()
    if xref_note:
        flag, confidence = XREF_NOTE_FLAGS.get(xref_note.lower(), XREF_OTHER_NOTE)
        flags.append(flag)
        notes.append(f"Cross-reference note: {xref_note}.")
    if row["ridgeline_part_number"] not in load_products():
        return _no_match("xref_target_missing", f"Cross-reference target {row['ridgeline_part_number']} is not in the catalog.")
    return _resolve_status(row["ridgeline_part_number"], "cross_reference", confidence, flags, notes)


# --- 3. Description ---------------------------------------------------------------

_ABBREVIATIONS = {
    "fp": "full port",
    "ss": "stainless steel",
    "hyd": "hydraulic",
    "gr": "grade",
    "bolt": "hex cap screw",
    "bolts": "hex cap screw",
    "gal": "gallon",
    "lf": "lead free",
}
_UNIT_SUFFIX = re.compile(r"\b(\d+(?:\.\d+)?)(hp|in|mm|v|psi|gal|oz|ft|lb|micron)\b")
_TOKEN = re.compile(r"\d+-\d+/\d+|\d+/\d+|\d+(?:\.\d+)?|[a-z0-9]+")


def _normalize(text: str) -> str:
    t = text.lower()
    t = re.sub(r'(\d)\s*(?:"|”|in\.)', r"\1 in", t)  # 2" -> 2 in
    t = re.sub(r"(\d)\s*#", r"\1 lb", t)  # 150# -> 150 lb
    t = re.sub(r"\b(\d+)\s+(\d+/\d+)", r"\1-\2", t)  # 1 1/2 -> 1-1/2
    t = re.sub(r"\bgr(\d)", r"grade \1", t)  # gr5 -> grade 5
    t = re.sub(r"\b(aw|iso)(\d+)", r"\1 \2", t)  # aw46 -> aw 46
    t = _UNIT_SUFFIX.sub(r"\1 \2", t)  # 5hp -> 5 hp
    words = []
    for tok in _TOKEN.findall(t):
        tok = _ABBREVIATIONS.get(tok, tok)
        if tok.isalpha() and len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
            tok = tok[:-1]  # crude singular: bearings -> bearing
        words.append(tok)
    return " ".join(words)


def _spec_tokens(normalized: str) -> set[str]:
    """Tokens with digits: sizes, threads, grades. A candidate must contain all of them."""
    return {t for t in normalized.split() if any(c.isdigit() for c in t)}


@lru_cache(maxsize=1)
def _catalog_index() -> list[tuple[Product, str, set[str]]]:
    index = []
    for p in load_products().values():
        norm = _normalize(p.description)
        index.append((p, norm, set(norm.split())))
    return index


def _description_query(line: ExtractedLine) -> str:
    text = line.resolved_description or line.description or line.as_written
    pn = line.part_number
    if pn and SUPPLIER_PN.match(pn):
        text = re.sub(re.escape(pn), " ", text, flags=re.I)  # supplier codes don't describe the item
    elif pn and pn.lower() not in text.lower():
        text = f"{pn} {text}"  # "6204-2RS", "A42": a spec typed in the part column
    return text.strip()


def _description(line: ExtractedLine, flags=(), notes=()) -> MatchResult:
    query = _normalize(_description_query(line))
    if not query:
        return _no_match("no_match", "No description to match on.", flags, notes)
    specs = _spec_tokens(query)

    scored = []
    for product, norm, tokens in _catalog_index():
        if not specs <= tokens:
            continue  # a size or spec the customer wrote is missing: not this part
        score = fuzz.token_set_ratio(query, norm) / 100
        scored.append((score, product))
    scored.sort(key=lambda s: s[0], reverse=True)

    if not scored or scored[0][0] < MIN_DESCRIPTION_SCORE:
        hint = f" Closest: {scored[0][1].part_number} ({scored[0][0]:.2f})." if scored else ""
        return _no_match("no_match", f"No catalog product is a good match.{hint}", flags, notes)

    best_score, best = scored[0]
    runner_up = scored[1][0] if len(scored) > 1 else 0.0
    if best_score - runner_up < MIN_MARGIN:
        tied = [p for s, p in scored if best_score - s < MIN_MARGIN]
        same_unit = [p for p in tied if line.unit and p.unit == line.unit]
        if len(same_unit) == 1:  # the customer's unit tells them apart (e.g. gloves by the box)
            notes = [*notes, f"Chosen over {', '.join(p.part_number for p in tied if p is not same_unit[0])} by unit {line.unit}."]
            return _resolve_status(same_unit[0].part_number, "description", 0.75, flags, notes)
        close = ", ".join(p.part_number for p in tied[:4])
        return _no_match("ambiguous_match", f"Several products match equally well: {close}.", flags, notes)

    confidence = round(min(DESCRIPTION_CAP, best_score * min(1.0, 0.5 + (best_score - runner_up) * 5)), 2)
    return _resolve_status(best.part_number, "description", confidence, flags, notes)


# --- Entry point -------------------------------------------------------------------


def match_line(line: ExtractedLine) -> MatchResult:
    products = load_products()
    flags, notes = [], []

    pn = _ridgeline_pn(line)
    if pn:
        if pn in products:
            return _resolve_status(pn, "ridgeline_part_number", CONF_RIDGELINE_PN, flags, notes)
        flags.append("unknown_ridgeline_part")
        notes.append(f"{pn} is not in the catalog.")

    xref = _cross_reference(line)
    if xref:
        return xref

    text = " ".join(filter(None, [line.as_written, line.description, line.note]))
    if PREVIOUS_ORDER.search(text):
        return _no_match(
            "refers_to_previous_order",
            "Refers to a previous order that isn't in the data; confirm the exact product.",
            flags,
            notes,
        )

    if line.part_number and not pn and SUPPLIER_PN.match(line.part_number):
        notes.append(f"{line.part_number} is not in the cross-reference.")
    return _description(line, flags, notes)


