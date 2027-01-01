from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.collectors import greenhouse, html_to_text


class FakeResponse:
    def __init__(self, status_code: int = 200, payload: object | None = None) -> None:
        self.status_code = status_code
        self.payload = payload

    def json(self) -> object:
        return self.payload


def load_fixture() -> dict:
    path = Path(__file__).parent / "fixtures" / "greenhouse_response.json"
    return json.loads(path.read_text(encoding="utf-8"))


class HtmlToTextTest(unittest.TestCase):
    def test_plain_html(self) -> None:
        text = html_to_text("<p>Hello <b>world</b></p><ul><li>One</li><li>Two</li></ul>")
        self.assertIn("Hello world", text)
        self.assertIn("- One", text)
        self.assertIn("- Two", text)
        self.assertNotIn("<p>", text)

    def test_escaped_greenhouse_html(self) -> None:
        text = html_to_text(
            "&lt;div&gt;&lt;p&gt;Need &lt;strong&gt;Python&lt;/strong&gt;.&lt;/p&gt;"
            "&lt;ul&gt;&lt;li&gt;Docker &amp;amp; AWS&lt;/li&gt;&lt;/ul&gt;&lt;/div&gt;"
        )
        self.assertIn("Need Python.", text)
        self.assertIn("- Docker & AWS", text)
        self.assertNotIn("&lt;", text)
        self.assertNotIn("<div>", text)

    def test_empty(self) -> None:
        self.assertEqual(html_to_text(""), "")
        self.assertEqual(html_to_text(None), "")


class FetchJobsTest(unittest.TestCase):
    @patch("src.collectors.greenhouse.httpx.get")
    def test_fetch_jobs_parses_fixture(self, mock_get) -> None:
        mock_get.return_value = FakeResponse(200, load_fixture())
        jobs = greenhouse.fetch_jobs("acme", "Acme Corp", limit=2)

        self.assertEqual(mock_get.call_count, 1)
        args, kwargs = mock_get.call_args
        self.assertIn("/boards/acme/jobs", args[0])
        self.assertEqual(kwargs["params"], {"content": "true"})
        self.assertEqual(len(jobs), 2)

        first = jobs[0]
        self.assertEqual(first.source, "greenhouse")
        self.assertEqual(first.source_id, "12345")
        self.assertEqual(first.url, "https://boards.greenhouse.io/acme/jobs/12345")
        self.assertEqual(first.company, "Acme Corp")
        self.assertEqual(first.title, "Backend Engineer (Python)")
        self.assertEqual(first.location, "Remote - India")
        self.assertTrue(first.remote)
        self.assertEqual(first.posted_at, "2026-12-20T10:30:00-05:00")
        self.assertIn("We need Python and FastAPI.", first.description)
        self.assertIn("- SQL", first.description)
        self.assertIn("- Docker & AWS", first.description)
        self.assertNotIn("&lt;", first.description)

        second = jobs[1]
        self.assertEqual(second.source_id, "67890")
        self.assertEqual(second.posted_at, "2026-11-01T08:00:00-05:00")
        self.assertFalse(bool(second.remote))

    @patch("src.collectors.greenhouse.httpx.get")
    def test_limit_is_applied(self, mock_get) -> None:
        mock_get.return_value = FakeResponse(200, load_fixture())
        jobs = greenhouse.fetch_jobs("acme", limit=1)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].company, "acme")

    @patch("src.collectors.greenhouse.httpx.get")
    def test_http_error_raises_collector_error(self, mock_get) -> None:
        mock_get.return_value = FakeResponse(404, {})
        with self.assertRaises(greenhouse.CollectorError) as ctx:
            greenhouse.fetch_jobs("missing")
        self.assertIn("404", str(ctx.exception))

    @patch("src.collectors.greenhouse.httpx.get")
    def test_network_error_raises_collector_error(self, mock_get) -> None:
        mock_get.side_effect = httpx.ConnectError("boom")
        with self.assertRaises(greenhouse.CollectorError):
            greenhouse.fetch_jobs("acme")

    @patch("src.collectors.greenhouse.httpx.get")
    def test_invalid_json_raises_collector_error(self, mock_get) -> None:
        class BadJson(FakeResponse):
            def json(self):
                raise ValueError("bad")

        mock_get.return_value = BadJson(200)
        with self.assertRaises(greenhouse.CollectorError):
            greenhouse.fetch_jobs("acme")

    def test_invalid_token_never_calls_network(self) -> None:
        with self.assertRaises(greenhouse.CollectorError):
            greenhouse.fetch_jobs("bad token!")
        with self.assertRaises(greenhouse.CollectorError):
            greenhouse.fetch_jobs("")


if __name__ == "__main__":
    unittest.main()
