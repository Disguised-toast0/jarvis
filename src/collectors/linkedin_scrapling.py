from __future__ import annotations

import random
import re
import time
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

from src.collectors import html_to_text
from src.collectors.greenhouse import CollectorError
from src.models import Job
from src.pipeline import filter as filter_pipeline

SEARCH_URL = (
    "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
    "?keywords={keywords}&location={location}&start={start}"
)


def _extract_job_id(url: str) -> str:
    match = re.search(r"-(\d{6,})(?:[/?]|$)", url)
    if match:
        return match.group(1)
    match = re.search(r"/jobs/view/(\d+)", url)
    if match:
        return match.group(1)
    return re.sub(r"[^a-zA-Z0-9]+", "-", url).strip("-")[-48:]


def _clean_linkedin_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme in {"http", "https"}:
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    return raw


def _unwrap_external_apply(href: str) -> str | None:
    raw = (href or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    if "linkedin.com" in parsed.netloc and parsed.path.startswith("/redir/"):
        qs = parse_qs(parsed.query)
        target = (qs.get("url") or [""])[0]
        return unquote(target) if target.startswith("http") else None
    if parsed.scheme in {"http", "https"} and "linkedin.com" not in parsed.netloc:
        return raw
    return None


class _LinkedInCardsParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[dict] = []
        self._card: dict | None = None
        self._card_depth = 0
        self._field: str | None = None
        self._buf: list[str] = []

    def _flush_field(self) -> None:
        if self._card is not None and self._field:
            text = " ".join("".join(self._buf).split())
            if text:
                self._card[self._field] = text
        self._field = None
        self._buf = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        cls = attr_map.get("class", "")

        if tag in {"div", "li"} and (
            "base-search-card" in cls or "job-search-card" in cls
        ) and self._card is None:
            self._card = {"source_id": attr_map.get("data-entity-urn", "")}
            self._card_depth = 1
            return

        if self._card is None:
            return

        if tag in {"div", "li"}:
            self._card_depth += 1

        if tag == "a" and "base-card__full-link" in cls and not self._card.get("url"):
            self._card["url"] = _clean_linkedin_url(attr_map.get("href", ""))
        elif tag == "a" and "hidden-nested-link" in cls:
            href = _clean_linkedin_url(attr_map.get("href", ""))
            if href:
                self._card["company_url"] = href
            self._field = "company"
            self._buf = []
        elif tag in {"h3", "span"} and "base-search-card__title" in cls:
            self._field = "title"
            self._buf = []
        elif tag in {"h4", "span"} and "base-search-card__subtitle" in cls and not self._card.get("company"):
            self._field = "company"
            self._buf = []
        elif tag == "span" and "job-search-card__location" in cls:
            self._field = "location"
            self._buf = []
        elif tag == "time" and not self._card.get("posted_at"):
            dt = attr_map.get("datetime", "").strip()
            if dt:
                self._card["posted_at"] = dt

    def handle_data(self, data: str) -> None:
        if self._field:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._card is None:
            return
        if self._field and tag in {"h3", "h4", "span", "a"}:
            self._flush_field()
        if tag in {"div", "li"}:
            self._card_depth -= 1
            if self._card_depth <= 0:
                self._flush_field()
                if self._card.get("url") and self._card.get("title"):
                    urn = self._card.get("source_id", "")
                    m = re.search(r"(\d{6,})", urn)
                    self._card["source_id"] = m.group(1) if m else _extract_job_id(self._card["url"])
                    self.cards.append(self._card)
                self._card = None
                self._card_depth = 0


def parse_search_cards(html: str) -> list[dict]:
    parser = _LinkedInCardsParser()
    parser.feed(html or "")
    return parser.cards


def parse_job_detail(html: str) -> dict[str, str | None]:
    raw = html or ""
    result: dict[str, str | None] = {
        "description": None,
        "apply_url": None,
        "company_url": None,
        "salary": None,
    }

    desc_match = re.search(
        r'class="[^"]*(?:show-more-less-html__markup|description__text)[^"]*"[^>]*>(.*?)</div>',
        raw,
        re.IGNORECASE | re.DOTALL,
    )
    if desc_match:
        result["description"] = html_to_text(desc_match.group(1))

    for href in re.findall(r'href="([^"]+)"', raw):
        if "linkedin.com/redir/" in href or "applyUrl" in href:
            unwrapped = _unwrap_external_apply(href.replace("&amp;", "&"))
            if unwrapped:
                result["apply_url"] = unwrapped
                break

    code_match = re.search(r'id="applyUrl"[^>]*><!--(.*?)-->', raw, re.DOTALL)
    if not result["apply_url"] and code_match:
        candidate = code_match.group(1).strip().strip('"')
        if candidate.startswith("http"):
            result["apply_url"] = candidate

    comp_match = re.search(
        r'class="[^"]*topcard__org-name-link[^"]*"[^>]*href="([^"]+)"',
        raw,
        re.IGNORECASE,
    )
    if comp_match:
        result["company_url"] = _clean_linkedin_url(comp_match.group(1).replace("&amp;", "&"))

    sal_match = re.search(
        r'class="[^"]*salary[^"]*"[^>]*>\s*([^<]{4,60}?)\s*<',
        raw,
        re.IGNORECASE,
    )
    if sal_match:
        result["salary"] = " ".join(sal_match.group(1).split())

    return result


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


def _fetch_html(url: str, *, use_stealth_fallback: bool = True) -> str:
    try:
        from scrapling.fetchers import Fetcher, StealthyFetcher  # type: ignore[import-not-found]
    except ImportError as exc:
        raise CollectorError(
            "scrapling is not installed. Run: pip install 'scrapling[fetchers]'"
        ) from exc

    page = None
    try:
        page = Fetcher.get(url, stealthy_headers=True, follow_redirects=True)
    except Exception:
        page = None

    status = getattr(page, "status", 0) if page is not None else 0
    if status == 200:
        html = _html_from_page(page)
        if "linkedin.com/authwall" in html[:2000]:
            raise CollectorError("linkedin: hit authwall (rate-limited)")
        return html
    if status == 429:
        raise CollectorError("linkedin: HTTP 429 rate-limited")

    if not use_stealth_fallback:
        raise CollectorError(f"linkedin: HTTP {status} for {url}")

    try:
        page = StealthyFetcher.fetch(url, headless=True, network_idle=False, timeout=12000)
    except Exception as exc:
        raise CollectorError(f"linkedin: stealth fetch failed for {url}: {exc}") from exc
    return _html_from_page(page)


def _polite_sleep(delay_range: tuple[float, float]) -> None:
    low, high = delay_range
    if high > 0:
        time.sleep(random.uniform(max(0.0, low), max(low, high)))


def fetch_jobs(
    keywords: str,
    location: str,
    *,
    max_pages: int = 2,
    delay_seconds: tuple[float, float] = (2.0, 4.5),
    fetch_details: bool = True,
    max_details: int = 25,
    filters: dict | None = None,
) -> list[Job]:
    seen_ids: set[str] = set()
    candidates: list[dict] = []

    for page_idx in range(max(1, int(max_pages))):
        start = page_idx * 25
        url = SEARCH_URL.format(
            keywords=quote_plus(keywords),
            location=quote_plus(location),
            start=start,
        )
        html = _fetch_html(url)
        cards = parse_search_cards(html)
        if not cards:
            break
        for card in cards:
            sid = str(card.get("source_id") or "")
            if not sid or sid in seen_ids:
                continue
            seen_ids.add(sid)
            candidates.append(card)
        if page_idx + 1 < max_pages:
            _polite_sleep(delay_seconds)

    jobs: list[Job] = []
    detail_count = 0
    for card in candidates:
        title = str(card.get("title") or "").strip()
        company = str(card.get("company") or "Unknown").strip()
        loc = str(card.get("location") or location).strip()
        job_url = str(card.get("url") or "").strip()
        remote = "remote" in loc.lower() or "remote" in title.lower()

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

        description = ""
        apply_url: str | None = None
        company_url: str | None = card.get("company_url") or None
        salary: str | None = None

        if fetch_details and detail_count < max_details and job_url:
            _polite_sleep(delay_seconds)
            try:
                detail_html = _fetch_html(job_url, use_stealth_fallback=False)
                detail = parse_job_detail(detail_html)
                description = detail.get("description") or ""
                apply_url = detail.get("apply_url")
                company_url = detail.get("company_url") or company_url
                salary = detail.get("salary")
                detail_count += 1
            except CollectorError:
                pass

        jobs.append(
            Job(
                source="linkedin",
                source_id=str(card["source_id"]),
                url=job_url,
                apply_url=apply_url,
                company_url=company_url,
                company=company,
                title=title,
                location=loc,
                remote=remote or None,
                salary=salary,
                posted_at=card.get("posted_at"),
                description=description,
            )
        )
    return jobs
