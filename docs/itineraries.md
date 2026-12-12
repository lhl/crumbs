# Import a TripIt calendar

Install the current package (`pip install -e .`) and save a TripIt iCalendar export under an ignored directory. The command reads the local file. It never follows a calendar URL, downloads attachments, or sends the calendar to a model.

```sh
crumbs import-tripit exports/travel.ics
crumbs itinerary
crumbs status
```

The import prints counts only. `itinerary` prints personal schedule details as JSON for local use. Keep those results private. A scheduled flight or hotel check-in is evidence of a plan. Even a calendar status of confirmed does not establish travel or an actual stay.

- The reader expects TripIt event UIDs with version timestamps and the nonrecurring format observed in an actual export. It recognizes flight numbers and airport pairs, lodging check-ins and checkouts, and car pickups and returns. Other events retain their interval without a free-form title.
- Timed events with a known offset keep the supplied clock time and a UTC instant. Floating times and date-only spans have no assigned UTC instant. The end of an interval is exclusive, following [RFC 5545](https://www.rfc-editor.org/rfc/rfc5545.html#section-3.6.1). A hotel check-in event's end does not indicate checkout.
- The database keeps supplied event coordinates, a hash of each calendar UID, calendar revision metadata and the recognized fields above. It drops location text, notes, attendees and links. A lodging header can contain a private name. Original files remain untouched.
- Newer sequence numbers and revision timestamps take precedence. Cancellations remain in the observation history and disappear from the active itinerary. Replaying an export never duplicates identical events. Omission from an export never deletes an old plan.
- Conflicting versions, unknown time zones, recurrence, duration-based spans and malformed records stop the import. No partial set of events is committed.

## Flighty CSV files

Save a Flighty export under ignored `exports/` or `data/`. Run the import on local storage.

```sh
crumbs import-flighty exports/flights.csv
crumbs itinerary
```

History → Plans shows uncancelled flights alongside TripIt plans. A provider and local ID together identify an event. The same flight can appear in both sources. A trip shows a Flighty record only when a complete, increasing UTC interval overlaps the trip. No imported flight proves boarding or changes trip boundaries.

- The reader expects a UTF-8 CSV with a header row and airport-local gate or runway clocks. It reads departure day, route, flight number, cancellation, diversion and clock fields. Missing departure dates can come from the departure timestamp. A record with neither a usable date nor a departure clock fails validation. Unsupported or conflicting rows abort the transaction with a record number.
- Scheduled and actual times are separate. Gate times take precedence over takeoff or landing for display. A diversion changes the airport used for the actual arrival. For overlap, Crumbs uses the actual pair when available and otherwise the scheduled pair. A partial actual record cannot borrow a schedule value. Time zones come from [airportsdata](https://pypi.org/project/airportsdata/) (MIT) and are estimates from IATA codes. Unknown airports, ambiguous or nonexistent times, all-midnight placeholders and incomplete or reversed intervals cannot establish overlap.
- Raw booking references, seats, tails, notes and provider IDs stay out of the store. A hashed flight ID identifies versions when available. Otherwise the key uses the scheduled departure day, carrier, flight number and airport pair. Without an ID a schedule or route change can appear as a new flight. The CSV has no authoritative revision clock. The most recently **first seen** distinct version wins. Import old exports first. Replaying a known version leaves the current one intact. Cancelled versions remain in the observation history.
- Format checks used a [published export example](https://www.reddit.com/r/flighty/comments/1m1bgts/example_csv_format/) and [field reference](https://github.com/SSARCandy/flighty-web-viewer#csv-format). Different app versions may produce different headers. Tests use synthetic records.
