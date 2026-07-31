"""One-off remediation: QA (qa_sample.py) surfaced a systematic pattern --
31/578 findings had a quote that didn't literally contain every amount in
its own amounts_kes, because the LLM sometimes started the quote mid-
paragraph (e.g. at the "However, ..." sentence) and skipped the earlier
sentence stating the finding's own headline figure. The amount itself is
correct; the citation span was just too narrow.

This widens each affected finding's stored quote by locating it in the
cited OCR page and expanding outward (in fixed steps, snapped to sentence
boundaries) until all of that finding's amounts_kes are literally present
in the quote text -- verified programmatically before writing anything.
Findings where no such window is found (capped expansion) are left alone
and reported for manual review.

Run: dira-backend/.venv/bin/python pipeline/stages/fix_quote_coverage.py
"""
import re
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy.orm import joinedload  # noqa: E402

from shared.db import session_scope  # noqa: E402
from shared.models import Finding, Report  # noqa: E402

OCR_TEXT_DIR = Path(__file__).resolve().parents[1] / "data" / "ocr_text"

MAX_EXPANSION = 1200  # chars added on each side before giving up


def school_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def report_filename_map(db) -> dict[int, str]:
    import collections

    reports = (
        db.query(Report).options(joinedload(Report.school)).order_by(Report.id).all()
    )
    seen: collections.Counter = collections.Counter()
    out = {}
    for r in reports:
        key = (r.school.name, r.financial_year, r.period.value)
        seen[key] += 1
        suffix = "" if seen[key] == 1 else f"-dup{seen[key]}"
        out[r.id] = f"{school_slug(r.school.name)}_{r.financial_year}_{r.period.value}{suffix}"
    return out


def load_page_text(stem: str, page: int) -> str | None:
    import json

    path = OCR_TEXT_DIR / f"{stem}.json"
    if not path.exists():
        return None
    for p in json.loads(path.read_text()):
        if p["page"] == page:
            return p["text"]
    return None


def amounts_covered(text: str, amounts: list[str]) -> bool:
    stripped = re.sub(r"[,\s]", "", text)
    return all(a.lstrip("-") in stripped for a in amounts)


def snap_to_boundary(text: str, pos: int, *, forward: bool) -> int:
    """Nudge pos to the nearest sentence-ish boundary (". ", newline) so the
    widened quote doesn't start/end mid-word."""
    window = text[pos : pos + 40] if forward else text[max(0, pos - 40) : pos]
    if forward:
        m = re.search(r"[.\n]\s*", window)
        return pos + m.end() if m else pos
    else:
        matches = list(re.finditer(r"[.\n]\s*", window))
        return max(0, pos - 40) + matches[-1].end() if matches else pos


def widen_quote(page_text: str, original_quote: str, amounts: list[str]) -> str | None:
    # OCR line-wraps insert '\n' where the LLM's quote has a plain space
    # (it reflows OCR text into prose) -- collapse whitespace on both sides
    # before searching, or the anchor never matches.
    norm_page = re.sub(r"\s+", " ", page_text)
    norm_quote = re.sub(r"\s+", " ", original_quote)

    anchor = norm_quote[:40]
    start = norm_page.find(anchor)
    if start == -1:
        anchor = norm_quote[:20]
        start = norm_page.find(anchor)
        if start == -1:
            return None
    end = start + len(norm_quote)
    page_text = norm_page

    expansion = 0
    step = 150
    while expansion <= MAX_EXPANSION:
        window_start = max(0, start - expansion)
        window_end = min(len(page_text), end + expansion)
        candidate = page_text[window_start:window_end]
        if amounts_covered(candidate, amounts):
            snapped_start = snap_to_boundary(page_text, window_start, forward=False)
            snapped_end = snap_to_boundary(page_text, window_end, forward=True)
            return page_text[snapped_start:snapped_end].strip()
        expansion += step
    return None


def run() -> None:
    with session_scope() as db:
        filenames = report_filename_map(db)
        findings = db.query(Finding).all()

        fixed = failed = 0
        for f in findings:
            snippet_digits = f.source_snippet.replace(",", "")
            missing = [a for a in f.amounts_kes if a.lstrip("-") not in snippet_digits]
            if not missing:
                continue

            stem = filenames[f.report_id]
            page_text = load_page_text(stem, f.source_page)
            if page_text is None:
                print(f"[{f.id}] no OCR text for {stem} page {f.source_page} -- skipped")
                failed += 1
                continue

            widened = widen_quote(page_text, f.source_snippet, f.amounts_kes)
            if widened is None:
                print(f"[{f.id}] {stem} page {f.source_page}: could not widen to cover {missing} -- needs manual review")
                failed += 1
                continue

            print(f"[{f.id}] {stem} page {f.source_page}: widened quote to cover {missing}")
            f.source_snippet = widened
            fixed += 1

        db.commit()
        print(f"\nfixed {fixed}, {failed} need manual review")


if __name__ == "__main__":
    run()
