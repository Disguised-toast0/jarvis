from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx
import streamlit as st
import yaml
from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

from src import db, profile_store
from src.models import Status

st.set_page_config(page_title="Job Radar", layout="wide")


def _load_cutoff() -> int:
    try:
        with (ROOT / "config" / "filters.yaml").open("r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
        return int(data.get("min_score", 70))
    except (OSError, TypeError, ValueError):
        return 70


@st.cache_resource
def _conn():
    return db.get_conn(check_same_thread=False)


def _score_payload(row) -> dict:
    raw = row["score_json"]
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _row_get(row, key: str, default=None):
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def _format_date(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return text[:10]


def _tier_badge(tier: object) -> str:
    val = str(tier or "other").strip().lower()
    if val == "mnc":
        return "MNC"
    if val == "startup":
        return "Startup"
    return "Other"


def _github_config() -> tuple[str, str, str, str] | None:
    token = os.getenv("GITHUB_TOKEN", "").strip()
    repo = os.getenv("GITHUB_REPO", "").strip()
    if not token or not repo:
        return None
    workflow = os.getenv("GITHUB_WORKFLOW", "scrape.yml").strip() or "scrape.yml"
    ref = os.getenv("GITHUB_REF", "main").strip() or "main"
    return token, repo, workflow, ref


def _trigger_github_scrape() -> tuple[bool, str]:
    cfg = _github_config()
    if cfg is None:
        return False, "Set GITHUB_TOKEN and GITHUB_REPO to trigger cloud scraping from mobile."
    token, repo, workflow, ref = cfg
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        resp = httpx.post(url, headers=headers, json={"ref": ref}, timeout=15.0)
    except httpx.HTTPError as exc:
        return False, f"GitHub API error: {exc}"
    if resp.status_code == 204:
        return True, "Scrape workflow triggered! New jobs will appear in 2–4 minutes."
    return False, f"GitHub API returned HTTP {resp.status_code}: {resp.text[:200]}"


def _latest_github_run() -> dict | None:
    cfg = _github_config()
    if cfg is None:
        return None
    token, repo, workflow, _ = cfg
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/runs?per_page=1"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        resp = httpx.get(url, headers=headers, timeout=10.0)
        if resp.status_code != 200:
            return None
        runs = resp.json().get("workflow_runs") or []
        return runs[0] if runs else None
    except (httpx.HTTPError, ValueError):
        return None


def _check_password() -> bool:
    required = os.getenv("DASHBOARD_PASSWORD", "").strip()
    if not required:
        return True
    if st.session_state.get("auth_ok"):
        return True
    st.title("Job Radar")
    entered = st.text_input("Access PIN / password", type="password", key="dashboard_pw")
    if st.button("Unlock", key="dashboard_unlock"):
        if entered == required:
            st.session_state["auth_ok"] = True
            st.rerun()
        st.error("Incorrect password.")
    return False


def _job_card(conn, row, cutoff: int, *, allow_actions: bool = False, show_applied: bool = False) -> None:
    payload = _score_payload(row)
    score = _row_get(row, "score")
    priority = _row_get(row, "priority_score", 0)
    tier = _tier_badge(_row_get(row, "company_tier"))
    rating = _row_get(row, "company_rating")
    salary = _row_get(row, "salary")
    posted = _format_date(_row_get(row, "posted_at"))
    applied_at = _format_date(_row_get(row, "applied_at"))
    apply_url = str(_row_get(row, "apply_url") or _row_get(row, "url") or "").strip()
    listing_url = str(_row_get(row, "url") or "").strip()
    company_url = str(_row_get(row, "company_url") or "").strip()
    scorer = str(payload.get("scorer") or "")

    with st.container(border=True):
        left, right = st.columns([5, 2])
        with left:
            st.markdown(f"#### {row['title']}")
            meta = [str(row["company"]), tier]
            if rating is not None:
                meta.append(f"★ {float(rating):.1f}")
            loc_text = row["location"] or "Location not specified"
            if row["remote"] and "remote" not in loc_text.lower():
                loc_text += " (Remote)"
            meta.append(loc_text)
            if salary:
                meta.append(str(salary))
            st.write(" · ".join(meta))

            tags = [f"source: {row['source']}"]
            if posted:
                tags.append(f"posted: {posted}")
            if show_applied and applied_at:
                tags.append(f"applied: {applied_at}")
            if scorer:
                tags.append(f"scorer: {scorer}")
            if priority:
                tags.append(f"priority: {priority}")
            st.caption(" · ".join(tags))
        with right:
            if score is not None:
                st.markdown(f"### {score}/100")
                st.caption("above cutoff" if score >= cutoff else "below cutoff")
            if show_applied and applied_at:
                st.success(f"Applied {applied_at}")

        matched = payload.get("matched_skills") or []
        missing = payload.get("missing_skills") or []
        if matched:
            st.markdown("**Matched:** " + ", ".join(str(x) for x in matched[:12]))
        if missing:
            st.markdown("**Missing:** " + ", ".join(str(x) for x in missing[:10]))
        if payload.get("reason"):
            st.write(payload["reason"])
        if _row_get(row, "reject_reason"):
            st.caption(f"Reason: {row['reject_reason']}")

        link_parts: list[str] = []
        if apply_url:
            link_parts.append(f"[Apply Direct]({apply_url})")
        if listing_url and listing_url != apply_url:
            link_parts.append(f"[Open Listing]({listing_url})")
        if company_url:
            link_parts.append(f"[Company Site]({company_url})")
        if link_parts:
            st.markdown(" · ".join(link_parts))

        with st.expander("Job description"):
            st.text((row["description"] or "(no description)")[:6000])

        if allow_actions:
            col_a, col_b, _ = st.columns([2, 1, 3])
            if col_a.button("Mark Applied", type="primary", key=f"apply_{row['id']}"):
                db.mark_applied(conn, int(row["id"]))
                st.rerun()
            if col_b.button("Skip", key=f"skip_{row['id']}"):
                db.set_status(conn, int(row["id"]), Status.SKIPPED)
                st.rerun()


def _pkey(nonce: int, name: str) -> str:
    return f"profile_{nonce}_{name}"


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _as_list(value: object) -> list:
    return value if isinstance(value, list) else []


def _as_mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _as_lines(value: object) -> str:
    if isinstance(value, list):
        return "\n".join(_as_text(item) for item in value if item is not None)
    return _as_text(value)


def _split_lines(text: str, *, dedupe: bool = False) -> list[str]:
    items: list[str] = []
    for line in (text or "").splitlines():
        item = line.strip()
        if not item:
            continue
        if dedupe and item in items:
            continue
        items.append(item)
    return items


def _clamp_float(value: object, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:
        return default
    return max(0.0, min(60.0, number))


def _optional_fields(pairs: list[tuple[str, str]]) -> dict:
    result: dict[str, object] = {}
    for key, value in pairs:
        cleaned = value.strip()
        if cleaned:
            result[key] = cleaned
    return result


def _edit_experience(nonce: int, entries: list) -> list[dict]:
    result: list[dict] = []
    for index, entry in enumerate(entries):
        entry_map = _as_mapping(entry)
        title_text = _as_text(entry_map.get("title"))
        company_text = _as_text(entry_map.get("company"))
        label = f"Experience {index + 1}"
        if title_text or company_text:
            label += f": {title_text or 'Role'} @ {company_text or 'Company'}"
        with st.expander(label, expanded=index == 0):
            col1, col2 = st.columns(2)
            company = col1.text_input(
                "Company", value=company_text, key=_pkey(nonce, f"exp_company_{index}")
            )
            title = col2.text_input(
                "Job title", value=title_text, key=_pkey(nonce, f"exp_title_{index}")
            )
            col3, col4, col5 = st.columns(3)
            location = col3.text_input(
                "Location",
                value=_as_text(entry_map.get("location")),
                key=_pkey(nonce, f"exp_location_{index}"),
            )
            start = col4.text_input(
                "Start (e.g. 2025-11)",
                value=_as_text(entry_map.get("start")),
                key=_pkey(nonce, f"exp_start_{index}"),
            )
            end = col5.text_input(
                "End (e.g. 2024-07 or present)",
                value=_as_text(entry_map.get("end")),
                key=_pkey(nonce, f"exp_end_{index}"),
            )
            bullets_text = st.text_area(
                "Bullets (one per line)",
                value=_as_lines(entry_map.get("bullets")),
                height=140,
                key=_pkey(nonce, f"exp_bullets_{index}"),
            )
            remove = st.checkbox(
                "Remove this experience when saving",
                key=_pkey(nonce, f"exp_remove_{index}"),
            )
        if remove:
            continue
        item = _optional_fields(
            [
                ("company", company),
                ("title", title),
                ("location", location),
                ("start", start),
                ("end", end),
            ]
        )
        bullets = _split_lines(bullets_text)
        if bullets:
            item["bullets"] = bullets
        if item:
            result.append(item)

    with st.expander("Add a new experience", expanded=False):
        col1, col2 = st.columns(2)
        new_company = col1.text_input(
            "Company", value="", key=_pkey(nonce, "exp_new_company")
        )
        new_title = col2.text_input(
            "Job title", value="", key=_pkey(nonce, "exp_new_title")
        )
        col3, col4, col5 = st.columns(3)
        new_location = col3.text_input(
            "Location", value="", key=_pkey(nonce, "exp_new_location")
        )
        new_start = col4.text_input(
            "Start (e.g. 2025-11)", value="", key=_pkey(nonce, "exp_new_start")
        )
        new_end = col5.text_input(
            "End (e.g. 2024-07 or present)", value="", key=_pkey(nonce, "exp_new_end")
        )
        new_bullets = st.text_area(
            "Bullets (one per line)",
            value="",
            height=100,
            key=_pkey(nonce, "exp_new_bullets"),
        )
    new_item = _optional_fields(
        [
            ("company", new_company),
            ("title", new_title),
            ("location", new_location),
            ("start", new_start),
            ("end", new_end),
        ]
    )
    new_bullet_items = _split_lines(new_bullets)
    if new_bullet_items:
        new_item["bullets"] = new_bullet_items
    if new_item:
        result.append(new_item)
    return result


def _edit_projects(nonce: int, entries: list) -> list[dict]:
    result: list[dict] = []
    for index, entry in enumerate(entries):
        entry_map = _as_mapping(entry)
        name_text = _as_text(entry_map.get("name"))
        label = f"Project {index + 1}"
        if name_text:
            label += f": {name_text}"
        with st.expander(label, expanded=False):
            name = st.text_input(
                "Project name", value=name_text, key=_pkey(nonce, f"proj_name_{index}")
            )
            description = st.text_area(
                "Description",
                value=_as_text(entry_map.get("description")),
                height=90,
                key=_pkey(nonce, f"proj_description_{index}"),
            )
            remove = st.checkbox(
                "Remove this project when saving",
                key=_pkey(nonce, f"proj_remove_{index}"),
            )
        if remove:
            continue
        item = _optional_fields([("name", name), ("description", description)])
        if item:
            result.append(item)

    with st.expander("Add a new project", expanded=False):
        new_name = st.text_input(
            "Project name", value="", key=_pkey(nonce, "proj_new_name")
        )
        new_description = st.text_area(
            "Description", value="", height=90, key=_pkey(nonce, "proj_new_description")
        )
    new_item = _optional_fields(
        [("name", new_name), ("description", new_description)]
    )
    if new_item:
        result.append(new_item)
    return result


def _edit_education(nonce: int, entries: list) -> list[dict]:
    result: list[dict] = []
    for index, entry in enumerate(entries):
        entry_map = _as_mapping(entry)
        degree_text = _as_text(entry_map.get("degree"))
        institution_text = _as_text(entry_map.get("institution"))
        label = f"Education {index + 1}"
        if degree_text or institution_text:
            label += f": {degree_text or 'Degree'}"
            if institution_text:
                label += f", {institution_text}"
        with st.expander(label, expanded=False):
            col1, col2 = st.columns(2)
            degree = col1.text_input(
                "Degree", value=degree_text, key=_pkey(nonce, f"edu_degree_{index}")
            )
            institution = col2.text_input(
                "Institution",
                value=institution_text,
                key=_pkey(nonce, f"edu_institution_{index}"),
            )
            col3, col4, col5, col6 = st.columns(4)
            start = col3.text_input(
                "Start",
                value=_as_text(entry_map.get("start")),
                key=_pkey(nonce, f"edu_start_{index}"),
            )
            end = col4.text_input(
                "End",
                value=_as_text(entry_map.get("end")),
                key=_pkey(nonce, f"edu_end_{index}"),
            )
            year = col5.text_input(
                "Year",
                value=_as_text(entry_map.get("year")),
                key=_pkey(nonce, f"edu_year_{index}"),
            )
            score = col6.text_input(
                "Score / CGPA",
                value=_as_text(entry_map.get("score")),
                key=_pkey(nonce, f"edu_score_{index}"),
            )
            remove = st.checkbox(
                "Remove this education when saving",
                key=_pkey(nonce, f"edu_remove_{index}"),
            )
        if remove:
            continue
        item = _optional_fields(
            [
                ("degree", degree),
                ("institution", institution),
                ("start", start),
                ("end", end),
                ("year", year),
                ("score", score),
            ]
        )
        if item:
            result.append(item)

    with st.expander("Add a new education entry", expanded=False):
        col1, col2 = st.columns(2)
        new_degree = col1.text_input(
            "Degree", value="", key=_pkey(nonce, "edu_new_degree")
        )
        new_institution = col2.text_input(
            "Institution", value="", key=_pkey(nonce, "edu_new_institution")
        )
        col3, col4, col5, col6 = st.columns(4)
        new_start = col3.text_input(
            "Start", value="", key=_pkey(nonce, "edu_new_start")
        )
        new_end = col4.text_input(
            "End", value="", key=_pkey(nonce, "edu_new_end")
        )
        new_year = col5.text_input(
            "Year", value="", key=_pkey(nonce, "edu_new_year")
        )
        new_score = col6.text_input(
            "Score / CGPA", value="", key=_pkey(nonce, "edu_new_score")
        )
    new_item = _optional_fields(
        [
            ("degree", new_degree),
            ("institution", new_institution),
            ("start", new_start),
            ("end", new_end),
            ("year", new_year),
            ("score", new_score),
        ]
    )
    if new_item:
        result.append(new_item)
    return result


def _resume_section(profile: dict) -> None:
    st.subheader("Resume")
    with st.container(border=True):
        uploaded = st.file_uploader(
            "Upload a new resume (PDF, max 10 MB)",
            type=["pdf"],
            key="resume_upload",
        )
        upload_clicked = st.button(
            "Upload and replace resume",
            key="resume_upload_button",
            disabled=uploaded is None,
        )
        if upload_clicked and uploaded is not None:
            try:
                info = profile_store.save_resume(uploaded.getvalue(), profile)
            except profile_store.ProfileStoreError as exc:
                st.error(f"Resume not replaced: {exc}")
            else:
                st.success(
                    f"Resume replaced with {uploaded.name}: "
                    f"{info['pages']} page(s), {info['bytes']:,} bytes."
                )
        try:
            current = profile_store.resolve_resume_path(profile.get("resume_path"))
        except profile_store.ProfileStoreError as exc:
            st.error(str(exc))
            return
        rel = current.relative_to(profile_store.ROOT.resolve()).as_posix()
        if current.exists():
            data = current.read_bytes()
            col_info, col_download = st.columns([4, 1])
            col_info.caption(f"Current resume: `{rel}` ({len(data):,} bytes)")
            col_download.download_button(
                "Download current resume",
                data=data,
                file_name=current.name,
                mime="application/pdf",
                key="resume_download",
            )
        else:
            st.info(f"No resume found at `{rel}`. Upload a PDF above.")


def _profile_editor(profile: dict) -> None:
    nonce = int(st.session_state.get("profile_form_nonce", 0))
    links = _as_mapping(profile.get("links"))
    standard_answers = _as_mapping(profile.get("standard_answers"))

    with st.form(key=_pkey(nonce, "form")):
        st.markdown("**Basic information**")
        col1, col2 = st.columns(2)
        name = col1.text_input(
            "Full name", value=_as_text(profile.get("name")), key=_pkey(nonce, "name")
        )
        email = col2.text_input(
            "Email", value=_as_text(profile.get("email")), key=_pkey(nonce, "email")
        )
        col3, col4 = st.columns(2)
        phone = col3.text_input(
            "Phone", value=_as_text(profile.get("phone")), key=_pkey(nonce, "phone")
        )
        location = col4.text_input(
            "Location",
            value=_as_text(profile.get("location")),
            key=_pkey(nonce, "location"),
        )
        col5, col6 = st.columns(2)
        work_auth = col5.text_input(
            "Work authorization",
            value=_as_text(profile.get("work_authorization")),
            key=_pkey(nonce, "work_authorization"),
        )
        years = col6.number_input(
            "Years of experience",
            min_value=0.0,
            max_value=60.0,
            value=_clamp_float(profile.get("years_experience")),
            step=0.1,
            format="%.1f",
            key=_pkey(nonce, "years_experience"),
        )
        summary = st.text_area(
            "Professional summary",
            value=_as_text(profile.get("summary")),
            height=130,
            key=_pkey(nonce, "summary"),
        )

        st.markdown("**Links**")
        link_cols = st.columns(3)
        linkedin = link_cols[0].text_input(
            "LinkedIn URL",
            value=_as_text(links.get("linkedin")),
            key=_pkey(nonce, "linkedin"),
        )
        github = link_cols[1].text_input(
            "GitHub URL",
            value=_as_text(links.get("github")),
            key=_pkey(nonce, "github"),
        )
        portfolio = link_cols[2].text_input(
            "Portfolio URL",
            value=_as_text(links.get("portfolio")),
            key=_pkey(nonce, "portfolio"),
        )

        st.markdown("**Job preferences**")
        col_titles, col_skills = st.columns(2)
        target_titles = col_titles.text_area(
            "Target job titles (one per line)",
            value=_as_lines(profile.get("target_titles")),
            height=260,
            key=_pkey(nonce, "target_titles"),
        )
        skills = col_skills.text_area(
            "Skills (one per line)",
            value=_as_lines(profile.get("skills")),
            height=260,
            key=_pkey(nonce, "skills"),
        )

        st.markdown("**Experience**")
        experience_items = _edit_experience(
            nonce, _as_list(profile.get("experience"))
        )
        st.markdown("**Projects**")
        project_items = _edit_projects(nonce, _as_list(profile.get("projects")))
        st.markdown("**Education**")
        education_items = _edit_education(nonce, _as_list(profile.get("education")))

        col_awards, col_certs = st.columns(2)
        awards = col_awards.text_area(
            "Awards (one per line)",
            value=_as_lines(profile.get("awards")),
            height=100,
            key=_pkey(nonce, "awards"),
        )
        certifications = col_certs.text_area(
            "Certifications (one per line)",
            value=_as_lines(profile.get("certifications")),
            height=100,
            key=_pkey(nonce, "certifications"),
        )

        st.markdown("**Standard answers**")
        answer_values: dict[str, str] = {}
        for answer_key, answer_value in standard_answers.items():
            key_text = str(answer_key)
            widget_key = _pkey(nonce, f"answer_{key_text}")
            label = key_text.replace("_", " ").title()
            if key_text in {
                "notice_period",
                "expected_salary",
                "work_mode",
                "current_ctc",
            }:
                answer_values[key_text] = st.text_input(
                    label, value=_as_text(answer_value), key=widget_key
                )
            else:
                answer_values[key_text] = st.text_area(
                    label, value=_as_text(answer_value), key=widget_key, height=110
                )
        with st.expander("Add a custom standard answer", expanded=False):
            new_answer_key = st.text_input(
                "Answer name (e.g. relocation)", value="", key=_pkey(nonce, "answer_new_key")
            )
            new_answer_value = st.text_area(
                "Answer text", value="", height=80, key=_pkey(nonce, "answer_new_value")
            )

        never_answer = st.text_area(
            "Never answer (one per line)",
            value=_as_lines(profile.get("never_answer")),
            height=100,
            key=_pkey(nonce, "never_answer"),
        )

        submitted = st.form_submit_button(
            "Save profile", type="primary", key=_pkey(nonce, "save")
        )

    if not submitted:
        return

    new_answers = {key: value.strip() for key, value in answer_values.items()}
    custom_key = new_answer_key.strip()
    if custom_key and new_answer_value.strip():
        new_answers[custom_key] = new_answer_value.strip()

    new_profile: dict[str, object] = {
        "name": name.strip(),
        "email": email.strip(),
        "phone": phone.strip(),
        "location": location.strip(),
        "links": {
            "linkedin": linkedin.strip(),
            "github": github.strip(),
            "portfolio": portfolio.strip(),
        },
        "work_authorization": work_auth.strip(),
        "resume_path": _as_text(profile.get("resume_path")) or "data/resume.pdf",
        "summary": summary.strip(),
        "years_experience": round(float(years), 2),
        "target_titles": _split_lines(target_titles, dedupe=True),
        "skills": _split_lines(skills, dedupe=True),
        "experience": experience_items,
        "projects": project_items,
        "education": education_items,
        "awards": _split_lines(awards, dedupe=True),
        "certifications": _split_lines(certifications, dedupe=True),
        "standard_answers": new_answers,
        "question_answers": _as_mapping(profile.get("question_answers")),
        "never_answer": _split_lines(never_answer, dedupe=True),
    }
    try:
        resolved = profile_store.resolve_resume_path(new_profile["resume_path"])
        new_profile["resume_path"] = resolved.relative_to(
            profile_store.ROOT.resolve()
        ).as_posix()
        profile_store.save_profile(new_profile)
    except profile_store.ProfileStoreError as exc:
        st.error(f"Profile not saved: {exc}")
        return
    st.session_state["profile_flash"] = "Profile saved to config/profile.yaml."
    st.session_state["profile_form_nonce"] = nonce + 1
    st.rerun()


def main() -> None:
    if not _check_password():
        return
    conn = _conn()
    cutoff = _load_cutoff()
    counts = db.status_counts(conn)
    api_ready = bool(os.getenv("NVIDIA_API_KEY", "").strip())
    profile_error: str | None = None
    try:
        profile = profile_store.load_profile()
    except profile_store.ProfileStoreError as exc:
        profile = {}
        profile_error = str(exc)

    pending_count = counts.get(Status.SCORED.value, 0) + counts.get(Status.APPROVED.value, 0)
    applied_count = counts.get(Status.APPLIED.value, 0)

    with st.sidebar:
        st.title("Job Radar")
        st.metric("Total jobs", sum(counts.values()))
        col1, col2 = st.columns(2)
        col1.metric("Pending", pending_count)
        col2.metric("Applied", applied_count)
        col1.metric("Filtered", counts.get(Status.FILTERED.value, 0))
        col2.metric("Skipped", counts.get(Status.SKIPPED.value, 0))
        new_count = counts.get(Status.NEW.value, 0)
        if new_count:
            st.caption(f"Unfiltered / new in queue: {new_count}")
        st.divider()
        db_mode = "Turso (Cloud)" if db.using_turso() else "Local SQLite"
        st.caption(f"Database: {db_mode}")
        st.caption(f"Score cutoff: {cutoff}")
        if api_ready:
            st.success("NVIDIA NIM scoring enabled.")
        else:
            st.info("Offline heuristic scoring active.")
        st.divider()
        st.markdown("**CLI**")
        st.code(
            "python src/main.py collect\n"
            "python src/main.py filter\n"
            "python src/main.py score\n"
            "python src/main.py mark-applied <id>",
            language="bash",
        )

    st.title("Job Radar")
    st.caption("MNC-first & startup job board for fast manual applying.")

    tab_pending, tab_applied, tab_filtered, tab_profile = st.tabs(
        ["Pending", "Applied", "Filtered & skipped", "Profile"]
    )

    with tab_pending:
        top_l, top_r = st.columns([2, 3])
        with top_l:
            if st.button("Scrape Jobs Now", type="primary", key="scrape_now"):
                ok, msg = _trigger_github_scrape()
                if ok:
                    st.success(msg)
                else:
                    st.warning(msg)
        with top_r:
            latest_run = _latest_github_run()
            if latest_run:
                run_status = latest_run.get("conclusion") or latest_run.get("status") or "unknown"
                run_url = latest_run.get("html_url") or ""
                when = _format_date(latest_run.get("created_at"))
                label = f"Last cloud scrape: **{run_status}** ({when})"
                if run_url:
                    label += f" · [View run]({run_url})"
                st.caption(label)

        all_pending = db.list_jobs(
            conn,
            statuses=[Status.SCORED, Status.APPROVED],
            sort_by="priority",
        )
        known_sources = sorted({str(r["source"]) for r in all_pending if r["source"]})
        location_presets = ["All", "Hyderabad", "Bengaluru", "Pune", "Noida", "Gurugram", "Remote"]

        f1, f2, f3, f4, f5 = st.columns([2, 2, 2, 2, 2])
        loc_choice = f1.selectbox("Location", location_presets, key="pending_location")
        tier_choice = f2.selectbox("Tier", ["All", "MNC", "Startup", "Other"], key="pending_tier")
        source_choice = f3.selectbox("Source", ["All"] + known_sources, key="pending_source")
        sort_choice = f4.selectbox(
            "Sort by",
            ["priority", "score", "newest", "rating"],
            format_func=lambda v: {
                "priority": "Priority (MNC first)",
                "score": "Match score",
                "newest": "Newest posted",
                "rating": "Company stars",
            }[v],
            key="pending_sort",
        )
        min_score = f5.slider("Min score", 0, 100, 0, 5, key="pending_min_score")

        rows = db.list_jobs(
            conn,
            statuses=[Status.SCORED, Status.APPROVED],
            min_score=min_score,
            location=None if loc_choice == "All" else loc_choice,
            source=None if source_choice == "All" else source_choice,
            company_tier=None if tier_choice == "All" else tier_choice.lower(),
            sort_by=sort_choice,
        )
        st.caption(f"{len(rows)} pending job(s) shown.")
        if not rows:
            st.info(
                "No pending jobs match these filters. Tap **Scrape Jobs Now** or run "
                "`python src/main.py run`."
            )
        for row in rows:
            _job_card(conn, row, cutoff, allow_actions=True)

    with tab_applied:
        rows = db.list_jobs(conn, status=Status.APPLIED, sort_by="applied")
        st.caption(f"{len(rows)} applied job(s).")
        if not rows:
            st.info("Nothing marked as applied yet. Tap **Mark Applied** on a job in Pending.")
        else:
            records = [
                {
                    "ID": row["id"],
                    "Applied Date": _format_date(_row_get(row, "applied_at")) or "-",
                    "Company": row["company"],
                    "Tier": _tier_badge(_row_get(row, "company_tier")),
                    "Stars": _row_get(row, "company_rating"),
                    "Title": row["title"],
                    "Location": row["location"],
                    "Salary": _row_get(row, "salary") or "",
                    "Source": row["source"],
                }
                for row in rows
            ]
            st.dataframe(records, hide_index=True, width="stretch")
            for row in rows:
                _job_card(conn, row, cutoff, allow_actions=False, show_applied=True)

    with tab_filtered:
        rows = db.list_jobs(
            conn, statuses=[Status.FILTERED, Status.SKIPPED, Status.REJECTED]
        )
        st.caption(f"{len(rows)} filtered, skipped or rejected job(s).")
        if rows:
            records = [
                {
                    "ID": row["id"],
                    "Status": row["status"],
                    "Title": row["title"],
                    "Company": row["company"],
                    "Tier": _tier_badge(_row_get(row, "company_tier")),
                    "Location": row["location"],
                    "Reason": row["reject_reason"] or "",
                }
                for row in rows
            ]
            st.dataframe(records, hide_index=True, width="stretch")
        else:
            st.info("No filtered or skipped jobs.")

    with tab_profile:
        flash = st.session_state.pop("profile_flash", None)
        if flash:
            st.success(flash)
        if profile_error:
            st.error(f"Could not load profile: {profile_error}")
            st.info("Fix config/profile.yaml so the profile editor can load it.")
        else:
            st.title("Profile")
            st.caption(
                "Edit the details used for scoring, then click Save profile. "
                "Changes apply on the next scoring run."
            )
            _resume_section(profile)
            st.divider()
            _profile_editor(profile)
            st.divider()
            totals = db.llm_usage_totals(conn)
            st.caption(
                f"LLM usage: {totals['calls']} call(s) · "
                f"{totals['prompt_tokens']} prompt tokens · "
                f"{totals['completion_tokens']} completion tokens"
            )


main()
