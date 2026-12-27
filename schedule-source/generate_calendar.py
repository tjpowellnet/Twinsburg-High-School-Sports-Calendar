#!/usr/bin/env python3
"""Build a combined Apple Calendar-compatible iCalendar feed.

The script reads the text files in tmp/extracted. Those files are produced from
the PDFs in Current Schedules by the existing weekly-report workflow.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent
PDF_DIR = ROOT / "Current Schedules"
SOURCE_DIR = ROOT / "tmp" / "extracted"
SPECIAL_EVENTS = PDF_DIR / "_Special Events.txt"
HOME_LOCATIONS_FILE = PDF_DIR / "_Home Locations.txt"
EVENT_DURATIONS_FILE = PDF_DIR / "_Event Durations.txt"
SCHEDULE_CORRECTIONS_FILE = PDF_DIR / "_Schedule Corrections.json"
REPORT_DIR = ROOT / "Weekly Reports"
OUTPUT = REPORT_DIR / "THS-Sports.ics"
TIMEZONE = "America/New_York"
DEFAULT_HOME_LOCATION = "Twinsburg High School"
UNKNOWN_GOLF_LOCATION = "Unknown"

DATE_RE = re.compile(r"^\s*\*?(\d{1,2}/\d{1,2}/\d{4})\s+(.*)$")
TIME_RE = re.compile(r"\b(\d{1,2}:\d{2}\s*(?:AM|PM)|TBD)\s*$", re.I)


@dataclass(frozen=True)
class Event:
    source: str
    team: str
    date: datetime
    time_text: str
    opponent: str
    away: bool
    duration: timedelta
    location: str = ""
    special: bool = False


def load_pdf_reader():
    """Load pypdf, relaunching with Codex's bundled Python when available."""
    try:
        from pypdf import PdfReader

        return PdfReader
    except ImportError:
        runtimes = sorted(
            (Path.home() / ".cache" / "codex-runtimes").glob(
                "*/dependencies/python/bin/python3"
            ),
            reverse=True,
        )
        if runtimes and os.environ.get("TWINSBURG_PDF_REEXEC") != "1":
            os.environ["TWINSBURG_PDF_REEXEC"] = "1"
            os.execv(str(runtimes[0]), [str(runtimes[0]), *sys.argv])
        raise SystemExit(
            "PDF support is unavailable. Run 'python3 -m pip install pypdf' once, "
            "then rerun this command."
        )


def refresh_extracted_schedules() -> int:
    """Extract every current PDF to text, validating before replacing old text."""
    PdfReader = load_pdf_reader()
    pdfs = sorted(PDF_DIR.glob("*.pdf"))
    if not pdfs:
        raise SystemExit(f"No schedule PDFs found in {PDF_DIR}")
    SOURCE_DIR.mkdir(parents=True, exist_ok=True)

    # Keep the extraction cache synchronized with Current Schedules. Otherwise,
    # deleted schedule PDFs continue contributing stale calendar events.
    current_outputs = {f"{pdf.stem}.txt" for pdf in pdfs}
    for old_text in SOURCE_DIR.glob("*.txt"):
        if old_text.name not in current_outputs:
            old_text.unlink()

    refreshed = 0
    for pdf in pdfs:
        output = SOURCE_DIR / f"{pdf.stem}.txt"
        candidate = output.with_suffix(".txt.tmp")
        try:
            reader = PdfReader(pdf)
            pages = [
                page.extract_text(extraction_mode="layout") or "" for page in reader.pages
            ]
            extracted = "\n\f\n".join(pages).strip() + "\n"
            if not extracted.strip():
                raise ValueError("no readable text was found")
            candidate.write_text(extracted, encoding="utf-8")
            parsed = parse_source(candidate)
            if not parsed:
                raise ValueError("no dated schedule events were found")
            candidate.replace(output)
            refreshed += 1
        except Exception as error:
            candidate.unlink(missing_ok=True)
            if output.exists():
                print(
                    f"Warning: could not refresh {pdf.name} ({error}); "
                    "using its previous extracted text.",
                    file=sys.stderr,
                )
            else:
                raise SystemExit(f"Could not extract {pdf.name}: {error}") from error
    return refreshed


def team_name(path: Path) -> str:
    name = re.sub(r"\s+", " ", path.stem).strip()
    # Finder adds suffixes such as "(1)" when a replacement PDF is downloaded.
    # That suffix is not part of the team name.
    name = re.sub(r"\s*\(\d+\)$", "", name)
    # Winter downloads include a season year and sometimes a trailing underscore.
    return re.sub(r"\s+Schedule(?:\s+\d{4}(?:[-–]\d{2,4})?)?_*\s*$", "", name, flags=re.I)


def source_family(path: Path) -> str:
    """Return a normalized name used to identify replacement schedule copies."""
    return team_name(path).casefold()


def current_sources(paths: list[Path]) -> tuple[list[Path], int]:
    """Choose the newest PDF-backed extraction from each schedule family.

    Google Drive permits identically named files, and macOS appends suffixes
    such as ``(1)`` when both are downloaded. Treat every numbered copy as the
    same schedule family, select the PDF with the newest modification time,
    and report the decision instead of silently adding duplicate events.
    """
    families: dict[str, list[Path]] = {}
    for path in paths:
        families.setdefault(source_family(path), []).append(path)

    selected: list[Path] = []
    ignored = 0
    for family_paths in families.values():
        def pdf_modified(path: Path) -> int:
            pdf = PDF_DIR / f"{path.stem}.pdf"
            return pdf.stat().st_mtime_ns if pdf.exists() else path.stat().st_mtime_ns

        chosen = max(family_paths, key=lambda path: (pdf_modified(path), path.name))
        selected.append(chosen)
        if len(family_paths) > 1:
            ignored += len(family_paths) - 1
            copies = ", ".join(path.name.replace(".txt", ".pdf") for path in sorted(family_paths))
            print(
                f"Warning: duplicate schedule family found ({copies}); "
                f"using newest copy {chosen.name.replace('.txt', '.pdf')} and "
                f"ignoring {len(family_paths) - 1} older copy/copies.",
                file=sys.stderr,
            )
    return sorted(selected), ignored


def parse_event_durations(path: Path) -> tuple[timedelta, dict[str, timedelta]]:
    """Read the user-maintained default and event-type duration rules."""
    if not path.exists():
        raise FileNotFoundError(f"Required event-duration file is missing: {path}")

    text = path.read_text(encoding="utf-8")
    default_match = re.search(
        r"assume all events have a duration\s+(?:of|or)\s+(\d+)\s*min",
        text,
        re.I,
    )
    if not default_match:
        raise ValueError(f"No default duration could be parsed from {path.name}")

    durations: dict[str, timedelta] = {}
    in_table = False
    for raw in text.splitlines():
        if re.search(r"\bevent type\b", raw, re.I) and re.search(r"\bduration\b", raw, re.I):
            in_table = True
            continue
        if not in_table:
            continue
        match = re.fullmatch(r"\s*(.+?)\s+(\d+)\s*min\s*", raw, re.I)
        if match:
            durations[clean_fragment(match.group(1)).lower()] = timedelta(
                minutes=int(match.group(2))
            )
    if not durations:
        raise ValueError(f"No event-type durations could be parsed from {path.name}")
    return timedelta(minutes=int(default_match.group(1))), durations


def configured_duration(team: str, path: Path = EVENT_DURATIONS_FILE) -> timedelta:
    """Return the configured event-type duration, falling back to the file default."""
    default, durations = parse_event_durations(path)
    team_lower = team.lower()
    matches = (name for name in durations if name in team_lower)
    event_type = max(matches, key=len, default=None)
    return durations[event_type] if event_type else default


def clean_fragment(value: str) -> str:
    value = re.sub(r"\s+", " ", value).strip()
    return value.strip(" -")


def parse_source(path: Path) -> list[Event]:
    corrections = (
        json.loads(SCHEDULE_CORRECTIONS_FILE.read_text(encoding="utf-8"))
        if SCHEDULE_CORRECTIONS_FILE.exists() else []
    )
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    starts: list[tuple[int, str, str]] = []
    team = team_name(path)
    for index, line in enumerate(lines):
        # Repair the confirmed school typo before detecting wrapped rows.
        if team == "Boys Freshman Basketball" and re.fullmatch(
            r"\s*12/29/20269\s+Wadsworth\s+3:00\s*PM\s*", line
        ):
            line = line.replace("12/29/20269", "12/29/2026", 1)
        match = DATE_RE.match(line)
        if match:
            starts.append((index, match.group(1), match.group(2)))

    events: list[Event] = []
    for number, (index, date_text, first) in enumerate(starts):
        end = starts[number + 1][0] if number + 1 < len(starts) else len(lines)
        block = [first]
        # Continuation lines carry wrapped opponents, tournament names, courses,
        # and occasional source footnotes. Stop before long footer prose.
        for raw in lines[index + 1 : end]:
            fragment = clean_fragment(raw)
            if not fragment:
                continue
            if fragment.startswith("*") or fragment.lower().startswith(("schedule", "all ")):
                continue
            block.append(fragment)
            if len(block) >= 3:
                break

        time_match = TIME_RE.search(block[0])
        if not time_match:
            # A wrapped time can occasionally land on the next extracted line.
            joined = " ".join(block)
            time_match = TIME_RE.search(joined)
            if not time_match:
                raise ValueError(f"No time found for {date_text} in {path.name}: {joined}")
            opponent = clean_fragment(joined[: time_match.start()])
        else:
            opponent_parts = [clean_fragment(block[0][: time_match.start()]), *block[1:]]
            opponent = clean_fragment(" ".join(part for part in opponent_parts if part))

        location = ""

        # A schedule note following a complete row is not part of its opponent.
        opponent = re.sub(
            r"\s+Sectional Tournament Week of\s+\d{1,2}/+\d{1,2}/\d{4}\s*$",
            "",
            opponent,
            flags=re.I,
        )
        away = bool(re.match(r"^@\s*", opponent))
        opponent = clean_fragment(re.sub(r"^@\s*", "", opponent))

        # Some meet schedules wrap a venue beginning with @ onto the next line.
        # Retain the meet name as the opponent/title and use the trailing text as
        # its location instead of leaving the event home/away ambiguous.
        if "golf" not in team.lower() and " @ " in opponent:
            opponent, location = (clean_fragment(part) for part in opponent.rsplit(" @ ", 1))
            away = True
        time_text = time_match.group(1).upper().replace(" ", "")
        event_date = datetime.strptime(date_text, "%m/%d/%Y")
        if (team == "Boys Freshman Basketball" and date_text == "12/22/2026"
                and away and opponent == "Brecksville-Broadview Heights" and not location):
            location = "Brecksville-Broadview Heights High School"
        # Apply only the exact source value confirmed by the user, so a later
        # school PDF with a different time remains authoritative.
        for correction in corrections:
            if (team == correction["team"]
                    and event_date.strftime("%Y-%m-%d") == correction["date"]
                    and opponent == correction["opponent"]
                    and time_text == correction["original_time"]):
                time_text = correction["corrected_time"]
        events.append(
            Event(
                source=path.name.replace(".txt", ".pdf"),
                team=team,
                date=event_date,
                time_text=time_text,
                opponent=opponent,
                away=away,
                duration=configured_duration(team),
                location=location,
            )
        )
    return events


def parse_special_events(path: Path) -> list[Event]:
    """Parse the tab-separated supplemental events maintained by the user."""
    if not path.exists():
        return []
    events: list[Event] = []
    for line_number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        parts = [part.strip() for part in re.split(r"\t+", raw) if part.strip()]
        if len(parts) != 5 or not re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", parts[0]):
            continue
        date_text, time_text, duration_text, title, location = parts
        duration_match = re.fullmatch(
            r"(\d+(?:\.\d+)?)\s+(Min(?:ute)?s?|Hours?)", duration_text, re.I
        )
        if not duration_match:
            raise ValueError(f"Invalid duration on line {line_number} of {path.name}")
        duration_value = float(duration_match.group(1))
        if duration_match.group(2).lower().startswith("hour"):
            duration_value *= 60
        if not duration_value.is_integer():
            raise ValueError(f"Invalid duration on line {line_number} of {path.name}")
        minutes = int(duration_value)
        location = clean_fragment(location)
        away = location.lower() == "away"
        events.append(
            Event(
                source=path.name,
                team="Special Event",
                date=datetime.strptime(date_text, "%m/%d/%Y"),
                time_text=time_text.upper().replace(" ", ""),
                opponent=clean_fragment(title),
                away=away,
                duration=timedelta(minutes=minutes),
                location=location,
                special=True,
            )
        )
    if path.exists() and not events:
        raise ValueError(f"No dated special events could be parsed from {path.name}")
    return events


def parse_home_locations(path: Path) -> dict[str, str]:
    """Read the user-maintained sport-to-home-location mapping."""
    if not path.exists():
        raise FileNotFoundError(f"Required home-location file is missing: {path}")
    locations: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        parts = [part.strip() for part in re.split(r"\t+|\s{2,}", raw) if part.strip()]
        if len(parts) == 2 and parts[0].lower() not in {"sport", "home event locations by sport"}:
            locations[parts[0].lower()] = parts[1]
    if not locations:
        raise ValueError(f"No sport locations could be parsed from {path.name}")
    return locations


def sport_for_event(event: Event) -> str | None:
    text = f"{event.team} {event.opponent}".lower()
    for sport in ("soccer", "football", "volleyball", "golf", "tennis", "basketball", "bowling", "wrestling"):
        if sport in text:
            return sport
    if "stadium" in text:
        return "football"
    return None


def mapped_home_location(event: Event, locations: dict[str, str]) -> str:
    # Prefer the most specific mapping whose words appear in the event. This
    # lets entries such as "Soccer JV-B" override the general "Soccer" venue
    # even though the schedule title orders the words as "Boys JV-B Soccer".
    event_terms = set(re.findall(r"[a-z0-9]+", f"{event.team} {event.opponent}".lower()))
    matches: list[tuple[int, int, str]] = []
    for key, location in locations.items():
        key_terms = set(re.findall(r"[a-z0-9]+", key.lower()))
        if key_terms and key_terms.issubset(event_terms):
            matches.append((len(key_terms), len(key), location))
    if matches:
        return max(matches)[2]

    sport = sport_for_event(event)
    if sport == "bowling":
        # The school gym is not a bowling venue. Wait for a configured home lane.
        return locations.get(sport, "Unknown")
    return locations.get(sport, DEFAULT_HOME_LOCATION) if sport else DEFAULT_HOME_LOCATION


def escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace(";", "\\;")
        .replace(",", "\\,")
    )


def fold(line: str) -> list[str]:
    """Fold an iCalendar content line at 75 UTF-8 octets."""
    result: list[str] = []
    remaining = line
    first = True
    while len(remaining.encode("utf-8")) > 75:
        limit = 75 if first else 74
        cut = 0
        used = 0
        for char in remaining:
            size = len(char.encode("utf-8"))
            if used + size > limit:
                break
            used += size
            cut += 1
        result.append(("" if first else " ") + remaining[:cut])
        remaining = remaining[cut:]
        first = False
    result.append(("" if first else " ") + remaining)
    return result


def add(lines: list[str], key: str, value: str) -> None:
    lines.extend(fold(f"{key}:{value}"))


# Keep subscriber identities from the manual December 2026 feed repair.
BRECKSVILLE_UID = "2b4df2ecfbcaadc02d6ea0dd@twinsburg-athletics.local"


def event_uid(event: Event, occurrence: int) -> str:
    if (event.source == "Boys Freshman Basketball Schedule 2026_.pdf"
            and event.team == "Boys Freshman Basketball" and occurrence == 1):
        if event.opponent == "Brecksville-Broadview Heights":
            return BRECKSVILLE_UID
        if event.opponent == "Wadsworth":
            return "20261229-1500-boys-freshman-basketball-wadsworth@twinsburg-athletics.local"
    # Date and time are deliberately excluded: changing either should update the
    # existing subscribed-calendar event instead of creating a duplicate.
    identity = "|".join(
        [event.source.lower(), event.team.lower(), event.opponent.lower(), str(occurrence)]
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return f"{digest}@twinsburg-athletics.local"


def build(events: list[Event], home_locations: dict[str, str]) -> str:
    generated = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Twinsburg Athletics//Combined Schedule//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:Twinsburg Athletics",
        f"X-WR-TIMEZONE:{TIMEZONE}",
        "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
        "X-PUBLISHED-TTL:PT6H",
    ]

    occurrences: dict[tuple[str, str, str], int] = {}
    for event in sorted(events, key=lambda item: (item.date, item.time_text, item.team)):
        identity = (event.source.lower(), event.team.lower(), event.opponent.lower())
        occurrences[identity] = occurrences.get(identity, 0) + 1
        lines.append("BEGIN:VEVENT")
        uid = event_uid(event, occurrences[identity])
        add(lines, "UID", uid)
        if uid == BRECKSVILLE_UID:
            add(lines, "SEQUENCE", "1")
        add(lines, "DTSTAMP", generated)
        ambiguous = " @ " in event.opponent
        if event.special:
            title = event.opponent
            home_away_note = "Supplemental special event"
        elif event.away:
            title = f"{event.team} at {event.opponent}"
            home_away_note = "Away event"
        elif ambiguous:
            title = f"{event.team} — {event.opponent}"
            home_away_note = "Home/away not explicit in source"
        else:
            title = f"{event.team} vs {event.opponent}"
            home_away_note = "Home event"
        add(lines, "SUMMARY", escape(title))
        if event.time_text == "TBD":
            add(lines, "DTSTART;VALUE=DATE", event.date.strftime("%Y%m%d"))
            add(lines, "DTEND;VALUE=DATE", (event.date + timedelta(days=1)).strftime("%Y%m%d"))
            time_note = "Start time: TBD"
        else:
            start = datetime.strptime(
                f"{event.date.strftime('%m/%d/%Y')} {event.time_text}", "%m/%d/%Y %I:%M%p"
            )
            end = start + event.duration
            add(lines, f"DTSTART;TZID={TIMEZONE}", start.strftime("%Y%m%dT%H%M%S"))
            add(lines, f"DTEND;TZID={TIMEZONE}", end.strftime("%Y%m%dT%H%M%S"))
            minutes = int(event.duration.total_seconds() // 60)
            if event.special:
                time_note = f"Duration: {minutes} minutes (provided)"
            else:
                time_note = f"Duration: {minutes} minutes (from {EVENT_DURATIONS_FILE.name})"
        if sport_for_event(event) == "golf":
            # Golf venues can vary even for events marked home. Follow the
            # instruction in _Home Locations.txt and never infer a venue.
            add(lines, "LOCATION", UNKNOWN_GOLF_LOCATION)
        elif event.special and event.location:
            if event.location.lower() == "home":
                location = mapped_home_location(event, home_locations)
            elif event.location.lower() == "away":
                opponent_match = re.search(r"\bvs\.?\s+(.+?)(?:\s+\(.*\))?$", event.opponent, re.I)
                location = opponent_match.group(1) if opponent_match else "Away"
            else:
                location = event.location
            add(lines, "LOCATION", escape(location))
        elif event.away:
            add(lines, "LOCATION", escape(event.location or event.opponent))
        elif not event.away and not ambiguous:
            add(lines, "LOCATION", escape(mapped_home_location(event, home_locations)))
        description = (
            f"{home_away_note}\\n{time_note}\\n"
            f"Source: {event.source}"
        )
        add(lines, "DESCRIPTION", escape(description).replace("\\\\n", "\\n"))
        add(lines, "STATUS", "CONFIRMED")
        add(lines, "TRANSP", "OPAQUE")
        lines.append("END:VEVENT")

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def main() -> None:
    refreshed = refresh_extracted_schedules()
    sources, ignored_duplicates = current_sources(list(SOURCE_DIR.glob("*.txt")))
    if not sources:
        raise SystemExit(f"No extracted schedules found in {SOURCE_DIR}")
    events = [event for source in sources for event in parse_source(source)]
    special_events = parse_special_events(SPECIAL_EVENTS)
    events.extend(special_events)
    home_locations = parse_home_locations(HOME_LOCATIONS_FILE)
    REPORT_DIR.mkdir(exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="") as calendar_file:
        calendar_file.write(build(events, home_locations))
    print(
        f"Refreshed {refreshed} PDFs and created {OUTPUT.name} with "
        f"{len(events)} events from {len(sources)} schedules"
        f" plus {len(special_events)} supplemental events; "
        f"ignored {ignored_duplicates} duplicate schedule PDF(s)."
    )


if __name__ == "__main__":
    main()
