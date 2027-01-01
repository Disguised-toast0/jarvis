from __future__ import annotations

from typing import Iterable

from src import db
from src.models import Job


def persist_new_jobs(conn, jobs: Iterable[Job]) -> dict[str, int]:
    inserted = 0
    duplicates = 0
    for job in jobs:
        if db.insert_job(conn, job):
            inserted += 1
        else:
            duplicates += 1
    return {"inserted": inserted, "duplicates": duplicates}
