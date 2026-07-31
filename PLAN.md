# DIRA — Backend & AI Build Plan

**Project:** DIRA — public reconciliation of education capitation, Isiolo County
**Competition:** Mozilla × KamiLimu "Democracy & AI" — subtopic: Government Accountability (final 7 of 34)
**This document covers:** backend + AI. Frontend is built (Next.js, deployed on Vercel).

---

## 0. What DIRA is (and is not) — read this first

DIRA publishes **discrepancies from the public audit record** so a citizen can check them. It ingests Office of the Auditor-General (OAG) audit reports on individual Isiolo secondary schools (FY2021–2025, ~44 reports, from the Kenya Parliamentary Digital Repository), reads figures out of the scanned PDFs, and reconciles **what the Ministry recorded disbursing** against **what each school recorded receiving** — with every figure carrying its source page.

Non-negotiable principles (these are the scoring rubric, from Phase 2 feedback + the live Method page):

- **Every figure carries its source.** No number is stored or served without `report + page + verbatim snippet`. An extraction with no source snippet is rejected, not published.
- **Discrepancies, not verdicts.** No "ghost school" label. No fraud score. No AI confidence percentage. A variance is a discrepancy a human should review — the language stays with what the auditor wrote.
- **AI assists, humans decide.** AI's job is reading messy OCR text into structured, cited facts and explaining variances in plain language. It never classifies a school as fraudulent.
- **Accuracy is unstated until measured.** Extraction accuracy is left blank until a hand-checked sample exists. Every finding exposes a `verified` status.
- **Inferences are flagged, not hidden.** Sub-county is inferred from school name; schools that can't be placed are shown as `unmapped`, never guessed.

> The AI-appropriateness argument now writes itself: reading figures + provenance out of OCR-degraded audit PDFs is genuine natural-language reasoning over messy text. That is what the LLM is for — not deciding guilt.

---

## 1. Architecture

Two decoupled halves. The pipeline can run and be judged on its own; the API just serves what the pipeline produced.

```
  Kenya Parliamentary Digital Repository (OAG PDFs)
                 │
        ┌────────▼─────────┐
        │  EXTRACTION      │  Python, batch/offline
        │  PIPELINE        │  acquire → OCR → LLM extract →
        │                  │  classify → normalize → reconcile → QA
        └────────┬─────────┘
                 │ writes structured, cited records
        ┌────────▼─────────┐
        │   PostgreSQL     │  reports · schools · findings ·
        │                  │  bank_accounts · reconciliations
        └────────┬─────────┘
                 │ read-only
        ┌────────▼─────────┐
        │   READ API       │  FastAPI — overview · schools ·
        │                  │  school detail · findings
        └────────┬─────────┘
                 │ JSON
        ┌────────▼─────────┐
        │  Next.js frontend│  (already built, on Vercel)
        └──────────────────┘
```

**Recommended stack**

| Layer | Choice | Why |
|---|---|---|
| Pipeline | Python | OCR + PDF + schema-enforced LLM extraction is Python's home turf |
| OCR | `pdfplumber` (text-layer) + `pytesseract` + `pdf2image`/poppler (scanned) | keeps page numbers so every fact keeps its citation |
| LLM extraction | Gemini API **or** Gemma via Ollama, behind a swappable interface | Gemini is stronger on degraded OCR; Gemma fits the civic/sovereignty framing. Keep it swappable. |
| Schema enforcement | Pydantic | reject any extraction missing a source snippet |
| Storage | PostgreSQL | relational report/school/finding model; your comfort zone |
| API | FastAPI | pairs with the pipeline; read endpoints are quick to ship |

Spring Boot is viable for the API if you'd rather reuse it (point it at the same Postgres), but the pipeline should stay Python regardless. Given the data is small and batch-produced, a static-JSON export is an acceptable time-pressure fallback for the API — but a live API tells the "ATI data arrives later" story better and looks stronger to judges.

---

## 2. Data model (Postgres)

Provenance is a first-class citizen: it lives on every fact, not in a side note.

**`reports`**
- `id` (pk)
- `title`
- `financial_year` (int, 2021–2025)
- `source_url` (Parliamentary repo PDF)
- `retrieved_at`
- `ocr_status` (pending | done | failed)
- `page_count`

**`schools`**
- `id` (pk)
- `name` (canonical)
- `sub_county` (nullable → shown as `unmapped`)
- `sub_county_inferred` (bool — true = derived from name)

**`findings`** — the core object
- `id` (pk)
- `school_id` (fk)
- `report_id` (fk)
- `type` (enum: `records_completeness`, `disbursement_reconciliation`, `bank_account`, `other` — extend as the data demands)
- `description` (what the auditor wrote — auditor's language, no editorializing)
- `amount` (nullable, for single-figure findings)
- `source_page` (int, required)
- `source_snippet` (verbatim text the figure was read from, **required**)
- `verified` (bool, default false)
- `extraction_confidence` (internal only — used for QA triage, **never served to the public**)

**`reconciliations`** — the rare both-sides case
- `id` (pk)
- `school_id` (fk)
- `report_id` (fk)
- `period` (term/FY)
- `ministry_figure`
- `school_figure`
- `variance` (computed)
- `source_page`, `source_snippet` (required)
- `verified`

**`bank_accounts`**
- `id` (pk)
- `school_id` (fk)
- `report_id` (fk)
- `account_ref` (**store masked for public display** — see §6)
- `source_page`, `source_snippet` (required)

---

## 3. API contract (inferred — verify against the real frontend calls in Phase 0)

> These match what the live pages render. **Confirm exact paths/field names from the frontend repo before building.**

- `GET /api/overview` →
  ```json
  {
    "schools_covered": 0,
    "reports_ingested": 0,
    "findings_extracted": 0,
    "bank_accounts_on_record": 0,
    "reports_with_both_sides": 1,
    "total_reports": 44,
    "findings_by_type": [{ "type": "records_completeness", "count": 0 }],
    "reports_by_year": [{ "year": 2023, "count": 0 }],
    "reports_by_sub_county": [{ "sub_county": "unmapped", "count": 3 }]
  }
  ```
- `GET /api/schools` → list: `{ id, name, sub_county, report_count, finding_count, has_disbursement_variance }`
- `GET /api/schools/{id}` → school + its findings, each with `type, description, amount, source_page, source_snippet, source_url`
- `GET /api/findings?type=` → list of findings with school, type, amount, and full source citation
- (optional / enhancement) `GET /api/findings/{id}/explanation` → plain-language explanation of a variance, generated by the LLM from the stored figures. Directly serves the "explain discrepancies" item from your feedback.

---

## 4. The extraction pipeline — build order

Each stage is a standalone, re-runnable script. Store intermediate outputs so you can re-run one stage without redoing OCR.

**Stage 1 — Acquire.** Download the ~44 Isiolo secondary-school OAG PDFs from the Parliamentary repo. Record `source_url` + `retrieved_at`. Store raw PDFs untouched (they are your ground truth for verification).

**Stage 2 — OCR.** For each PDF: try text-layer extraction (`pdfplumber`) first; fall back to `pdf2image` + `pytesseract` for scanned pages. **Preserve page numbers** — output one text blob per page, not per document. Page number is what makes every downstream citation possible.

**Stage 3 — LLM extraction (the AI core).** Per report, feed page text to the LLM with a strict Pydantic schema. The model returns, for each figure: the value, the finding type, the auditor's wording, the page number, **and the verbatim snippet it read the figure from**. Rules baked into the prompt:
- Return valid JSON matching the schema, nothing else.
- Every figure MUST include its source snippet; if you can't cite it, don't return it.
- Use the auditor's language. Never label a school "ghost" or "fraudulent." Never infer intent.
- If a figure is ambiguous or OCR is unreadable, flag low confidence rather than guessing.

Post-process: drop any record missing a `source_snippet`. Set `verified=false` on all.

**Stage 4 — Classify.** Assign each finding a `type`. Can be part of Stage 3's schema, or a light second pass. Expect `records_completeness` to dominate by volume and `disbursement_reconciliation` to be rare — that skew is real and should be visible, not smoothed.

**Stage 5 — Normalize.** Canonicalize school names (same school appears across reports); dedupe into `schools`. Infer `sub_county` from the name; set `sub_county_inferred=true`; leave unresolvable ones as `unmapped` (expect ~3).

**Stage 6 — Reconcile.** For each school+period where **both** a Ministry disbursement figure and a school-recorded figure exist, create a `reconciliations` row with the variance. Across 44 reports this fires roughly once — show that one worked example plainly; do not imply scale you don't have.

**Stage 7 — QA / verification.** Pull a random sample of findings; hand-check each against its source page. Store the pass rate privately. **Do not publish an accuracy number until this is done** — the Method page promises exactly this. Mark hand-checked findings `verified=true`.

**Stage 8 — Load.** Write everything to Postgres with provenance intact.

---

## 5. AI's role, mapped to your feedback (say this to judges)

| Task | AI? | Where in DIRA |
|---|---|---|
| Store records, count figures | ❌ rules/DB | Stages 5–8, API |
| Reconcile two numbers | ❌ business rule | Stage 6 (deterministic) |
| Read figures + provenance out of OCR-degraded PDFs | ✅ | Stage 3 |
| Explain a variance in plain language | ✅ | optional explanation endpoint |
| Summarise what a report contains | ✅ | optional, per-report summary |

The reconciliation math is deterministic code, not AI — that's deliberate and defensible. AI only does the language-reasoning tasks that genuinely need it.

---

## 6. Guardrails to implement (not just document)

- **Provenance gate:** a DB constraint / pipeline check that rejects any `finding`, `reconciliation`, or `bank_account` row with a null `source_snippet` or `source_page`.
- **No-verdict guarantee:** no field anywhere named or valued as fraud/ghost/probability. `extraction_confidence` is internal-only and must never appear in an API response.
- **Bank-account privacy:** audit reports are public, but account numbers are sensitive. Mask them for public display (e.g. last 3 digits) and store the reasoning. Flag this decision explicitly in your writeup — it's a responsible-computing point in your favour.
- **Verified status is visible:** the API exposes `verified` per finding so the UI can distinguish hand-checked from pipeline-only figures.
- **Accuracy stays blank until measured** (Stage 7). Resist the urge to ship an estimate.

---

## 7. The KEMIS answer (have this ready)

KEMIS is the government's single top-down source of truth — and a single source can't verify itself. If the government's own disbursement figure is wrong, KEMIS shows the wrong number confidently. DIRA trusts *no single institution, including the government*, and cross-checks the audit record against what schools recorded. KEMIS is a **data source DIRA consumes**, not a competitor. It makes the Government side of the ledger better; it doesn't remove the need for independent reconciliation. DIRA is also live-now with real audit data; KEMIS only went live January 2026 and its data quality is unproven.

---

## 8. Milestones

- **M0 — Contract lock (½ day):** read the frontend's actual API calls; freeze endpoint paths + field names. Everything below builds to the real contract.
- **M1 — Data model + empty API (1 day):** Postgres schema, FastAPI skeleton returning stub data shaped like §3. Frontend can point at it immediately.
- **M2 — OCR working (1–2 days):** Stages 1–2 over all 44 PDFs; page-level text stored.
- **M3 — Extraction working (2–3 days):** Stage 3 schema + prompt; findings with citations for a handful of reports, then all.
- **M4 — Normalize + reconcile (1 day):** Stages 4–6; the one worked reconciliation appears; sub-county inference with `unmapped` flags.
- **M5 — Live API on real data (1 day):** load to Postgres; API serves real numbers; frontend lights up.
- **M6 — QA + guardrails (1 day):** Stage 7 hand-check sample; provenance gate; bank-account masking; `verified` surfaced.
- **M7 (optional) — Explanation endpoint:** LLM plain-language variance explanations.

---

## 9. Open questions to resolve before/at M0

- Confirm pilot county is **Isiolo** (this plan assumes it; earlier notes said Taita Taveta).
- How does the frontend currently get data — static JSON committed to the repo, a mock, or an existing API? That decides whether M1 replaces something or fills a gap.
- Is there any existing backend code, or is this greenfield?
- LLM choice for extraction: Gemini (hosted, stronger on messy OCR) vs Gemma/Ollama (local, on-theme). Pick per reliability vs framing.
- Where does the API deploy (Railway / Render / Fly), and where does Postgres live (Supabase / Neon / Railway)?
- Status of the Access-to-Information request to the Ministry — that data, when it lands, is what turns "1 of 44 both-sides" into scale.
