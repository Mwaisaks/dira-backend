"""DIRA read API. Endpoints match dira-frontend's existing Next.js API
routes (src/app/api/**) field-for-field -- see PLAN.md §3. Run from
dira-backend/:

    .venv/bin/uvicorn api.main:app --reload --port 8000
"""
from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from api import queries
from api.schemas import FindingRecord, FindingType, SchoolDetail, SchoolSummary, Stats

app = FastAPI(title="DIRA API")

# Dev-permissive; tighten to the deployed frontend origin before shipping.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)


@app.get("/api/stats", response_model=Stats)
def stats() -> dict:
    return queries.get_stats()


@app.get("/api/schools", response_model=list[SchoolSummary])
def schools(sub_county: str | None = Query(default=None)) -> list[dict]:
    return queries.get_schools(sub_county)


@app.get("/api/schools/{school_id}", response_model=SchoolDetail)
def school(school_id: str) -> dict:
    result = queries.get_school(school_id)
    if result is None:
        raise HTTPException(status_code=404, detail="not found")
    return result


@app.get("/api/findings", response_model=list[FindingRecord])
def findings(
    type: FindingType | None = Query(default=None),
    sub_county: str | None = Query(default=None),
) -> list[dict]:
    return queries.get_findings(type=type, sub_county=sub_county)
