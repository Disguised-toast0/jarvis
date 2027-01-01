from __future__ import annotations

from typing import Iterable

from src import db
from src.models import Job


def persist_new_jobs(conn, jobs: Iterable[Job]) -> dict[str, int]:
    inserted, duplicates = db.bulk_insert_jobs(conn, jobs)
    return {"inserted": inserted, "duplicates": duplicates}
