"""Stage 8 -- Load. Reads pipeline/data/normalized/reports.json (Stage 5's
output: the rebuilt from-PDF pipeline's extractions, joined with
dira_ledger.json's administrative metadata -- see normalize.py) and writes
it into Postgres per db/schema.sql (v2). See PLAN.md Stage 8.

Falls back to dira_ledger.json directly if normalize.py hasn't been run yet
(normalized/reports.json doesn't exist), so this script still works before
Stages 1-5 of the from-PDF rebuild are complete.

This stage assumes Stages 1-7 already happened upstream of this JSON file --
it does no OCR or LLM extraction itself.

Idempotent: truncates and reloads every run, so it's safe to re-run whenever
dira_ledger.json changes.

Citation-coverage gate: every finding (and any reconciliation derived from
one) is checked with shared.citation.check_coverage before being loaded --
does every one of its amounts_kes actually appear in its own
source_snippet, accounting for this corpus's known OCR digit-confusions?
Anything that fails is NOT loaded into the live findings/reconciliations
tables; it's written to `quarantine` instead, with a reason, for review.
This is a standing control (every run), not a one-time cleanup pass.

Note on provenance field naming: the JSON's citations are text-line numbers
(the extractor didn't preserve PDF page boundaries), not PDF page numbers.
They are stored in the schema's `source_page` column as-is -- see the
schema.sql header for the "aligns to the frontend's real contract" rationale;
renaming that column is a separate schema change, out of scope here.

Bank accounts have no per-account quote in the source JSON (Account has no
`quote` field, only the OCR'd account token). account_raw is used as the
source_snippet -- it *is* the verbatim text the account number was read from.

Run: dira-backend/.venv/bin/python pipeline/stages/load.py
"""
import json
import re
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BACKEND_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND_ROOT))

from shared.citation import amount_needed_normalization, check_coverage  # noqa: E402
from shared.db import session_scope  # noqa: E402
from shared.models import (  # noqa: E402
    BankAccount,
    Finding,
    QaSample,
    Quarantine,
    Reconciliation,
    Report,
    School,
)

NORMALIZED_JSON = Path(__file__).resolve().parents[1] / "data" / "normalized" / "reports.json"
LEDGER_JSON_FALLBACK = (
    Path(__file__).resolve().parents[3]
    / "dira-frontend"
    / "src"
    / "data"
    / "dira_ledger.json"
)
LEDGER_JSON = NORMALIZED_JSON if NORMALIZED_JSON.exists() else LEDGER_JSON_FALLBACK


def school_slug(name: str) -> str:
    """Mirrors dira-frontend/src/lib/ledger.ts:schoolId() exactly."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower())
    return slug.strip("-")


def load() -> None:
    reports = json.loads(LEDGER_JSON.read_text())
    print(f"read {len(reports)} reports from {LEDGER_JSON}")

    with session_scope() as db:
        # Idempotent full reload, children first (FK order). qa_samples
        # references findings.id, which is not stable across reloads (SERIAL,
        # not derived from source data), so any prior QA hand-checks are
        # necessarily invalidated by a reload -- re-run qa_sample.py after.
        db.query(QaSample).delete()
        db.query(Quarantine).delete()
        db.query(Reconciliation).delete()
        db.query(BankAccount).delete()
        db.query(Finding).delete()
        db.query(Report).delete()
        db.query(School).delete()
        db.flush()

        schools_by_name: dict[str, School] = {}
        for r in reports:
            name = r["school"]
            if name in schools_by_name:
                continue
            raw_sub_county = r["sub_county"]
            unmapped = raw_sub_county == "unknown"
            school = School(
                name=name,
                slug=school_slug(name),
                sub_county=None if unmapped else raw_sub_county,
                # sub_county is derived from the school name, not an authoritative
                # source -- PLAN.md Stage 5 -- so every mapped one is "inferred".
                sub_county_inferred=not unmapped,
            )
            db.add(school)
            schools_by_name[name] = school
        db.flush()  # assign PKs

        n_reports = n_findings = n_accounts = n_recon = n_quarantined = 0
        for r in reports:
            school = schools_by_name[r["school"]]
            report = Report(
                school_id=school.id,
                title=r["source_title"],
                financial_year=int(r["report_year"]),
                period=r["period"],
                source_url=r["source_url"],
                ocr_status="done",
            )
            db.add(report)
            db.flush()  # assign report.id
            n_reports += 1

            for f in r["findings"]:
                covered, missing = check_coverage(f["amounts_kes"], f["quote"])
                if not covered:
                    db.add(
                        Quarantine(
                            entity_type="finding",
                            school_id=school.id,
                            report_id=report.id,
                            payload=f,
                            reason=f"amounts not covered by source_snippet: {missing}",
                        )
                    )
                    n_quarantined += 1
                    continue

                finding = Finding(
                    school_id=school.id,
                    report_id=report.id,
                    type=f["type"],
                    amounts_kes=f["amounts_kes"],
                    source_page=f["line"],
                    source_snippet=f["quote"],
                    amounts_ocr_normalized=amount_needed_normalization(f["amounts_kes"], f["quote"]),
                )
                db.add(finding)
                n_findings += 1

                if f["type"] == "moe_vs_school_variance" and len(f["amounts_kes"]) >= 2:
                    # Convention: amounts_kes[0]=school-recorded, [1]=ministry-
                    # disbursed (extract.py's prompt enforces this ordering).
                    # Any further figures (e.g. a third source the auditor
                    # compared against) are decorative context in the quote,
                    # not structural -- the DB computes variance from just
                    # these two.
                    school_figure, ministry_figure = f["amounts_kes"][0], f["amounts_kes"][1]
                    # Defense-in-depth: the parent finding already passed
                    # coverage for its full amounts_kes (a superset of these
                    # two), so this should never fail -- but check
                    # independently anyway, since "any finding (and
                    # reconciliation)" is the invariant, not "any finding
                    # implies its reconciliation."
                    recon_covered, recon_missing = check_coverage(
                        [school_figure, ministry_figure], f["quote"]
                    )
                    if not recon_covered:
                        db.add(
                            Quarantine(
                                entity_type="reconciliation",
                                school_id=school.id,
                                report_id=report.id,
                                payload=f,
                                reason=f"amounts not covered by source_snippet: {recon_missing}",
                            )
                        )
                        n_quarantined += 1
                        continue
                    db.add(
                        Reconciliation(
                            school_id=school.id,
                            report_id=report.id,
                            period=f"{r['report_year']} ({r['period']})",
                            ministry_figure=ministry_figure,
                            school_figure=school_figure,
                            source_page=f["line"],
                            source_snippet=f["quote"],
                        )
                    )
                    n_recon += 1

            for a in r["accounts"]:
                db.add(
                    BankAccount(
                        school_id=school.id,
                        report_id=report.id,
                        bank_name=a["bank"] or None,
                        account_raw=a["account_raw"],
                        account_clean=a["account_clean"],
                        source_page=a["line"],
                        source_snippet=a["account_raw"],
                    )
                )
                n_accounts += 1

        db.commit()
        print(
            f"loaded {len(schools_by_name)} schools, {n_reports} reports, "
            f"{n_findings} findings, {n_accounts} bank accounts, "
            f"{n_recon} reconciliations"
        )
        print(f"citation-coverage gate: {n_quarantined} quarantined (see `quarantine` table)")


if __name__ == "__main__":
    load()
