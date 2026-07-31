-- DIRA schema v2. Provenance is required, not optional: every findings/reconciliations/
-- bank_accounts row is gated by a CHECK constraint requiring source_page + source_snippet.
-- See PLAN.md §2 (data model) and §6 (guardrails: "Provenance gate").
--
-- v2 aligns the schema to the frontend's real, already-shipped contract
-- (dira-frontend/src/lib/types.ts) rather than the placeholder shape PLAN.md
-- originally sketched: finding types match the auditor categories the
-- extractor actually produces, findings carry an ordered amounts_kes array
-- (not a single amount), reports carry period + school_id directly, and
-- schools carry a public slug so /api/schools/{slug} matches existing
-- frontend URLs.

CREATE TYPE ocr_status AS ENUM ('pending', 'done', 'failed');
CREATE TYPE report_period AS ENUM ('6-month', 'full-year');

-- The four categories the OAG audit reports actually surface. moe_vs_school_variance
-- is the rare both-sides reconciliation (PLAN.md Stage 6); the other three are
-- single-sided findings the auditor recorded about a school's own records.
CREATE TYPE finding_type AS ENUM (
    'moe_vs_school_variance',
    'nemis_enrolment_mismatch',
    'unexplained_variance',
    'unconfirmed_balance'
);

CREATE TABLE schools (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    slug TEXT NOT NULL UNIQUE, -- same slugify rule as dira-frontend/src/lib/ledger.ts:schoolId()
    sub_county TEXT,           -- null -> served as "unknown" (frontend's unmapped sentinel)
    sub_county_inferred BOOLEAN NOT NULL DEFAULT false
);

CREATE TABLE reports (
    id SERIAL PRIMARY KEY,
    school_id INTEGER NOT NULL REFERENCES schools(id), -- every OAG report here is single-school
    title TEXT NOT NULL,       -- served as source_title
    financial_year INTEGER NOT NULL CHECK (financial_year BETWEEN 2021 AND 2025),
    period report_period NOT NULL,
    source_url TEXT NOT NULL,
    retrieved_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ocr_status ocr_status NOT NULL DEFAULT 'pending',
    page_count INTEGER
);

CREATE TABLE findings (
    id SERIAL PRIMARY KEY,
    school_id INTEGER NOT NULL REFERENCES schools(id),
    report_id INTEGER NOT NULL REFERENCES reports(id),
    type finding_type NOT NULL,
    -- Ordered raw digit-strings as read off the page (not parsed to numeric, to
    -- preserve exactly what the extractor saw). For moe_vs_school_variance the
    -- fixed convention is [school_recorded, ministry_recorded, variance] --
    -- enforced by the pipeline/loader, consumed positionally by the frontend's
    -- ReconciliationCard.
    amounts_kes TEXT[] NOT NULL DEFAULT '{}',
    source_page INTEGER NOT NULL,
    source_snippet TEXT NOT NULL, -- served as "quote" -- the verbatim provenance text
    verified BOOLEAN NOT NULL DEFAULT false,
    extraction_confidence REAL, -- internal only; never appears in an API response
    -- true if shared/citation.py's coverage check only passed after OCR-
    -- confusion normalization (not a raw literal match) -- a per-figure
    -- confidence signal, internal only, never appears in an API response.
    amounts_ocr_normalized BOOLEAN NOT NULL DEFAULT false,
    CONSTRAINT findings_provenance_gate
        CHECK (source_page IS NOT NULL AND length(trim(source_snippet)) > 0)
);

-- The deterministic "Ministry figure vs school figure" match (PLAN.md §5: this
-- math is business logic, not AI). Rare by construction -- across the corpus it
-- fires once, because a Ministry disbursement figure only appears where an
-- auditor happened to record it. The loader also writes a companion `findings`
-- row (type = moe_vs_school_variance) for each row here, so the read API only
-- ever has to query `findings`.
CREATE TABLE reconciliations (
    id SERIAL PRIMARY KEY,
    school_id INTEGER NOT NULL REFERENCES schools(id),
    report_id INTEGER NOT NULL REFERENCES reports(id),
    period TEXT NOT NULL, -- term/FY label as stated in the source, not the report_period enum
    ministry_figure NUMERIC(14, 2) NOT NULL,
    school_figure NUMERIC(14, 2) NOT NULL,
    variance NUMERIC(14, 2) GENERATED ALWAYS AS (ministry_figure - school_figure) STORED,
    source_page INTEGER NOT NULL,
    source_snippet TEXT NOT NULL,
    verified BOOLEAN NOT NULL DEFAULT false,
    CONSTRAINT reconciliations_provenance_gate
        CHECK (source_page IS NOT NULL AND length(trim(source_snippet)) > 0)
);

CREATE TABLE bank_accounts (
    id SERIAL PRIMARY KEY,
    school_id INTEGER NOT NULL REFERENCES schools(id),
    report_id INTEGER NOT NULL REFERENCES reports(id),
    bank_name TEXT,          -- often blank in the source; never required
    account_raw TEXT NOT NULL,   -- exactly as OCR'd, at rest only
    account_clean TEXT NOT NULL, -- digits-only normalization, at rest only
    source_page INTEGER NOT NULL,
    source_snippet TEXT NOT NULL,
    verified BOOLEAN NOT NULL DEFAULT false,
    CONSTRAINT bank_accounts_provenance_gate
        CHECK (source_page IS NOT NULL AND length(trim(source_snippet)) > 0)
    -- account_raw/account_clean are stored in full but the API layer masks
    -- account_clean to its last 3 digits before it is ever serialized --
    -- see PLAN.md §6 "Bank-account privacy". Full values never leave the DB.
);

-- Stage 7 QA: a hand-checked sample of findings against their source page.
-- extraction_accuracy in /api/stats stays NULL until this table has rows --
-- PLAN.md §6 "Accuracy stays blank until measured", enforced by data, not by
-- convention.
CREATE TABLE qa_samples (
    id SERIAL PRIMARY KEY,
    finding_id INTEGER NOT NULL REFERENCES findings(id),
    is_correct BOOLEAN NOT NULL,
    checked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    notes TEXT
);

-- Standing gate (pipeline/stages/load.py, shared/citation.py): any finding
-- or reconciliation whose amounts_kes isn't fully covered by its own
-- source_snippet (accounting for known OCR digit-confusions) is quarantined
-- here instead of being loaded into the live findings/reconciliations
-- tables. This is a permanent control, not a one-time cleanup log -- expect
-- it to gain rows on future pipeline runs.
CREATE TABLE quarantine (
    id SERIAL PRIMARY KEY,
    entity_type TEXT NOT NULL, -- 'finding' | 'reconciliation'
    school_id INTEGER REFERENCES schools(id),
    report_id INTEGER REFERENCES reports(id),
    payload JSONB NOT NULL, -- the would-be record: type, amounts_kes, source_page, source_snippet, etc.
    reason TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_reports_school ON reports(school_id);
CREATE INDEX idx_findings_school ON findings(school_id);
CREATE INDEX idx_findings_report ON findings(report_id);
CREATE INDEX idx_findings_type ON findings(type);
CREATE INDEX idx_reconciliations_school ON reconciliations(school_id);
CREATE INDEX idx_bank_accounts_school ON bank_accounts(school_id);
CREATE INDEX idx_qa_samples_finding ON qa_samples(finding_id);
CREATE INDEX idx_quarantine_report ON quarantine(report_id);
