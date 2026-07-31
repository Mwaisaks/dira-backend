"""Stage 3 -- LLM extraction (the AI core). See PLAN.md Stage 3 / §5.

Feeds each report's page-numbered OCR text to the LLM with a strict schema.
For every figure the model must return the value, finding type, the
auditor's own wording, the page number, and the verbatim snippet it read the
figure from. Records missing a snippet or page are dropped, not guessed at
-- PLAN.md's provenance gate applies here, before anything reaches the DB.

Run: dira-backend/.venv/bin/python pipeline/stages/extract.py
"""
import json
import re
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field, ValidationError, field_validator

load_dotenv()

import sys  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from shared.llm import complete  # noqa: E402

OCR_TEXT_DIR = Path(__file__).resolve().parents[1] / "data" / "ocr_text"
EXTRACTED_DIR = Path(__file__).resolve().parents[1] / "data" / "extracted"

FindingType = Literal[
    "moe_vs_school_variance",
    "nemis_enrolment_mismatch",
    "unexplained_variance",
    "unconfirmed_balance",
]

SYSTEM_PROMPT = """\
You are extracting structured findings from a Kenyan Office of the \
Auditor-General (OAG) report on a single secondary school's capitation \
funds. The report text below is OCR'd and may contain garbled characters -- \
read through that noise for the underlying facts.

Extract two things:

1. "findings" -- any auditor-recorded discrepancy, unreconciled balance, \
mismatch, or unexplained variance.

   ONE FINDING PER DISTINCT COMPARISON -- this is the most important rule. \
Auditors often state several separate comparisons back-to-back in the same \
paragraph (e.g. an operations-fund Ministry-vs-school comparison AND a \
separate infrastructure-fund Ministry-vs-school comparison; or a \
Ministry-vs-school comparison followed by an unrelated internal \
inconsistency between two of the school's own documents). Each distinct \
comparison -- each separate pair (or set) of figures the auditor weighs \
against each other and draws a conclusion about -- is its OWN finding \
object, with its OWN quote scoped tightly to just the sentence(s) stating \
that one comparison, and its OWN amounts_kes containing only that \
comparison's figures. Never merge two distinct comparisons into one \
finding's amounts_kes just because they appear in the same paragraph or \
sentence. A useful test: if you can point to two separate "X differs from \
Y, resulting in variance Z" statements, that's two findings, even if a \
human wrote them as one sentence with "and."

   For each finding:
   - type: one of "moe_vs_school_variance" (this ONE comparison is \
specifically a Ministry-disbursed figure against what the school recorded \
as received -- both sides must be clearly Ministry-side vs school-side), \
"nemis_enrolment_mismatch" (school-recorded enrolment differs from the \
NEMIS figure), "unexplained_variance" (an internal inconsistency between \
two of the school's own figures/documents that the school did not account \
for -- including when one side is a Ministry disbursement but the other \
side isn't cleanly "what the school received," e.g. a school's own \
performance-summary-report figure vs its own financial-statement figure, \
or a three-way comparison across financial statements/Ministry/cash book \
with no single clean two-way pair), "unconfirmed_balance" (anything the \
auditor flagged as unconfirmed, unsupported, or incomplete because \
required records weren't provided -- a cash/receivables/payments balance \
without support, but ALSO non-monetary completeness gaps: no \
textbook/asset inventory register, board/committee minutes or meetings not \
evidenced, assets not confirmed, procurement records missing, etc. Not \
every unconfirmed_balance finding has a figure attached -- capture these \
even when there's no Kshs amount at all.)
   - amounts_kes: every Kenyan-shilling figure (Kshs/KES) stated for THIS \
ONE comparison only, as plain digit strings in the order they appear (no \
commas, no "Kshs" prefix). Empty list if the finding states no figure -- \
that's normal for e.g. missing-register findings, don't invent a number to \
fill this. For moe_vs_school_variance specifically, list exactly \
[school_recorded_amount, ministry_disbursed_amount] first (in that order), \
then the stated variance if the auditor computed one for THIS comparison.
   - quote: the VERBATIM text from the source that states this ONE \
comparison -- copy it exactly, do not paraphrase or clean it up, and do not \
include a neighboring, separately-reported comparison's sentence in this \
quote (give that one its own finding instead). This is the only proof the \
finding exists. If you cannot quote it verbatim, do not report it.
   - page: the page number (from the "--- PAGE N ---" markers) the quote \
appears on.
   - confidence: 0.0-1.0, your confidence that you read the OCR'd figures \
correctly -- not your opinion of the finding's severity.

2. "accounts" -- any bank account the school holds, mentioned anywhere:
   - bank: bank name if stated, else ""
   - account_raw: the account number exactly as it appears, OCR artifacts \
included
   - page: the page number it appears on

Rules:
- Use the auditor's own language and framing. Never use words like "fraud," \
"ghost," "theft," or state an opinion on guilt or intent -- you are \
extracting what the auditor wrote, not judging the school.
- Every finding and account MUST have a page number; every finding MUST have \
a verbatim quote. If you cannot cite a specific page (and, for findings, a \
quote), omit that item entirely rather than guessing.
- If OCR text is garbled or a figure is ambiguous, extract your best reading \
but set confidence low -- do not silently guess and report high confidence.
- Return ONLY valid JSON matching {"findings": [...], "accounts": [...]}, \
nothing else. Return empty arrays if the report contains none.
"""


class ExtractedFinding(BaseModel):
    type: FindingType
    amounts_kes: list[str] = Field(default_factory=list)
    quote: str = Field(min_length=10)
    page: int = Field(gt=0)
    confidence: float = Field(ge=0, le=1, default=0.5)

    @field_validator("amounts_kes")
    @classmethod
    def strip_formatting(cls, values: list[str]) -> list[str]:
        # Despite the prompt asking for plain digit strings, the model
        # occasionally returns comma-formatted numbers (e.g. "3,727,299") --
        # normalize rather than reject, since the underlying value is fine.
        return [re.sub(r"[,\s]", "", v) for v in values]


class ExtractedAccount(BaseModel):
    bank: str = ""
    account_raw: str = Field(min_length=1)
    page: int = Field(gt=0)


def build_document_text(pages: list[dict]) -> str:
    return "\n\n".join(f"--- PAGE {p['page']} ---\n{p['text']}" for p in pages)


def parse_extraction(raw_json: str, *, source: str) -> tuple[list[dict], list[dict]]:
    data = json.loads(raw_json)

    findings = []
    for f in data.get("findings", []):
        try:
            findings.append(ExtractedFinding(**f).model_dump())
        except ValidationError as e:
            print(f"  dropped finding ({source}): {e.errors()[0]['msg']}")

    accounts = []
    for a in data.get("accounts", []):
        try:
            accounts.append(ExtractedAccount(**a).model_dump())
        except ValidationError as e:
            print(f"  dropped account ({source}): {e.errors()[0]['msg']}")

    return findings, accounts


def extract_one(ocr_path: Path) -> dict:
    pages = json.loads(ocr_path.read_text())
    document_text = build_document_text(pages)
    raw = complete(SYSTEM_PROMPT, document_text)
    findings, accounts = parse_extraction(raw, source=ocr_path.stem)
    return {"findings": findings, "accounts": accounts}


def run(limit: int | None = None) -> None:
    EXTRACTED_DIR.mkdir(parents=True, exist_ok=True)
    ocr_files = sorted(OCR_TEXT_DIR.glob("*.json"))
    if not ocr_files:
        print(f"no OCR output in {OCR_TEXT_DIR} -- run ocr.py first")
        return
    if limit:
        ocr_files = ocr_files[:limit]

    ok = skipped = failed = 0
    for ocr_path in ocr_files:
        out_path = EXTRACTED_DIR / ocr_path.name
        if out_path.exists():
            skipped += 1
            continue
        try:
            result = extract_one(ocr_path)
        except Exception as e:  # noqa: BLE001 -- log and keep going across 44 docs
            print(f"FAIL  {ocr_path.name}  {e}")
            failed += 1
            continue
        out_path.write_text(json.dumps(result, indent=2))
        print(
            f"ok    {ocr_path.name}  "
            f"{len(result['findings'])} findings, {len(result['accounts'])} accounts"
        )
        ok += 1

    print(f"\nextracted {ok}, skipped {skipped} (already done), failed {failed}")


if __name__ == "__main__":
    import sys as _sys

    n = int(_sys.argv[1]) if len(_sys.argv) > 1 else None
    run(limit=n)
