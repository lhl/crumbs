# Foursquare and Swarm

`crumbs sync-foursquare` reads your own history through the [Foursquare user check-ins API](https://docs.foursquare.com/developer/reference/get-user-checkins). It works independently of the old sync service and its database. There is no background polling.

For an independent copy of the history, [compare a personal Swarm download](#compare-a-personal-swarm-download). That path works offline without credentials.

Provide an authorized user access token in the `FOURSQUARE_ACCESS_TOKEN` environment variable or as an unquoted assignment in the ignored repository `.env` file. The environment takes precedence. Only this variable is read from the file. Use a single assignment in a regular file owned by the current user with mode 600. Symlinks, multiple hard links and group or public permissions are refused. Set the environment variable directly on systems without POSIX file locking. The sync does not need the application's client credentials.

For an existing JSON credentials file with a `token` field, run `crumbs import-foursquare-credentials private/4sq.creds` once, substituting the path to the original file. This offline command works from an editable checkout on Linux or macOS. It appends only the user token to the ignored `.env`, creates that file with mode 600 if needed and refuses to overwrite a different token. Repeating the import with the same value makes no change. You can then sync without the legacy file or service.

```sh
crumbs sync-foursquare
crumbs run --no-inference
crumbs status
# Optional historical refresh, or import a local export
crumbs sync-foursquare --full
crumbs import-foursquare data/exports/checkins.json
crumbs import-foursquare --historical data/exports/earlier.json
```

- First sync reads from newest to oldest, up to 250 check-ins per page. Later syncs stop after the page containing the most recent check-in from the last completed run. Use `--full` after historical edits or to recover an older gap.
- The CLI sends page progress to standard error. On success, standard output contains one JSON object with `pages`, `read`, `new` and `changed`. The count read includes overlapping records. An interrupted sync exits with an error and prints no final report.
- Identical check-ins on overlapping pages count once toward coverage. If one ID has conflicting retained fields in the same sync, or the reported total drops below the number of distinct IDs returned, the command stops before saving that page. Rerun the sync for a consistent result. A change between separate syncs still appends a version.
- The provider may report a total larger than the history it returns. After a short page followed by an empty page the command reports the difference as `reported_but_unavailable`. It never manufactures missing entries. An empty first page needs an explicit total of zero. An empty page after a full batch while more entries are expected is an error.
- Each completed page is committed. If a request fails, rerun the command. Already imported records are deduplicated, and a failed sync never advances the completion marker. If another Foursquare import starts before a sync finishes, the earlier run stops before it can replace newer work. Respect rate limits if the provider returns HTTP 429.
- `crumbs runs` records each sync attempt. A successful refresh updates coverage even when nothing changed. `crumbs imports foursquare` shows a new live batch only when the sync saves at least one new or changed observation. Changes across pages belong to the same batch. Earlier empty batches remain in the archive.
- `crumbs status` shows the last successful sync time in UTC, the count reported during that run and the last full scan's distinct readable count alongside the provider's reported total. An incremental refresh preserves that comparison. A missing total or a store predating this measurement shows null until a full scan supplies it. Local history may also include older records or offline imports.
- The offline command reads a local array of check-in objects or the API's `response.checkins.items` structure. Keep exports under ignored local storage. Repeating the same normalized file reuses a content digest. Historical versions already seen for a given check-in are skipped even across overlapping files. A live sync can still record a venue changing back. Distinct versions of one ID inside a single file are rejected because their order is ambiguous. A never-seen version in a new export is treated as an update. Use `--historical` for a known older snapshot.
- Historical import adds missing check-ins and records older, different versions for IDs already present. These versions never replace the current observation, invalidate its photo links or move the sync cursor. The `historical` count is newly saved older versions, separate from new check-ins. Only a regular import or a live edit can update a known current observation. Crumbs reads JSON only. For a legacy database, export only the check-in objects to a private file. Never load an untrusted SQL dump into your store.
- A check-in records the provider ID, UTC instant, supplied offset in minutes, and available venue identity, category and coordinates. Venue coordinates describe the venue. They are not a device GPS fix. Missing data stays unknown. A changed observation appends a new version. Missing upstream entries do not delete local history.
- The sync requests only the owner's check-in endpoint. It sends the OAuth token to Foursquare over HTTPS, disables redirects and does not print request URLs. It discards unrelated response fields, including comments and photos. Use one account per database.

## Compare a personal Swarm download

In [Foursquare privacy settings](https://foursquare.com/legal/privacy-center/), choose **Initiate Data Download Request**. Keep the downloaded ZIP private. Pass the ZIP itself, the extracted folder containing `checkins1.json`, `checkins2.json` and so on, or one numbered JSON file. Prefer the entire ZIP for coverage checks.

```sh
crumbs compare-foursquare data/exports/swarm.zip
```

This reads only the numbered JSON parts in a ZIP or folder. Photos, account files, comments and passive location history stay out of the comparison. Crumbs does not extract files, contact the provider, save check-ins or move a sync cursor. The report contains counts and existing sync coverage. It omits names, coordinates and check-in IDs.

- `missing_locally` counts distinct IDs in the download that are absent from the current store. `only_local` is the reverse. The store may include earlier imports and check-ins made after the export. A single part can only show partial coverage.
- `shared_differences` compares the UTC second, offset, venue ID and name on matching IDs. Missing values and later edits can both cause differences. A provider lifetime count alone cannot tell which records are missing or why.
- A ZIP needs one sequence of files starting at 1 in the same folder. A directory reader looks only at the selected level. Gaps in numbering, conflicting versions of one ID, malformed parts, files over 32 MiB or a combined check-in payload over 128 MiB stop the comparison.

The personal download shape differs from API JSON. The [published sample](https://github.com/Freika/dawarich/blob/32ee5dbf06ceb401ad49b1b0854f6cf0d7e56165/spec/fixtures/files/swarm/checkins1.json) has a top-level `items` array, UTC text timestamps with optional fractions, offsets in minutes and optional venue metadata. See the [ZIP layout](https://dawarich.app/docs/getting-started/import-existing-data/) and [time interpretation](https://checkinredate.utilpop.com/). Top-level coordinates describe the check-in and can occur even on a record without a venue.

### Backfill missing check-ins

After reviewing the comparison for the same account, run the following locally. The same command accepts the extracted folder or a single part.

```sh
crumbs import-swarm data/exports/swarm.zip
crumbs run --no-inference
crumbs imports foursquare
```

Only previously missing IDs enter the current timeline. For an existing ID, the first copy from a personal download is a separate historical observation, even when its venue matches the API. This retains evidence from both sources. Repeated copies of the same normalized record add nothing. The import never advances the sync cursor or changes a newer observation. A subsequent live change can update a current check-in.

You can [preview one JSON part](pipeline.md#preview-a-structured-file) with `crumbs import-file swarm data/exports/checkins1.json` or **Status → Sources → Import a file → Swarm · personal JSON**. Confirm only after reviewing new and historical counts. Browser preview sends the full selected part, which can contain private comments, to the displayed Crumbs API. Keep the full account ZIP on your machine and use the local commands above to process it.

The report counts `new` IDs, `historical` observations and `positions` retained from this import. Crumbs stores the exact UTC timestamp and any usable check-in position and accuracy privately. Calendar uses the whole UTC second and reported offset. A check-in position does not populate the venue coordinates, affect venue matching or enter the GPS track. Shouts, URLs, and other account material are discarded.

Check the **Swarm personal download** entry in [import history](pipeline.md#inspect-import-batches). [Withdrawing that batch](pipeline.md#remove-an-import) also removes its associated precise timestamps and positions. If another batch is withdrawn, a historical copy stays historical. A new explicit import can restore a missing current ID.

## Sync from the owner app

After setting up the token on the server, open **Status → Sources → Sync Foursquare**. The button contacts Foursquare and imports the check-ins into the archive served by this API. Check that you are using the intended archive, especially if you also have a separate test or hosted-model store. Opening Status or choosing **Refresh** only checks local state.

The first sync reads available history. Subsequent web syncs use the same incremental path as `crumbs sync-foursquare`. The dialog shows records read, new and updated. You can close and reopen it while a sync runs. After an interruption, check `crumbs runs` and retry. To revisit older edits, use `crumbs sync-foursquare --full`. Reopen Check-ins after syncing.

Choose **Review pending stages → Rebuild locally** to refresh affected place links and review questions, or run `crumbs run --no-inference`. [Rebuilding](pipeline.md#rebuild-from-status) also handles any other stale stages shown under Processing.

The owner-only `POST /v1/sync/foursquare` accepts `{"scope":"checkins"}` and waits for the result. The server reads its own credential and accepts no token, URL or file path from the client. `GET /v1/sync/foursquare` reports progress and the last web result for the current server process. A concurrent web request returns 409. A failed import returns 502 with a generic message. Durable sync coverage remains in `GET /v1/status` across restarts.

## Compare place guesses

Run `crumbs evaluate-places` after `crumbs candidates` and `crumbs reconcile`. The report uses check-ins as a reference for algorithmic guesses. A venue must be within 150 m of a stop and its check-in within 30 minutes of the stop's UTC window. Multiple venues at one stop or a check-in that could fit multiple stops exclude those visits from scoring. Repeat check-ins to the same venue count once per stop.

A candidate agrees if a normalized primary or alternate name matches exactly and the two venue coordinates are within 100 m. Name changes, different writing systems, moved venues and noisy locations can lower agreement even for a correct resolution. A check-in can also refer to a different nearby business. These numbers measure agreement with the proxy, not verified accuracy.

The report separates all linked stops from those with food photos. Candidate recall and top-1 agreement use every reference, including abstentions. Answered and strong agreement use only the corresponding algorithmic decisions. Missing denominators yield null. Owner answers and check-in suggestions are excluded from the score.

Overture can use Foursquare as a source. The `provider_overlap` breakdown reports the same metrics separately when a candidate's [latest whole-feature attribution](https://docs.overturemaps.org/schema/reference/places/place/) includes the reference Foursquare venue ID. It checks every candidate, including those with a different name. A shared ID cannot earn credit by itself. A missing ID does not prove independence.

In the local archive, 34 of 562 food references had a candidate with a shared ID. Top-1 agreement was 10/34 there and 82/528 elsewhere. Candidate recall was 18/34 and 150/528 respectively. The samples differ in directory coverage, so this split cannot isolate the effect of attribution.

Use [`crumbs evaluate-directory`](offline-places.md#measure-directory-coverage-at-photo-stops) to measure retrieval across food, lodging, shops, attractions and transport, including listings outside the current ranking.

### Compare name variants

`crumbs evaluate-names` uses the same set of reference check-ins and the same 100 m limit for candidate venues. It compares each check-in name with primary and alternate place names, and separately with place names read in that stop's photos. Install the ICU command-line tool `uconv` for Japanese and Chinese script conversions. The comparison runs locally and prints only counts.

Each row includes all earlier rules. `strict` uses the normal benchmark. `compact` also ignores spacing. `core` drops generic words where enough of the name remains. `tokens` allows those words to change order. `script` adds equivalent kana and traditional or simplified characters. `romaji` compares kana-only cores to Latin spellings of at least five letters. Crumbs does not guess kanji pronunciations.

- `candidate` counts stops with at least one agreeing directory record. `multiple` counts the subset with more than one, including possible duplicates across providers.
- `top1` counts agreement with the existing top guess. `photo_text` counts agreement with any extracted place name at the stop. The latter can include a menu or receipt.
- The command leaves place links, owner decisions and rankings unchanged. Broader rules can increase both matches and ambiguity.

### Compare repeat visits

`crumbs evaluate-repeats` measures how well visual similarity and GPS proximity retrieve an earlier visit to the same Foursquare venue. The local report uses the same unambiguous check-in references as `evaluate-places`. It compares visit centers within 150 m on different local dates. An earlier stop must have ended before the new stop began. It uses the highest cosine across pairs of photos with compatible vectors from the active embedding model. A stop with many photos has more opportunities to match.

- `nearby_pairs` includes pairs without usable embeddings. `scored` counts only comparable pairs. `same` requires identical provider and venue IDs. For each minimum cosine, agreement uses qualifying pairs and recall uses all scored same-venue pairs.
- `top1` compares nearest GPS and highest cosine using the same available earlier stops. Distance breaks visual ties, then visit ID. `repeat_with_alternative` restricts the comparison to later stops that have both a matching venue and another venue among earlier choices.

Among 926 scored pairs in the local archive, 124 shared an ID. With a minimum cosine of 0.80, 50 of 68 pairs agreed. Among 38 stops with a repeat and an alternative, nearest GPS agreed 29 times and highest cosine agreed 28 times. These proxy results leave the place ranking unchanged.

### Compare earlier check-ins

Run `crumbs evaluate-history` to test earlier Foursquare venues as clues to later camera stops. Each unambiguous reference from `evaluate-places` stays in the denominator. A candidate needs a known offset, an earlier local date and a check-in more than 24 hours before the stop. The current version of each observation is used, so its name or coordinates may include subsequent provider edits. The comparison needs no photos from the earlier visit.

At each radius, `choices` counts stops with any earlier venue, `multiple` counts those with several and `same` counts those with the reference venue ID. `additional` is the part of `same` missed by the strict directory comparison. `nearest`, `most_dates` and `latest` count first choices that agreed. Distinct dates and recency use distance to break ties, then the local observation ID. `one_photo_match` counts stops where exactly one earlier venue matched a distinctive extracted place name after normalization. `photo_same` counts agreements among those stops.

In the local archive, 306 of 562 food stops had choices within 150 m. In 237 cases there were several venues. Earlier check-ins included the reference ID at 120 stops, including 88 without a strict directory match. Nearest agreed 95 times, most dates 62 and latest 60. A unique name reading agreed 11 of 12 times. These are small or noisy proxy samples. The command prints counts and leaves the live place scores unchanged.

## Link venues across sources

`crumbs run --no-inference` compares the latest check-ins to the local place directory, including years without photos. The `place-links` stage reports distinct venues and counts of pairs. `crumbs status` counts current pairs across all states. An edit to either source hides old links until the next run.

- **Linked** requires a shared Foursquare ID in Overture's whole-feature attribution, one directory entry per ID and one ID per entry. Every available observation of the venue must supply coordinates within 100 m of that entry. A different name can reflect a rename.
- **Unlocated** means a shared ID lacks coordinates for comparison. **Conflict** includes shared IDs farther apart than 100 m and name matches credited to a different Foursquare ID.
- **Suggested** means a distinctive primary or alternate name matches within 50 m after normalizing text and optionally removing spaces. Name suggestions require consistent observations and no competing match within 100 m in either direction. **Ambiguous** includes competing IDs and nearby names.

Links are inferred. They leave the original records, place rankings, stop associations and benchmark unchanged. Rebuilding uses no online service.

## Use check-ins in Ask

For a direct history lookup, ask an explicit check-in question as the owner. Search includes prior names from the same check-in. Older names are marked separately. These lookups work before grouping and can include years without any photos. The local parser handles them even when the Ask agent is enabled. The read-only agent token cannot access this route.

```sh
crumbs ask "When was my first Foursquare check-in?"
crumbs ask "How many times did I check in at Synthetic Grill?"
crumbs ask "Show my check-ins in Kyoto in November 2025"
crumbs ask "Foursquare check-ins on my last trip"
crumbs ask "Check-ins on days without photos in January 2012"
crumbs ask "Check-ins with linked photos"
crumbs ask "Check-ins without photo links on my last trip"
crumbs ask "Check-ins on days with photos but no link"
crumbs ask "Where did I check in most often in Kyoto in 2025?"
crumbs ask "Where did I check in on multiple dates on my last trip?"
crumbs ask "Check-ins by venue on days without photos"
crumbs ask "My shortlist in Kyoto"
crumbs ask "Which places did I like on my last trip?"
crumbs ask "Saved venues on multiple dates in 2025"
```

Use a venue or category after “at”, a city, region or country after “in”, and an optional year or month and year. Text matching includes partial names, so a count can span multiple branches. The answer shows up to six recent observations or the earliest or latest match when requested. The web app can open the matching History page. Dates use the recorded offset when present, with UTC explicitly marked otherwise. Area filters use the venue coordinates and [approximate offline boundaries](history.md#ask-about-an-area).

These [photo filters](history.md#check-in-history) compare the imported dates or the current stop links. A missing link can reflect uncertainty or an outstanding rebuild.

“Most often” and “by venue” rank the matches by check-in count. “On multiple dates” requires at least two different dates and ranks by date count. Results use the latest matching observation per venue ID as the label and show up to six venues. **Open matching venues** opens the same filters in History. Check-in frequency alone says nothing about whether you liked a place.

“My shortlist”, “saved places” and “liked venues” look up [your explicit choices](history.md#saved-and-liked-venues) locally, even in the Shisa profile. “Places I liked” and “which venues did I save” work too. Dates and trips filter the check-ins, regardless of when you made a choice. The answer ranks current matches by check-in count unless you specify multiple dates. Other free-form questions may reach the configured Ask model.

### Browse check-ins during a trip

Open **History → Trips**, select a trip and choose the check-in count when available. The list uses the UTC interval from the first recorded stop's start through the last recorded stop's end, including both endpoints at second precision. It includes check-ins with no photo link or known location. A time match can be unrelated to the trip. The displayed local dates can differ from a stop's date.

Ask also supports [trip selection](history.md#ask-about-trips), for example “My check-ins at café during my trip to Kyoto”. The category must contain the search text. Searching or paging keeps the trip filter. **All check-ins** and the repeat count for a venue switch to the full timeline.

The owner API accepts `GET /v1/checkins?trip=KEY` using `trip_key` from the trip's History page. A changed photo set or missing UTC interval prevents the lookup. Reopen the trip to refresh the key.

### Look up a photo stop by its linked venue

Run `crumbs run --no-inference` after syncing. It checks [camera clock estimates](pipeline.md#camera-clocks-and-gps) before rebuilding stop links using the same ambiguity rules as the comparison report. A single matched check-in supplies a tentative place name and the evidence card shows the distance and time gap. A competing map guess stays visible. Both Ask modes can retrieve these stops by name. The link is inferred, even though the source check-in is observed.

The review inbox can ask about a link. Confirming records an owner-provided name. Rejecting suppresses that association while preserving the original check-in. New sync data takes effect on the next reconciliation. Hosted Ask can see matching place names when enabled.

### Inspect earlier check-ins nearby

In **History → See evidence**, expand **Earlier check-ins nearby** when available. It uses the [earlier check-in comparison](#compare-earlier-check-ins) within 150 m. It can appear even without a check-in during the photo stop. Select a date to see that day's observations and use Back to return.

The owner view shows up to five venues, with matching photo names first, then nearer examples. For each venue ID, it shows the most recent qualifying check-in that matched a distinctive name read in the photos, or the latest qualifying example otherwise. The displayed date, name and distance refer to that one check-in. The count covers all distinct qualifying dates at that venue. These clues do not change place scores or answer a review question.

## Browse all observations

Open [History → Check-ins](history.md#check-in-history) for a searchable timeline independent of photo coverage. You can browse immediately after a sync or import. Run `crumbs run --no-inference` to update the optional links to photo stops.

## Check-in stops without a photo match

Open **History → Check-ins** and switch **Newest check-ins** to **Check-in stops** to browse possible stops and their individual source times. **How stops are counted** shows exclusions for your current filters.

Ask “My earliest check-in stop”, “Check-in stops with GPS support in 2025”, “Check-in stops with multiple check-ins” or “Check-ins by stop during my latest trip”. Use **Open check-in stops** to inspect all matches in History, newest first. The owner lookup stays local even with the Shisa profile and `--agent`. It returns the matching count and up to six groups, or one group for first or latest. The evidence includes each displayed check-in ID.

Run `crumbs checkin-stops` for a count of possible stops supported by Foursquare check-ins. It reads the current versions and the stored photo stops and GPS dwells. Refresh photo links and dwells first with `crumbs run --no-inference` if those stages are pending.

- Exclude observations linked to photo stops. Set aside any other check-in within 150 m and 30 minutes of a timed, located photo stop, including ambiguous or rejected links. This avoids counting those overlaps a second time. An incomplete venue ID, name or position also keeps the check-in out of the stop count. All records remain in the timeline.
- Group consecutive observations at the same venue ID on one source date, with the same known offset, within 150 m and 60 minutes of the **first** observation. Any other check-in or the start of a timed photo stop in between breaks the group. An unknown offset leaves the check-in on its own, displayed in UTC.
- Count supporting GPS dwells when the check-in instant falls inside the recorded dwell interval and its venue lies within 150 m of the center. This is evidence of being nearby. It does not establish the time spent at a venue or prove a purchase.

The owner API returns `GET /v1/checkins?view=stops` in pages of 40 groups, newest first. `stop_counts` partitions matching check-ins into `linked`, `near_photo_stop`, `incomplete_venue` and `included`. Of the resulting `stops`, `repeated` counts groups containing multiple observations and `with_dwell` counts those with any supporting dwell. Each item lists the matching `observations` in time order. The visible times are check-in instants. Arrival and departure remain unknown.

In this view, `support=gps` keeps groups with a supporting GPS dwell for at least one matching observation. `support=repeated` keeps groups with at least two matching check-ins. `total` and the page items reflect the chosen support filter. `stop_counts` always describes the groups before that last filter so the totals remain comparable.

Grouping is computed before applying filters so a hidden intervening stop still counts as a break. Only matching members contribute to the filtered evidence and counts. The grouping is recomputed on read and kept separate from photo visits, meal estimates, trip boundaries, and the independent venue benchmark.

### Explain unlinked photo overlaps

In **History → Check-ins** select **Near a stop, no link** under **All photo evidence**. On a phone open **More filters** first. From **Check-in stops**, expand **How stops are counted** and choose **Inspect photo overlaps**. This returns to individual check-ins and replaces any photo date filter. Choose **Inspect photo stop** for the full evidence.

To resolve an ambiguity, choose **Review this stop** if the question isn't open yet. Under **Which check-in matches these photos?**, compare the name, source time and distance for each option. **Confirm this check-in** links one record and uses its place name. The other check-ins remain in History. Use **Review again → Reopen question** to change your answer. Leave the link open if the evidence is inconclusive.

The `overlap_reasons` in `crumbs checkin-stops` and the API count each check-in set aside under `near_photo_stop` once. The window includes 30 minutes before the stop, the entire stop and 30 minutes afterward, within 150 m of the photo center.

| Reason | Meaning |
|---|---|
| `venues` | Multiple venue IDs near one photo stop |
| `stops` | A check-in near more than one stop |
| `both` | Several possible stops and competing venues at one or more of them |
| `repeat` | Another check-in at the same venue is the representative observation |
| `competing` | Another check-in at the same venue could belong to several stops |
| `rejected` | The owner rejected the available association |
| `confirmed` | A different link for this check-in or stop is already confirmed |
| `pending` | A unique possible association has no current link |

Use `GET /v1/checkins?photos=overlap` for the owner timeline. Each result has an `overlap` with the reason, total possible photo stops and up to ten stops in order of time gap, distance and local stop ID. Each stop shows the camera times, photo count, direction and gap from the check-in, distance, competing venue count and whether the owner rejected that pair. Search and date filters hide observations from the list but keep their effect on ambiguity.

The owner detail `GET /v1/history?visit={id}` includes `evidence.other_checkins` with the observations near that stop outside its current link. Check-in times use the source offset or UTC when the offset is missing. Proximity alone leaves these associations unresolved.

During an open place review, History and `GET /v1/review/inbox` can offer a `choice` on each eligible entry in `other_checkins`. To confirm an ambiguous observation for this photo stop, send `{"answer":"link","choice":"<offered value>"}` to `POST /v1/review/{question_id}`. This records the check-in's name, reviewed version and photo set. A check-in already linked elsewhere stays unavailable. If the evidence changes, refresh the review before answering. A check-in decision stays separate from directory ranking and calibration.

### Keep a check-in decision after syncing

Confirming a check-in preserves the specific observation you reviewed with that set of photos. A later sync may add a different venue nearby or update that same check-in. History keeps the confirmed version on the stop and labels it when a newer version exists. The check-in timeline shows current records. A new version never inherits your confirmation. The old distance and time gap can be unavailable for older answers.

Changing the stop's photo set puts its confirmation on hold. If you link the same check-in to a different stop and then restore the original grouping, only the later confirmation applies. The earlier stop returns to **Review places → Regrouped stops**. Reopening the newer answer leaves both stops available for review.

A rejection excludes that provider check-in from the same photo stop, even if the provider revises the venue. A different check-in at that venue remains eligible. [Reopen the review](history.md#revise-an-answer-or-a-skip) to reconsider the answer using current evidence. Neither action edits the provider record or the independent evaluation.
