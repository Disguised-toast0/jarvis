from __future__ import annotations

import json
import random
import re
import time
from html.parser import HTMLParser
from urllib.parse import urlparse

from src.collectors.greenhouse import CollectorError
from src.models import Job
from src.pipeline import filter as filter_pipeline


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").strip().lower()).strip("-")


def build_search_url(keywords: str, location: str, page: int = 1) -> str:
    kw_slug = _slugify(keywords) or "software-engineer"
    loc_slug = _slugify(location)
    base = f"https://www.naukri.com/{kw_slug}-jobs"
    if loc_slug:
        base += f"-in-{loc_slug}"
    if page > 1:
        base += f"-{page}"
    return base


def _parse_rating(text: str) -> float | None:
    match = re.search(r"([0-5](?:\.\d+)?)", text or "")
    if not match:
        return None
    try:
        val = float(match.group(1))
    except ValueError:
        return None
    return val if 0.0 < val <= 5.0 else None


def _extract_job_id(url: str, fallback: str = "") -> str:
    match = re.search(r"(\d{8,})", url or "")
    if match:
        return match.group(1)
    if fallback:
        return re.sub(r"[^a-zA-Z0-9_-]+", "-", fallback).strip("-")
    return re.sub(r"[^a-zA-Z0-9]+", "-", url or "").strip("-")[-48:]


class _NaukriCardsParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[dict] = []
        self._card: dict | None = None
        self._depth = 0
        self._field: str | None = None
        self._buf: list[str] = []

    def _flush(self) -> None:
        if self._card is not None and self._field:
            text = " ".join("".join(self._buf).split())
            if text:
                if self._field == "rating":
                    rating = _parse_rating(text)
                    if rating is not None:
                        self._card["company_rating"] = rating
                else:
                    self._card[self._field] = text
        self._field = None
        self._buf = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        cls = attr_map.get("class", "")

        if tag in {"div", "article"} and (
            "srp-jobtuple-wrapper" in cls or "cust-job-tuple" in cls
        ) and self._card is None:
            self._card = {"source_id": attr_map.get("data-job-id", "")}
            self._depth = 1
            return

        if self._card is None:
            return
        if tag in {"div", "article"}:
            self._depth += 1

        if tag == "a" and "title" in cls.split() and not self._card.get("url"):
            href = attr_map.get("href", "").strip()
            if href:
                self._card["url"] = href
            self._field = "title"
            self._buf = []
        elif tag == "a" and "comp-name" in cls:
            href = attr_map.get("href", "").strip()
            if href:
                self._card["company_url"] = href
            self._field = "company"
            self._buf = []
        elif tag == "span" and "comp-name" in cls and not self._card.get("company"):
            self._field = "company"
            self._buf = []
        elif tag in {"span", "a"} and "rating" in cls and not self._card.get("company_rating"):
            self._field = "rating"
            self._buf = []
        elif tag == "span" and "locWdth" in cls:
            self._field = "location"
            self._buf = []
        elif tag == "span" and ("sal-wrap" in cls or "sal" in cls.split()):
            self._field = "salary"
            self._buf = []
        elif tag in {"span", "div"} and "job-desc" in cls:
            self._field = "description"
            self._buf = []
        elif tag == "span" and "job-post-day" in cls:
            self._field = "posted_at"
            self._buf = []

    def handle_data(self, data: str) -> None:
        if self._field:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._card is None:
            return
        if self._field and tag in {"a", "span", "div"}:
            self._flush()
        if tag in {"div", "article"}:
            self._depth -= 1
            if self._depth <= 0:
                self._flush()
                if self._card.get("url") and self._card.get("title"):
                    self._card["source_id"] = _extract_job_id(
                        self._card["url"], self._card.get("source_id", "")
                    )
                    self.cards.append(self._card)
                self._card = None
                self._depth = 0


def _parse_json_ld(html: str) -> list[dict]:
    items: list[dict] = []
    for match in re.finditer(
        r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
        html or "",
        re.IGNORECASE | re.DOTALL,
    ):
        try:
            payload = json.loads(match.group(1).strip())
        except ValueError:
            continue
        blocks = payload if isinstance(payload, list) else [payload]
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("@type") == "JobPosting":
                org = block.get("hiringOrganization") if isinstance(block.get("hiringOrganization"), dict) else {}
                loc_obj = block.get("jobLocation")
                loc_text = ""
                if isinstance(loc_obj, dict):
                    addr = loc_obj.get("address") or {}
                    if isinstance(addr, dict):
                        loc_text = str(addr.get("addressLocality") or "").strip()
                url = str(block.get("url") or "").strip()
                title = str(block.get("title") or "").strip()
                if not url or not title:
                    continue
                items.append(
                    {
                        "source_id": _extract_job_id(url),
                        "url": url,
                        "company_url": str(org.get("sameAs") or "").strip() or None,
                        "company": str(org.get("name") or "Unknown").strip(),
                        "title": title,
                        "location": loc_text,
                        "posted_at": str(block.get("datePosted") or "").strip() or None,
                        "description": str(block.get("description") or "").strip(),
                    }
                )
    return items


def parse_search_cards(html: str) -> list[dict]:
    parser = _NaukriCardsParser()
    parser.feed(html or "")
    if parser.cards:
        return parser.cards
    return _parse_json_ld(html)


def _html_from_page(page: object) -> str:
    body = getattr(page, "body", None)
    if isinstance(body, bytes):
        return body.decode("utf-8", errors="replace")
    if isinstance(body, str):
        return body
    html_content = getattr(page, "html_content", None)
    if isinstance(html_content, str):
        return html_content
    return str(page or "")


def _fetch_html(url: str) -> str:
    try:
        from scrapling.fetchers import Fetcher, StealthyFetcher  # type: ignore[import-not-found]
    except ImportError as exc:
        raise CollectorError(
            "scrapling is not installed. Run: pip install 'scrapling[fetchers]'"
        ) from exc

    last_err: Exception | None = None
    for fn in (
        lambda: StealthyFetcher.fetch(url, headless=True, network_idle=False, timeout=15000),
        lambda: Fetcher.get(url, stealthy_headers=True, follow_redirects=True),
    ):
        try:
            page = fn()
            html = _html_from_page(page)
            if html:
                return html
        except Exception as exc:
            last_err = exc
    raise CollectorError(f"naukri: failed to fetch {url}: {last_err}")


def _polite_sleep(delay_range: tuple[float, float]) -> None:
    low, high = delay_range
    if high > 0:
        time.sleep(random.uniform(max(0.0, low), max(low, high)))


def _is_external_url(url: str | None) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    return parsed.scheme in {"http", "https"} and "naukri.com" not in parsed.netloc


def fetch_jobs(
    keywords: str,
    location: str,
    *,
    max_pages: int = 2,
    delay_seconds: tuple[float, float] = (2.5, 5.0),
    filters: dict | None = None,
) -> list[Job]:
    seen_ids: set[str] = set()
    jobs: list[Job] = []

    for page_idx in range(1, max(1, int(max_pages)) + 1):
        url = build_search_url(keywords, location, page=page_idx)
        html = _fetch_html(url)
        cards = parse_search_cards(html)
        if not cards:
            break
        for card in cards:
            sid = str(card.get("source_id") or "")
            if not sid or sid in seen_ids:
                continue
            seen_ids.add(sid)

            title = str(card.get("title") or "").strip()
            company = str(card.get("company") or "Unknown").strip()
            loc = str(card.get("location") or location).strip()
            job_url = str(card.get("url") or "").strip()
            remote = "remote" in loc.lower() or "work from home" in loc.lower()

            if filters is not None:
                ok, _ = filter_pipeline.evaluate(
                    {
                        "title": title,
                        "company": company,
                        "location": loc,
                        "remote": remote,
                        "posted_at": card.get("posted_at"),
                    },
                    filters,
                )
                if not ok:
                    continue

            apply_url = card.get("apply_url")
            if not apply_url and _is_external_url(job_url):
                apply_url = job_url

            jobs.append(
                Job(
                    source="naukri",
                    source_id=sid,
                    url=job_url,
                    apply_url=apply_url,
                    company_url=card.get("company_url") or None,
                    company=company,
                    company_rating=card.get("company_rating"),
                    title=title,
                    location=loc,
                    remote=remote or None,
                    salary=card.get("salary") or None,
                    posted_at=card.get("posted_at") or None,
                    description=str(card.get("description") or "").strip(),
                )
            )
        if page_idx < max_pages:
            _polite_sleep(delay_seconds)
    return jobs
