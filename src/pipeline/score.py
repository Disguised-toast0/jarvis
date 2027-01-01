from __future__ import annotations

import re

import yaml

from src import db
from src.llm.client import ChatUsage, LLMError, NvidiaClient
from src.llm.prompts import SCORE_SYSTEM, build_score_user
from src.models import ScoreResult

SKILL_ALIASES: dict[str, list[str]] = {
    "python": ["python"],
    "fastapi": ["fastapi"],
    "django": ["django"],
    "flask": ["flask"],
    "sql": ["sql"],
    "postgresql": ["postgresql", "postgres", "psql"],
    "mysql": ["mysql"],
    "mongodb": ["mongodb", "mongo"],
    "redis": ["redis"],
    "docker": ["docker"],
    "kubernetes": ["kubernetes", "k8s"],
    "aws": ["aws", "amazon web services"],
    "gcp": ["gcp", "google cloud platform", "google cloud"],
    "azure": ["azure"],
    "airflow": ["airflow"],
    "kafka": ["kafka"],
    "spark": ["spark", "pyspark"],
    "dbt": ["dbt"],
    "rest apis": ["rest api", "rest apis", "restful api", "restful apis", "restful"],
    "graphql": ["graphql"],
    "pytest": ["pytest"],
    "git": ["git"],
    "linux": ["linux"],
    "javascript": ["javascript"],
    "typescript": ["typescript"],
    "react": ["react", "reactjs", "react.js"],
    "node.js": ["node.js", "nodejs"],
    "java": ["java"],
    "go": ["golang", "go"],
    "rust": ["rust"],
    "c++": ["c++"],
    "c#": ["c#"],
    "machine learning": ["machine learning"],
    "pytorch": ["pytorch"],
    "tensorflow": ["tensorflow"],
    "scikit-learn": ["scikit-learn", "sklearn"],
    "nlp": ["nlp", "natural language processing"],
    "llm": ["llm", "llms", "large language model", "large language models"],
    "terraform": ["terraform"],
    "ci/cd": ["ci/cd", "cicd", "ci cd"],
    "express.js": ["express.js", "expressjs", "express"],
    "next.js": ["next.js", "nextjs"],
    "tailwind css": ["tailwind css", "tailwindcss", "tailwind"],
    "jwt": ["jwt", "json web token", "json web tokens"],
    "mcp": ["mcp", "model context protocol"],
    "openai api": ["openai api", "openai apis", "openai"],
    "puppeteer": ["puppeteer"],
    "web scraping": [
        "web scraping",
        "web scraper",
        "web scrapers",
        "scraping",
        "scraper",
        "crawler",
        "crawlers",
        "web crawling",
        "crawling",
    ],
    "ai agents": [
        "ai agents",
        "ai agent",
        "ai-agent",
        "ai-agents",
        "agentic",
        "agentic ai",
        "agentic workflows",
        "agentic workflow",
        "agent workflows",
        "agent workflow",
    ],
    "prompt engineering": ["prompt engineering", "prompt engineer", "prompt design"],
    "tool calling": ["tool calling", "function calling", "tool use", "tool-use"],
    "chrome devtools": ["chrome devtools", "chrome developer tools", "devtools"],
    "generative ai": ["generative ai", "genai", "gen ai", "gen-ai"],
}

SKILL_DISPLAY: dict[str, str] = {
    "python": "Python",
    "fastapi": "FastAPI",
    "django": "Django",
    "flask": "Flask",
    "sql": "SQL",
    "postgresql": "PostgreSQL",
    "mysql": "MySQL",
    "mongodb": "MongoDB",
    "redis": "Redis",
    "docker": "Docker",
    "kubernetes": "Kubernetes",
    "aws": "AWS",
    "gcp": "GCP",
    "azure": "Azure",
    "airflow": "Airflow",
    "kafka": "Kafka",
    "spark": "Spark",
    "dbt": "dbt",
    "rest apis": "REST APIs",
    "graphql": "GraphQL",
    "pytest": "pytest",
    "git": "Git",
    "linux": "Linux",
    "javascript": "JavaScript",
    "typescript": "TypeScript",
    "react": "React",
    "node.js": "Node.js",
    "java": "Java",
    "go": "Go",
    "rust": "Rust",
    "c++": "C++",
    "c#": "C#",
    "machine learning": "Machine Learning",
    "pytorch": "PyTorch",
    "tensorflow": "TensorFlow",
    "scikit-learn": "scikit-learn",
    "nlp": "NLP",
    "llm": "LLM",
    "terraform": "Terraform",
    "ci/cd": "CI/CD",
    "express.js": "Express.js",
    "next.js": "Next.js",
    "tailwind css": "Tailwind CSS",
    "jwt": "JWT",
    "mcp": "MCP",
    "openai api": "OpenAI API",
    "puppeteer": "Puppeteer",
    "web scraping": "Web Scraping",
    "ai agents": "AI Agents",
    "prompt engineering": "Prompt Engineering",
    "tool calling": "Tool Calling",
    "chrome devtools": "Chrome DevTools",
    "generative ai": "Generative AI",
}

PROFILE_KEYS = (
    "name",
    "summary",
    "location",
    "work_authorization",
    "years_experience",
    "target_titles",
    "skills",
    "experience",
    "projects",
    "education",
    "certifications",
    "awards",
)


def _term_in_text(text_lower: str, term: str) -> bool:
    term = term.strip().lower()
    if not term:
        return False
    pattern = r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])"
    return re.search(pattern, text_lower) is not None


def _mentions_skill(text_lower: str, skill: str) -> bool:
    key = skill.strip().lower()
    aliases = SKILL_ALIASES.get(key, [key])
    return any(_term_in_text(text_lower, alias) for alias in aliases)


def _display(skill: str) -> str:
    key = skill.strip().lower()
    return SKILL_DISPLAY.get(key, skill.strip())


def profile_subset(profile: dict) -> dict:
    return {
        key: profile[key]
        for key in PROFILE_KEYS
        if key in profile and profile[key] not in (None, "", [], {})
    }


def heuristic_score(job: dict, profile: dict, filters: dict | None = None) -> ScoreResult:
    filters = filters or {}
    title = str(job.get("title") or "")
    title_lower = title.lower()
    location = str(job.get("location") or "")
    location_lower = location.lower()
    text_lower = f"{title}\n{job.get('description') or ''}".lower()

    profile_skills: list[str] = []
    for raw in profile.get("skills") or []:
        skill = str(raw).strip().lower()
        if skill and skill not in profile_skills:
            profile_skills.append(skill)
    profile_skill_set = set(profile_skills)

    matched = [skill for skill in profile_skills if _mentions_skill(text_lower, skill)]
    matched_display = [_display(skill) for skill in matched]

    missing: list[str] = []
    for canonical in SKILL_ALIASES:
        if canonical in profile_skill_set or canonical in matched:
            continue
        if _mentions_skill(text_lower, canonical):
            missing.append(_display(canonical))
    missing = missing[:10]

    skill_points = min(50.0, 50.0 * len(matched) / 8.0)

    targets = [
        str(t).strip().lower()
        for t in (profile.get("target_titles") or [])
        if str(t).strip()
    ]
    if any(target in title_lower for target in targets):
        title_points = 25.0
    elif any(
        keyword in title_lower
        for keyword in ("engineer", "developer", "data scientist", "software", "analyst")
    ):
        title_points = 12.0
    else:
        title_points = 0.0

    allowed_locations = [
        str(item).strip().lower()
        for item in (filters.get("allowed_locations") or [])
        if str(item).strip()
    ]
    if not allowed_locations and profile.get("location"):
        allowed_locations = [str(profile["location"]).split(",")[0].strip().lower()]
    allow_remote = bool(filters.get("allow_remote", True))
    is_remote = bool(job.get("remote")) or "remote" in location_lower
    if location_lower and ((allow_remote and is_remote) or any(a in location_lower for a in allowed_locations)):
        location_points = 10.0
    elif not location_lower:
        location_points = 5.0
    else:
        location_points = 0.0

    years = profile.get("years_experience")
    senior_penalty = 0.0
    try:
        years_num = float(years) if years is not None else None
    except (TypeError, ValueError):
        years_num = None
    if years_num is not None and years_num < 5 and "senior" in title_lower:
        senior_penalty = 8.0

    total = skill_points + title_points + location_points + 5.0 - senior_penalty
    score = max(0, min(100, int(round(total))))

    reason_parts = [
        f"Offline heuristic: {len(matched)} profile skill(s) matched",
        f"title fit {int(title_points)}/25",
        f"location fit {int(location_points)}/10",
    ]
    if senior_penalty:
        reason_parts.append(f"senior title vs {years_num:g} yrs experience")
    if filters.get("min_score") is not None:
        reason_parts.append(f"cutoff {filters['min_score']}")

    return ScoreResult(
        score=score,
        matched_skills=matched_display[:12],
        missing_skills=missing,
        reason="; ".join(reason_parts) + ".",
        scorer="heuristic",
    )


def score_with_llm(client: NvidiaClient, job: dict, profile: dict) -> tuple[ScoreResult, ChatUsage]:
    profile_text = yaml.safe_dump(
        profile_subset(profile),
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )
    user = build_score_user(profile_text, job)
    result, usage = client.chat_structured(SCORE_SYSTEM, user, ScoreResult, max_tokens=700)
    result.scorer = "nvidia"
    return result, usage


def score_jobs(
    conn,
    profile: dict,
    filters: dict | None = None,
    *,
    limit: int = 50,
    offline: bool = False,
) -> dict:
    rows = db.list_jobs(conn, status="new", limit=limit)
    client: NvidiaClient | None = None
    if not offline:
        try:
            client = NvidiaClient()
        except LLMError as exc:
            if rows:
                print(f"[score] NVIDIA not available ({exc}); using offline heuristic")
    results: list[dict] = []
    score_updates: list[tuple[int, int, str]] = []
    for row in rows:
        job = dict(row)
        result: ScoreResult | None = None
        if client is not None:
            try:
                result, usage = score_with_llm(client, job, profile)
                db.log_llm_call(
                    conn,
                    job_id=row["id"],
                    purpose="score",
                    model=usage.model,
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                )
            except LLMError as exc:
                err_text = str(exc)
                if "401" in err_text or "403" in err_text or "unauthorized" in err_text.lower():
                    print(
                        f"[score] NVIDIA auth error ({err_text}); "
                        "disabling LLM for remaining jobs and using offline heuristic"
                    )
                    client = None
                else:
                    print(f"[score] job #{row['id']} LLM error ({err_text}); using heuristic")
                result = None
        if result is None:
            result = heuristic_score(job, profile, filters)
        score_updates.append((int(row["id"]), int(result.score), result.model_dump_json()))
        results.append(
            {
                "id": row["id"],
                "title": row["title"],
                "company": row["company"],
                "score": result.score,
                "scorer": result.scorer,
            }
        )
    if score_updates:
        db.bulk_save_scores(conn, score_updates)
    remaining = conn.execute("SELECT COUNT(*) AS c FROM jobs WHERE status = 'new'").fetchone()["c"]
    return {"scored": len(results), "remaining_new": int(remaining), "results": results}
