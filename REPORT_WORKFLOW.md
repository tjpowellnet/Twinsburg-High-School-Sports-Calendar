# Current calendar and report workflow

Schedule processing runs on the Mac mini. School PDF sources and maintained rules
remain local. The Mac publishes THS-Sports.ics to GitHub Pages and uploads website
events.json directly to Sites. The old schedule-source tree, GitHub refresh action,
and GitHub events.json were retired and removed.

Generate and validate schedule PDF reports and weekly JPEG calendars locally.
Do not upload generated schedule PDFs or JPEGs to this repository. Tournament
brackets and the subscription guide are separate published resources. Keep the
ICS subscription URL stable. The legacy calendar-only publisher uploads only the
ICS; obsolete _data/calendar.yml metadata and reports/.gitkeep were removed.

The August 4 article's report and Apple Calendar example images now live in the
WordPress media library (attachment IDs 6945 and 6946). Its image blocks use those
WordPress URLs. The old GitHub image copies were removed after verifying both
images loaded successfully on the published article.
