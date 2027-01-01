from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.collectors import ashby, lever, linkedin_scrapling, naukri_scrapling


class _FakeResp:
    def __init__(self, status_code: int, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class LeverCollectorTest(unittest.TestCase):
    def test_fetch_jobs_extracts_apply_url_salary_and_tier(self) -> None:
        payload = [
            {
                "id": "lev-1",
                "text": "Backend Engineer",
                "hostedUrl": "https://jobs.lever.co/acme/lev-1",
                "applyUrl": "https://jobs.lever.co/acme/lev-1/apply",
                "categories": {"location": "Hyderabad, India"},
                "workplaceType": "remote",
                "createdAt": 1735689600000,
                "salaryRange": {"min": 1800000, "max": 2600000, "currency": "INR", "interval": "per-year"},
                "descriptionPlain": "Build Python APIs.",
                "lists": [{"text": "Requirements", "content": "<li>Python</li><li>SQL</li>"}],
            }
        ]
        with patch("src.collectors.lever.httpx.get", return_value=_FakeResp(200, payload)):
            jobs = lever.fetch_jobs("acme", "Acme", tier="startup", limit=10)
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual(job.source, "lever")
        self.assertEqual(job.apply_url, "https://jobs.lever.co/acme/lev-1/apply")
        self.assertEqual(job.company_url, "https://jobs.lever.co/acme")
        self.assertEqual(job.company_tier, "startup")
        self.assertEqual(job.salary, "INR 1800000 - 2600000 (per-year)")
        self.assertTrue(job.remote)
        self.assertIn("Requirements", job.description)


class AshbyCollectorTest(unittest.TestCase):
    def test_fetch_jobs_extracts_apply_url_and_compensation(self) -> None:
        payload = {
            "jobs": [
                {
                    "id": "ash-1",
                    "title": "AI Engineer",
                    "jobUrl": "https://jobs.ashbyhq.com/example/ash-1",
                    "applyUrl": "https://jobs.ashbyhq.com/example/ash-1/application",
                    "location": "Bengaluru, India",
                    "isRemote": False,
                    "publishedAt": "2027-01-01T00:00:00Z",
                    "descriptionPlain": "Build agentic workflows.",
                    "compensation": {"compensationTierSummary": "$80K - $110K"},
                }
            ]
        }
        with patch("src.collectors.ashby.httpx.get", return_value=_FakeResp(200, payload)):
            jobs = ashby.fetch_jobs("example", "Example AI", tier="mnc", limit=10)
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual(job.source, "ashby")
        self.assertEqual(job.apply_url, "https://jobs.ashbyhq.com/example/ash-1/application")
        self.assertEqual(job.company_url, "https://jobs.ashbyhq.com/example")
        self.assertEqual(job.company_tier, "mnc")
        self.assertEqual(job.salary, "$80K - $110K")


class LinkedInScraplingTest(unittest.TestCase):
    def test_parse_search_cards_and_detail(self) -> None:
        search_html = """
        <ul class="jobs-search__results-list">
          <li>
            <div class="base-search-card" data-entity-urn="urn:li:jobPosting:4123456789">
              <a class="base-card__full-link" href="https://in.linkedin.com/jobs/view/software-engineer-at-microsoft-4123456789?trackingId=abc"></a>
              <h3 class="base-search-card__title">Software Engineer</h3>
              <h4 class="base-search-card__subtitle">
                <a class="hidden-nested-link" href="https://www.linkedin.com/company/microsoft?trk=foo">Microsoft</a>
              </h4>
              <span class="job-search-card__location">Hyderabad, Telangana, India</span>
              <time datetime="2027-01-01">Today</time>
            </div>
          </li>
        </ul>
        """
        cards = linkedin_scrapling.parse_search_cards(search_html)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["source_id"], "4123456789")
        self.assertEqual(cards[0]["title"], "Software Engineer")
        self.assertEqual(cards[0]["company"], "Microsoft")
        self.assertEqual(cards[0]["location"], "Hyderabad, Telangana, India")
        self.assertEqual(cards[0]["company_url"], "https://www.linkedin.com/company/microsoft")
        self.assertEqual(cards[0]["posted_at"], "2027-01-01")

        detail_html = """
        <div class="topcard__content-left">
          <a class="topcard__org-name-link" href="https://www.linkedin.com/company/microsoft?trk=bar">Microsoft</a>
        </div>
        <a href="https://www.linkedin.com/redir/redirect?url=https%3A%2F%2Fcareers.microsoft.com%2Fapply%2F123">Apply</a>
        <div class="show-more-less-html__markup"><p>Work on distributed Python services.</p></div>
        <div class="salary compensation__salary">₹20L - ₹35L</div>
        """
        detail = linkedin_scrapling.parse_job_detail(detail_html)
        self.assertEqual(detail["apply_url"], "https://careers.microsoft.com/apply/123")
        self.assertEqual(detail["company_url"], "https://www.linkedin.com/company/microsoft")
        self.assertIn("distributed Python services", detail["description"])
        self.assertEqual(detail["salary"], "₹20L - ₹35L")


class NaukriScraplingTest(unittest.TestCase):
    def test_parse_naukri_cards_extracts_rating_salary_and_links(self) -> None:
        html = """
        <div class="srp-jobtuple-wrapper" data-job-id="123456789012">
          <div class="row1">
            <a class="title" href="https://www.naukri.com/job-listings-backend-engineer-123456789012">Backend Engineer</a>
          </div>
          <div class="row2">
            <a class="comp-name" href="https://www.naukri.com/adobe-jobs">Adobe</a>
            <span class="rating">4.3</span>
          </div>
          <div class="row3">
            <span class="sal-wrap">18-28 Lacs PA</span>
            <span class="locWdth">Hyderabad</span>
          </div>
          <span class="job-desc">Python, FastAPI, AWS microservices.</span>
          <span class="job-post-day">1 Day Ago</span>
        </div>
        """
        cards = naukri_scrapling.parse_search_cards(html)
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual(card["source_id"], "123456789012")
        self.assertEqual(card["company"], "Adobe")
        self.assertAlmostEqual(card["company_rating"], 4.3)
        self.assertEqual(card["salary"], "18-28 Lacs PA")
        self.assertEqual(card["location"], "Hyderabad")
        self.assertEqual(card["company_url"], "https://www.naukri.com/adobe-jobs")
        self.assertEqual(
            naukri_scrapling.build_search_url("AI Engineer", "Hyderabad", page=2),
            "https://www.naukri.com/ai-engineer-jobs-in-hyderabad-2",
        )


if __name__ == "__main__":
    unittest.main()
