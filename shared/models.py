"""SQLAlchemy ORM models mirroring db/schema.sql (v2). See PLAN.md §2.

v2 aligns these models to the frontend's real, already-shipped contract
(dira-frontend/src/lib/types.ts) -- see db/schema.sql's header comment for the
full rationale.
"""
import enum

from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    Column,
    Computed,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, relationship


class Base(DeclarativeBase):
    pass


class OcrStatus(str, enum.Enum):
    pending = "pending"
    done = "done"
    failed = "failed"


class ReportPeriod(str, enum.Enum):
    six_month = "6-month"
    full_year = "full-year"


class FindingType(str, enum.Enum):
    moe_vs_school_variance = "moe_vs_school_variance"
    nemis_enrolment_mismatch = "nemis_enrolment_mismatch"
    unexplained_variance = "unexplained_variance"
    unconfirmed_balance = "unconfirmed_balance"


class School(Base):
    __tablename__ = "schools"

    id = Column(Integer, primary_key=True)
    name = Column(Text, nullable=False, unique=True)
    slug = Column(Text, nullable=False, unique=True)
    sub_county = Column(Text, nullable=True)
    sub_county_inferred = Column(Boolean, nullable=False, default=False)

    reports = relationship("Report", back_populates="school")
    findings = relationship("Finding", back_populates="school")
    reconciliations = relationship("Reconciliation", back_populates="school")
    bank_accounts = relationship("BankAccount", back_populates="school")


class Report(Base):
    __tablename__ = "reports"

    id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("schools.id"), nullable=False)
    title = Column(Text, nullable=False)  # served as source_title
    financial_year = Column(Integer, nullable=False)
    # values_callable: store enum *values* ("full-year") not member names
    # ("full_year") -- required since this enum's names and values differ.
    period = Column(
        Enum(ReportPeriod, name="report_period", values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    source_url = Column(Text, nullable=False)
    retrieved_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    ocr_status = Column(Enum(OcrStatus, name="ocr_status"), nullable=False, default=OcrStatus.pending)
    page_count = Column(Integer)

    school = relationship("School", back_populates="reports")
    findings = relationship("Finding", back_populates="report")
    bank_accounts = relationship("BankAccount", back_populates="report")


class Finding(Base):
    __tablename__ = "findings"
    __table_args__ = (
        CheckConstraint(
            "source_page IS NOT NULL AND length(trim(source_snippet)) > 0",
            name="findings_provenance_gate",
        ),
    )

    id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("schools.id"), nullable=False)
    report_id = Column(Integer, ForeignKey("reports.id"), nullable=False)
    type = Column(Enum(FindingType, name="finding_type"), nullable=False)
    # Ordered raw digit-strings; for moe_vs_school_variance the fixed convention
    # is [school_recorded, ministry_recorded, variance] (see schema.sql).
    amounts_kes = Column(ARRAY(Text), nullable=False, default=list)
    source_page = Column(Integer, nullable=False)
    source_snippet = Column(Text, nullable=False)  # served as "quote"
    verified = Column(Boolean, nullable=False, default=False)
    extraction_confidence = Column(Float, nullable=True)  # internal only, never serialized
    # True if shared/citation.py's coverage check only passed after OCR-
    # confusion normalization, not a raw literal match. Internal only.
    amounts_ocr_normalized = Column(Boolean, nullable=False, default=False)

    school = relationship("School", back_populates="findings")
    report = relationship("Report", back_populates="findings")
    qa_samples = relationship("QaSample", back_populates="finding")


class Reconciliation(Base):
    __tablename__ = "reconciliations"
    __table_args__ = (
        CheckConstraint(
            "source_page IS NOT NULL AND length(trim(source_snippet)) > 0",
            name="reconciliations_provenance_gate",
        ),
    )

    id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("schools.id"), nullable=False)
    report_id = Column(Integer, ForeignKey("reports.id"), nullable=False)
    period = Column(Text, nullable=False)
    ministry_figure = Column(Numeric(14, 2), nullable=False)
    school_figure = Column(Numeric(14, 2), nullable=False)
    # DB-generated (STORED) column -- Computed() tells SQLAlchemy to omit it
    # from INSERT/UPDATE and just read back what Postgres computes.
    variance = Column(Numeric(14, 2), Computed("ministry_figure - school_figure"))
    source_page = Column(Integer, nullable=False)
    source_snippet = Column(Text, nullable=False)
    verified = Column(Boolean, nullable=False, default=False)

    school = relationship("School", back_populates="reconciliations")


class BankAccount(Base):
    __tablename__ = "bank_accounts"
    __table_args__ = (
        CheckConstraint(
            "source_page IS NOT NULL AND length(trim(source_snippet)) > 0",
            name="bank_accounts_provenance_gate",
        ),
    )

    id = Column(Integer, primary_key=True)
    school_id = Column(Integer, ForeignKey("schools.id"), nullable=False)
    report_id = Column(Integer, ForeignKey("reports.id"), nullable=False)
    bank_name = Column(Text, nullable=True)
    account_raw = Column(Text, nullable=False)    # full value at rest; never serialized
    account_clean = Column(Text, nullable=False)  # full value at rest; API masks to last 3 digits
    source_page = Column(Integer, nullable=False)
    source_snippet = Column(Text, nullable=False)
    verified = Column(Boolean, nullable=False, default=False)

    school = relationship("School", back_populates="bank_accounts")
    report = relationship("Report", back_populates="bank_accounts")


class QaSample(Base):
    """Stage 7 hand-check record. extraction_accuracy stays unpublished until
    this table has rows -- see db/schema.sql's header comment."""

    __tablename__ = "qa_samples"

    id = Column(Integer, primary_key=True)
    finding_id = Column(Integer, ForeignKey("findings.id"), nullable=False)
    is_correct = Column(Boolean, nullable=False)
    checked_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    notes = Column(Text, nullable=True)

    finding = relationship("Finding", back_populates="qa_samples")


class Quarantine(Base):
    """Standing gate output (pipeline/stages/load.py + shared/citation.py):
    any finding/reconciliation whose amounts_kes isn't fully covered by its
    own source_snippet lands here instead of the live tables. A permanent
    control, not a one-time cleanup log -- see db/schema.sql's header
    comment on this table."""

    __tablename__ = "quarantine"

    id = Column(Integer, primary_key=True)
    entity_type = Column(Text, nullable=False)  # 'finding' | 'reconciliation'
    school_id = Column(Integer, ForeignKey("schools.id"), nullable=True)
    report_id = Column(Integer, ForeignKey("reports.id"), nullable=True)
    payload = Column(JSONB, nullable=False)
    reason = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
