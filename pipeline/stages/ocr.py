"""Stage 2 -- OCR. Extracts page-level text from every downloaded PDF.

Text-layer extraction (pdfplumber) is tried first; pages with no usable text
layer (scanned pages) fall back to pdf2image + pytesseract. Page numbers are
preserved throughout -- this is what makes every downstream citation
possible (PLAN.md Stage 2: "output one text blob per page, not per
document").

Run: dira-backend/.venv/bin/python pipeline/stages/ocr.py
"""
import json
from pathlib import Path

import pdfplumber
import pytesseract
from pdf2image import convert_from_path

RAW_PDFS_DIR = Path(__file__).resolve().parents[1] / "data" / "raw_pdfs"
OCR_TEXT_DIR = Path(__file__).resolve().parents[1] / "data" / "ocr_text"

# Below this many characters, a pdfplumber-extracted page is treated as an
# empty/unreadable text layer (i.e. a scanned image) and sent to OCR instead.
MIN_TEXT_LAYER_CHARS = 20


class TesseractUnavailable(Exception):
    pass


def _ocr_page_image(pdf_path: Path, page_number: int) -> str:
    images = convert_from_path(
        str(pdf_path), first_page=page_number, last_page=page_number, dpi=300
    )
    try:
        return pytesseract.image_to_string(images[0])
    except pytesseract.TesseractNotFoundError as e:
        raise TesseractUnavailable from e


def ocr_pdf(pdf_path: Path) -> list[dict]:
    """Raises TesseractUnavailable (without partial output) if any page needs
    the OCR fallback and tesseract isn't installed yet -- caller should skip
    writing output so a later re-run (once tesseract exists) retries cleanly.
    """
    pages = []
    with pdfplumber.open(pdf_path) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            method = "text_layer"
            if len(text.strip()) < MIN_TEXT_LAYER_CHARS:
                text = _ocr_page_image(pdf_path, i)
                method = "tesseract"
            pages.append({"page": i, "text": text, "method": method})
    return pages


def run() -> None:
    OCR_TEXT_DIR.mkdir(parents=True, exist_ok=True)
    pdfs = sorted(RAW_PDFS_DIR.glob("*.pdf"))
    if not pdfs:
        print(f"no PDFs in {RAW_PDFS_DIR} -- run acquire.py first")
        return

    ok = skipped = failed = needs_tesseract = 0
    for pdf_path in pdfs:
        out_path = OCR_TEXT_DIR / f"{pdf_path.stem}.json"
        if out_path.exists():
            skipped += 1
            continue
        try:
            pages = ocr_pdf(pdf_path)
        except TesseractUnavailable:
            print(f"WAIT  {pdf_path.name}  needs tesseract (not installed) -- will retry later")
            needs_tesseract += 1
            continue
        except Exception as e:  # noqa: BLE001 -- log and keep going across 44 docs
            print(f"FAIL  {pdf_path.name}  {e}")
            failed += 1
            continue
        out_path.write_text(json.dumps(pages, indent=2))
        n_ocr = sum(1 for p in pages if p["method"] == "tesseract")
        print(f"ok    {pdf_path.name}  {len(pages)} pages ({n_ocr} OCR'd)")
        ok += 1

    print(
        f"\nprocessed {ok}, skipped {skipped} (already done), "
        f"{needs_tesseract} waiting on tesseract, {failed} failed"
    )


if __name__ == "__main__":
    run()
