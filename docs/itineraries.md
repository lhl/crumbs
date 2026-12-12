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

## Other iCalendar events

Choose an export containing events you want in Crumbs. Store it under an ignored directory. The reader takes a local file and makes no network or model requests.

```sh
crumbs import-calendar exports/calendar.ics
crumbs imports calendar
crumbs itinerary
```

Single events appear in **History → Plans**, on their start date in **Calendar** and alongside trips with overlapping intervals. The import reports counts. The itinerary command and owner views can show private titles. Calendar titles never count as a hotel or flight match, change trip boundaries, or enter Ask.

- Use `import-tripit` for a TripIt export. The two readers have separate source identities. General events retain start and end, clock precision, status, a hash of the UID, version fields and an optional short title. They drop the location and coordinates, descriptions, organizer, attendees and attachment fields. Titles marked private or confidential and some link-like or sensitive titles stay blank. Short titles can still contain private information.
- The reader accepts ordinary event files, published calendars, invitations and [cancellations](https://www.rfc-editor.org/rfc/rfc5546.html#section-3.2.5). Scheduled status refers to the calendar only. A cancellation can remove an earlier plan by UID even without a start time. Absence from a later export leaves an earlier record in place.
- Recurring series, including their exceptions, are skipped and counted. If nothing else remains the import stops. Duration-based spans, unsupported methods, missing versions, unrecognized time zones and conflicting versions stop the whole import. Day-only and floating events retain their local values without a UTC conversion.
- Use [import removal](pipeline.md#remove-an-import) to preview and withdraw a batch. Removing an update can restore an earlier version.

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

For a separate local archive of selected booking messages, see [msgvault setup](msgvault.md).

## Ask about flights

The owner can search uncancelled flight records from Flighty, TripIt and selected booking emails. An explicit “flight” or “flights” lookup runs locally even with the Ask agent enabled. The read-only agent token cannot use it.

```sh
crumbs ask "When was my first flight from JFK to LHR?"
crumbs ask "Flights to HND in March 2025"
crumbs ask "Flight ZZ123 on 2025-03-01"
```

Use a flight number, three-letter origin and destination codes, or both. Routes refer to the original destination. Diversions appear separately. End with a year, month and year, `YYYY-MM` or `YYYY-MM-DD` to filter by date. Flighty uses its departure day. Calendar and email times use the departure airport's local date when a UTC instant and airport zone are available. Otherwise the recorded date is labeled separately.

Ask counts source records and displays up to six, newest first. “First” and “last” select the earliest and latest matching dates, keeping same-day records together up to the limit. Sources can describe the same flight. Even actual arrival and departure times cannot establish that you boarded.

## Check-ins near flight times

In **History → Plans**, open **Compare nearby check-ins** under a flight or TripIt lodging marker. The same control appears in Calendar, in a trip's plans, under TripIt bookings in [Stays](history.md#plans-and-overnight-evidence) and on flight cards in Ask. Opening it loads the comparison from the owner API. Close it to clear the details and reopen it to check for updates.

`crumbs itinerary` shows private plans and nearby Foursquare observations. The comparison works offline without a photo or trip. It uses the latest uncancelled records on each read and never changes a stop or assigns a flight to a trip.

For a flight with known airports and a complete UTC interval of up to 24 hours, Crumbs checks for nearby observations in two windows. An observation must fall within 3 km of the corresponding airport reference point and be closer to that airport than to the other end of the flight.

- `before` covers the six hours up to and including departure.
- `after` covers arrival through six hours later, inclusive.

The comparison uses one pair of scheduled or actual times. A diversion needs actual times and uses the recorded diversion airport. Tentative plans and unconfirmed booking emails are excluded. Both sides show total matches and up to three examples ordered by time gap, distance and local row ID. Check-in clocks retain their own recorded offset or show UTC if unknown. Airport positions are reference points. A nearby shop may be outside an airport, and one check-in can match multiple flight records. This cannot verify boarding.

The owner-only `GET /v1/plans/{provider}/{id}/checkins` returns a current plan by provider and local ID. On flights, `nearby_checkins` is null if comparison is unavailable. Zero matches in a valid window give a count of zero. Refresh History after a revision or cancellation. The normal History index omits these details.

## Check-ins near a planned stay

The same command and endpoint compare TripIt lodging markers with Foursquare. A pair needs adjacent check-in and checkout markers for the same normalized name, positions within 150 m of each other and a span of one to 60 nights. A tentative marker cannot form a pair and still breaks adjacency. Timed markers use the time zone at the property's coordinates. Unpaired markers have `nearby_checkins` set to null.

Both markers return the same comparison. Use the two local IDs in `events` to count a pair once. Crumbs includes lodging-category check-ins within 150 m of the planned check-in point from the arrival date through the checkout date, inclusive. Each check-in needs its own recorded UTC offset. A hotel bar is excluded. The result includes the total, the number of exact normalized name matches and up to three examples ordered by distance, time and local ID. A missing venue name leaves `names_agree` unknown. A matching name or a visit to the neighborhood cannot establish an overnight stay.

## Compare documents

After [reading an individual document](model-endpoints.md#read-selected-documents), use `crumbs documents 12` with its photo ID. Comparisons run offline each time you inspect the photo. Revisions and cancellations take effect immediately. Each candidate lists the provider, local record IDs and the basis of the comparison.

In **History → Plans**, open **Private document readings** to inspect the latest saved readings for the active vision model. The owner-only `GET /v1/documents` shows up to 12 readings per page and eight comparisons per reading. Use `offset` to page. It omits receipt amounts and currencies. **View private photo** opens the image in the viewer and can expose all its visible details. No model runs when viewing these records.

- A boarding pass needs the flight number, both airport codes and the departure date. Flighty supplies the departure day. For TripIt and confirmed [booking email](msgvault.md), Crumbs converts a timed event to the departure airport's time zone and skips unknown zones. A date-only or floating event keeps the stated date.
- A train ticket needs the same ordered pair of normalized station names and departure date as a confirmed email booking. The printed service number or departure minute must also agree. A conflict in either field rules out that candidate. Crumbs compares the source clocks as printed, without estimating station time zones.
- A lodging confirmation needs the same distinctive normalized property name and both dates as a paired TripIt stay or a confirmed email booking of one to 60 nights. TripIt pairing requires both markers to have coordinates. Email comparisons use the dates as stated by the provider.
- A receipt needs the same normalized merchant name as a current Foursquare venue. The check-in needs a supplied UTC offset and must fall on the same local date within one hour of the printed time. `gap_seconds` is the absolute time difference. The total plays no role.

Ambiguous matches stay separate. These comparisons never use the photo timestamp as a substitute for the printed date. They do not prove boarding, stays or purchases and cannot change venue scores or trip boundaries.
