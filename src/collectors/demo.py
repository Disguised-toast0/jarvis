from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.models import Job

_DEMO_SPECS = [
    {
        "title": "Backend Engineer (Python)",
        "company": "Nimbus Labs",
        "location": "Bengaluru, India",
        "remote": False,
        "days_ago": 2,
        "description": """
        Nimbus Labs is hiring a Backend Engineer to build the billing and
        payments APIs behind our SaaS platform.

        What you will do:
        - Design and ship Python services and REST APIs with FastAPI.
        - Own PostgreSQL schemas, migrations and Redis caching.
        - Package services with Docker and run them on AWS.
        - Write pytest suites and review code in Git on Linux workstations.

        What we look for:
        - 2-4 years of backend engineering experience.
        - Strong Python, SQL and PostgreSQL fundamentals.
        - Hands-on experience with FastAPI, Docker, AWS and REST APIs.
        - Comfort with Git, Linux and automated testing.
        """,
    },
    {
        "title": "Senior Software Engineer, Data Platform",
        "company": "Orbit Analytics",
        "location": "Remote - India",
        "remote": True,
        "days_ago": 4,
        "description": """
        Orbit Analytics is building a self-serve data platform. You will design
        reliable batch and streaming pipelines and the APIs that expose them.

        Requirements:
        - 5+ years of software or data engineering experience with Python.
        - Production experience with SQL, PostgreSQL, Airflow and Kafka.
        - Comfort operating services with Docker and Kubernetes on AWS.
        - Strong testing habits with pytest and Git-based code review on Linux.

        Nice to have: dbt, Spark, Terraform.
        """,
    },
    {
        "title": "Data Engineer",
        "company": "Cobalt Health",
        "location": "Hyderabad, India",
        "remote": False,
        "days_ago": 7,
        "description": """
        Cobalt Health is looking for a Data Engineer to build clinical data
        pipelines on AWS.

        Responsibilities:
        - Build Airflow DAGs that ingest and model data in PostgreSQL.
        - Stream events through Kafka into downstream analytics tables.
        - Write Python utilities and SQL transformations, with pytest coverage.
        - Containerise jobs with Docker and manage code with Git.

        You should have 2+ years of data engineering experience with Python,
        SQL, Airflow, Kafka and AWS.
        """,
    },
    {
        "title": "Machine Learning Engineer",
        "company": "Lumen AI",
        "location": "Bengaluru, India (Remote)",
        "remote": True,
        "days_ago": 1,
        "description": """
        Lumen AI builds document understanding workflows for finance teams.
        As an early ML Engineer you will take models from notebook to service.

        What we expect:
        - Strong Python and FastAPI skills for serving model endpoints.
        - Experience with Docker, Kubernetes, Linux and AWS deployments.
        - Working knowledge of PostgreSQL, pytest and clean Git workflows.
        - Familiarity with PyTorch, scikit-learn, NLP and LLM evaluation.

        This is an applied role: half the work is data and evaluation, half is
        production engineering.
        """,
    },
    {
        "title": "Frontend Engineer (React)",
        "company": "Pixelforge",
        "location": "Remote",
        "remote": True,
        "days_ago": 3,
        "description": """
        Pixelforge is hiring a Frontend Engineer to own our design system and
        customer dashboard.

        Requirements:
        - 2+ years building production web apps with React and TypeScript.
        - Solid JavaScript, HTML and CSS fundamentals.
        - Experience consuming REST APIs and using Git in a team workflow.
        - Familiarity with Node.js tooling and component testing.

        Bonus: accessibility auditing and design tooling experience.
        """,
    },
    {
        "title": "Platform Engineer (Go)",
        "company": "Kite Systems",
        "location": "Remote",
        "remote": True,
        "days_ago": 5,
        "description": """
        Kite Systems runs a multi-tenant platform and needs a Platform Engineer
        to improve reliability and developer experience.

        Requirements:
        - 2+ years of infrastructure or platform engineering experience.
        - Production Go services and tooling.
        - Kubernetes, Docker, Linux and AWS operations.
        - Infrastructure as code with Terraform and CI/CD pipelines.
        - PostgreSQL and Redis for stateful workloads.
        """,
    },
    {
        "title": "Senior Rust Engineer",
        "company": "Fermion Systems",
        "location": "Berlin, Germany",
        "remote": False,
        "days_ago": 6,
        "description": """
        Fermion Systems is building a high-throughput ledger in Rust.

        Requirements:
        - 5+ years of systems programming with Rust.
        - Strong knowledge of distributed systems, Kafka and PostgreSQL.
        - Experience with Docker, Kubernetes and Linux internals.
        - On-site in Berlin three days per week.
        """,
    },
    {
        "title": "Sales Manager",
        "company": "Brightline",
        "location": "Bengaluru, India",
        "remote": False,
        "days_ago": 5,
        "description": """
        Brightline is looking for a Sales Manager to lead a team of account
        executives selling our analytics product to mid-market companies.

        You will own pipeline generation, forecasting and quarterly targets.
        Experience with CRM tools and B2B SaaS sales is required.
        """,
    },
    {
        "title": "Software Engineering Intern",
        "company": "Nimbus Labs",
        "location": "Bengaluru, India",
        "remote": False,
        "days_ago": 10,
        "description": """
        Six-month internship for students or recent graduates. You will work
        with a mentor on Python scripts, pytest tests and small FastAPI
        endpoints. Familiarity with Git and SQL is a plus.
        """,
    },
    {
        "title": "Backend Developer",
        "company": "Legacy Corp",
        "location": "Bengaluru, India",
        "remote": False,
        "days_ago": 70,
        "description": """
        Legacy Corp is looking for a Backend Developer with Python, FastAPI,
        PostgreSQL, Redis, Docker and AWS experience. This posting was opened
        several months ago and is being kept for reference.
        """,
    },
    {
        "title": "Backend Engineer",
        "company": "Demo Scam Corp",
        "location": "Bengaluru, India",
        "remote": False,
        "days_ago": 2,
        "description": """
        Demo Scam Corp is a placeholder company on the blocklist. It lists
        Python, FastAPI, SQL, Docker and AWS skills to look like a good match.
        """,
    },
]


def demo_jobs(now: datetime | None = None) -> list[Job]:
    now = now or datetime.now(timezone.utc)
    jobs: list[Job] = []
    for index, spec in enumerate(_DEMO_SPECS, start=1):
        posted_at = (now - timedelta(days=int(spec["days_ago"]))).isoformat(timespec="seconds")
        jobs.append(
            Job(
                source="demo",
                source_id=f"demo-{index}",
                url=f"https://jobs.example.com/demo/{index}",
                company=spec["company"],
                title=spec["title"],
                location=spec["location"],
                remote=bool(spec["remote"]),
                posted_at=posted_at,
                description=spec["description"].strip(),
            )
        )
    return jobs
