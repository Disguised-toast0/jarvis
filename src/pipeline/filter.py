from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src import db


def parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d %b %Y", "%b %d, %Y"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def evaluate(job: dict, filters: dict) -> tuple[bool, str | None]:
    title = str(job.get("title") or "").lower()
    company = str(job.get("company") or "").lower()
    location = str(job.get("location") or "").lower()
    remote = bool(job.get("remote"))

    for blocked in filters.get("blocked_companies") or []:
        blocked_text = str(blocked or "").strip().lower()
        if blocked_text and blocked_text in company:
            return False, f"blocked company: {blocked}"

    for pattern in filters.get("exclude_title_patterns") or []:
        pattern_text = str(pattern or "").lower()
        if pattern_text and pattern_text in title:
            return False, f"excluded title pattern: {pattern}"

    includes = [str(p).lower() for p in (filters.get("include_title_patterns") or []) if str(p).strip()]
    if includes and not any(pattern in title for pattern in includes):
        return False, "title does not match target roles"

    max_age_days = filters.get("max_age_days")
    if max_age_days is not None:
        posted = parse_datetime(job.get("posted_at"))
        if posted is not None:
            cutoff = datetime.now(timezone.utc) - timedelta(days=int(max_age_days))
            if posted < cutoff:
                return False, f"older than {max_age_days} days"

    allowed_locations = [
        str(item).strip().lower()
        for item in (filters.get("allowed_locations") or [])
        if str(item).strip()
    ]
    allow_remote = bool(filters.get("allow_remote", True))
    if location:
        is_remote = remote or "remote" in location
        if allow_remote and is_remote:
            pass
        elif any(allowed in location for allowed in allowed_locations):
            pass
        else:
            return False, f"location mismatch: {job.get('location') or 'unknown'}"

    return True, None


def run_filter(conn, filters: dict) -> dict[str, int]:
    rows = db.list_jobs(conn, status="new")
    passed = 0
    rejected = 0
    reasons: dict[str, int] = {}
    updates: list[tuple[int, str]] = []
    for row in rows:
        ok, reason = evaluate(dict(row), filters)
        if ok:
            passed += 1
            continue
        reason_text = reason or "filtered"
        updates.append((int(row["id"]), reason_text))
        rejected += 1
        key = reason_text.split(":")[0]
        reasons[key] = reasons.get(key, 0) + 1
    if updates:
        db.bulk_set_filtered(conn, updates)
    return {"passed": passed, "rejected": rejected, "reasons": reasons}
