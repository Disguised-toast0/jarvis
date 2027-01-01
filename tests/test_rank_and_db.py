from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import db
from src.models import Job, ScoreResult, Status
from src.pipeline import rank


class RankAndDbTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "jobs.db"

    def test_migration_preserves_existing_rows_and_adds_new_columns(self) -> None:
        legacy = sqlite3.connect(str(self.db_path))
        legacy.execute(
            """
            CREATE TABLE jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                source_id TEXT NOT NULL,
                url TEXT NOT NULL UNIQUE,
                company TEXT NOT NULL,
                title TEXT NOT NULL,
                location TEXT NOT NULL DEFAULT '',
                remote INTEGER,
                salary TEXT,
                posted_at TEXT,
                description TEXT NOT NULL DEFAULT '',
                content_hash TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'new',
                reject_reason TEXT,
                score INTEGER,
                score_json TEXT,
                UNIQUE(source, source_id)
            )
            """
        )
        legacy.execute(
            """
            INSERT INTO jobs (source, source_id, url, company, title, location, content_hash, fetched_at, status)
            VALUES ('greenhouse', '1', 'https://example.com/1', 'Stripe', 'Backend Engineer', 'Hyderabad, India', 'h1', '2027-01-01T00:00:00+00:00', 'scored')
            """
        )
        legacy.commit()
        legacy.close()

        conn = db.get_conn(self.db_path)
        try:
            row = db.get_job(conn, 1)
            self.assertIsNotNone(row)
            self.assertEqual(row["company"], "Stripe")
            self.assertEqual(row["company_tier"], "other")
            self.assertEqual(row["priority_score"], 0)
            self.assertIsNone(row["apply_url"])
            self.assertIsNone(row["company_url"])
            self.assertIsNone(row["company_rating"])
            self.assertIsNone(row["applied_at"])
        finally:
            conn.close()

    def test_insert_filter_sort_and_mark_applied(self) -> None:
        conn = db.get_conn(self.db_path)
        try:
            now = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
            fresh = (now - timedelta(days=1)).isoformat(timespec="seconds")
            old = (now - timedelta(days=10)).isoformat(timespec="seconds")

            db.insert_job(
                conn,
                Job(
                    source="greenhouse",
                    source_id="mnc-1",
                    url="https://jobs.example.com/mnc-1",
                    apply_url="https://boards.greenhouse.io/microsoft/jobs/1",
                    company_url="https://microsoft.com",
                    company="Microsoft",
                    company_rating=4.4,
                    title="Software Engineer",
                    location="Hyderabad, India",
                    salary="25 LPA",
                    posted_at=fresh,
                ),
            )
            db.insert_job(
                conn,
                Job(
                    source="naukri",
                    source_id="startup-1",
                    url="https://naukri.com/job/startup-1",
                    company="Groww",
                    company_rating=4.0,
                    title="Backend Engineer",
                    location="Bengaluru, India",
                    posted_at=old,
                ),
            )
            db.insert_job(
                conn,
                Job(
                    source="linkedin",
                    source_id="other-1",
                    url="https://linkedin.com/jobs/other-1",
                    company="Local Co",
                    title="Developer",
                    location="Pune, India",
                    posted_at=old,
                ),
            )

            # Give identical role scores so tier + bonuses determine ordering.
            for job_id in (1, 2, 3):
                db.save_score(conn, job_id, ScoreResult(score=80, scorer="heuristic"))

            companies_cfg = {
                "companies": [{"name": "Groww", "source": "greenhouse", "tier": "startup"}]
            }
            stats = rank.rank_jobs(conn, companies_config=companies_cfg, now=now)
            self.assertEqual(stats, {"updated": 3, "mnc": 1, "startup": 1, "other": 1})

            ordered = db.list_jobs(conn, status=Status.SCORED, sort_by="priority")
            self.assertEqual([r["company"] for r in ordered], ["Microsoft", "Groww", "Local Co"])

            hyd = db.list_jobs(conn, location="hyderabad")
            self.assertEqual(len(hyd), 1)
            self.assertEqual(hyd[0]["apply_url"], "https://boards.greenhouse.io/microsoft/jobs/1")

            applied_at = db.mark_applied(conn, 1)
            self.assertTrue(applied_at)
            job = db.get_job(conn, 1)
            self.assertEqual(job["status"], "applied")
            self.assertEqual(job["applied_at"], applied_at)
        finally:
            conn.close()

    def test_priority_score_bonuses(self) -> None:
        now = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
        base_mnc = rank.compute_priority_score(
            {"company": "Google", "score": 80},
            company_tier="mnc",
            now=now,
        )
        rich_mnc = rank.compute_priority_score(
            {
                "company": "Google",
                "score": 80,
                "company_rating": 4.5,
                "apply_url": "https://careers.google.com/1",
                "salary": "30 LPA",
                "posted_at": (now - timedelta(hours=12)).isoformat(),
            },
            company_tier="mnc",
            now=now,
        )
        self.assertEqual(base_mnc, 30 + 48)
        self.assertGreater(rich_mnc, base_mnc)
        self.assertEqual(rich_mnc, 30 + 48 + 7 + 5 + 4 + 5)

    def test_classify_company_tier_overrides(self) -> None:
        lookup = rank.build_tier_lookup(
            companies_config={"companies": [{"name": "Acme Corp", "tier": "startup"}]},
            search_config={"mnc_companies": ["MegaTech"], "startup_companies": ["Stripe"]},
        )
        self.assertEqual(rank.classify_company_tier("Acme Corp", tier_lookup=lookup), "startup")
        self.assertEqual(rank.classify_company_tier("MegaTech India", tier_lookup=lookup), "mnc")
        self.assertEqual(rank.classify_company_tier("Stripe", tier_lookup=lookup), "startup")
        self.assertEqual(rank.classify_company_tier("Unknown Studio", tier_lookup=lookup), "other")


if __name__ == "__main__":
    unittest.main()
