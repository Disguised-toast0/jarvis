from __future__ import annotations

import re
from datetime import datetime, timezone

import httpx

from src.collectors import html_to_text
from src.collectors.greenhouse import CollectorError
from src.models import Job

API_URL = "https://api.lever.co/v0/postings/{token}"
HEADERS = {"User-Agent": "job-applier/0.2 (personal job search)"}


def _format_salary(item: dict) -> str | None:
    sal = item.get("salaryRange")
    if not isinstance(sal, dict):
        return None
    low = sal.get("min")
    high = sal.get("max")
    currency = str(sal.get("currency") or "").strip()
    interval = str(sal.get("interval") or "").strip()
    if low is None and high is None:
        return None
    parts = [str(p) for p in (low, high) if p is not None]
    text = " - ".join(parts)
    if currency:
        text = f"{currency} {text}"
    if interval:
        text = f"{text} ({interval})"
    return text


def _ms_to_iso(value: object) -> str | None:
    if value is None:
        return None
    try:
        ms = int(value)
    except (TypeError, ValueError):
        return str(value) or None
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat(timespec="seconds")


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
        raise CollectorError(f"invalid lever board token: {token!r}")
    try:
        response = httpx.get(
            API_URL.format(token=token),
            params={"mode": "json"},
            headers=HEADERS,
            timeout=timeout,
            follow_redirects=True,
        )
    except httpx.HTTPError as exc:
        raise CollectorError(f"lever/{token}: request failed: {exc}") from exc
    if response.status_code != 200:
        raise CollectorError(f"lever/{token}: HTTP {response.status_code}")
    try:
        raw_jobs = response.json()
    except ValueError as exc:
        raise CollectorError(f"lever/{token}: invalid JSON response") from exc
    if not isinstance(raw_jobs, list):
        raise CollectorError(f"lever/{token}: unexpected response shape")

    board_url = f"https://jobs.lever.co/{token}"
    jobs: list[Job] = []
    for item in raw_jobs[:limit]:
        if not isinstance(item, dict):
            continue
        job_id = item.get("id")
        hosted_url = str(item.get("hostedUrl") or "").strip()
        apply_url = str(item.get("applyUrl") or hosted_url).strip()
        title = str(item.get("text") or "").strip()
        if not job_id or not hosted_url or not title:
            continue
        categories = item.get("categories") if isinstance(item.get("categories"), dict) else {}
        location = str(categories.get("location") or "").strip()
        workplace = str(item.get("workplaceType") or "").strip().lower()
        remote = workplace == "remote" or "remote" in location.lower() or "remote" in title.lower()
        desc_parts = [str(item.get("descriptionPlain") or html_to_text(item.get("description") or ""))]
        for extra in item.get("lists") or []:
            if isinstance(extra, dict):
                heading = str(extra.get("text") or "").strip()
                content = html_to_text(str(extra.get("content") or ""))
                if heading or content:
                    desc_parts.append(f"{heading}\n{content}".strip())
        description = "\n\n".join(part for part in desc_parts if part).strip()
        jobs.append(
            Job(
                source="lever",
                source_id=str(job_id),
                url=hosted_url,
                apply_url=apply_url or hosted_url,
                company_url=board_url,
                company=company_name or token,
                company_tier=tier if tier in {"mnc", "startup", "other"} else "other",
                title=title,
                location=location,
                remote=remote or None,
                salary=_format_salary(item),
                posted_at=_ms_to_iso(item.get("createdAt")),
                description=description,
            )
        )
    return jobs
