from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import json, sys
sys.path.insert(0, str(Path(__file__).parent))
import generate_calendar as g
sources, _ = g.current_sources(sorted(g.SOURCE_DIR.glob("*.txt")))
events = [event for source in sources for event in g.parse_source(source)]
events.extend(g.parse_special_events(g.SPECIAL_EVENTS))
locations = g.parse_home_locations(g.HOME_LOCATIONS_FILE)
rows=[]
for event in sorted(events, key=lambda e:(e.date,e.time_text,e.team)):
    rows.append(dict(date=event.date.strftime("%Y-%m-%d"), time=event.time_text, team=event.team,
        opponent=event.opponent, away=event.away, special=event.special,
        location=(event.location or event.opponent) if event.away else (event.location or g.mapped_home_location(event, locations)),
        source=event.source))
if len(rows) < 20:
    raise SystemExit("Refusing to publish unexpectedly empty schedule")
for row in rows:
    datetime.strptime(row["date"], "%Y-%m-%d")
output=Path(__file__).resolve().parent.parent
(output/"events.json").write_text(json.dumps(dict(refreshedAt=datetime.now(timezone.utc).isoformat(),events=rows), indent=2)+"\n")
(output/"_data").mkdir(exist_ok=True)
(output/"_data/calendar.yml").write_text('last_updated: "' + datetime.now(ZoneInfo("America/New_York")).strftime("%B %d, %Y")+'"\n')
print(f"Validated {len(rows)} events for website")
