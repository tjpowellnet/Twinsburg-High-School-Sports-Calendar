# Current calendar and report workflow

Schedule processing runs on the Mac mini. School PDF sources and maintained rules
remain local. The Mac publishes THS-Sports.ics to GitHub Pages and uploads website
events.json directly to Sites. The old schedule-source tree, GitHub refresh action,
and GitHub events.json were retired and removed.

Generate and validate schedule PDF reports and weekly JPEG calendars locally.
Do not upload generated schedule PDFs or JPEGs to this repository. Tournament
brackets, the subscription guide, and calendar subscription examples are separate
published resources. Keep the ICS subscription URL stable. The existing
_data/calendar.yml is retained for compatibility with the calendar-only publisher.
