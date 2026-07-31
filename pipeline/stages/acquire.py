"""Stage 1 -- Acquire. Downloads the 44 Isiolo OAG PDFs from the Kenya
Parliamentary Digital Repository. See PLAN.md Stage 1.

Source list: dira_ledger.json already carries the exact source_url each of
the 44 reports was extracted from (that data was produced by an earlier,
separate extraction run -- see PLAN.md's "not yet built" note). Reusing it
here means Stage 1 doesn't have to re-solve "which 44 documents on the
repo," only re-download them, so the from-scratch pipeline (this stage
onward) can be verified against the same known-good source set.

Raw PDFs are the ground truth for verification (PLAN.md §4) -- stored
untouched, gitignored (large binaries), re-downloaded on demand.

Run: dira-backend/.venv/bin/python pipeline/stages/acquire.py
"""
import collections
import json
import re
import time
from pathlib import Path

import requests

LEDGER_JSON = (
    Path(__file__).resolve().parents[3]
    / "dira-frontend"
    / "src"
    / "data"
    / "dira_ledger.json"
)
RAW_PDFS_DIR = Path(__file__).resolve().parents[1] / "data" / "raw_pdfs"
MANIFEST_PATH = RAW_PDFS_DIR / "manifest.json"


def school_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower())
    return slug.strip("-")


def acquire() -> None:
    RAW_PDFS_DIR.mkdir(parents=True, exist_ok=True)
    reports = json.loads(LEDGER_JSON.read_text())

    manifest = json.loads(MANIFEST_PATH.read_text()) if MANIFEST_PATH.exists() else {}

    # dira_ledger.json has at least one genuine duplicate: two distinct PDFs
    # (different source bitstreams -- a re-filed/corrected report) sharing
    # the same school+year+period. Suffix from the 2nd occurrence onward so
    # both get their own file instead of one silently overwriting/skipping
    # the other. Suffix-free names for 1st occurrences stay stable so
    # already-downloaded/OCR'd/extracted files aren't invalidated by this.
    seen: collections.Counter = collections.Counter()

    ok = skipped = failed = 0
    for r in reports:
        key = (r["school"], r["report_year"], r["period"])
        seen[key] += 1
        suffix = "" if seen[key] == 1 else f"-dup{seen[key]}"
        filename = f"{school_slug(r['school'])}_{r['report_year']}_{r['period']}{suffix}.pdf"
        dest = RAW_PDFS_DIR / filename

        if dest.exists() and dest.stat().st_size > 0:
            skipped += 1
            continue

        try:
            resp = requests.get(r["source_url"], timeout=60)
            resp.raise_for_status()
            dest.write_bytes(resp.content)
            manifest[filename] = {
                "source_url": r["source_url"],
                "school": r["school"],
                "report_year": r["report_year"],
                "period": r["period"],
                "retrieved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "bytes": len(resp.content),
            }
            print(f"ok    {filename}  ({len(resp.content):,} bytes)")
            ok += 1
        except requests.RequestException as e:
            print(f"FAIL  {filename}  {e}")
            failed += 1

    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2))
    print(f"\ndownloaded {ok}, skipped {skipped} (already present), failed {failed}")


if __name__ == "__main__":
    acquire()
