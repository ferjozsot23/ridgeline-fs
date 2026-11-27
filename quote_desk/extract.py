"""Extraction step: RFQ plain text -> customer + line items, via Bedrock Converse tool use.

The model only reads and structures the request. Units are normalized and the
customer is resolved against customers.csv in code. Responses are cached on
disk, keyed by model, prompt and input text, so re-runs don't call the model.

    python -m quote_desk.extract rfqs/rfq_01_email.txt [--refresh]
"""

import hashlib
import json
import os
import re
import sys
from pathlib import Path

import boto3
from dotenv import load_dotenv
from pydantic import BaseModel, Field

from quote_desk.customers import resolve_customer
from quote_desk.loaders import load_rfq
from quote_desk.units import normalize_unit

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / ".cache" / "extractions"
PROMPT_VERSION = "4"  # bump to invalidate the cache after changing prompt or tool schema
TOOL_NAME = "record_rfq"

SYSTEM_PROMPT = """You read requests for quotation (RFQs) sent to Ridgeline Industrial Supply and \
record them with the record_rfq tool. You only extract what the customer asked for; you never \
pick Ridgeline products.

Rules:
- One line per requested item, in the order the customer listed them.
- source_text: the full line or table row the item comes from, copied character for character \
(including quantity and unit words). Never edit it.
- as_written: the item as the customer wrote it. For free text, the whole item line without \
bullet markers. For a table row, only the part number and the description, joined with a space \
(no quantities, units, notes or "|" separators).
- part_number: any part number the customer gave (theirs, a competitor's, or a Ridgeline \
"RL..." number), otherwise null.
- description: the final item description with every size, thread, length, grade, material \
and spec the customer gave (e.g. "1/2-13 x 2\\" grade 8 hex bolts"); remove only the order \
quantity and unit.
- quantity: only when the customer states a clear number for this item. Vague amounts \
("a few", "some", "same as last time") -> null. Never guess.
- unit: only a unit word the customer attached to this item's quantity, copied as written \
("ea", "boxes", "cases", "PAIL"...). If no unit is written for the item, null; do not assume \
"each". Side remarks such as "(we usually get boxes)" are not the unit: put them in note.
- References to other lines ("same as above but ...", "ditto"): set refers_to_line to the \
1-based number of the referenced line, and write resolved_description as the referenced item \
with the stated differences applied. Example: "same but 3/4\\"" after "1\\" copper elbow 90" -> \
"3/4\\" copper elbow 90".
- quantity is how many units are ordered. It is never a number that is part of the spec \
(horsepower, voltage, size, thread, rpm, pressure class).
- Email chains and forwards: the most recent message wins. Keep source_text and as_written \
from the line where the item was listed, but set description and quantity to the final \
version after every later change, and explain the change in note. Example: original \
"- 2 HP pump, 230V - qty 3", later reply "make it 230V 5HP and only 2 of them" -> \
description "5 HP pump, 230V", quantity 2, note "Changed from 2 HP to 5 HP and qty 3 to 2 in \
a later email". A change to one attribute leaves the other attributes as they were.
- non_item_rows: only rows mixed in with the items that are instructions rather than items \
(delivery notes, ship-to, dock hours, terms), verbatim. Ignore email headers, greetings, \
signatures, letterheads and quoted chain messages entirely.
- customer_name: the requesting company, from letterhead, signature or sender email domain \
(e.g. lakeshorefoods.example -> "Lakeshore Foods"). Not Ridgeline.
- note: only information about this specific line (ambiguity, reference to a past order, \
"or equivalent" for this item, change made in a later email). Remarks that apply to the whole \
RFQ do not go in note. Otherwise null."""

_NULLABLE_STR = {"type": ["string", "null"]}
TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "customer_name": {**_NULLABLE_STR, "description": "Requesting company name"},
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "source_text": {"type": "string", "description": "Source line/row, verbatim"},
                    "as_written": {"type": "string", "description": "Item text as the customer wrote it"},
                    "part_number": {**_NULLABLE_STR, "description": "Part number the customer gave"},
                    "description": {**_NULLABLE_STR, "description": "Item description without qty/unit"},
                    "quantity": {"type": ["number", "null"], "description": "Clear quantity only"},
                    "unit": {**_NULLABLE_STR, "description": "Unit word as written"},
                    "refers_to_line": {
                        "type": ["integer", "null"],
                        "description": "1-based line this item refers to ('same as above')",
                    },
                    "resolved_description": {
                        **_NULLABLE_STR,
                        "description": "Full item when it refers to another line",
                    },
                    "note": _NULLABLE_STR,
                },
                "required": ["source_text", "as_written", "part_number", "description", "quantity", "unit"],
            },
        },
        "non_item_rows": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Rows that are not line items, verbatim",
        },
    },
    "required": ["customer_name", "lines", "non_item_rows"],
}


class ExtractedLine(BaseModel):
    line: int
    source_text: str  # verbatim row/line from the RFQ, used to check the model's unit
    as_written: str
    part_number: str | None = None
    description: str | None = None
    quantity: int | float | None = None
    unit: str | None = None  # normalized code
    unit_as_written: str | None = None
    refers_to_line: int | None = None
    resolved_description: str | None = None
    note: str | None = None


class Extraction(BaseModel):
    rfq_id: str
    customer_id: str | None
    customer_name: str | None
    lines: list[ExtractedLine]
    non_item_rows: list[str] = Field(default_factory=list)


# --- Bedrock -----------------------------------------------------------------


def _model_id() -> str:
    load_dotenv(ROOT / ".env")
    model_id = os.getenv("BEDROCK_MODEL_ID")
    if not model_id:
        raise RuntimeError("BEDROCK_MODEL_ID is not set (see .env.example)")
    return model_id


def _client():
    load_dotenv(ROOT / ".env")
    session = boto3.Session(
        profile_name=os.getenv("AWS_PROFILE") or None,
        region_name=os.getenv("AWS_REGION") or None,
    )
    return session.client("bedrock-runtime")


def _call_model(text: str, model_id: str, client=None) -> dict:
    client = client or _client()
    response = client.converse(
        modelId=model_id,
        system=[{"text": SYSTEM_PROMPT}],
        messages=[{"role": "user", "content": [{"text": f"<rfq>\n{text}\n</rfq>"}]}],
        toolConfig={
            "tools": [
                {
                    "toolSpec": {
                        "name": TOOL_NAME,
                        "description": "Record the customer and the requested line items of an RFQ.",
                        "inputSchema": {"json": TOOL_SCHEMA},
                    }
                }
            ],
            "toolChoice": {"tool": {"name": TOOL_NAME}},
        },
        inferenceConfig={"maxTokens": 4096, "temperature": 0},
    )
    for block in response["output"]["message"]["content"]:
        tool_use = block.get("toolUse")
        if tool_use and tool_use.get("name") == TOOL_NAME:
            return {"input": tool_use["input"], "usage": response.get("usage", {})}
    raise RuntimeError(f"Model did not call {TOOL_NAME} (stopReason={response.get('stopReason')})")


# --- Cache -------------------------------------------------------------------


def _cache_key(text: str, model_id: str) -> str:
    payload = json.dumps(
        [model_id, PROMPT_VERSION, SYSTEM_PROMPT, TOOL_SCHEMA, text], sort_keys=True
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _cached_call(rfq_id: str, text: str, model_id: str, refresh: bool, client=None) -> dict:
    path = CACHE_DIR / f"{rfq_id}.{_cache_key(text, model_id)}.json"
    if path.exists() and not refresh:
        return json.loads(path.read_text(encoding="utf-8"))["input"]
    result = _call_model(text, model_id, client)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"model_id": model_id, "prompt_version": PROMPT_VERSION, **result}, indent=2),
        encoding="utf-8",
    )
    return result["input"]


# --- Post-processing (in code, not in the prompt) ------------------------------


def _to_number(value):
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return int(num) if num.is_integer() else num


def _strip_cells(text: str) -> str:
    """Remove the ' | ' cell separators the xlsx loader adds."""
    return " ".join(cell.strip() for cell in text.split("|") if cell.strip())


_QTY_WORD = r"(?:\d+(?:\.\d+)?|few|several|some|couple(?:\s+of)?)"
_EMAIL_HEADER = re.compile(r"^\s*(?:from|to|cc|date|sent|subject)\s*:|^\s*-{3,}", re.I)


def _unit_in_source(unit_raw: str | None, source_text: str) -> str | None:
    """Keep the unit only if the customer wrote it right after a quantity.

    Models like to assume 'ea', or take a side remark ("we usually get boxes") as the unit.
    """
    if not unit_raw:
        return None
    unit = re.escape(unit_raw.strip())
    if re.search(rf"\b{_QTY_WORD}[\s|]{{0,5}}{unit}(?![A-Za-z])", source_text, re.I):
        return unit_raw
    return None


def _is_non_item(row: str) -> bool:
    return bool(row) and not _EMAIL_HEADER.search(row)


def _build(rfq_id: str, raw: dict) -> Extraction:
    lines: list[ExtractedLine] = []
    for item in raw.get("lines") or []:
        as_written = _strip_cells(item.get("as_written") or "")
        if not as_written:
            continue
        number = len(lines) + 1
        source_text = item.get("source_text") or item.get("as_written") or ""
        unit_raw = _unit_in_source(item.get("unit"), source_text)
        ref = item.get("refers_to_line")
        ref = ref if isinstance(ref, int) and 1 <= ref < number else None
        line = ExtractedLine(
            line=number,
            source_text=source_text,
            as_written=as_written,
            part_number=item.get("part_number") or None,
            description=item.get("description") or None,
            quantity=_to_number(item.get("quantity")),
            unit=normalize_unit(unit_raw),
            unit_as_written=unit_raw,
            refers_to_line=ref,
            resolved_description=item.get("resolved_description") or None,
            note=item.get("note") or None,
        )
        if ref is not None and line.unit is None:
            line.unit = lines[ref - 1].unit  # "same as above" inherits the unit, never the qty
        lines.append(line)

    customer_id, customer_name = resolve_customer(raw.get("customer_name"))
    return Extraction(
        rfq_id=rfq_id,
        customer_id=customer_id,
        customer_name=customer_name,
        lines=lines,
        non_item_rows=[r for r in (_strip_cells(x or "") for x in raw.get("non_item_rows") or []) if _is_non_item(r)],
    )


def extract(path: str | Path, refresh: bool = False, client=None) -> Extraction | None:
    """Extract one RFQ file. Returns None for formats with no text yet (images)."""
    path = Path(path)
    text = load_rfq(path)
    if text is None:
        return None
    if not text.strip():
        raise ValueError("no text could be read from the file (scanned PDF or empty message?)")
    raw =_cached_call(path.stem, text, _model_id(), refresh, client)
    return _build(path.stem, raw)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    for arg in args:
        result = extract(arg, refresh="--refresh" in sys.argv)
        print(json.dumps(result.model_dump() if result else None, indent=2))
