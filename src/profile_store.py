from __future__ import annotations

import io
import os
from pathlib import Path

import yaml
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
MAX_RESUME_BYTES = 10 * 1024 * 1024


class ProfileStoreError(ValueError):
    pass


def profile_path(root: Path | None = None) -> Path:
    return (Path(root) if root is not None else ROOT) / "config" / "profile.yaml"


def load_profile(path: Path | None = None) -> dict:
    target = Path(path) if path is not None else profile_path()
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ProfileStoreError(f"could not read {target}: {exc}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ProfileStoreError(f"invalid YAML in {target}: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ProfileStoreError(f"{target} must contain a YAML mapping")
    return data


def save_profile(profile: dict, path: Path | None = None) -> None:
    if not isinstance(profile, dict):
        raise ProfileStoreError("profile must be a mapping")
    target = Path(path) if path is not None else profile_path()
    try:
        text = yaml.safe_dump(
            profile,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
            width=1000,
        )
    except yaml.YAMLError as exc:
        raise ProfileStoreError(f"could not serialize profile: {exc}") from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    try:
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, target)
    except OSError as exc:
        try:
            temp.unlink()
        except OSError:
            pass
        raise ProfileStoreError(f"could not write {target}: {exc}") from exc


def resolve_resume_path(raw: object, root: Path | None = None) -> Path:
    root_path = (Path(root) if root is not None else ROOT).resolve()
    text = str(raw or "data/resume.pdf").strip() or "data/resume.pdf"
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = root_path / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root_path)
    except ValueError as exc:
        raise ProfileStoreError("resume_path must stay inside the project folder") from exc
    if resolved.suffix.lower() != ".pdf":
        raise ProfileStoreError("resume_path must end with .pdf")
    return resolved


def save_resume(
    data: bytes,
    profile: dict,
    root: Path | None = None,
    *,
    max_bytes: int = MAX_RESUME_BYTES,
) -> dict:
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ProfileStoreError("resume file is empty")
    if len(data) > max_bytes:
        limit_mb = max_bytes / (1024 * 1024)
        raise ProfileStoreError(f"resume is too large (max {limit_mb:g} MB)")
    if b"%PDF-" not in bytes(data[:1024]):
        raise ProfileStoreError("file does not look like a PDF")
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = len(reader.pages)
    except Exception as exc:
        raise ProfileStoreError("file could not be read as a PDF") from exc
    if pages < 1:
        raise ProfileStoreError("PDF has no readable pages")
    root_path = (Path(root) if root is not None else ROOT).resolve()
    target = resolve_resume_path((profile or {}).get("resume_path"), root_path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".upload.tmp")
        temp.write_bytes(bytes(data))
        os.replace(temp, target)
    except OSError as exc:
        raise ProfileStoreError(f"could not save resume: {exc}") from exc
    return {"path": target, "pages": pages, "bytes": len(data)}
