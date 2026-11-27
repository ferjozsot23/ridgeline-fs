"""Turn an RFQ file into plain text for the extraction step.

Supported: .txt, .pdf, .xlsx. Images (.png, .jpg, .jpeg) return None for now;
the caller is expected to produce a stub output for them.
"""

from pathlib import Path

import openpyxl
import pdfplumber

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}


def load_txt(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def load_pdf(path: Path) -> str:
    with pdfplumber.open(path) as pdf:
        pages = [page.extract_text() or "" for page in pdf.pages]
    return "\n\n".join(p for p in pages if p.strip())


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def load_xlsx(path: Path) -> str:
    """One row per line, cells joined with ' | '. Empty rows are dropped."""
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        blocks = []
        for ws in wb.worksheets:
            rows = []
            for row in ws.iter_rows(values_only=True):
                cells = [_cell(v) for v in row]
                while cells and not cells[-1]:
                    cells.pop()
                if cells:
                    rows.append(" | ".join(cells))
            if rows:
                header = f"## Sheet: {ws.title}\n" if len(wb.worksheets) > 1 else ""
                blocks.append(header + "\n".join(rows))
        return "\n\n".join(blocks)
    finally:
        wb.close()


def load_image(path: Path) -> None:
    """Stub: image RFQs are not read yet."""
    return None


LOADERS = {
    ".txt": load_txt,
    ".pdf": load_pdf,
    ".xlsx": load_xlsx,
    **{suffix: load_image for suffix in IMAGE_SUFFIXES},
}


def load_rfq(path: str | Path) -> str | None:
    """Return the RFQ's plain text, or None for formats that are stubbed (images)."""
    path = Path(path)
    loader = LOADERS.get(path.suffix.lower())
    if loader is None:
        raise ValueError(f"Unsupported RFQ format: {path.suffix} ({path.name})")
    return loader(path)
