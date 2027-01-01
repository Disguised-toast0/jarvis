from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import db
from src.models import Job, ScoreResult
from src.pipeline import dedupe


def make_job(**overrides) -> Job:
    base = {
        "source": "greenhouse",
        "source_id": "1",
        "url": "https://example.com/1",
        "company": "Nimbus Labs",
        "title": "Backend Engineer",
        "location": "Bengaluru, India",
        "description": "Python",
    }
    base.update(overrides)
    return Job(**base)


class DedupeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conn = db.get_conn(Path(self.tmp.name) / "jobs.db")
        self.addCleanup(self.conn.close)

    def test_same_source_id_is_duplicate(self) -> None:
        self.assertTrue(db.insert_job(self.conn, make_job()))
        duplicate = make_job(
            url="https://example.com/1-mirror",
            title="Another Title",
        )
        self.assertFalse(db.insert_job(self.conn, duplicate))

    def test_same_url_is_duplicate(self) -> None:
        self.assertTrue(db.insert_job(self.conn, make_job()))
        duplicate = make_job(source="lever", source_id="999", title="Different Title")
        self.assertFalse(db.insert_job(self.conn, duplicate))

    def test_content_hash_matches_across_sources(self) -> None:
        self.assertTrue(db.insert_job(self.conn, make_job()))
        duplicate = make_job(
            source="lever",
            source_id="abc",
            url="https://example.com/other",
            company="  nimbus  labs! ",
            title="Backend   Engineer!",
            location="Bengaluru India",
        )
        self.assertEqual(duplicate.content_hash, make_job().content_hash)
        self.assertFalse(db.insert_job(self.conn, duplicate))

    def test_distinct_jobs_both_inserted(self) -> None:
        self.assertTrue(db.insert_job(self.conn, make_job()))
        other = make_job(
            source_id="2",
            url="https://example.com/2",
            title="Data Engineer",
        )
        self.assertTrue(db.insert_job(self.conn, other))

    def test_persist_new_jobs_counts(self) -> None:
        jobs = [
            make_job(),
            make_job(source_id="2", url="https://example.com/2", title="Data Engineer"),
            make_job(source_id="3", url="https://example.com/3", title="Backend Engineer"),
        ]
        result = dedupe.persist_new_jobs(self.conn, jobs)
        self.assertEqual(result, {"inserted": 2, "duplicates": 1})


class StatusTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conn = db.get_conn(Path(self.tmp.name) / "jobs.db")
        self.addCleanup(self.conn.close)
        self.assertTrue(db.insert_job(self.conn, make_job()))
        self.job_id = db.list_jobs(self.conn)[0]["id"]

    def test_invalid_transition_rejected(self) -> None:
        with self.assertRaises(ValueError):
            db.set_status(self.conn, self.job_id, "applied")
        self.assertEqual(db.get_job(self.conn, self.job_id)["status"], "new")

    def test_score_and_approval_flow(self) -> None:
        result = ScoreResult(
            score=84,
            matched_skills=["Python"],
            missing_skills=[],
            reason="good fit",
            scorer="heuristic",
        )
        db.save_score(self.conn, self.job_id, result)
        row = db.get_job(self.conn, self.job_id)
        self.assertEqual(row["status"], "scored")
        self.assertEqual(row["score"], 84)
        self.assertIn('"scorer":"heuristic"', row["score_json"])

        db.set_status(self.conn, self.job_id, "approved")
        self.assertEqual(db.get_job(self.conn, self.job_id)["status"], "approved")
        with self.assertRaises(ValueError):
            db.set_status(self.conn, self.job_id, "interview")

    def test_filtered_job_cannot_be_scored(self) -> None:
        db.set_status(self.conn, self.job_id, "filtered", reject_reason="old")
        row = db.get_job(self.conn, self.job_id)
        self.assertEqual(row["reject_reason"], "old")
        with self.assertRaises(ValueError):
            db.save_score(
                self.conn,
                self.job_id,
                ScoreResult(score=50, reason="test"),
            )


if __name__ == "__main__":
    unittest.main()
