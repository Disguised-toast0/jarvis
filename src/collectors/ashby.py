from __future__ import annotations

import re

import httpx

from src.collectors import html_to_text
from src.collectors.greenhouse import CollectorError
from src.models import Job

API_URL = "https://api.ashbyhq.com/posting-api/job-board/{token}"
HEADERS = {"User-Agent": "job-applier/0.2 (personal job search)"}


def _format_compensation(item: dict) -> str | None:
    comp = item.get("compensation")
    if isinstance(comp, dict):
        summary = str(comp.get("compensationTierSummary") or "").strip()
        if summary:
            return summary
    return None


def fetch_jobs(
    token: str,
    company_name: str | None = None,
    *,
    tier: str = "other",
    limit: int = 50,
    timeout: float = 20.0,
) -> list[Job]:
    token = (token or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", token):
        raise CollectorError(f"invalid ashby board token: {token!r}")
    try:
        response = httpx.get(
            API_URL.format(token=token),
            params={"includeCompensation": "true"},
            headers=HEADERS,
            timeout=timeout,
            follow_redirects=True,
        )
    except httpx.HTTPError as exc:
        raise CollectorError(f"ashby/{token}: request failed: {exc}") from exc
    if response.status_code != 200:
        raise CollectorError(f"ashby/{token}: HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise CollectorError(f"ashby/{token}: invalid JSON response") from exc
    raw_jobs = payload.get("jobs") or []
    if not isinstance(raw_jobs, list):
        raise CollectorError(f"ashby/{token}: unexpected response shape")

    board_url = f"https://jobs.ashbyhq.com/{token}"
    jobs: list[Job] = []
    for item in raw_jobs[:limit]:
        if not isinstance(item, dict):
            continue
        job_id = item.get("id")
        job_url = str(item.get("jobUrl") or "").strip()
        apply_url = str(item.get("applyUrl") or job_url).strip()
        title = str(item.get("title") or "").strip()
        if not job_id or not job_url or not title:
            continue
        location = str(item.get("location") or "").strip()
        if not location:
            secondary = item.get("secondaryLocations") or []
            if isinstance(secondary, list) and secondary:
                first = secondary[0]
                if isinstance(first, dict):
                    location = str(first.get("location") or "").strip()
        remote = bool(item.get("isRemote")) or "remote" in location.lower() or "remote" in title.lower()
        description = str(
            item.get("descriptionPlain") or html_to_text(item.get("descriptionHtml") or "")
        ).strip()
        posted_at = item.get("publishedAt") or item.get("updatedAt")
        jobs.append(
            Job(
                source="ashby",
                source_id=str(job_id),
                url=job_url,
                apply_url=apply_url or job_url,
                company_url=board_url,
                company=company_name or token,
                company_tier=tier if tier in {"mnc", "startup", "other"} else "other",
                title=title,
                location=location,
                remote=remote or None,
                salary=_format_compensation(item),
                posted_at=str(posted_at) if posted_at else None,
                description=description,
            )
        )
    return jobs
