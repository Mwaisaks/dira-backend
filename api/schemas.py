"""Pydantic response models. Field-for-field mirror of
dira-frontend/src/lib/types.ts -- this is the frozen public contract; do not
rename fields here without updating the frontend too.
"""
from typing import Literal, Optional

from pydantic import BaseModel

FindingType = Literal[
    "moe_vs_school_variance",
    "nemis_enrolment_mismatch",
    "unexplained_variance",
    "unconfirmed_balance",
]

Period = Literal["6-month", "full-year"]


class Account(BaseModel):
    bank: str
    account_raw: str
    account_clean: str
    line: int
    verified: bool


class Finding(BaseModel):
    type: FindingType
    line: int
    amounts_kes: list[str]
    quote: str
    verified: bool


class Report(BaseModel):
    school: str
    sub_county: str
    report_year: str
    period: Period
    source_title: str
    source_url: str
    accounts: list[Account]
    findings: list[Finding]


class FindingTypeCount(BaseModel):
    type: FindingType
    count: int


class YearCount(BaseModel):
    year: str
    count: int


class SubCountyCount(BaseModel):
    sub_county: str
    count: int


class Stats(BaseModel):
    schools_covered: int
    reports_ingested: int
    findings_total: int
    accounts_total: int
    # distinct (school, account_number) pairs -- accounts_total counts every
    # disclosure, including the same account re-listed across years' reports.
    accounts_distinct: int
    sub_counties: list[str]
    year_min: str
    year_max: str
    findings_by_type: list[FindingTypeCount]
    reports_by_year: list[YearCount]
    schools_by_sub_county: list[SubCountyCount]
    # count of distinct REPORTS with >=1 moe_vs_school_variance finding --
    # not the finding/reconciliation-row count, which can be >1 per report.
    reports_with_both_sides: int
    # stays null until Stage 7 QA sampling has rows -- see PLAN.md §6.
    extraction_accuracy: Optional[float]


class SchoolSummary(BaseModel):
    id: str
    name: str
    sub_county: str
    report_count: int
    finding_count: int
    account_count: int
    years: list[str]
    finding_type_counts: dict[str, int]


class SchoolDetail(SchoolSummary):
    reports: list[Report]


class FindingRecord(BaseModel):
    id: str
    school: str
    school_id: str
    sub_county: str
    report_year: str
    period: Period
    type: FindingType
    amounts_kes: list[str]
    quote: str
    source_line: int
    source_url: str
    source_title: str
    verified: bool
