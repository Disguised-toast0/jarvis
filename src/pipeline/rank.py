from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable

from src import db
from src.pipeline.filter import parse_datetime

# Baseline list of well-known MNCs and large established product companies.
# Users can extend or override this via config/companies.yaml (tier: mnc)
# or config/search.yaml (mnc_companies / startup_companies).
DEFAULT_MNC_COMPANIES: frozenset[str] = frozenset(
    {
        "google",
        "microsoft",
        "amazon",
        "apple",
        "meta",
        "netflix",
        "nvidia",
        "adobe",
        "salesforce",
        "oracle",
        "ibm",
        "intel",
        "qualcomm",
        "cisco",
        "uber",
        "linkedin",
        "paypal",
        "stripe",
        "mongodb",
        "datadog",
        "databricks",
        "cloudflare",
        "twilio",
        "airbnb",
        "pinterest",
        "dropbox",
        "robinhood",
        "coinbase",
        "instacart",
        "lyft",
        "gitlab",
        "figma",
        "reddit",
        "discord",
        "anthropic",
        "vercel",
        "scale ai",
        "airtable",
        "atlassian",
        "snowflake",
        "palantir",
        "siemens",
        "sap",
        "intuit",
        "servicenow",
        "workday",
        "vmware",
        "goldman sachs",
        "jpmorgan",
        "morgan stanley",
        "american express",
        "visa",
        "mastercard",
        "walmart",
        "target",
        "accenture",
        "deloitte",
        "samsung",
        "sony",
        "flipkart",
        "swiggy",
        "zomato",
        "phonepe",
    }
)

VALID_TIERS = {"mnc", "startup", "other"}


def _norm_company(name: str | None) -> str:
    return " ".join((name or "").strip().lower().split())


def build_tier_lookup(
    companies_config: dict | None = None,
    search_config: dict | None = None,
) -> dict[str, str]:
    lookup: dict[str, str] = {name: "mnc" for name in DEFAULT_MNC_COMPANIES}

    if isinstance(search_config, dict):
        for name in search_config.get("startup_companies") or []:
            key = _norm_company(str(name))
            if key:
                lookup[key] = "startup"
        for name in search_config.get("mnc_companies") or []:
            key = _norm_company(str(name))
            if key:
                lookup[key] = "mnc"

    if isinstance(companies_config, dict):
        for entry in companies_config.get("companies") or []:
            if not isinstance(entry, dict):
                continue
            tier = str(entry.get("tier") or "").strip().lower()
            name = _norm_company(str(entry.get("name") or ""))
            if name and tier in VALID_TIERS:
                lookup[name] = tier

    return lookup


def classify_company_tier(
    company: str | None,
    *,
    tier_lookup: dict[str, str] | None = None,
    existing_tier: str | None = None,
) -> str:
    existing = str(existing_tier or "").strip().lower()
    if existing in {"mnc", "startup"}:
        return existing

    name = _norm_company(company)
    if not name:
        return "other"

    lookup = tier_lookup if tier_lookup is not None else build_tier_lookup()
    if name in lookup:
        return lookup[name]

    for known, tier in lookup.items():
        if len(known) >= 4 and known in name:
            return tier

    return "other"


def compute_priority_score(
    job: dict,
    *,
    company_tier: str | None = None,
    now: datetime | None = None,
) -> int:
    tier = (company_tier or str(job.get("company_tier") or "other")).strip().lower()
    tier_bonus = 30 if tier == "mnc" else (15 if tier == "startup" else 0)

    raw_score = job.get("score")
    try:
        role_score = max(0.0, min(100.0, float(raw_score))) if raw_score is not None else 0.0
    except (TypeError, ValueError):
        role_score = 0.0
    role_points = round(role_score * 0.6)

    raw_rating = job.get("company_rating")
    rating_bonus = 0
    if raw_rating is not None:
        try:
            rating_val = max(0.0, min(5.0, float(raw_rating)))
            rating_bonus = round(rating_val * 1.6)  # max +8 for 5.0 stars
        except (TypeError, ValueError):
            rating_bonus = 0

    apply_bonus = 5 if str(job.get("apply_url") or "").strip() else 0
    salary_bonus = 4 if str(job.get("salary") or "").strip() else 0

    fresh_bonus = 0
    posted = parse_datetime(job.get("posted_at"))
    if posted is not None:
        ref = now or datetime.now(timezone.utc)
        age_days = (ref - posted).total_seconds() / 86400.0
        if age_days <= 3.0:
            fresh_bonus = 5

    return int(tier_bonus + role_points + rating_bonus + apply_bonus + salary_bonus + fresh_bonus)


def rank_jobs(
    conn,
    *,
    companies_config: dict | None = None,
    search_config: dict | None = None,
    statuses: Iterable[str] | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    lookup = build_tier_lookup(companies_config, search_config)
    target_statuses = list(statuses) if statuses is not None else ["scored", "approved", "applied"]
    rows = db.list_jobs(conn, statuses=target_statuses)
    counts = {"updated": 0, "mnc": 0, "startup": 0, "other": 0}
    updates: list[tuple[int, str, int]] = []
    for row in rows:
        item = dict(row)
        tier = classify_company_tier(
            item.get("company"),
            tier_lookup=lookup,
            existing_tier=item.get("company_tier"),
        )
        priority = compute_priority_score(item, company_tier=tier, now=now)
        updates.append((int(item["id"]), tier, priority))
        counts["updated"] += 1
        counts[tier] = counts.get(tier, 0) + 1
    if updates:
        db.bulk_update_rankings(conn, updates)
    return counts
