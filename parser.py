from __future__ import annotations

import argparse
import csv
import logging
import re
import sys
from collections import defaultdict
from pathlib import Path

import pdfplumber

TITLE = "MARCHE PRINCIPAL - ACTIONS"

# Column boundaries: (start_x, column_name). A word is assigned to the last
# column whose start_x is <= the word's x0.
COLUMNS = [
    (0, "capital_titres"),
    (60, "valeur_nominale"),
    (90, "secteur_activite"),
    (140, "cycle_negociation"),
    (168, "dividende_montant"),
    (198, "dividende_exercice"),
    (218, "dividende_date"),
    (248, "cours_reference"),
    (280, "date_suivante"),
    (314, "cours_reference_seance"),
    (348, "code_isin"),
    (395, "designation"),
    (530, "ouverture"),
    (565, "cloture"),
    (598, "haut_jour"),
    (632, "bas_jour"),
    (662, "statut"),
    (686, "demande"),
    (718, "offre"),
    (752, "haut_annuel"),
    (788, "bas_annuel"),
]
COL_NAMES = [c[1] for c in COLUMNS]
FIELDNAMES = ["segment"] + COL_NAMES

# Columns whose values are text with multiple words (joined with a space).
# All other columns are treated as numeric/code fields (joined without a space
# so that French thousand-separator spaces, e.g. "3 437 500", are removed).
TEXT_COLUMNS = {"designation"}

ISIN_RE = re.compile(r"^MA\d{10}$")

logger = logging.getLogger("casablanca_parser")


def _configure_logging(log_level: int = logging.INFO) -> None:
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(levelname)s | %(message)s"))
        logger.addHandler(handler)
    logger.setLevel(log_level)
    logger.propagate = False


def assign_column(x0: float) -> str:
    col = COLUMNS[0][1]
    for start_x, name in COLUMNS:
        if x0 >= start_x:
            col = name
        else:
            break
    return col


def group_words_into_lines(words: list[dict], tol: float = 2.5) -> list[list[dict]]:
    """Group words into visual lines by their vertical position."""
    lines: defaultdict[float, list[dict]] = defaultdict(list)
    for w in words:
        top = w["top"]
        placed = False
        for key in list(lines.keys()):
            if abs(key - top) <= tol:
                lines[key].append(w)
                placed = True
                break
        if not placed:
            lines[top].append(w)
    return [sorted(v, key=lambda w: w["x0"]) for _, v in sorted(lines.items())]


def clean_number(raw: str) -> str:
    if raw in ("", "-"):
        return ""
    return raw.replace(" ", "").replace(",", ".")


def parse_page(
    page: pdfplumber.page.Page, current_segment: str | None
) -> tuple[list[dict[str, str]], str | None]:
    """Return `(rows, segment)` for a single PDF page."""
    words = page.extract_words(use_text_flow=False, keep_blank_chars=False)
    lines = group_words_into_lines(words)
    rows: list[dict[str, str]] = []

    for line in lines:
        texts = [w["text"] for w in line]
        joined = " ".join(texts)

        # Section/segment header lines, e.g. "Principal A", "Alternatif A"
        if joined.startswith(("Principal ", "Alternatif ")) and not any(
            ISIN_RE.match(t) for t in texts
        ):
            current_segment = joined.strip()
            continue

        if not any(ISIN_RE.match(t) for t in texts):
            continue  # Not a data row (title, header, footnotes, page number...)

        cols: defaultdict[str, list[str]] = defaultdict(list)
        for w in line:
            cols[assign_column(w["x0"])].append(w["text"])

        record: dict[str, str] = {"segment": current_segment or ""}
        for name in COL_NAMES:
            parts = cols.get(name, [])
            if name in TEXT_COLUMNS:
                record[name] = " ".join(parts)
            else:
                record[name] = clean_number("".join(parts))
        rows.append(record)

    return rows, current_segment


def parse_bulletin_pdf(
    pdf_path: str | Path,
    *,
    title: str = TITLE,
    max_pages: int = 3,
    log_level: int = logging.INFO,
) -> list[dict[str, str]]:
    """Parse equity rows from a local BCFR PDF and return them as a list of dicts."""
    _configure_logging(log_level)

    src = Path(pdf_path)
    if not src.exists():
        raise FileNotFoundError(f"PDF not found: {src}")

    all_rows: list[dict[str, str]] = []
    segment: str | None = None

    with pdfplumber.open(src) as pdf:
        pages_to_scan = min(max_pages, len(pdf.pages))
        for page_num in range(pages_to_scan):
            page = pdf.pages[page_num]
            text = page.extract_text() or ""
            if title not in text:
                logger.warning(
                    "Page %d of %s does not contain title '%s'",
                    page_num + 1,
                    src.name,
                    title,
                )
            page_rows, segment = parse_page(page, segment)
            all_rows.extend(page_rows)

    logger.info("Parsed %d rows from %s", len(all_rows), src.name)
    return all_rows


def write_rows_to_csv(
    rows: list[dict[str, str]],
    out_path: str | Path,
    *,
    fieldnames: list[str] = FIELDNAMES,
    log_level: int = logging.INFO,
) -> Path:
    """Write parsed bulletin rows to a CSV file and return the output path."""
    _configure_logging(log_level)

    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    logger.info("Wrote %d rows to %s", len(rows), dest)
    return dest


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Parse a downloaded BCFR bulletin PDF into CSV."
    )
    parser.add_argument(
        "--pdf-path",
        required=True,
        help="Local path to downloaded bulletin PDF",
    )
    parser.add_argument(
        "--out-path",
        default=None,
        help="Output CSV path (default: <pdf_stem>.csv next to PDF)",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=3,
        help="Maximum number of leading pages to scan (default: 3)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    pdf_path = Path(args.pdf_path)
    out_path = Path(args.out_path) if args.out_path else pdf_path.with_suffix(".csv")

    rows = parse_bulletin_pdf(pdf_path, max_pages=args.max_pages)
    write_rows_to_csv(rows, out_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
