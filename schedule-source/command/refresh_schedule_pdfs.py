#!/usr/bin/env python3
"""Refresh winter schedule PDFs from the two public Google Drive folders."""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SCHEDULE_DIR = ROOT / "Current Schedules"
SYNC_STATE = SCHEDULE_DIR / ".google_drive_schedule_sync.json"
FOLDER_IDS = (
    ("THS Winter Sports Schedules", "1JkZSlIrMZT_gbZLDBHM8s74OuGHMcMS2"),
    ("RBC Winter Sports Schedules", "1pXLToYGrP5of6RbbNsA-iiRrehwX8BGH"),
)
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) TwinsburgScheduleUpdater/1.0"


@dataclass(frozen=True)
class DriveFile:
    file_id: str
    title: str


class FolderListingParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.files: list[DriveFile] = []
        self._entry_id: str | None = None
        self._in_title = False
        self._title_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        classes = set((values.get("class") or "").split())
        if tag == "div" and "flip-entry" in classes:
            entry_id = values.get("id") or ""
            self._entry_id = entry_id.removeprefix("entry-") or None
        elif tag == "div" and "flip-entry-title" in classes and self._entry_id:
            self._in_title = True
            self._title_parts = []

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "div" and self._in_title:
            title = html.unescape("".join(self._title_parts)).strip()
            if self._entry_id and title:
                self.files.append(DriveFile(self._entry_id, title))
            self._in_title = False
            self._title_parts = []


def request_bytes(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read()
    except (urllib.error.URLError, TimeoutError) as error:
        raise RuntimeError(f"Could not download {url}: {error}") from error


def download_pdf(url: str) -> tuple[bytes, datetime]:
    """Download a PDF and return Google's full Last-Modified timestamp."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            last_modified = response.headers.get("Last-Modified")
            if not last_modified:
                raise RuntimeError("Google Drive did not provide a Last-Modified timestamp")
            modified_at = parsedate_to_datetime(last_modified)
            if modified_at.tzinfo is None:
                raise RuntimeError(
                    f"Google Drive returned an invalid Last-Modified timestamp: {last_modified}"
                )
            return response.read(), modified_at
    except (urllib.error.URLError, TimeoutError) as error:
        raise RuntimeError(f"Could not download {url}: {error}") from error


def list_folder(folder_id: str) -> list[DriveFile]:
    url = f"https://drive.google.com/embeddedfolderview?id={folder_id}#list"
    parser = FolderListingParser()
    parser.feed(request_bytes(url).decode("utf-8", errors="replace"))
    if not parser.files:
        raise RuntimeError(f"Google Drive folder {folder_id} did not list any files")
    return parser.files


def schedule_family(name: str) -> str:
    stem = Path(name).stem
    stem = re.sub(r"\s+", " ", stem).strip()
    stem = re.sub(r"\s*\(\d+\)$", "", stem)
    stem = re.sub(
        r"\s+Schedule(?:\s+\d{4}(?:[-–]\d{2,4})?)?_?\s*$", "", stem, flags=re.I
    )
    return stem.casefold()


def destination_for(title: str, existing_pdfs: list[Path]) -> Path:
    family = schedule_family(title)
    matches = [path for path in existing_pdfs if schedule_family(path.name) == family]
    if matches:
        # Keep exactly one active copy per Drive schedule. Prefer the newest
        # existing file; when timestamps tie, prefer a name without the
        # browser-added trailing underscore.
        return max(
            matches,
            key=lambda path: (
                path.stat().st_mtime_ns,
                not bool(re.search(r"_\.pdf$", path.name, re.I)),
                path.name,
            ),
        )
    safe_title = re.sub(r"[/:]", "-", re.sub(r"\s+", " ", title).strip())
    return SCHEDULE_DIR / f"{safe_title}.pdf"


def prior_managed_paths() -> set[Path]:
    if not SYNC_STATE.exists():
        return set()
    try:
        names = json.loads(SYNC_STATE.read_text(encoding="utf-8"))["managed_files"]
        return {SCHEDULE_DIR / Path(name).name for name in names}
    except (KeyError, TypeError, ValueError, OSError) as error:
        raise RuntimeError(f"Could not read sync state {SYNC_STATE.name}: {error}") from error


def validate_pdf(path: Path) -> None:
    data = path.read_bytes()
    if len(data) < 1024 or not data.startswith(b"%PDF-") or b"%%EOF" not in data[-2048:]:
        raise RuntimeError(f"Downloaded file is not a complete PDF: {path.name}")


def refresh() -> int:
    existing_pdfs = list(SCHEDULE_DIR.glob("*.pdf"))
    planned: list[tuple[DriveFile, list[Path], str]] = []
    seen_destinations: set[Path] = set()

    for folder_name, folder_id in FOLDER_IDS:
        files = list_folder(folder_id)
        for drive_file in files:
            destination = destination_for(drive_file.title, existing_pdfs)
            if destination in seen_destinations:
                raise RuntimeError(f"Two Drive files map to {destination.name}")
            seen_destinations.add(destination)
            planned.append((drive_file, [destination], folder_name))

    with tempfile.TemporaryDirectory(prefix="twinsburg-schedules-") as temporary:
        stage = Path(temporary)
        staged: list[tuple[Path, list[Path], str, datetime]] = []
        for index, (drive_file, destinations, folder_name) in enumerate(planned, start=1):
            staged_path = stage / f"{index:02d}.pdf"
            url = (
                "https://drive.usercontent.google.com/download"
                f"?id={drive_file.file_id}&export=download&confirm=t"
            )
            pdf_bytes, modified_at = download_pdf(url)
            staged_path.write_bytes(pdf_bytes)
            validate_pdf(staged_path)
            staged.append((staged_path, destinations, folder_name, modified_at))

        for staged_path, destinations, _folder_name, modified_at in staged:
            for destination in destinations:
                destination.parent.mkdir(parents=True, exist_ok=True)
                candidate = destination.with_name(f".{destination.name}.download")
                shutil.copyfile(staged_path, candidate)
                os.replace(candidate, destination)
                timestamp = modified_at.timestamp()
                os.utime(destination, (timestamp, timestamp))

    current_managed = seen_destinations
    for stale_path in sorted(prior_managed_paths() - current_managed):
        if stale_path.parent == SCHEDULE_DIR and stale_path.suffix.casefold() == ".pdf":
            stale_path.unlink(missing_ok=True)
            print(f"Removed Drive-managed schedule no longer present online: {stale_path.name}")

    state_candidate = SYNC_STATE.with_suffix(".json.tmp")
    state_candidate.write_text(
        json.dumps(
            {"managed_files": sorted(path.name for path in current_managed)},
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    os.replace(state_candidate, SYNC_STATE)

    print(f"Refreshed and validated {len(planned)} schedule PDFs from Google Drive:")
    for _drive_file, destinations, folder_name in planned:
        for destination in destinations:
            local_time = datetime.fromtimestamp(destination.stat().st_mtime).astimezone()
            print(
                f"  {folder_name}: {destination.name} "
                f"(Drive timestamp {local_time:%Y-%m-%d %I:%M:%S %p %Z})"
            )
    return len(planned)


if __name__ == "__main__":
    try:
        refresh()
    except Exception as error:
        raise SystemExit(f"Schedule PDF refresh failed: {error}") from error
