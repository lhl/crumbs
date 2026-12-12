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
