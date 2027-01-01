from __future__ import annotations

import re

import httpx

from src.collectors import html_to_text
from src.models import Job

API_URL = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs"
HEADERS = {"User-Agent": "job-applier/0.1 (personal job search)"}


class CollectorError(RuntimeError):
    pass


def fetch_jobs(
    token: str,
    company_name: str | None = None,
    *,
    tier: str = "other",
    limit: int = 50,
    timeout: float = 20.0,
) -> list[Job]:
    token = (token or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        raise CollectorError(f"invalid greenhouse board token: {token!r}")
    try:
        response = httpx.get(
            API_URL.format(token=token),
            params={"content": "true"},
            headers=HEADERS,
            timeout=timeout,
            follow_redirects=True,
        )
    except httpx.HTTPError as exc:
        raise CollectorError(f"gh/{token}: request failed: {exc}") from exc
    if response.status_code != 200:
        raise CollectorError(f"gh/{token}: HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise CollectorError(f"gh/{token}: invalid JSON response") from exc
    raw_jobs = payload.get("jobs") or []
    if not isinstance(raw_jobs, list):
        raise CollectorError(f"gh/{token}: unexpected response shape")

    board_url = f"https://boards.greenhouse.io/{token}"
    jobs: list[Job] = []
    for item in raw_jobs[:limit]:
        job_id = item.get("id")
        url = item.get("absolute_url") or item.get("url")
        title = (item.get("title") or "").strip()
        if job_id is None or not url or not title:
            continue
        location = ((item.get("location") or {}).get("name") or "").strip()
        description = html_to_text(item.get("content") or "")
        remote = "remote" in location.lower() or "remote" in title.lower()
        posted_at = item.get("updated_at") or item.get("first_published")
        jobs.append(
            Job(
                source="greenhouse",
                source_id=str(job_id),
                url=str(url),
                apply_url=str(url),
                company_url=board_url,
                company=company_name or token,
                company_tier=tier if tier in {"mnc", "startup", "other"} else "other",
                title=title,
                location=location,
                remote=remote or None,
                posted_at=str(posted_at) if posted_at else None,
                description=description,
            )
        )
    return jobs
