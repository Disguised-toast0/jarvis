from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def fingerprint(company: str, title: str, location: str | None = None) -> str:
    raw = "|".join(_norm(part) for part in (company, title, location))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class Status(str, Enum):
    NEW = "new"
    FILTERED = "filtered"
    SCORED = "scored"
    DRAFTED = "drafted"
    APPROVED = "approved"
    APPLIED = "applied"
    INTERVIEW = "interview"
    REJECTED = "rejected"
    SKIPPED = "skipped"
    FAILED = "failed"


ALLOWED_TRANSITIONS: dict[Status, set[Status]] = {
    Status.NEW: {Status.FILTERED, Status.SCORED, Status.SKIPPED, Status.FAILED},
    Status.FILTERED: {Status.NEW, Status.SKIPPED, Status.REJECTED},
    Status.SCORED: {
        Status.DRAFTED,
        Status.APPROVED,
        Status.APPLIED,
        Status.SKIPPED,
        Status.REJECTED,
    },
    Status.DRAFTED: {Status.APPROVED, Status.APPLIED, Status.SKIPPED, Status.REJECTED},
    Status.APPROVED: {Status.APPLIED, Status.SKIPPED, Status.FAILED},
    Status.APPLIED: {Status.INTERVIEW, Status.REJECTED},
    Status.INTERVIEW: {Status.REJECTED},
    Status.REJECTED: set(),
    Status.SKIPPED: set(),
    Status.FAILED: {Status.NEW},
}


class Job(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int | None = None
    source: str
    source_id: str
    url: str
    apply_url: str | None = None
    company_url: str | None = None
    company: str
    company_tier: str = "other"
    company_rating: float | None = None
    title: str
    location: str = ""
    remote: bool | None = None
    salary: str | None = None
    posted_at: str | None = None
    applied_at: str | None = None
    description: str = ""
    content_hash: str = ""
    fetched_at: str = Field(default_factory=utc_now_iso)
    status: Status = Status.NEW
    reject_reason: str | None = None
    score: int | None = None
    priority_score: int = 0
    score_json: str | None = None

    @model_validator(mode="after")
    def _fill_content_hash(self) -> "Job":
        if not self.content_hash:
            self.content_hash = fingerprint(self.company, self.title, self.location)
        return self


class ScoreResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    score: int = Field(ge=0, le=100)
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    reason: str = ""
    scorer: str = "nvidia"


class Draft(BaseModel):
    id: int | None = None
    job_id: int
    cover_note: str = ""
    answers_json: str = "{}"
    needs_user_json: str = "[]"
    prompt_version: str = ""
    model: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
