"""Stage 5 -- Normalize (+ folds in Stage 4 classification, which already
happened inside Stage 3's schema). Joins each report's administrative
metadata with its Stage 3 extraction into one row per report, in the same
shape dira_ledger.json used -- ready for Stage 6 (reconcile, done inline
here since it's a light pass) and Stage 8 (load).

Sub-county and the human-readable report title are rules-based, non-AI
metadata (PLAN.md §5) that this rebuilt pipeline doesn't independently
derive -- they're looked up per-school from dira_ledger.json's existing,
already-correct values rather than re-deriving them from scratch.

Fallback: for any report Stage 3 hasn't produced output for yet (e.g. the
scanned-only PDFs still waiting on tesseract -- see ocr.py), this stage
falls back to that report's dira_ledger.json findings/accounts so the
combined output stays complete at 44/44 rather than silently dropping
schools. Each such report is tagged "source": "fallback_ledger_json" so
Stage 8 (and anyone reading normalized/reports.json) can tell old-pipeline
from new-pipeline rows apart; re-run this stage after Stage 3 finishes the
rest to replace the fallback rows with real extractions.

Run: dira-backend/.venv/bin/python pipeline/stages/normalize.py
"""
import collections
import json
import re
from pathlib import Path

LEDGER_JSON = (
    Path(__file__).resolve().parents[3]
    / "dira-frontend"
    / "src"
    / "data"
    / "dira_ledger.json"
)
EXTRACTED_DIR = Path(__file__).resolve().parents[1] / "data" / "extracted"
NORMALIZED_DIR = Path(__file__).resolve().parents[1] / "data" / "normalized"
OUT_PATH = NORMALIZED_DIR / "reports.json"


def school_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def run() -> None:
    NORMALIZED_DIR.mkdir(parents=True, exist_ok=True)
    old_reports = json.loads(LEDGER_JSON.read_text())

    # dira_ledger.json has at least one genuine duplicate (same
    # school+year+period, two distinct source PDFs) -- must use the same
    # occurrence-count suffix scheme as acquire.py, walking the list in the
    # same order, so each old-ledger entry maps to the right extracted file.
    seen: collections.Counter = collections.Counter()

    out = []
    used_new = used_fallback = 0
    for old in old_reports:
        key = (old["school"], old["report_year"], old["period"])
        seen[key] += 1
        suffix = "" if seen[key] == 1 else f"-dup{seen[key]}"
        stem = f"{school_slug(old['school'])}_{old['report_year']}_{old['period']}{suffix}"
        extracted_path = EXTRACTED_DIR / f"{stem}.json"
        if extracted_path.exists():
            new = json.loads(extracted_path.read_text())
            findings = [
                {
                    "type": f["type"],
                    "line": f["page"],  # schema's provenance column is named source_page/"line" downstream
                    "amounts_kes": f["amounts_kes"],
                    "quote": f["quote"],
                }
                for f in new["findings"]
            ]
            accounts = [
                {
                    "bank": a["bank"],
                    "account_raw": a["account_raw"],
                    "account_clean": re.sub(r"[^0-9]", "", a["account_raw"]),
                    "line": a["page"],
                }
                for a in new["accounts"]
            ]
            source = "pipeline_v2"
            used_new += 1
        else:
            findings = old["findings"]
            accounts = old["accounts"]
            source = "fallback_ledger_json"
            used_fallback += 1

        out.append(
            {
                "school": old["school"],
                "sub_county": old["sub_county"],
                "report_year": old["report_year"],
                "period": old["period"],
                "source_title": old["source_title"],
                "source_url": old["source_url"],
                "accounts": accounts,
                "findings": findings,
                "_source": source,
            }
        )

    OUT_PATH.write_text(json.dumps(out, indent=2))
    print(f"wrote {len(out)} reports to {OUT_PATH}")
    print(f"  {used_new} from the rebuilt pipeline, {used_fallback} still on ledger.json fallback")
    if used_fallback:
        print("  fallback reports (re-run once Stage 2/3 finish these):")
        for r in out:
            if r["_source"] == "fallback_ledger_json":
                print(f"    - {r['school']} {r['report_year']} ({r['period']})")


if __name__ == "__main__":
    run()
