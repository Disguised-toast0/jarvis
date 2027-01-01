from __future__ import annotations

import email
import hashlib
import html as html_lib
import imaplib
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import Message
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlencode, urlparse, urlunparse

from src import db
from src.models import Job, utc_now_iso

DEFAULT_IMAP_HOST = "imap.gmail.com"
DEFAULT_IMAP_PORT = 993

_LINK_PARAM_KEYS = (
    "url",
    "u",
    "target",
    "dest",
    "destination",
    "redirect",
    "redirect_url",
    "redirect_uri",
    "redir",
    "link",
    "joburl",
    "job_url",
    "to",
)

_GENERIC_ANCHOR_TEXTS = {
    "",
    "view",
    "view job",
    "view jobs",
    "view details",
    "view all jobs",
    "see job",
    "see jobs",
    "see details",
    "see more",
    "see all jobs",
    "apply",
    "apply now",
    "details",
    "click here",
    "learn more",
    "read more",
    "job details",
    "unsubscribe",
    "manage alerts",
}

_TRACKING_PARAMS = {
    "src",
    "sid",
    "xp",
    "px",
    "nignbe",
    "gclid",
    "fbclid",
    "ref",
    "refid",
    "trackingid",
    "trk",
    "origin",
}

_URL_RE = re.compile(r"https?://[^\s\"'<>()]+", re.IGNORECASE)


class EmailCollectorError(RuntimeError):
    pass


@dataclass(frozen=True)
class ImapConfig:
    host: str = DEFAULT_IMAP_HOST
    port: int = DEFAULT_IMAP_PORT
    user: str = ""
    password: str = ""
    mailbox: str = "INBOX"
    since_days: int = 7
    max_emails: int = 100
    timeout: float = 30.0
    senders: tuple[str, ...] = ()

    @classmethod
    def from_env(cls) -> "ImapConfig":
        def _int(name: str, default: int) -> int:
            try:
                return int(os.getenv(name, str(default)))
            except (TypeError, ValueError):
                return default

        def _float(name: str, default: float) -> float:
            try:
                return float(os.getenv(name, str(default)))
            except (TypeError, ValueError):
                return default

        return cls(
            host=(os.getenv("ALERT_IMAP_HOST") or DEFAULT_IMAP_HOST).strip(),
            port=_int("ALERT_IMAP_PORT", DEFAULT_IMAP_PORT),
            user=(os.getenv("ALERT_IMAP_USER") or "").strip(),
            password=(os.getenv("ALERT_IMAP_PASSWORD") or "").strip(),
            mailbox=(os.getenv("ALERT_MAILBOX") or "INBOX").strip(),
            since_days=max(1, _int("ALERT_SINCE_DAYS", 7)),
            max_emails=max(1, _int("ALERT_MAX_EMAILS", 100)),
            timeout=max(1.0, _float("ALERT_IMAP_TIMEOUT", 30.0)),
            senders=tuple(
                sender.strip().lower()
                for sender in (os.getenv("ALERT_IMAP_SENDERS") or "").split(",")
                if sender.strip()
            ),
        )


def is_configured(config: ImapConfig | None = None) -> bool:
    config = config or ImapConfig.from_env()
    return bool(config.user and config.password)


# ---------------------------------------------------------------------------
# HTML / link parsing
# ---------------------------------------------------------------------------


_BLOCK_TAGS = {
    "address",
    "article",
    "aside",
    "blockquote",
    "br",
    "dd",
    "div",
    "dl",
    "dt",
    "fieldset",
    "figcaption",
    "figure",
    "footer",
    "form",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "hr",
    "li",
    "main",
    "nav",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "tbody",
    "td",
    "tfoot",
    "th",
    "thead",
    "tr",
    "ul",
}

_SKIP_TAGS = {"head", "script", "style", "title"}

_NOISE_SUBSTRINGS = (
    "actively recruiting",
    "easy apply",
    "view all jobs",
    "view more jobs",
    "see all jobs",
    "view jobs",
    "are these jobs relevant",
    "are you still looking",
    "not looking for a job change",
    "new jobs from your other alerts",
    "edit alert",
    "manage alerts",
    "manage job alerts",
    "unsubscribe",
    "report a problem",
    "this email was intended",
    "you are receiving",
    "linkedin and the linkedin logo",
    "get the new linkedin",
    "install linkedin widgets",
    "stay updated at a glance",
    "stand out and let hirers",
    "try premium",
    "add widget",
    "terms & conditions",
    "security advice",
    "company alum",
    "connection",
    "fintech jobs",
    "api jobs",
)

_EXPERIENCE_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:-|–|to)\s*\d+(?:\.\d+)?\s*(?:yrs?|years?)\b",
    re.IGNORECASE,
)
_SALARY_RE = re.compile(
    r"(?:₹|rs\.?|inr)\s?[\d,.]+|\blpa\b|/\s*(?:year|yr|annum)\b",
    re.IGNORECASE,
)
_RATING_RE = re.compile(r"^\d+(?:\.\d+)?$")
_LOCATION_RE = re.compile(
    r"\b(?:remote|hybrid|on[- ]?site|india|bengaluru|bangalore|gurugram|gurgaon|"
    r"noida|greater\s+noida|new\s+delhi|delhi|pune|hyderabad|mumbai|chennai|"
    r"kolkata|ahmedabad|jaipur|chandigarh|indore|kochi|coimbatore|"
    r"thiruvananthapuram|trivandrum|mysuru|mysore|bhubaneswar|nagpur|surat|"
    r"vadodara|lucknow|kanpur|visakhapatnam|vizag|united\s+states|usa|canada|"
    r"united\s+kingdom|uk|europe|singapore|dubai|uae|australia)\b",
    re.IGNORECASE,
)


@dataclass
class _HtmlEvent:
    kind: str
    href: str = ""
    text: str = ""
    alts: tuple[str, ...] = ()


@dataclass
class _JobContext:
    source: str
    source_id: str
    url: str
    anchors: list[str]
    alts: list[str]
    texts: list[str]


def _clean_text(value: str | None) -> str:
    text = (value or "").replace("\u200b", " ").replace("\u034f", " ").replace("\xa0", " ")
    return " ".join(text.split())


class _EventParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.events: list[_HtmlEvent] = []
        self._skip_depth = 0
        self._text_parts: list[str] = []
        self._anchors: list[dict] = []

    def flush_text(self) -> None:
        text = _clean_text("".join(self._text_parts))
        self._text_parts = []
        if text:
            self.events.append(_HtmlEvent("text", text=text))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "a":
            self.flush_text()
            attr_map = {str(key).lower(): (value or "") for key, value in attrs}
            self._anchors.append(
                {"href": attr_map.get("href", ""), "parts": [], "alts": []}
            )
            return
        if tag == "img":
            alt = _clean_text(next((v for k, v in attrs if k.lower() == "alt"), ""))
            if self._anchors and alt:
                self._anchors[-1]["alts"].append(alt)
            return
        if tag in _BLOCK_TAGS:
            if self._anchors:
                self._anchors[-1]["parts"].append("\n")
            else:
                self.flush_text()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() in _SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag == "a" and self._anchors:
            frame = self._anchors.pop()
            raw_text = "".join(frame["parts"])
            lines = [_clean_text(line) for line in raw_text.split("\n")]
            lines = [line for line in lines if line]
            alts = tuple(frame["alts"])
            for index, line in enumerate(lines):
                self.events.append(
                    _HtmlEvent(
                        "anchor",
                        href=frame["href"],
                        text=line,
                        alts=alts if index == 0 else (),
                    )
                )
            if not lines and alts:
                self.events.append(
                    _HtmlEvent("anchor", href=frame["href"], text="", alts=alts)
                )
            return
        if tag in _BLOCK_TAGS:
            if self._anchors:
                self._anchors[-1]["parts"].append("\n")
            else:
                self.flush_text()

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._anchors:
            self._anchors[-1]["parts"].append(data)
        else:
            self._text_parts.append(data)


def _events_from_html(html_body: str) -> list[_HtmlEvent]:
    parser = _EventParser()
    try:
        parser.feed(html_body or "")
        parser.close()
        parser.flush_text()
    except Exception:
        pass
    return parser.events


def _extract_job_contexts(html_body: str, plain_body: str) -> list[_JobContext]:
    contexts: dict[tuple[str, str], _JobContext] = {}
    order: list[tuple[str, str]] = []
    current: tuple[str, str] | None = None

    def add_link(href: str, text: str = "", alts: tuple[str, ...] = ()) -> None:
        nonlocal current
        info = parse_job_link(href)
        if info is None:
            return
        source, source_id, url = info
        key = (source, source_id)
        if key not in contexts:
            contexts[key] = _JobContext(source, source_id, url, [], [], [])
            order.append(key)
        ctx = contexts[key]
        cleaned = _clean_text(text)
        if cleaned:
            ctx.anchors.append(cleaned)
        for alt in alts:
            cleaned_alt = _clean_text(alt)
            if cleaned_alt:
                ctx.alts.append(cleaned_alt)
        current = key

    for event in _events_from_html(html_body):
        if event.kind == "anchor":
            add_link(event.href, event.text, event.alts)
        elif event.kind == "text" and current is not None:
            contexts[current].texts.append(event.text)

    for source in (html_lib.unescape(html_body or ""), plain_body or ""):
        for match in _URL_RE.findall(source):
            url = match.rstrip(".,;:")
            info = parse_job_link(url)
            if info is None:
                continue
            key = (info[0], info[1])
            if key not in contexts:
                contexts[key] = _JobContext(info[0], info[1], info[2], [], [], [])
                order.append(key)
    return [contexts[key] for key in order]


def _normalize_href(href: str) -> str:
    text = html_lib.unescape((href or "").strip())
    if text.startswith("//"):
        text = "https:" + text
    return text


def _unwrap_url(url: str, depth: int = 0) -> str:
    if depth > 3:
        return url
    url = _normalize_href(url)
    if not url:
        return url
    decoded = unquote(url)
    if decoded != url and decoded.lower().startswith(("http://", "https://")):
        return _unwrap_url(decoded, depth + 1)
    try:
        parsed = urlparse(url)
    except ValueError:
        return url
    if parsed.scheme.lower() not in ("http", "https"):
        return url

    query = parse_qs(parsed.query)
    candidates: list[str] = []
    for key in _LINK_PARAM_KEYS:
        for value in query.get(key, []):
            candidates.append(value)
        for value in query.get(key.lower(), []):
            candidates.append(value)
    for values in query.values():
        for value in values:
            lowered = value.lower()
            if lowered.startswith(("http://", "https://", "//")):
                candidates.append(value)

    for candidate in candidates:
        cand = candidate.strip()
        if cand.startswith("//"):
            cand = "https:" + cand
        lowered = cand.lower()
        if lowered.startswith(("http://", "https://")) and (
            "linkedin.com" in lowered or "naukri.com" in lowered
        ):
            return _unwrap_url(cand, depth + 1)

    embedded = re.search(r"https?%3A%2F%2F[^&\"'\s<>]+", url, re.IGNORECASE)
    if embedded:
        cand = unquote(embedded.group(0))
        lowered = cand.lower()
        if "linkedin.com" in lowered or "naukri.com" in lowered:
            return _unwrap_url(cand, depth + 1)
    return url


def _host_is(host: str | None, domain: str) -> bool:
    host = (host or "").lower()
    return host == domain or host.endswith("." + domain)


def _linkedin_job_id(parsed) -> str | None:
    path = parsed.path or ""
    if "/jobs/view/" in path:
        segment = path.split("/jobs/view/", 1)[1].split("/", 1)[0]
        match = re.search(r"(\d{5,})$", segment)
        if match:
            return match.group(1)
    query = parse_qs(parsed.query)
    for key in ("currentJobId", "currentJobID", "jobId", "jobID", "jobid", "job_id"):
        for value in query.get(key, []):
            if value.isdigit() and len(value) >= 5:
                return value
    match = re.search(
        r"(?:currentJobId|jobId|job_id|jobPosting%3A|jobPosting:)(\d{5,})",
        parsed.geturl(),
        re.IGNORECASE,
    )
    return match.group(1) if match else None


def _naukri_job_id(parsed) -> str | None:
    query = parse_qs(parsed.query)
    for key in ("jobId", "jobid", "jobID", "jid", "job_id"):
        for value in query.get(key, []):
            if value.isdigit() and len(value) >= 5:
                return value
    path = parsed.path or ""
    lowered = path.lower()
    if "job-listing" in lowered or "/jobs/" in lowered:
        clean_path = path.rstrip("/")
        trailing = re.search(r"(?:-|/)(\d{5,})$", clean_path)
        if trailing:
            return trailing.group(1)
        matches = re.findall(r"(\d{5,})", clean_path)
        if matches:
            return matches[-1]
    return None


def _clean_naukri_url(parsed) -> str:
    query = parse_qs(parsed.query, keep_blank_values=True)
    kept = [
        (key, value)
        for key, values in query.items()
        for value in values
        if key.lower() not in _TRACKING_PARAMS and not key.lower().startswith("utm_")
    ]
    return urlunparse(
        (
            parsed.scheme or "https",
            parsed.netloc,
            parsed.path,
            "",
            urlencode(kept),
            "",
        )
    )


def parse_job_link(href: str) -> tuple[str, str, str] | None:
    """Return (source, source_id, canonical_url) for a LinkedIn/Naukri job link."""
    url = _normalize_href(href)
    if not url:
        return None
    url = _unwrap_url(url)
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    host = parsed.hostname
    if _host_is(host, "linkedin.com"):
        job_id = _linkedin_job_id(parsed)
        if job_id:
            return ("linkedin_alert", job_id, f"https://www.linkedin.com/jobs/view/{job_id}")
    if _host_is(host, "naukri.com"):
        job_id = _naukri_job_id(parsed)
        if job_id:
            return ("naukri_alert", job_id, _clean_naukri_url(parsed))
        if (parsed.path or "").rstrip("/").lower() == "/jd":
            query = parse_qs(parsed.query, keep_blank_values=True)
            xp = (query.get("xp") or [""])[0]
            xid = (query.get("xid") or [""])[0]
            ref = f"{xid}-{xp}".strip("-")
            if ref:
                token = re.sub(r"[^A-Za-z0-9_-]+", "-", ref).strip("-")
                if token:
                    return ("naukri_alert", f"jd-{token}", url)
    return None


def _clean_anchor_title(text: str) -> str:
    cleaned = " ".join((text or "").split())
    cleaned = re.sub(
        r"^(?:view job|new job|job alert|view|apply)\s*[:\-–—]\s*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = cleaned.strip(" \t-–—|·•:;")
    if cleaned.lower() in _GENERIC_ANCHOR_TEXTS:
        return ""
    if len(cleaned) > 140:
        cleaned = cleaned[:137].rstrip() + "..."
    return cleaned


def _split_title_company(text: str) -> tuple[str, str]:
    parts = re.split(r"\s+at\s+", text, maxsplit=1, flags=re.IGNORECASE)
    if len(parts) == 2:
        title, company = parts[0].strip(), parts[1].strip()
        if title and company and len(company) <= 80:
            return title, company
    return text, ""


# ---------------------------------------------------------------------------
# Email parsing
# ---------------------------------------------------------------------------


def _message_meta(msg: Message) -> tuple[str, str, str]:
    subject = " ".join(str(msg.get("Subject") or "").split())
    sender = parseaddr(str(msg.get("From") or ""))[1].strip().lower()
    posted_at = utc_now_iso()
    raw_date = msg.get("Date")
    if raw_date:
        try:
            parsed_date = parsedate_to_datetime(str(raw_date))
            if parsed_date.tzinfo is None:
                parsed_date = parsed_date.replace(tzinfo=timezone.utc)
            posted_at = parsed_date.astimezone(timezone.utc).isoformat(timespec="seconds")
        except (TypeError, ValueError, OverflowError):
            pass
    return subject, sender, posted_at


def _extract_bodies(msg: Message) -> tuple[str, str]:
    html_parts: list[str] = []
    text_parts: list[str] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        content_type = part.get_content_type()
        if content_type not in ("text/html", "text/plain"):
            continue
        disposition = ""
        getter = getattr(part, "get_content_disposition", None)
        if callable(getter):
            disposition = (getter() or "").lower()
        if disposition == "attachment":
            continue
        try:
            payload = part.get_payload(decode=True)
            if payload is None:
                content = str(part.get_payload() or "")
            else:
                charset = part.get_content_charset() or "utf-8"
                try:
                    content = payload.decode(charset, errors="replace")
                except LookupError:
                    content = payload.decode("utf-8", errors="replace")
        except Exception:
            continue
        if content_type == "text/html":
            html_parts.append(content)
        else:
            text_parts.append(content)
    return "\n".join(html_parts), "\n".join(text_parts)


def _fallback_title(source: str) -> str:
    label = "LinkedIn" if source == "linkedin_alert" else "Naukri"
    return f"{label} job alert"


def _fallback_company(source: str) -> str:
    label = "LinkedIn" if source == "linkedin_alert" else "Naukri"
    return f"{label} alert"


def _is_noise(value: str, *, max_len: int = 200) -> bool:
    text = _trim_noise_suffix(value)
    if not text:
        return True
    lowered = text.lower().strip(" -–—|·•:;")
    if not lowered:
        return True
    if lowered in _GENERIC_ANCHOR_TEXTS:
        return True
    if len(text) > max_len or len(lowered) <= 1:
        return True
    if _RATING_RE.match(lowered):
        return True
    if _EXPERIENCE_RE.search(lowered) or _SALARY_RE.search(lowered):
        return True
    if any(phrase in lowered for phrase in _NOISE_SUBSTRINGS):
        return True
    return False


def _trim_noise_suffix(value: str) -> str:
    text = _clean_text(value)
    if not text:
        return ""
    patterns = (
        r"(?:^|\s+)Actively recruiting\b.*$",
        r"(?:^|\s+)Easy Apply\b.*$",
        r"(?:^|\s+)\d+\s+company\s+alum(?:n(?:us|i|a)?)?\b.*$",
        r"(?:^|\s+)\d+\s+connections?\b.*$",
    )
    for pattern in patterns:
        text = re.sub(pattern, "", text, flags=re.IGNORECASE).strip()
        if not text:
            return ""
    return text


def _split_company_location(text: str) -> tuple[str, str] | None:
    cleaned = _trim_noise_suffix(text)
    parts = re.split(r"\s+[·•]\s+", cleaned, maxsplit=1)
    if len(parts) != 2:
        return None
    company = parts[0].strip(" -–—|:;")
    location = parts[1].strip(" -–—|:;")
    salary_match = _SALARY_RE.search(location)
    if salary_match and salary_match.start() > 0:
        location = location[: salary_match.start()].strip()
    if not company or not location or len(company) > 120 or len(location) > 100:
        return None
    return company, location


def _looks_like_location(text: str) -> bool:
    value = _trim_noise_suffix(text)
    if not value or _is_noise(value):
        return False
    return bool(_LOCATION_RE.search(value))


def _job_from_context(ctx: _JobContext, *, subject: str, posted_at: str) -> Job:
    anchors = [_trim_noise_suffix(anchor) for anchor in ctx.anchors if _trim_noise_suffix(anchor)]
    alts = [_trim_noise_suffix(alt) for alt in ctx.alts if _trim_noise_suffix(alt)]
    texts = [_trim_noise_suffix(text) for text in ctx.texts if _trim_noise_suffix(text)]

    title = ""
    at_company = ""
    for raw in anchors:
        cleaned = _clean_anchor_title(raw)
        if not cleaned or _is_noise(cleaned, max_len=180):
            continue
        if _split_company_location(cleaned):
            continue
        parts = re.split(r"\s+at\s+", cleaned, maxsplit=1, flags=re.IGNORECASE)
        if len(parts) == 2 and parts[0].strip() and parts[1].strip() and len(parts[1].strip()) <= 80:
            title = parts[0].strip()
            at_company = parts[1].strip()
        else:
            title = cleaned
        break

    company = ""
    location = ""
    for line in [*anchors, *alts, *texts]:
        split = _split_company_location(line)
        if split:
            company, location = split
            break

    if not location:
        later_anchors = anchors[1:] if title and anchors and anchors[0] == title else anchors
        for line in [*later_anchors, *texts, *alts]:
            if _split_company_location(line):
                continue
            if _looks_like_location(line):
                location = line
                break

    if not company and at_company:
        company = at_company

    if not company:
        for line in [*anchors, *alts, *texts]:
            if line == title or location and line == location:
                continue
            if _is_noise(line, max_len=120) or _split_company_location(line):
                continue
            if _looks_like_location(line):
                continue
            if title and line in title:
                continue
            company = line
            break

    fallback_title = _fallback_title(ctx.source)
    fallback_company = _fallback_company(ctx.source)
    final_title = title[:160] if title else fallback_title
    final_company = company[:120] if company else fallback_company
    final_location = location[:120]

    source_id = ctx.source_id
    if (
        ctx.source == "naukri_alert"
        and source_id.startswith("jd-")
        and title
        and company
    ):
        fingerprint = hashlib.sha1(
            f"{final_title.lower()}|{final_company.lower()}|{final_location.lower()}".encode("utf-8")
        ).hexdigest()[:16]
        source_id = f"jd-{fingerprint}"

    label = "LinkedIn" if ctx.source == "linkedin_alert" else "Naukri"
    description = (
        f"Imported from {label} job alert email.\n"
        f"Subject: {subject or '(none)'}\n"
        "Open the posting link for the full description."
    )
    location_lower = final_location.lower()
    remote: bool | None = None
    if "remote" in location_lower:
        remote = True
    elif any(token in location_lower for token in ("on-site", "onsite", "hybrid")):
        remote = False

    return Job(
        source=ctx.source,
        source_id=source_id,
        url=ctx.url,
        company=final_company,
        title=final_title,
        location=final_location,
        remote=remote,
        posted_at=posted_at,
        description=description,
    )


def parse_alert_message(msg: Message) -> list[Job]:
    subject, _sender, posted_at = _message_meta(msg)
    html_body, plain_body = _extract_bodies(msg)
    contexts = _extract_job_contexts(html_body, plain_body)

    jobs: dict[tuple[str, str], Job] = {}
    order: list[tuple[str, str]] = []
    for context in contexts:
        job = _job_from_context(context, subject=subject, posted_at=posted_at)
        key = (job.source, job.source_id)
        if key not in jobs:
            jobs[key] = job
            order.append(key)
    return [jobs[key] for key in order]


def parse_alert_email(raw: bytes | str) -> list[Job]:
    if isinstance(raw, str):
        raw = raw.encode("utf-8", errors="replace")
    msg = email.message_from_bytes(raw, policy=policy.default)
    return parse_alert_message(msg)


def email_fingerprint(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# IMAP access
# ---------------------------------------------------------------------------


def _extract_fetch_bytes(fetch_data) -> bytes | None:
    if not fetch_data:
        return None
    for item in fetch_data:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
            return bytes(item[1])
    for item in fetch_data:
        if isinstance(item, (bytes, bytearray)):
            return bytes(item)
    return None


def fetch_raw_emails(config: ImapConfig) -> list[tuple[str, bytes]]:
    since_date = (datetime.now(timezone.utc) - timedelta(days=config.since_days)).strftime("%d-%b-%Y")
    try:
        conn = imaplib.IMAP4_SSL(config.host, config.port, timeout=config.timeout)
    except (OSError, imaplib.IMAP4.error) as exc:
        raise EmailCollectorError(f"connect failed: {exc}") from exc
    try:
        try:
            conn.login(config.user, config.password)
        except imaplib.IMAP4.error as exc:
            raise EmailCollectorError(f"login failed: {exc}") from exc

        mailbox_arg = '"' + config.mailbox.replace("\\", "\\\\").replace('"', '\\"') + '"'
        try:
            status, _ = conn.select(mailbox_arg, readonly=True)
        except imaplib.IMAP4.error as exc:
            raise EmailCollectorError(f"select {config.mailbox!r} failed: {exc}") from exc
        if status != "OK":
            raise EmailCollectorError(f"mailbox not found: {config.mailbox}")

        def search_uids(*criteria: str) -> list[str]:
            try:
                status, data = conn.uid("SEARCH", None, "SINCE", since_date, *criteria)
            except imaplib.IMAP4.error as exc:
                raise EmailCollectorError(f"search failed: {exc}") from exc
            if status != "OK":
                raise EmailCollectorError("search failed")
            raw_ids = data[0] if data and data[0] else b""
            if isinstance(raw_ids, (bytes, bytearray)):
                return raw_ids.decode("ascii", errors="ignore").split()
            return str(raw_ids).split()

        if config.senders:
            seen: set[str] = set()
            uids: list[str] = []
            succeeded = False
            for sender in config.senders:
                try:
                    found = search_uids("FROM", sender)
                except EmailCollectorError:
                    continue
                succeeded = True
                for uid in found:
                    if uid not in seen:
                        seen.add(uid)
                        uids.append(uid)
            if not succeeded:
                raise EmailCollectorError("search failed")
            uids.sort(key=lambda item: int(item) if item.isdigit() else 0)
        else:
            uids = search_uids()
        uids = uids[-config.max_emails:]

        messages: list[tuple[str, bytes]] = []
        for uid in uids:
            try:
                status, fetch_data = conn.uid("FETCH", uid, "(BODY.PEEK[])")
            except imaplib.IMAP4.error:
                continue
            if status != "OK":
                continue
            raw = _extract_fetch_bytes(fetch_data)
            if raw:
                messages.append((uid, raw))
        return messages
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def collect_alert_emails(
    conn,
    *,
    config: ImapConfig | None = None,
    filters: dict | None = None,
) -> dict[str, int]:
    from src.pipeline import filter as filter_pipeline

    config = config or ImapConfig.from_env()
    if not is_configured(config):
        raise EmailCollectorError(
            "email alerts are not configured (set ALERT_IMAP_USER and ALERT_IMAP_PASSWORD)"
        )
    messages = fetch_raw_emails(config)
    seen_hashes = db.load_seen_email_hashes(conn)
    stats = {
        "emails_scanned": 0,
        "emails_skipped": 0,
        "emails_new": 0,
        "jobs_found": 0,
        "inserted": 0,
        "duplicates": 0,
        "no_jobs": 0,
    }
    if filters is not None:
        stats["filtered_out"] = 0
    all_new_jobs: list[Job] = []
    processed_meta: list[tuple[str, str, str, str, str, int]] = []
    for uid, raw in messages:
        stats["emails_scanned"] += 1
        digest = email_fingerprint(raw)
        if digest in seen_hashes:
            stats["emails_skipped"] += 1
            continue
        seen_hashes.add(digest)
        try:
            jobs = parse_alert_email(raw)
        except Exception as exc:
            print(f"[email] warning: failed to parse email uid={uid}: {exc}")
            continue
        subject, sender, _posted_at = _message_meta(
            email.message_from_bytes(raw, policy=policy.default)
        )
        stats["emails_new"] += 1
        stats["jobs_found"] += len(jobs)
        if not jobs:
            stats["no_jobs"] += 1
        for job in jobs:
            if filters is not None:
                ok, _ = filter_pipeline.evaluate(job.model_dump(), filters)
                if not ok:
                    stats["filtered_out"] += 1
                    continue
            all_new_jobs.append(job)
        processed_meta.append((digest, config.mailbox, uid, subject[:300], sender[:200], len(jobs)))

    if all_new_jobs:
        inserted, duplicates = db.bulk_insert_jobs(conn, all_new_jobs)
        stats["inserted"] = inserted
        stats["duplicates"] = duplicates
    for digest, mailbox, uid, subject, sender, job_count in processed_meta:
        db.mark_email_processed(
            conn,
            email_hash=digest,
            mailbox=mailbox,
            uid=uid,
            subject=subject,
            sender=sender,
            job_count=job_count,
        )
    return stats
