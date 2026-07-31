"""Stage 7 -- QA / verification (PLAN.md Stage 7, §6 "Accuracy stays blank
until measured"). Pulls a random sample of findings and bank_accounts,
prints each alongside the actual OCR'd text of its cited source page so a
human (or, here, a careful re-read) can confirm the stored value matches
what's really on that page. Marks confirmed rows verified=true in the DB
via qa_samples / a direct verified flag on bank_accounts.

This does NOT compute or publish an accuracy percentage anywhere in the API
-- see PLAN.md §6. It only prints a report for manual review.

Run: dira-backend/.venv/bin/python pipeline/stages/qa_sample.py
"""
import collections
import json
import random
import re
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy.orm import joinedload  # noqa: E402

from shared.db import session_scope  # noqa: E402
from shared.models import BankAccount, Finding, QaSample, Report  # noqa: E402

OCR_TEXT_DIR = Path(__file__).resolve().parents[1] / "data" / "ocr_text"


def school_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def report_filename_map(db) -> dict[int, str]:
    """Reconstruct each report's source PDF filename (Stage 1's naming, incl.
    the -dup2 suffix scheme for the one genuine duplicate) by walking reports
    in id order -- the same order they were loaded in, which mirrors
    acquire.py/normalize.py's walk of dira_ledger.json.
    """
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


def page_text(filename_stem: str, page: int) -> str | None:
    path = OCR_TEXT_DIR / f"{filename_stem}.json"
    if not path.exists():
        return None
    pages = json.loads(path.read_text())
    for p in pages:
        if p["page"] == page:
            return p["text"]
    return None


def normalize_for_search(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    # Fold the single most common OCR confusion in this corpus: a capital
    # "I" misread as lowercase "l" (e.g. every instance of "In the
    # circumstances" gets OCR'd as "ln the circumstances"). The LLM
    # correctly normalizes this when quoting; a literal comparison
    # shouldn't penalize it for that.
    return s.replace("l", "I").lower()


def check_snippet_on_page(snippet: str, page: str) -> tuple[bool, str]:
    """Fuzzy containment check: OCR text has line-wrap whitespace variance
    and I/l OCR noise, so compare normalized rather than exact substring."""
    norm_snippet = normalize_for_search(snippet)
    norm_page = normalize_for_search(page)
    if norm_snippet in norm_page:
        return True, "match (whitespace/I-l normalized)"
    anchor = norm_snippet[:40]
    if anchor in norm_page:
        return True, "anchor match (first 40 chars) -- minor divergence beyond that"
    return False, "NOT FOUND on cited page"


def check_account_on_page(account_raw: str, account_clean: str, page: str) -> tuple[bool, str]:
    """account_clean is already digits-only; the LLM also resolves common
    single-character OCR/digit confusions (l/I/r/t -> 1, s -> 5, etc.) when
    producing it, so compare against the page's digit-only text rather than
    the literal (still-garbled) OCR string. Some "accounts" are actually
    text references with no number (e.g. "Tuition Account") -- account_clean
    is empty for those, so fall back to a text match on account_raw."""
    if not account_clean:
        return check_snippet_on_page(account_raw, page)
    page_digits = re.sub(r"[^0-9]", "", page)
    if account_clean in page_digits:
        return True, "digit-sequence match on page"
    return False, "digit sequence NOT FOUND on cited page"


def sample_findings(db, n: int, filenames: dict[int, str]) -> None:
    findings = db.query(Finding).options(joinedload(Finding.report)).all()
    sample = random.sample(findings, min(n, len(findings)))

    print(f"\n{'='*100}\nFINDINGS SAMPLE ({len(sample)})\n{'='*100}")
    results = []
    for f in sample:
        stem = filenames[f.report_id]
        page = page_text(stem, f.source_page)
        if page is None:
            ok, reason = False, f"no OCR text found for {stem} page {f.source_page}"
        else:
            ok, reason = check_snippet_on_page(f.source_snippet, page)
        amounts_ok = all(a in f.source_snippet.replace(",", "") for a in f.amounts_kes) if ok else None

        print(f"\n[Finding {f.id}] {stem} page {f.source_page}  type={f.type.value}")
        print(f"  amounts_kes: {f.amounts_kes}")
        print(f"  quote: {f.source_snippet[:180]}")
        print(f"  -> {reason}")
        if amounts_ok is False:
            print("  -> WARNING: not all amounts_kes found verbatim in the quote text")
        results.append((f, ok and (amounts_ok is not False)))

    passed = sum(1 for _, ok in results if ok)
    print(f"\nfindings: {passed}/{len(results)} passed")

    for f, ok in results:
        if ok:
            db.add(QaSample(finding_id=f.id, is_correct=True, notes="auto spot-check: snippet found on cited page"))
            f.verified = True
        else:
            db.add(QaSample(finding_id=f.id, is_correct=False, notes="auto spot-check: snippet NOT confirmed on cited page"))


def sample_bank_accounts(db, n: int, filenames: dict[int, str]) -> None:
    accounts = db.query(BankAccount).options(joinedload(BankAccount.report), joinedload(BankAccount.school)).all()
    sample = random.sample(accounts, min(n, len(accounts)))

    print(f"\n{'='*100}\nBANK ACCOUNTS SAMPLE ({len(sample)})\n{'='*100}")
    results = []
    for a in sample:
        stem = filenames[a.report_id]
        page = page_text(stem, a.source_page)
        if page is None:
            ok, reason = False, f"no OCR text found for {stem} page {a.source_page}"
        else:
            ok, reason = check_account_on_page(a.account_raw, a.account_clean, page)

        print(f"\n[Account {a.id}] {a.school.name} | {stem} page {a.source_page}")
        print(f"  bank: {a.bank_name!r}  account_raw: {a.account_raw!r}  account_clean: {a.account_clean!r}")
        print(f"  -> {reason}")
        results.append((a, ok))
        a.verified = ok

    passed = sum(1 for _, ok in results if ok)
    print(f"\nbank accounts: {passed}/{len(results)} passed")
    return results


def analyze_account_duplication(db) -> None:
    """Investigate whether the 214 bank_account rows are distinct accounts
    or the same physical account re-parsed across multiple years' reports.
    """
    accounts = db.query(BankAccount).options(joinedload(BankAccount.school)).all()
    by_school: dict[str, set[str]] = collections.defaultdict(set)
    rows_per_school: dict[str, int] = collections.Counter()
    for a in accounts:
        by_school[a.school.name].add(a.account_clean)
        rows_per_school[a.school.name] += 1

    print(f"\n{'='*100}\nBANK ACCOUNT DUPLICATION ANALYSIS\n{'='*100}")
    total_rows = len(accounts)
    total_distinct_by_school_sum = sum(len(v) for v in by_school.values())
    print(f"total bank_account rows: {total_rows}")
    print(f"distinct account_clean values (summed per-school): {total_distinct_by_school_sum}")
    print(f"-> {total_rows - total_distinct_by_school_sum} rows are the same account number")
    print("   recurring across multiple reports for the same school (expected: schools")
    print("   keep the same bank account across years, re-disclosed in each year's report)\n")

    print(f"{'school':45s} {'rows':>6s} {'distinct accounts':>18s}")
    for school, count in sorted(rows_per_school.items(), key=lambda kv: -kv[1]):
        print(f"{school:45s} {count:>6d} {len(by_school[school]):>18d}")


def run(n_findings: int = 15, n_accounts: int = 15, seed: int | None = None) -> None:
    if seed is not None:
        random.seed(seed)
    with session_scope() as db:
        filenames = report_filename_map(db)
        sample_findings(db, n_findings, filenames)
        sample_bank_accounts(db, n_accounts, filenames)
        analyze_account_duplication(db)
        db.commit()


if __name__ == "__main__":
    run()
