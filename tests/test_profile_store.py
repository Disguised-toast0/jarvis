from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path

import yaml
from pypdf import PdfWriter

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import profile_store


def make_pdf(pages: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class ProfileStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_save_and_load_roundtrip_preserves_order_and_unicode(self) -> None:
        profile = {
            "name": "Piyush Koundal",
            "email": "piyushk2325@gmail.com",
            "summary": "Builds AI-agent workflows — résumé ready.",
            "target_titles": ["Software Engineer", "AI Engineer"],
            "experience": [
                {
                    "company": "GlobalLogic",
                    "title": "Associate Software Engineer",
                    "end": "present",
                    "bullets": ["Built crawlers", "Cut time by 75%"],
                }
            ],
        }
        path = self.root / "config" / "profile.yaml"
        profile_store.save_profile(profile, path)
        self.assertTrue(path.exists())
        self.assertEqual(profile_store.load_profile(path), profile)
        first_line = path.read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(first_line, "name: Piyush Koundal")
        self.assertEqual(yaml.safe_load(path.read_text(encoding="utf-8")), profile)

    def test_load_defaults_and_errors(self) -> None:
        missing = self.root / "nope.yaml"
        self.assertEqual(profile_store.load_profile(missing), {})
        bad = self.root / "bad.yaml"
        bad.write_text("name: [unclosed\n", encoding="utf-8")
        with self.assertRaises(profile_store.ProfileStoreError):
            profile_store.load_profile(bad)
        not_mapping = self.root / "list.yaml"
        not_mapping.write_text("- one\n- two\n", encoding="utf-8")
        with self.assertRaises(profile_store.ProfileStoreError):
            profile_store.load_profile(not_mapping)

    def test_resolve_resume_path_relative_absolute_and_escapes(self) -> None:
        self.assertEqual(
            profile_store.resolve_resume_path("data/resume.pdf", self.root),
            (self.root / "data" / "resume.pdf").resolve(),
        )
        self.assertEqual(
            profile_store.resolve_resume_path("", self.root),
            (self.root / "data" / "resume.pdf").resolve(),
        )
        absolute = self.root / "docs" / "cv.pdf"
        self.assertEqual(
            profile_store.resolve_resume_path(str(absolute), self.root),
            absolute.resolve(),
        )
        for bad in ("../outside.pdf", "/tmp/outside.pdf", "data/resume.txt"):
            with self.subTest(bad=bad):
                with self.assertRaises(profile_store.ProfileStoreError):
                    profile_store.resolve_resume_path(bad, self.root)

    def test_save_resume_replaces_atomically(self) -> None:
        target = self.root / "data" / "resume.pdf"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(make_pdf(1))
        new_pdf = make_pdf(2)
        info = profile_store.save_resume(
            new_pdf, {"resume_path": "data/resume.pdf"}, root=self.root
        )
        self.assertEqual(info["path"], target.resolve())
        self.assertEqual(info["pages"], 2)
        self.assertEqual(info["bytes"], len(new_pdf))
        self.assertEqual(target.read_bytes(), new_pdf)
        self.assertFalse((target.parent / "resume.pdf.upload.tmp").exists())

        profile_store.save_resume(
            make_pdf(1), {"resume_path": "docs/cv.pdf"}, root=self.root
        )
        self.assertEqual((self.root / "docs" / "cv.pdf").read_bytes(), make_pdf(1))

    def test_save_resume_rejects_bad_input_without_touching_current_file(self) -> None:
        target = self.root / "data" / "resume.pdf"
        target.parent.mkdir(parents=True, exist_ok=True)
        original = make_pdf(1)
        target.write_bytes(original)
        cases = [
            (b"", "empty"),
            (b"not a pdf at all", "PDF"),
            (b"%PDF-1.4 broken", "PDF"),
            (make_pdf(1), "too large"),
        ]
        for data, message in cases:
            with self.subTest(message=message):
                with self.assertRaises(profile_store.ProfileStoreError) as ctx:
                    profile_store.save_resume(
                        data,
                        {"resume_path": "data/resume.pdf"},
                        root=self.root,
                        max_bytes=20 if message == "too large" else profile_store.MAX_RESUME_BYTES,
                    )
                self.assertIn(message, str(ctx.exception))
                self.assertEqual(target.read_bytes(), original)

        with self.assertRaises(profile_store.ProfileStoreError):
            profile_store.save_resume(
                make_pdf(1), {"resume_path": "../escape.pdf"}, root=self.root
            )


if __name__ == "__main__":
    unittest.main()
