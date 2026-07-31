"""Data access + aggregation. Deliberately mirrors the logic in
dira-frontend/src/lib/ledger.ts function-for-function (getStats/getSchools/
getSchool/getFindings) so the two implementations produce identical output
for identical data -- this file reads from Postgres, ledger.ts reads the
static JSON, but the shapes and sort orders must match exactly.
"""
from sqlalchemy.orm import joinedload

from shared.db import session_scope
from shared.models import Report, School

FINDING_ORDER = [
    "moe_vs_school_variance",
    "nemis_enrolment_mismatch",
    "unexplained_variance",
    "unconfirmed_balance",
]

# The shipped frontend contract has no null sub_county -- unmapped schools
# carry the literal string "unknown" (PLAN.md's "unmapped" concept, as
# actually shipped). DB stores NULL for these; this is the display mapping.
UNMAPPED = "unknown"


def _display_sub_county(sub_county: str | None) -> str:
    return sub_county or UNMAPPED


# PLAN.md guardrail: account numbers are public-record but sensitive --
# store full at rest (shared/models.py), mask to last 3 digits on the way
# out to the API. Dedup/aggregation elsewhere must use the unmasked column.
def _mask_account(value: str) -> str:
    digits = [c for c in value if c.isdigit()]
    if len(digits) <= 3:
        return value
    kept = "".join(digits[-3:])
    return "*" * (len(digits) - 3) + kept


def _all_reports(db):
    return (
        db.query(Report)
        .options(
            joinedload(Report.school),
            joinedload(Report.findings),
            joinedload(Report.bank_accounts),
        )
        .order_by(Report.id)
        .all()
    )


def _summarise(school: School, rs: list[Report]) -> dict:
    type_counts: dict[str, int] = {}
    finding_count = 0
    account_count = 0
    years: set[str] = set()
    for r in rs:
        years.add(str(r.financial_year))
        account_count += len(r.bank_accounts)
        for f in r.findings:
            finding_count += 1
            type_counts[f.type.value] = type_counts.get(f.type.value, 0) + 1
    return {
        "id": school.slug,
        "name": school.name,
        "sub_county": _display_sub_county(school.sub_county),
        "report_count": len(rs),
        "finding_count": finding_count,
        "account_count": account_count,
        "years": sorted(years),
        "finding_type_counts": type_counts,
    }


def _report_shape(r: Report, school: School) -> dict:
    return {
        "school": school.name,
        "sub_county": _display_sub_county(school.sub_county),
        "report_year": str(r.financial_year),
        "period": r.period.value,
        "source_title": r.title,
        "source_url": r.source_url,
        "accounts": [
            {
                "bank": a.bank_name or "",
                "account_raw": _mask_account(a.account_raw),
                "account_clean": _mask_account(a.account_clean),
                "line": a.source_page,
                "verified": a.verified,
            }
            for a in sorted(r.bank_accounts, key=lambda a: a.id)
        ],
        "findings": [
            {
                "type": f.type.value,
                "line": f.source_page,
                "amounts_kes": f.amounts_kes,
                "quote": f.source_snippet,
                "verified": f.verified,
            }
            for f in sorted(r.findings, key=lambda f: f.id)
        ],
    }


def get_stats() -> dict:
    with session_scope() as db:
        reports = _all_reports(db)

        type_counts: dict[str, int] = {}
        year_counts: dict[str, int] = {}
        sub_counts: dict[str, int] = {}
        schools_seen: set[int] = set()
        findings_total = 0
        accounts_total = 0
        distinct_accounts_seen: set[tuple[int, str]] = set()
        reports_with_both_sides = 0

        for r in reports:
            schools_seen.add(r.school_id)
            sub_county = _display_sub_county(r.school.sub_county)
            year = str(r.financial_year)
            year_counts[year] = year_counts.get(year, 0) + 1
            sub_counts[sub_county] = sub_counts.get(sub_county, 0) + 1
            findings_total += len(r.findings)
            accounts_total += len(r.bank_accounts)
            for a in r.bank_accounts:
                # Same account re-disclosed across multiple years' reports for
                # the same school is expected, not a distinct account -- see
                # PLAN.md's bank-account handling; dedupe per (school, number).
                distinct_accounts_seen.add((r.school_id, a.account_clean))
            has_both_sides = False
            for f in r.findings:
                type_counts[f.type.value] = type_counts.get(f.type.value, 0) + 1
                if f.type.value == "moe_vs_school_variance":
                    has_both_sides = True
            if has_both_sides:
                reports_with_both_sides += 1

        years = sorted(year_counts.keys())

        # Intentionally never published: a 15-finding spot-check (2026-07-30)
        # populated qa_samples for internal review, but that sample size
        # doesn't support a public accuracy claim -- PLAN.md's Stage 7 gate
        # is about a real hand-checked sample backing a real number, not
        # "the field is non-empty." Report accuracy from qa_samples directly
        # (ask, don't infer from this API) until a decision is made to wire
        # a rigorous measurement back into this response.
        extraction_accuracy = None

        return {
            "schools_covered": len(schools_seen),
            "reports_ingested": len(reports),
            "findings_total": findings_total,
            "accounts_total": accounts_total,
            "accounts_distinct": len(distinct_accounts_seen),
            "sub_counties": sorted(sub_counts.keys()),
            "year_min": years[0] if years else "—",
            "year_max": years[-1] if years else "—",
            "findings_by_type": [
                {"type": t, "count": type_counts[t]} for t in FINDING_ORDER if type_counts.get(t, 0) > 0
            ],
            "reports_by_year": [{"year": y, "count": year_counts[y]} for y in years],
            "reports_with_both_sides": reports_with_both_sides,
            "schools_by_sub_county": [
                {"sub_county": sc, "count": c}
                for sc, c in sorted(sub_counts.items(), key=lambda kv: -kv[1])
            ],
            "extraction_accuracy": extraction_accuracy,
        }


def get_schools(sub_county: str | None = None) -> list[dict]:
    with session_scope() as db:
        reports = _all_reports(db)
        by_school: dict[int, tuple[School, list[Report]]] = {}
        order: list[int] = []
        for r in reports:
            if r.school_id not in by_school:
                by_school[r.school_id] = (r.school, [])
                order.append(r.school_id)
            by_school[r.school_id][1].append(r)

        out = []
        for sid in order:
            school, rs = by_school[sid]
            summary = _summarise(school, rs)
            if sub_county and summary["sub_county"] != sub_county:
                continue
            out.append(summary)
        out.sort(key=lambda s: -s["finding_count"])
        return out


def get_school(slug: str) -> dict | None:
    with session_scope() as db:
        reports = _all_reports(db)
        school = None
        rs: list[Report] = []
        for r in reports:
            if r.school.slug == slug:
                school = r.school
                rs.append(r)
        if school is None:
            return None

        summary = _summarise(school, rs)
        reports_sorted = sorted(rs, key=lambda r: (-r.financial_year, r.period.value))
        summary["reports"] = [_report_shape(r, school) for r in reports_sorted]
        return summary


def get_findings(type: str | None = None, sub_county: str | None = None) -> list[dict]:
    with session_scope() as db:
        reports = _all_reports(db)
        out = []
        for r in reports:
            sc_display = _display_sub_county(r.school.sub_county)
            if sub_county and sc_display != sub_county:
                continue
            for f in sorted(r.findings, key=lambda f: f.id):
                if type and f.type.value != type:
                    continue
                out.append(
                    {
                        "id": f"{r.school.slug}-{r.financial_year}-{r.period.value}-r{r.id}-{f.id}",
                        "school": r.school.name,
                        "school_id": r.school.slug,
                        "sub_county": sc_display,
                        "report_year": str(r.financial_year),
                        "period": r.period.value,
                        "type": f.type.value,
                        "amounts_kes": f.amounts_kes,
                        "quote": f.source_snippet,
                        "source_line": f.source_page,
                        "source_url": r.source_url,
                        "source_title": r.title,
                        "verified": f.verified,
                    }
                )

        rank = {t: i for i, t in enumerate(FINDING_ORDER)}
        out.sort(key=lambda fr: (rank[fr["type"]], -int(fr["report_year"])))
        return out
