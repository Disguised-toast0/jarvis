from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import db
from src.collectors import email_alerts
from src.collectors.email_alerts import ImapConfig


def make_email(
    *,
    subject: str = "Job alert",
    html: str = "",
    plain: str | None = None,
    sender: str = "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>",
    date: str = "Mon, 21 Dec 2026 09:30:00 +0000",
) -> bytes:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = "piyushk2325@gmail.com"
    msg["Date"] = date
    if html:
        msg.set_content(plain if plain is not None else "Please view this email in HTML.")
        msg.add_alternative(html, subtype="html")
    else:
        msg.set_content(plain or "")
    return msg.as_bytes()


LINKEDIN_HTML = """
<html><body>
  <h2>Jobs you may be interested in</h2>
  <a href="https://www.linkedin.com/comm/jobs/view/3921847561/?trackingId=abc%2B123&amp;refId=xyz">View job: Backend Engineer at Acme Corp</a>
  <a href="https://www.linkedin.com/jobs/view/backend-engineer-4111222333?currentJobId=4111222333">AI Engineer at Beta Labs</a>
  <a href="https://www.linkedin.com/redir/redirect?url=https%3A%2F%2Fwww.linkedin.com%2Fjobs%2Fview%2F3987654321%3Futm_source%3Demail&amp;trk=abc">View job: Forward Deployed Engineer at Gamma AI</a>
  <a href="https://www.linkedin.com/jobs/view/3921847561/?trackingId=xyz">View job</a>
  <a href="https://www.linkedin.com/help/linkedin/answer/123">Help</a>
</body></html>
"""

NAUKRI_HTML = """
<html><body>
  <a href="https://www.naukri.com/job-listings-software-engineer-noida-123456789?src=jobseeker&amp;sid=1&amp;xp=2">Software Engineer at Nimbus Systems</a>
  <a href="https://www.naukri.com/click?url=https%3A%2F%2Fwww.naukri.com%2Fjob-listings-ai-engineer-pune-987654321%3FjobId%3D987654321%26src%3Djobseeker&amp;id=abc">GenAI Engineer at Kite Labs</a>
  <a href="https://www.naukri.com/jobapi/v3/search?noOfResults=20">View all jobs</a>
</body></html>
"""


class ParseAlertEmailTest(unittest.TestCase):
    def test_linkedin_alert_extracts_and_dedupes_links(self) -> None:
        raw = make_email(
            subject="3 new jobs for you",
            html=LINKEDIN_HTML,
            plain="View this email in HTML.",
        )
        jobs = email_alerts.parse_alert_email(raw)
        self.assertEqual(len(jobs), 3)

        first, second, third = jobs
        self.assertEqual(first.source, "linkedin_alert")
        self.assertEqual(first.source_id, "3921847561")
        self.assertEqual(first.url, "https://www.linkedin.com/jobs/view/3921847561")
        self.assertEqual(first.title, "Backend Engineer")
        self.assertEqual(first.company, "Acme Corp")
        self.assertEqual(first.location, "")
        self.assertIsNone(first.remote)
        self.assertEqual(first.posted_at, "2026-12-21T09:30:00+00:00")
        self.assertIn("LinkedIn job alert email", first.description)
        self.assertIn("3 new jobs for you", first.description)

        self.assertEqual(second.source_id, "4111222333")
        self.assertEqual(second.title, "AI Engineer")
        self.assertEqual(second.company, "Beta Labs")
        self.assertEqual(second.url, "https://www.linkedin.com/jobs/view/4111222333")

        self.assertEqual(third.source_id, "3987654321")
        self.assertEqual(third.title, "Forward Deployed Engineer")
        self.assertEqual(third.company, "Gamma AI")
        self.assertEqual(third.url, "https://www.linkedin.com/jobs/view/3987654321")

    def test_naukri_alert_unwraps_trackers_and_job_ids(self) -> None:
        raw = make_email(
            subject="Jobs matching your profile",
            html=NAUKRI_HTML,
            sender="Naukri <alerts@naukri.com>",
        )
        jobs = email_alerts.parse_alert_email(raw)
        self.assertEqual(len(jobs), 2)

        first, second = jobs
        self.assertEqual(first.source, "naukri_alert")
        self.assertEqual(first.source_id, "123456789")
        self.assertEqual(
            first.url,
            "https://www.naukri.com/job-listings-software-engineer-noida-123456789",
        )
        self.assertEqual(first.title, "Software Engineer")
        self.assertEqual(first.company, "Nimbus Systems")

        self.assertEqual(second.source_id, "987654321")
        self.assertEqual(
            second.url,
            "https://www.naukri.com/job-listings-ai-engineer-pune-987654321?jobId=987654321",
        )
        self.assertEqual(second.title, "GenAI Engineer")
        self.assertEqual(second.company, "Kite Labs")

    def test_generic_anchor_uses_fallback_then_upgrades(self) -> None:
        html = """
        <a href="https://www.linkedin.com/redir/redirect?url=https%3A%2F%2Fwww.linkedin.com%2Fjobs%2Fview%2F4555666777%3Fref%3Demail&amp;trk=1">View job</a>
        """
        jobs = email_alerts.parse_alert_email(make_email(html=html))
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].source_id, "4555666777")
        self.assertEqual(jobs[0].title, "LinkedIn job alert")
        self.assertEqual(jobs[0].company, "LinkedIn alert")

        upgraded_html = """
        <a href="https://www.linkedin.com/jobs/view/4555666777">View job</a>
        <a href="https://www.linkedin.com/jobs/view/4555666777/?trackingId=1">Data Engineer at Orbit Data</a>
        """
        jobs = email_alerts.parse_alert_email(make_email(html=upgraded_html))
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Data Engineer")
        self.assertEqual(jobs[0].company, "Orbit Data")

    def test_plain_text_naukri_link(self) -> None:
        raw = make_email(
            plain="New job: https://www.naukri.com/job-listings-backend-developer-bengaluru-556677889?src=jobseeker",
            sender="Naukri <alerts@naukri.com>",
        )
        jobs = email_alerts.parse_alert_email(raw)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].source, "naukri_alert")
        self.assertEqual(jobs[0].source_id, "556677889")
        self.assertEqual(jobs[0].title, "Naukri job alert")
        self.assertEqual(jobs[0].company, "Naukri alert")
        self.assertEqual(
            jobs[0].url,
            "https://www.naukri.com/job-listings-backend-developer-bengaluru-556677889",
        )

    def test_non_job_email_returns_no_jobs(self) -> None:
        raw = make_email(
            subject="Weekly newsletter",
            html='<a href="https://example.com/article">Read more</a>'
            '<a href="https://www.linkedin.com/help/">Help</a>',
            sender="news@example.com",
        )
        self.assertEqual(email_alerts.parse_alert_email(raw), [])

    def test_parse_job_link_misc(self) -> None:
        self.assertIsNone(email_alerts.parse_job_link("https://example.com/jobs/12345"))
        self.assertIsNone(email_alerts.parse_job_link("not a url"))
        self.assertEqual(
            email_alerts.parse_job_link(
                "https://www.linkedin.com/jobs/search/?currentJobId=4555666777"
            ),
            (
                "linkedin_alert",
                "4555666777",
                "https://www.linkedin.com/jobs/view/4555666777",
            ),
        )

    def test_real_linkedin_digest_cards_extract_company_and_location(self) -> None:
        html = """
        <html><body>
          <a href="https://www.linkedin.com/comm/jobs/view/4454269616/?trackingId=abc">
            <table>
              <tr>
                <td><a href="https://www.linkedin.com/comm/jobs/view/4454269616/"><img alt="Qualcomm"></a></td>
                <td><a href="https://www.linkedin.com/comm/jobs/view/4454269616/">AI Engineer</a></td>
              </tr>
              <tr><td colspan="2">Qualcomm · Bengaluru Actively recruiting</td></tr>
            </table>
          </a>
          <a href="https://www.linkedin.com/comm/jobs/view/4437122147/">
            <table>
              <tr><td><img alt="Bain &amp; Company"></td><td>Associate- PEG (AI Solutions Engineer)</td></tr>
              <tr><td colspan="2">Bain &amp; Company · Gurugram (Hybrid) 1 company alum</td></tr>
            </table>
          </a>
        </body></html>
        """
        jobs = email_alerts.parse_alert_email(make_email(html=html))
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].source_id, "4454269616")
        self.assertEqual(jobs[0].title, "AI Engineer")
        self.assertEqual(jobs[0].company, "Qualcomm")
        self.assertEqual(jobs[0].location, "Bengaluru")
        self.assertIsNone(jobs[0].remote)
        self.assertEqual(jobs[1].source_id, "4437122147")
        self.assertEqual(jobs[1].title, "Associate- PEG (AI Solutions Engineer)")
        self.assertEqual(jobs[1].company, "Bain & Company")
        self.assertEqual(jobs[1].location, "Gurugram (Hybrid)")
        self.assertFalse(jobs[1].remote)

    def test_linkedin_facet_cards_split_title_company_and_salary(self) -> None:
        html = """
        <html><body>
          <a href="https://www.linkedin.com/comm/jobs/view/4504024247/">
            <table>
              <tr><td>Software Engineer (Fullstack)</td></tr>
              <tr><td>Jobgether · India (Remote)</td></tr>
              <tr><td>Easy Apply</td></tr>
            </table>
          </a>
          <a href="https://www.linkedin.com/comm/jobs/view/4501466114/">
            <table>
              <tr><td>Full Stack Developer</td></tr>
              <tr><td>Deservely Technologies · India (Remote) ₹2.5M-₹3M / year</td></tr>
              <tr><td>Easy Apply</td></tr>
            </table>
          </a>
        </body></html>
        """
        jobs = email_alerts.parse_alert_email(make_email(html=html))
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Software Engineer (Fullstack)")
        self.assertEqual(jobs[0].company, "Jobgether")
        self.assertEqual(jobs[0].location, "India (Remote)")
        self.assertTrue(jobs[0].remote)
        self.assertEqual(jobs[1].title, "Full Stack Developer")
        self.assertEqual(jobs[1].company, "Deservely Technologies")
        self.assertEqual(jobs[1].location, "India (Remote)")
        self.assertTrue(jobs[1].remote)

    def test_naukri_recommendation_anchor_lines_extract_company_and_location(self) -> None:
        html = """
        <a href="https://www.naukri.com/job-listings-Senior-Full-Stack-Developer-Net-Connect-Bengaluru-0-to-0-081226053031?xp=1">
          <table>
            <tr><td>Senior Full-Stack Developer</td><td>Net Connect</td></tr>
            <tr><td>0 - 0 yrs</td><td>Bengaluru</td></tr>
          </table>
        </a>
        """
        jobs = email_alerts.parse_alert_email(
            make_email(html=html, sender="Naukri <recommendationnc@naukri.com>")
        )
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].source_id, "081226053031")
        self.assertEqual(jobs[0].title, "Senior Full-Stack Developer")
        self.assertEqual(jobs[0].company, "Net Connect")
        self.assertEqual(jobs[0].location, "Bengaluru")

    def test_naukri_jd_alert_gets_stable_id_and_company_location(self) -> None:
        href = (
            "https://www.naukri.com/jd?xp=1&src=ssa20261221&xid=20261221^gm^273462224"
            "&uid=273462224&alertId="
        )
        html = f"""
        <a href="{href}">
          <table>
            <tr><td>I</td><td><a href="{href}">Software Developer</a></td></tr>
            <tr><td>Info Edge</td><td>3.7</td><td>Greater Noida</td></tr>
          </table>
        </a>
        """
        jobs = email_alerts.parse_alert_email(
            make_email(html=html, sender="Naukri <naukrialerts@naukri.com>")
        )
        self.assertEqual(len(jobs), 1)
        self.assertTrue(jobs[0].source_id.startswith("jd-"))
        self.assertEqual(len(jobs[0].source_id), 19)
        self.assertEqual(jobs[0].title, "Software Developer")
        self.assertEqual(jobs[0].company, "Info Edge")
        self.assertEqual(jobs[0].location, "Greater Noida")
        self.assertIn("/jd?", jobs[0].url)
        again = email_alerts.parse_alert_email(
            make_email(html=html, sender="Naukri <naukrialerts@naukri.com>")
        )
        self.assertEqual(again[0].source_id, jobs[0].source_id)


class CollectAlertEmailsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conn = db.get_conn(Path(self.tmp.name) / "jobs.db")
        self.addCleanup(self.conn.close)
        self.config = ImapConfig(
            user="test@example.com",
            password="app-password",
            mailbox="job-alerts",
        )
        self.linkedin_raw = make_email(subject="LinkedIn alerts", html=LINKEDIN_HTML)
        self.naukri_raw = make_email(
            subject="Naukri alerts",
            html=NAUKRI_HTML,
            sender="Naukri <alerts@naukri.com>",
        )
        self.newsletter_raw = make_email(
            subject="Newsletter",
            html='<a href="https://example.com/news">Read more</a>',
            sender="news@example.com",
        )

    def test_not_configured_raises_without_fetching(self) -> None:
        with patch.object(email_alerts, "fetch_raw_emails") as fetch:
            with self.assertRaises(email_alerts.EmailCollectorError):
                email_alerts.collect_alert_emails(
                    self.conn, config=ImapConfig(user="", password="")
                )
        fetch.assert_not_called()
        self.assertFalse(email_alerts.is_configured(ImapConfig(user="x", password="")))
        self.assertTrue(email_alerts.is_configured(self.config))

    def test_collect_inserts_and_marks_emails_then_skips_seen(self) -> None:
        raws = [("10", self.linkedin_raw), ("11", self.naukri_raw), ("12", self.newsletter_raw)]
        with patch.object(email_alerts, "fetch_raw_emails", return_value=raws) as fetch:
            stats = email_alerts.collect_alert_emails(self.conn, config=self.config)
        fetch.assert_called_once_with(self.config)
        self.assertEqual(
            stats,
            {
                "emails_scanned": 3,
                "emails_skipped": 0,
                "emails_new": 3,
                "jobs_found": 5,
                "inserted": 5,
                "duplicates": 0,
                "no_jobs": 1,
            },
        )
        rows = db.list_jobs(self.conn, status="new")
        self.assertEqual(len(rows), 5)
        self.assertEqual(sum(1 for r in rows if r["source"] == "linkedin_alert"), 3)
        self.assertEqual(sum(1 for r in rows if r["source"] == "naukri_alert"), 2)
        self.assertEqual(db.email_processing_stats(self.conn), {"emails": 3, "jobs": 5})

        processed = self.conn.execute(
            "SELECT mailbox, uid, sender, job_count FROM processed_emails ORDER BY uid"
        ).fetchall()
        self.assertEqual([(r["mailbox"], r["uid"], r["job_count"]) for r in processed], [
            ("job-alerts", "10", 3),
            ("job-alerts", "11", 2),
            ("job-alerts", "12", 0),
        ])
        self.assertEqual(processed[0]["sender"], "jobalerts-noreply@linkedin.com")

        with patch.object(email_alerts, "fetch_raw_emails", return_value=raws):
            stats_again = email_alerts.collect_alert_emails(self.conn, config=self.config)
        self.assertEqual(
            stats_again,
            {
                "emails_scanned": 3,
                "emails_skipped": 3,
                "emails_new": 0,
                "jobs_found": 0,
                "inserted": 0,
                "duplicates": 0,
                "no_jobs": 0,
            },
        )
        self.assertEqual(len(db.list_jobs(self.conn, status="new")), 5)
        self.assertEqual(db.email_processing_stats(self.conn), {"emails": 3, "jobs": 5})

    def test_new_email_with_duplicate_job_counts_duplicate(self) -> None:
        with patch.object(
            email_alerts,
            "fetch_raw_emails",
            return_value=[("1", self.linkedin_raw)],
        ):
            email_alerts.collect_alert_emails(self.conn, config=self.config)

        html = """
        <a href="https://www.linkedin.com/jobs/view/3921847561/">View job: Backend Engineer at Acme Corp</a>
        <a href="https://www.linkedin.com/jobs/view/4999000111/">Platform Engineer at Delta Co</a>
        """
        new_raw = make_email(subject="More LinkedIn alerts", html=html)
        with patch.object(
            email_alerts,
            "fetch_raw_emails",
            return_value=[("2", new_raw)],
        ):
            stats = email_alerts.collect_alert_emails(self.conn, config=self.config)
        self.assertEqual(stats["emails_new"], 1)
        self.assertEqual(stats["jobs_found"], 2)
        self.assertEqual(stats["inserted"], 1)
        self.assertEqual(stats["duplicates"], 1)
        self.assertEqual(len(db.list_jobs(self.conn)), 4)


class FakeIMAP:
    instances: list["FakeIMAP"] = []

    def __init__(self, host: str, port: int, timeout: float | None = None) -> None:
        self.init_args = (host, port, timeout)
        self.calls: list[tuple] = []
        self.raw_by_uid = {}
        FakeIMAP.instances.append(self)

    def login(self, user: str, password: str):
        self.calls.append(("login", user, password))
        return ("OK", [b"logged in"])

    def select(self, mailbox: str, readonly: bool = False):
        self.calls.append(("select", mailbox, readonly))
        return ("OK", [b"2"])

    def uid(self, command: str, *args):
        self.calls.append(("uid", command) + args)
        if command == "SEARCH":
            return ("OK", [b"10 11 12"])
        if command == "FETCH":
            uid = args[0]
            return ("OK", [(f"1 (UID {uid} BODY[] {{4}}".encode(), b"BODY-" + uid.encode()), b")"])
        return ("OK", [None])

    def logout(self):
        self.calls.append(("logout",))
        return ("BYE", [b"bye"])


class FetchRawEmailsTest(unittest.TestCase):
    def test_fetch_uses_imap_search_and_body_peek(self) -> None:
        FakeIMAP.instances.clear()
        config = ImapConfig(
            user="me@example.com",
            password="app-password",
            mailbox="job alerts",
            since_days=5,
            max_emails=2,
            timeout=12.0,
        )
        with patch.object(
            email_alerts.imaplib, "IMAP4_SSL", side_effect=FakeIMAP
        ):
            messages = email_alerts.fetch_raw_emails(config)
        self.assertEqual(len(FakeIMAP.instances), 1)
        fake = FakeIMAP.instances[0]
        self.assertEqual(fake.init_args, ("imap.gmail.com", 993, 12.0))
        self.assertEqual(messages, [("11", b"BODY-11"), ("12", b"BODY-12")])

        login = [c for c in fake.calls if c[0] == "login"][0]
        self.assertEqual(login, ("login", "me@example.com", "app-password"))
        select = [c for c in fake.calls if c[0] == "select"][0]
        self.assertEqual(select[1], '"job alerts"')
        self.assertTrue(select[2])
        search = [c for c in fake.calls if c[0] == "uid" and c[1] == "SEARCH"][0]
        self.assertEqual(search[2:], (None, "SINCE", search[4]))
        expected_prefix = (datetime.now(timezone.utc) - timedelta(days=5)).strftime("%d-%b")
        self.assertTrue(search[4].startswith(expected_prefix))
        fetches = [c for c in fake.calls if c[0] == "uid" and c[1] == "FETCH"]
        self.assertEqual([f[2] for f in fetches], ["11", "12"])
        self.assertTrue(all(f[3] == "(BODY.PEEK[])" for f in fetches))
        self.assertIn(("logout",), fake.calls)

    def test_search_no_results(self) -> None:
        class EmptyIMAP(FakeIMAP):
            def uid(self, command: str, *args):
                self.calls.append(("uid", command) + args)
                return ("OK", [None])

        EmptyIMAP.instances.clear()
        config = ImapConfig(user="u", password="p")
        with patch.object(email_alerts.imaplib, "IMAP4_SSL", side_effect=EmptyIMAP):
            self.assertEqual(email_alerts.fetch_raw_emails(config), [])
        self.assertIn(("logout",), EmptyIMAP.instances[0].calls)

    def test_fetch_filters_by_alert_senders_and_merges_uids(self) -> None:
        class SenderIMAP(FakeIMAP):
            def uid(self, command: str, *args):
                self.calls.append(("uid", command) + args)
                if command == "SEARCH":
                    sender = args[-1]
                    if sender == "linkedin.com":
                        return ("OK", [b"12 10"])
                    if sender == "naukri.com":
                        return ("OK", [b"11 9"])
                    return ("OK", [None])
                if command == "FETCH":
                    uid = args[0]
                    return (
                        "OK",
                        [(f"1 (UID {uid} BODY[] {{4}}".encode(), b"BODY-" + uid.encode()), b")"],
                    )
                return ("OK", [None])

        SenderIMAP.instances.clear()
        config = ImapConfig(
            user="u@example.com",
            password="app-password",
            senders=("linkedin.com", "naukri.com"),
            max_emails=3,
        )
        with patch.object(email_alerts.imaplib, "IMAP4_SSL", side_effect=SenderIMAP):
            messages = email_alerts.fetch_raw_emails(config)
        self.assertEqual(
            messages,
            [("10", b"BODY-10"), ("11", b"BODY-11"), ("12", b"BODY-12")],
        )
        searches = [c for c in SenderIMAP.instances[0].calls if c[0] == "uid" and c[1] == "SEARCH"]
        self.assertEqual([c[-1] for c in searches], ["linkedin.com", "naukri.com"])
        self.assertTrue(all(c[-2] == "FROM" and c[-4] == "SINCE" for c in searches))


if __name__ == "__main__":
    unittest.main()
