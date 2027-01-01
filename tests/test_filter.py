from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import db
from src.models import Job
from src.pipeline import filter as filter_pipeline

FILTERS = {
    "max_age_days": 45,
    "allow_remote": True,
    "allowed_locations": ["bengaluru", "remote", "india"],
    "include_title_patterns": ["engineer", "developer"],
    "exclude_title_patterns": ["intern", "manager"],
    "blocked_companies": ["Bad Co"],
}


def make_job_dict(**overrides) -> dict:
    base = {
        "title": "Backend Engineer",
        "company": "Good Co",
        "location": "Bengaluru, India",
        "remote": False,
        "posted_at": datetime.now(timezone.utc).isoformat(),
        "description": "Python FastAPI",
    }
    base.update(overrides)
    return base


class EvaluateTest(unittest.TestCase):
    def test_passes_matching_job(self) -> None:
        ok, reason = filter_pipeline.evaluate(make_job_dict(), FILTERS)
        self.assertTrue(ok)
        self.assertIsNone(reason)

    def test_blocks_company(self) -> None:
        ok, reason = filter_pipeline.evaluate(
            make_job_dict(company="Bad Co Labs"), FILTERS
        )
        self.assertFalse(ok)
        self.assertIn("blocked company", reason or "")

    def test_excludes_title(self) -> None:
        ok, reason = filter_pipeline.evaluate(
            make_job_dict(title="Sales Manager"), FILTERS
        )
        self.assertFalse(ok)
        self.assertIn("excluded title pattern", reason or "")

    def test_rejects_old_job(self) -> None:
        old = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
        ok, reason = filter_pipeline.evaluate(
            make_job_dict(posted_at=old), FILTERS
        )
        self.assertFalse(ok)
        self.assertIn("older than 45 days", reason or "")

    def test_recent_job_passes_age_check(self) -> None:
        recent = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        ok, _ = filter_pipeline.evaluate(make_job_dict(posted_at=recent), FILTERS)
        self.assertTrue(ok)

    def test_location_mismatch(self) -> None:
        ok, reason = filter_pipeline.evaluate(
            make_job_dict(location="Berlin, Germany", remote=False), FILTERS
        )
        self.assertFalse(ok)
        self.assertIn("location mismatch", reason or "")

    def test_remote_passes_any_location(self) -> None:
        ok, _ = filter_pipeline.evaluate(
            make_job_dict(location="Berlin, Germany", remote=True), FILTERS
        )
        self.assertTrue(ok)

    def test_unknown_location_passes(self) -> None:
        ok, _ = filter_pipeline.evaluate(
            make_job_dict(location="", remote=False), FILTERS
        )
        self.assertTrue(ok)

    def test_title_not_matching_include_patterns(self) -> None:
        ok, reason = filter_pipeline.evaluate(
            make_job_dict(title="Accountant"), FILTERS
        )
        self.assertFalse(ok)
        self.assertIn("title does not match", reason or "")


class RunFilterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conn = db.get_conn(Path(self.tmp.name) / "jobs.db")
        self.addCleanup(self.conn.close)
        now = datetime.now(timezone.utc).isoformat()
        old = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
        jobs = [
            Job(
                source="test",
                source_id="good",
                url="https://example.com/good",
                company="Good Co",
                title="Backend Engineer",
                location="Bengaluru, India",
                posted_at=now,
                description="Python",
            ),
            Job(
                source="test",
                source_id="bad-title",
                url="https://example.com/bad-title",
                company="Good Co",
                title="Sales Manager",
                location="Bengaluru, India",
                posted_at=now,
                description="Sales",
            ),
            Job(
                source="test",
                source_id="old",
                url="https://example.com/old",
                company="Good Co",
                title="Backend Developer",
                location="Bengaluru, India",
                posted_at=old,
                description="Python",
            ),
        ]
        for job in jobs:
            self.assertTrue(db.insert_job(self.conn, job))

    def test_run_filter_updates_statuses(self) -> None:
        result = filter_pipeline.run_filter(self.conn, FILTERS)
        self.assertEqual(result["passed"], 1)
        self.assertEqual(result["rejected"], 2)
        self.assertIn("excluded title pattern", result["reasons"])
        self.assertIn("older than 45 days", result["reasons"])

        rows = {row["source_id"]: row for row in db.list_jobs(self.conn)}
        self.assertEqual(rows["good"]["status"], "new")
        self.assertEqual(rows["bad-title"]["status"], "filtered")
        self.assertIn("excluded title pattern", rows["bad-title"]["reject_reason"])
        self.assertEqual(rows["old"]["status"], "filtered")
        self.assertIn("older than 45 days", rows["old"]["reject_reason"])


if __name__ == "__main__":
    unittest.main()
