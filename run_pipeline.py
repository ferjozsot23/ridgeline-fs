"""Run the full quote-desk pipeline on every RFQ and write outputs/<rfq_id>.json.

    python run_pipeline.py [--refresh]

--refresh ignores the extraction cache and calls the model again.
"""

import re
import sys
import traceback
from collections import Counter
from pathlib import Path

from quote_desk.extract import ExtractedLine, extract
from quote_desk.loaders import LOADERS
from quote_desk.match import REVIEW_BELOW, load_products, match_line
from quote_desk.schema import STUB_FLAG, QuoteLine, RFQOutput

ROOT = Path(__file__).resolve().parent
RFQ_DIR = ROOT / "rfqs"
OUT_DIR = ROOT / "outputs"

PACK_SIZE = re.compile(r"\b(?:box|pack|case|bag|roll) of (\d+)\b", re.I)


def _resolve_unit(line: ExtractedLine, part_number: str | None) -> tuple[str | None, list[str], list[str]]:
    """Return (unit, flags, notes): the customer's unit expressed in the catalog's unit."""
    if not part_number:
        return line.unit, [], []
    product = load_products()[part_number]
    if line.unit == product.unit:
        return product.unit, [], []

    if line.unit is None:
        pack = PACK_SIZE.search(product.description)
        if pack and line.quantity and line.quantity >= int(pack.group(1)):
            return product.unit, ["unit_unclear"], [
                f"No unit given and {part_number} is sold per {product.unit} ({pack.group(0)}); "
                f"confirm whether {line.quantity} means pieces or {product.unit}."
            ]
        return product.unit, [], []

    # e.g. 6 PAIL of hydraulic oil -> 6 EA, because the catalog's EA *is* one 5 gallon pail.
    if line.unit_as_written and line.unit_as_written.lower().rstrip("s") in product.description.lower():
        return product.unit, [], [f"Customer unit {line.unit} = 1 {product.unit} ({product.description})."]

    return line.unit, ["unit_mismatch"], [
        f"Customer asked in {line.unit} but {part_number} is sold per {product.unit}."
    ]


def build_line(line: ExtractedLine) -> QuoteLine:
    match = match_line(line)
    unit, unit_flags, unit_notes = _resolve_unit(line, match.ridgeline_part_number)

    flags = [*match.flags, *unit_flags]
    if line.quantity is None:
        flags.append("quantity_missing")
    notes = [n for n in (line.note, match.note, *unit_notes) if n]

    return QuoteLine(
        line=line.line,
        as_written=line.as_written,
        quantity=line.quantity,
        unit=unit,
        ridgeline_part_number=match.ridgeline_part_number,
        match_method=match.match_method,
        confidence=match.confidence,
        needs_review=bool(flags) or (match.confidence or 0) < REVIEW_BELOW,
        flags=flags,
        note=" ".join(notes) or None,
    )


def stub_output(path: Path) -> RFQOutput:
    return RFQOutput(
        rfq_id=path.stem,
        customer_id=None,
        customer_name=None,
        lines=[
            QuoteLine(
                line=1,
                as_written=f"Photo of a handwritten list ({path.name})",
                quantity=None,
                unit=None,
                ridgeline_part_number=None,
                match_method=None,
                confidence=None,
                needs_review=True,
                flags=[STUB_FLAG],
                note="Image RFQ: reading photos is not implemented yet. A person needs to "
                "transcribe the list before it can be quoted.",
            )
        ],
    )


def review_output(path: Path, flag: str, reason: str) -> RFQOutput:
    """An RFQ the pipeline couldn't read: one line that sends the whole file to a person."""
    return RFQOutput(
        rfq_id=path.stem,
        customer_id=None,
        customer_name=None,
        lines=[
            QuoteLine(
                line=1,
                as_written=f"Unprocessed RFQ file ({path.name})",
                quantity=None,
                unit=None,
                ridgeline_part_number=None,
                match_method=None,
                confidence=None,
                needs_review=True,
                flags=[flag],
                note=f"{reason} A person needs to read the original file and enter the lines.",
            )
        ],
    )


def process(path: Path, refresh: bool) -> RFQOutput:
    if path.suffix.lower() not in LOADERS:
        return review_output(
            path, "unsupported_format", f"No loader for '{path.suffix or '(no extension)'}' files yet."
        )
    try:
        extraction = extract(path, refresh=refresh)
    except Exception as exc:  # one bad RFQ must not stop the batch
        print(f"[{path.name}] extraction failed:", file=sys.stderr)
        traceback.print_exc()
        return review_output(path, "extraction_failed", f"Extraction failed: {type(exc).__name__}: {exc}.")
    if extraction is None:  # images: no text to work with yet
        return stub_output(path)
    if not extraction.lines:
        return review_output(path, "no_lines_extracted", "The model found no line items in this RFQ.")
    return RFQOutput(
        rfq_id=extraction.rfq_id,
        customer_id=extraction.customer_id,
        customer_name=extraction.customer_name,
        lines=[build_line(line) for line in extraction.lines],
        non_item_rows=extraction.non_item_rows,
    )


def summarize(out: RFQOutput) -> str:
    matched = sum(1 for l in out.lines if l.ridgeline_part_number)
    review = sum(1 for l in out.lines if l.needs_review)
    flags = Counter(f for l in out.lines for f in l.flags)
    customer = f"{out.customer_id or '-'} {out.customer_name or '(unknown customer)'}"
    flag_text = ", ".join(f"{f} x{n}" for f, n in flags.most_common()) or "none"
    return (
        f"{out.rfq_id:<24} {customer:<34} lines={len(out.lines):<2} matched={matched:<2} "
        f"needs_review={review:<2} flags: {flag_text}"
    )


def main() -> None:
    refresh = "--refresh" in sys.argv
    OUT_DIR.mkdir(exist_ok=True)
    summaries = []
    for path in sorted(RFQ_DIR.iterdir()):
        if path.name.startswith("."):
            continue
        out = process(path, refresh)
        (OUT_DIR / f"{out.rfq_id}.json").write_text(out.model_dump_json(indent=2) + "\n", encoding="utf-8")
        summaries.append(summarize(out))

    print(f"Wrote {len(summaries)} files to {OUT_DIR.relative_to(ROOT)}/\n")
    print("\n".join(summaries))


if __name__ == "__main__":
    main()
