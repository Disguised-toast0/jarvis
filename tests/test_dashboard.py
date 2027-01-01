from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st
import yaml
from pypdf import PdfWriter
from streamlit.testing.v1 import AppTest

from src import db, profile_store
from src.collectors import demo
from src.models import Status
from src.pipeline import filter as filter_pipeline, score as score_pipeline


class DashboardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "jobs.db"
        conn = db.get_conn(self.db_path)
        for job in demo.demo_jobs():
            db.insert_job(conn, job)
        filters = yaml.safe_load(
            (ROOT / "tests" / "fixtures" / "demo_filters.yaml").read_text(encoding="utf-8")
        )
        profile = yaml.safe_load(
            (ROOT / "tests" / "fixtures" / "demo_profile.yaml").read_text(encoding="utf-8")
        )
        filter_pipeline.run_filter(conn, filters)
        score_pipeline.score_jobs(conn, profile, filters, offline=True)
        conn.close()
        self.env = patch.dict(os.environ, {"JOB_APPLIER_DB": str(self.db_path)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_dashboard_renders_and_marks_applied_and_skips(self) -> None:
        at = AppTest.from_file(str(ROOT / "dashboard" / "app.py"), default_timeout=30)
        at.run()
        self.assertEqual(len(at.exception), 0)
        self.assertEqual(
            [tab.label for tab in at.tabs],
            ["Pending", "Applied", "Filtered & skipped", "Profile"],
        )
        metrics = {metric.label: metric.value for metric in at.metric}
        self.assertEqual(metrics["Total jobs"], "11")
        self.assertEqual(metrics["Pending"], "6")
        self.assertEqual(metrics["Applied"], "0")
        self.assertEqual(metrics["Filtered"], "5")

        apply_buttons = [b for b in at.button if b.key == "apply_1"]
        self.assertEqual(len(apply_buttons), 1)
        apply_buttons[0].click().run()
        self.assertEqual(len(at.exception), 0)

        conn = db.get_conn(self.db_path)
        try:
            job = db.get_job(conn, 1)
            self.assertEqual(job["status"], "applied")
            self.assertTrue(job["applied_at"])
        finally:
            conn.close()

        metrics_after = {metric.label: metric.value for metric in at.metric}
        self.assertEqual(metrics_after["Applied"], "1")
        self.assertEqual(metrics_after["Pending"], "5")
        self.assertFalse([b for b in at.button if b.key == "apply_1"])

        skip_buttons = [b for b in at.button if b.key == "skip_2"]
        self.assertEqual(len(skip_buttons), 1)
        skip_buttons[0].click().run()
        self.assertEqual(len(at.exception), 0)
        conn = db.get_conn(self.db_path)
        try:
            self.assertEqual(db.get_job(conn, 2)["status"], "skipped")
        finally:
            conn.close()

    def test_scrape_now_button_warns_without_github_config(self) -> None:
        st.cache_resource.clear()
        self.addCleanup(st.cache_resource.clear)
        with patch.dict(os.environ, {"GITHUB_TOKEN": "", "GITHUB_REPO": ""}):
            at = AppTest.from_file(str(ROOT / "dashboard" / "app.py"), default_timeout=30)
            at.run()
            self.assertEqual(len(at.exception), 0)
            scrape_btn = [b for b in at.button if b.key == "scrape_now"][0]
            scrape_btn.click().run()
            self.assertEqual(len(at.exception), 0)
            self.assertTrue(any("GITHUB_TOKEN" in w.value for w in at.warning))


def make_pdf(pages: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def sample_profile() -> dict:
    return {
        "name": "Test User",
        "email": "test@example.com",
        "phone": "+91 90000 00000",
        "location": "Noida, India",
        "links": {
            "linkedin": "https://www.linkedin.com/in/test-user",
            "github": "https://github.com/test-user",
            "portfolio": "",
        },
        "work_authorization": "Authorized to work in India",
        "resume_path": "data/resume.pdf",
        "summary": "Backend engineer building automation workflows.",
        "years_experience": 1.1,
        "target_titles": ["Software Engineer", "AI Engineer"],
        "skills": ["python", "sql", "node.js"],
        "experience": [
            {
                "company": "Acme",
                "title": "Software Engineer",
                "location": "Gurugram, India",
                "start": "2025-11",
                "end": "present",
                "bullets": ["Built crawlers", "Automated triage"],
            }
        ],
        "projects": [{"name": "Bot", "description": "Discord code bot."}],
        "education": [
            {
                "degree": "B.Tech in Computer Science",
                "institution": "Demo Institute",
                "year": "2025",
                "score": "CGPA 8.0/10",
            }
        ],
        "awards": ["Quarterly Award"],
        "certifications": ["Generative AI for Software Development, IBM"],
        "standard_answers": {
            "notice_period": "30 days",
            "expected_salary": "6-7 LPA+",
            "why_this_role": "I like building reliable automation.",
        },
        "never_answer": ["criminal", "demographic"],
    }


class ProfileTabTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir(parents=True, exist_ok=True)
        (self.root / "data").mkdir(parents=True, exist_ok=True)
        self.profile = sample_profile()
        profile_store.save_profile(
            self.profile, self.root / "config" / "profile.yaml"
        )
        self.old_pdf = make_pdf(1)
        (self.root / "data" / "resume.pdf").write_bytes(self.old_pdf)
        env = patch.dict(os.environ, {"JOB_APPLIER_DB": str(self.root / "jobs.db")})
        env.start()
        self.addCleanup(env.stop)
        root_patch = patch.object(profile_store, "ROOT", self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)

    def test_profile_tab_renders_all_fields_and_saves_edits(self) -> None:
        at = AppTest.from_file(str(ROOT / "dashboard" / "app.py"), default_timeout=30)
        at.run()
        self.assertEqual(len(at.exception), 0)
        self.assertIn("Profile", [tab.label for tab in at.tabs])

        text_inputs = {w.key: w for w in at.text_input}
        text_areas = {w.key: w for w in at.text_area}
        numbers = {w.key: w for w in at.number_input}
        for key in (
            "profile_0_name",
            "profile_0_email",
            "profile_0_phone",
            "profile_0_location",
            "profile_0_work_authorization",
            "profile_0_linkedin",
            "profile_0_github",
            "profile_0_portfolio",
            "profile_0_exp_company_0",
            "profile_0_exp_title_0",
            "profile_0_exp_location_0",
            "profile_0_exp_start_0",
            "profile_0_exp_end_0",
            "profile_0_proj_name_0",
            "profile_0_edu_degree_0",
            "profile_0_edu_institution_0",
            "profile_0_edu_year_0",
            "profile_0_edu_score_0",
            "profile_0_answer_notice_period",
            "profile_0_answer_expected_salary",
        ):
            self.assertIn(key, text_inputs)
        for key in (
            "profile_0_summary",
            "profile_0_target_titles",
            "profile_0_skills",
            "profile_0_exp_bullets_0",
            "profile_0_proj_description_0",
            "profile_0_awards",
            "profile_0_certifications",
            "profile_0_answer_why_this_role",
            "profile_0_never_answer",
        ):
            self.assertIn(key, text_areas)
        self.assertEqual(text_inputs["profile_0_name"].value, "Test User")
        self.assertEqual(text_inputs["profile_0_email"].value, "test@example.com")
        self.assertEqual(text_inputs["profile_0_location"].value, "Noida, India")
        self.assertEqual(text_inputs["profile_0_exp_company_0"].value, "Acme")
        self.assertEqual(
            text_inputs["profile_0_answer_notice_period"].value, "30 days"
        )
        self.assertIn("Software Engineer", text_areas["profile_0_target_titles"].value)
        self.assertIn("python", text_areas["profile_0_skills"].value)
        self.assertIn("Built crawlers", text_areas["profile_0_exp_bullets_0"].value)
        self.assertAlmostEqual(float(numbers["profile_0_years_experience"].value), 1.1)
        self.assertEqual(
            text_inputs["profile_0_github"].value, "https://github.com/test-user"
        )

        text_inputs["profile_0_name"].set_value("Edited User")
        text_inputs["profile_0_phone"].set_value("+91 91111 11111")
        text_areas["profile_0_skills"].set_value("python\nsql\nnode.js\ndocker")
        text_inputs["profile_0_exp_new_company"].set_value("NewCo")
        text_inputs["profile_0_exp_new_title"].set_value("AI Engineer")
        text_areas["profile_0_exp_new_bullets"].set_value(
            "Built AI workflows\nCut latency"
        )
        text_inputs["profile_0_answer_notice_period"].set_value("15 days")
        text_areas["profile_0_target_titles"].set_value(
            "Software Engineer\nAI Engineer\nForward Deployed Engineer"
        )
        save_button = [b for b in at.button if b.key == "profile_0_save"][0]
        save_button.click().run()
        self.assertEqual(len(at.exception), 0)
        self.assertTrue(
            any("Profile saved" in s.value for s in at.success),
            [s.value for s in at.success],
        )

        saved = profile_store.load_profile(self.root / "config" / "profile.yaml")
        self.assertEqual(saved["name"], "Edited User")
        self.assertEqual(saved["phone"], "+91 91111 11111")
        self.assertEqual(saved["skills"], ["python", "sql", "node.js", "docker"])
        self.assertEqual(
            saved["target_titles"],
            ["Software Engineer", "AI Engineer", "Forward Deployed Engineer"],
        )
        self.assertEqual(saved["standard_answers"]["notice_period"], "15 days")
        self.assertEqual(saved["standard_answers"]["expected_salary"], "6-7 LPA+")
        self.assertEqual(len(saved["experience"]), 2)
        self.assertEqual(saved["experience"][1]["company"], "NewCo")
        self.assertEqual(saved["experience"][1]["title"], "AI Engineer")
        self.assertEqual(
            saved["experience"][1]["bullets"],
            ["Built AI workflows", "Cut latency"],
        )
        self.assertEqual(saved["resume_path"], "data/resume.pdf")
        self.assertEqual(saved["links"]["github"], "https://github.com/test-user")

        latest_inputs = {w.key: w for w in at.text_input}
        self.assertEqual(latest_inputs["profile_1_name"].value, "Edited User")

    def test_profile_tab_can_remove_entries_on_save(self) -> None:
        at = AppTest.from_file(str(ROOT / "dashboard" / "app.py"), default_timeout=30)
        at.run()
        at.checkbox(key="profile_0_proj_remove_0").check()
        at.checkbox(key="profile_0_exp_remove_0").check()
        at.button(key="profile_0_save").click().run()
        self.assertEqual(len(at.exception), 0)
        saved = profile_store.load_profile(self.root / "config" / "profile.yaml")
        self.assertEqual(saved["projects"], [])
        self.assertEqual(saved["experience"], [])

    def test_resume_upload_replaces_file_and_rejects_bad_pdf(self) -> None:
        at = AppTest.from_file(str(ROOT / "dashboard" / "app.py"), default_timeout=30)
        at.run()
        self.assertEqual(len(at.exception), 0)
        uploader = [w for w in at.file_uploader if w.key == "resume_upload"][0]
        upload_button = [b for b in at.button if b.key == "resume_upload_button"][0]
        self.assertTrue(upload_button.disabled)
        self.assertTrue([d for d in at.download_button if d.key == "resume_download"])

        new_pdf = make_pdf(2)
        uploader.upload("new_resume.pdf", new_pdf, "application/pdf")
        at.run()
        upload_button = [b for b in at.button if b.key == "resume_upload_button"][0]
        self.assertFalse(upload_button.disabled)
        upload_button.click().run()
        self.assertEqual(len(at.exception), 0)
        self.assertTrue(
            any("new_resume.pdf" in s.value and "2 page(s)" in s.value for s in at.success),
            [s.value for s in at.success],
        )
        self.assertEqual((self.root / "data" / "resume.pdf").read_bytes(), new_pdf)

        uploader = [w for w in at.file_uploader if w.key == "resume_upload"][0]
        uploader.upload("broken.pdf", b"this is not a pdf", "application/pdf")
        at.run()
        [b for b in at.button if b.key == "resume_upload_button"][0].click().run()
        self.assertEqual(len(at.exception), 0)
        self.assertTrue(
            any("Resume not replaced" in e.value for e in at.error),
            [e.value for e in at.error],
        )
        self.assertEqual((self.root / "data" / "resume.pdf").read_bytes(), new_pdf)


if __name__ == "__main__":
    unittest.main()
