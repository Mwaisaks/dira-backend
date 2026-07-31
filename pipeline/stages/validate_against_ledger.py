"""One-off validation: compare the rebuilt pipeline's Stage 3 output against
dira_ledger.json (the known-good data currently serving the live frontend)
for the same reports. Not part of the regular pipeline -- a sanity check to
catch systematic extraction problems (wrong finding types, missed figures,
hallucinated quotes) before treating the new pipeline as authoritative.

This is a diagnostic tool, not a pass/fail gate: some divergence is
expected and can be an improvement (see PLAN.md Stage 3 notes) -- e.g. the
old data merges multiple Notes into one finding sometimes, or omits
non-monetary completeness findings the new prompt is designed to catch.

Run: dira-backend/.venv/bin/python pipeline/stages/validate_against_ledger.py
"""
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


def school_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def main() -> None:
    old_reports = json.loads(LEDGER_JSON.read_text())
    old_by_stem = {
        f"{school_slug(r['school'])}_{r['report_year']}_{r['period']}": r for r in old_reports
    }

    new_files = sorted(EXTRACTED_DIR.glob("*.json"))
    if not new_files:
        print(f"no extracted output in {EXTRACTED_DIR} -- run extract.py first")
        return

    print(f"{'report':55s} {'old_f':>6s} {'new_f':>6s} {'old_a':>6s} {'new_a':>6s}")
    total_old_f = total_new_f = total_old_a = total_new_a = 0
    missing_from_old = []

    for f in new_files:
        stem = f.stem
        new = json.loads(f.read_text())
        old = old_by_stem.get(stem)
        if old is None:
            missing_from_old.append(stem)
            continue
        n_old_f, n_new_f = len(old["findings"]), len(new["findings"])
        n_old_a, n_new_a = len(old["accounts"]), len(new["accounts"])
        total_old_f += n_old_f
        total_new_f += n_new_f
        total_old_a += n_old_a
        total_new_a += n_new_a
        flag = "  <-- big diff" if abs(n_old_f - n_new_f) > 3 else ""
        print(f"{stem:55s} {n_old_f:>6d} {n_new_f:>6d} {n_old_a:>6d} {n_new_a:>6d}{flag}")

        # amounts sanity check: every old finding's first amount should be
        # findable somewhere in the new extraction's amounts for that report
        # (order/grouping may differ, so check as a set, not position).
        new_amounts = {a for nf in new["findings"] for a in nf["amounts_kes"]}
        old_amounts = {a for of in old["findings"] for a in of["amounts_kes"]}
        missing_amounts = old_amounts - new_amounts
        if missing_amounts:
            print(f"    amounts in old but not re-extracted: {sorted(missing_amounts)}")

    print(f"\n{'TOTAL':55s} {total_old_f:>6d} {total_new_f:>6d} {total_old_a:>6d} {total_new_a:>6d}")
    if missing_from_old:
        print(f"\n{len(missing_from_old)} extracted reports have no old-ledger match:")
        for s in missing_from_old:
            print(" -", s)


if __name__ == "__main__":
    main()
