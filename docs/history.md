# Browse history

Run `crumbs serve`, open the [web app](../web/README.md) and choose **History**. This view needs the local API and owner access. It works with stored results while the model server is offline.

- **Places** groups visits by registry record, check-in venue, or the same owner-entered label. Inferred registry matches and check-ins can share a group when a [shared venue ID](foursquare.md#link-venues-across-sources) and location connect the two records. The title retains the first name, and alternate names for the group are searchable. A name hint alone keeps the two sources separate. Repeated labels can refer to different branches. Groups can include suggested visits, with owner confirmations counted separately. Visits without a name remain on the calendar.
- **Photos** searches the whole store, including photos without GPS, stops or dates. Search by local date, classification, evidence type, visible text, dish, sign name, or optional [description](model-endpoints.md#describe-selected-photos). Each space-separated term must occur somewhere on the same photo, ignoring case and character width. For example, `2025 menu soup` can match terms in different fields. This is a substring search. A menu match says nothing about what you ate.
- In **Photos**, choose **Uncertain readings** to inspect photos where the reader returned text, dishes or names despite saying it could not determine the evidence. **Recovered labels** finds classifications salvaged from partial replies. Evidence labels may be missing. A photo can have both warnings. Search within either set and open the photo to check the clues.
- With a [local text index](model-endpoints.md#index-dish-readings-and-captions), choose **Photos → Related dishes & captions**. Try `grilled eel` or `うなぎ`. This scope looks for similar meanings across languages and hides literal matches. It shows up to 24 suggestions with the actual reading and its source field. Crumbs prepares recurring phrases during indexing. A new phrase can take several seconds to load the local model. Use **Find this text** on a short reading to search for its words in all photos.
- **Videos** lists [imported clips](pipeline.md#import-video-keyframes) with undated ones last. Choose **Undated only** to see clips outside Calendar. Open a clip and select an offset to inspect a private still. Each picture loads on demand. The original video and audio stay outside the viewer.
- **Calendar** shows stops alongside [source dates](#source-dates). The month controls skip empty months. A day can open without any photo visits.
- **Trips** shows inferred runs of days away. Crumbs compares each stop to the estimated home for its local day, including when the home period changes during a trip. Stops outside a trip still appear in other views. Stop order uses the UTC instant when available. Dates and clock times are local.
- **See evidence** shows the ranking and reasons, linked dwell stays, and individual photos grouped into moments. A new moment starts after a gap longer than 20 minutes, a local date change or a UTC offset change. Photos without GPS can still appear here. Readings include the model and checkpoint. Dish labels distinguish what looks visible from names read on a menu or receipt. They do not prove who ate the dish.
- Some readings contain text or candidate names even though the model marked the image unusable. Look for an uncertainty notice beside those photos. **Place evidence** and **Review places** also flag listings that match names from those readings. The count covers photos matching that listing. If you reread a photo, a match may still refer to an older reading until you rebuild. Check the image before confirming. These notices leave scores unchanged.
- **Ask** also warns about an uncertain reading behind a displayed name, dish or match. The warning applies to photo evidence. A place you confirmed remains confirmed. Read-only answer cards can include `uncertain_reading: true`. An absent flag doesn't verify a transcription.

**Nearby name match** compares a name read in a photo with the [offline directory](offline-places.md) of attractions, transport and shops within 150 m of that photo’s GPS. Matches require the same normalized name or alternate name. If several listings match, the closest three appear with the total number of possibilities. This clue can help identify a mall or station around a meal. It never changes the stop ranking or confirms a visit.

In Photos, open a thumbnail to step through the current results or choose **See evidence** on a grouped photo to inspect its stop. **With privacy cues** selects possible issues flagged by the description model. Other photos can still contain private content. Status shows how many photos have descriptions and captions for the active vision checkpoint. Searches and evidence views make no inference requests.

Use **Estimated offsets** to inspect [camera time estimates](pipeline.md#camera-clocks-and-gps), including those based on check-ins. **Missing UTC offset** selects photos with local clock time that cannot yet join a UTC-ordered stop. Choose [**Set offset**](#photo-offsets) if you know the correct offset. **Date only** selects folder dates without a time. **Undated** selects photos without a date. On a dated photo outside a stop, choose **See day** to inspect the other records from that date.

When a [Live Photo pair](pipeline.md#match-live-photos) is available, **Open paired photo** in Videos or Calendar opens the still. In Photos, choose **View keyframes** on its tile to inspect the clip’s sampled frames. Grouped tiles show the ID of each paired photo even if the cover is another shot. Both resources keep their recorded clocks, which can disagree.

Turn on **Group similar shots** to fold consecutive photos from one moment into a single tile. **View 2 shots** (or the indicated count) opens the group's previews in capture order. Switching grouping off restores the full grid. Nothing is deleted or relabeled.

Groups span at most 60 seconds with a known clock offset. All pairs must have DINOv3 cosine similarity of at least 0.98, and the category, evidence tags, extraction and description must agree. Owner-labeled photos stay separate. A group can hold up to 32 photos. Its cover has the highest mean similarity to the others, with ties broken by resolution then capture order. Similar appearances can still represent different subjects.

On any stop, choose **See evidence** to find the review form. If there is no question, choose **Review this stop** to add one, even for a strong suggestion or an unnamed stop. The question stays available in **Review places** until answered or skipped. Confirm, reject, choose another listing, type a name or skip. Your answer takes precedence in the title. The map ranking remains visible for comparison. Reopen History after a new import or reconstruction.

Each photo lists the models and checkpoints behind its classification and text extraction. New batches also show the reader version and run number. The `-long` suffix marks a successful retry with a larger output budget. `classify-shisa-de-v1` uses the typed decision API. Older records keep only the details recorded at the time. Use `crumbs runs --limit 50` in the same archive to inspect recent batches. A saved reading can come from a batch that later failed on another photo.

For a stop with [ambiguous check-ins](foursquare.md#explain-unlinked-photo-overlaps), compare the observation times and distances. **Confirm this check-in** links the selected version to these photos and uses its place name. This decision adds no directory ranking label.

## Calibrate place rankings

Open **Review places** and choose **Place candidates** in **Show** to focus on directory questions. The other filters cover check-in links, signs, unnamed food stops and stops changed by regrouping. Filtering keeps the priority order within the current queue. The totals and recent answers cover all questions. If a group runs out, choose **All questions** to continue. The progress line counts only current eligible judgments.

Look under **Nearby candidates** for up to five directory listings. If you recognize another listing, choose **Confirm this place** beside it. Your confirmation attaches to that listing. The original suggestion stays visible in History and receives no rejection. **Save name** records just the name, which can be useful when the place is missing from the list. Choose **Skip** if you are unsure.

When a later import renames a listing, your answer keeps the name you reviewed. Ask can still find the stop by its confirmed name. Older answers without a recorded name use the current listing.

### Search beyond the ranked candidates

In **Review places** or **History → See evidence**, open **Search offline directory**. Browse the nearest listings, choose a category or enter part of a name and press Enter. This keeps any draft in **Place name**. A listing can be near several businesses. Choose **Confirm this place** only if you recognize it.

The owner can request `GET /v1/review/{id}/directory` for an open question. It returns up to ten listings per page in distance order within 150 m of the photo stop. A stop with no position returns `located: false`. Search uses only the imported directory. The list can miss a business or include several nearby branches.

Supply `q` for a substring of a name or alias (up to 120 characters), `sector` for `food`, `lodging`, `transport`, `attraction` or `shop`, and `offset` from `next` or `previous` to page. The search folds case, Unicode width and punctuation. A result can include the alias that matched.

Send `{"answer":"select","choice":"…"}` with the returned `choice` to `POST /v1/review/{id}`. The listing already in the question uses the regular confirm action. Refresh if a listing, question or stop has changed. Selecting a place outside the ranked list preserves the existing scores and adds no calibration example unless the stop also has candidate evidence for that listing.

### Revise an answer or a skip

Under **Recent answers**, expand **Review again** and choose **Reopen question**. Crumbs withdraws the current answer, removes it from the next calibration report and puts a fresh question at the front of **All questions**. The prompt follows the current evidence, which may have changed. The previous answer stays in the log. Reopening never changes previously fitted weights.

**Recent answers** shows the last 20 actions. To reach an older answer, open the stop in **History → See evidence** and use **Review again** there. Only a current answer or skip that still matches the exact photos can be reopened. If the stop was rebuilt in another tab, refresh before editing. Open owner requests stay in the queue across reranking, even if the automatic question budget is zero.

`crumbs calibrate` reports how many stops have a confirmation or rejection of a specific directory candidate that still has evidence. A typed name may be an alias, so it supplies no yes or no judgment. Skips, sign readings and check-in answers also stay out of calibration. Each stop counts at most once.

With at least 30 eligible answers including both confirmations and rejections, the report fits new weights. The top-level scores measure the same answers used for fitting. The command prints a single JSON object. `active` identifies the weights for the next reconciliation. A report with `status: fitted` leaves those weights alone. If the sample is insufficient, `--apply` returns exit code 1 and keeps the active set.

### Compare with unseen listings

Read `held_out` in `crumbs calibrate` before deciding whether to use the fit. Crumbs divides the reviewed directory listings into up to five groups. For each group it fits temporary weights on the other listings and measures both those weights (`fitted`) and the original defaults (`hand`) on the held-out answers. Each stop contributes once. All answers about one listing stay together. Different records for the same business can still fall into different groups. The comparison needs at least two distinct listings with confirmations and two with rejections so that every training group has both answers.

- Higher `accuracy` means more answers matched the prediction at the weak-candidate threshold.
- Lower `brier` and `log_loss` mean the probability estimates came closer to the answers. Both use a logistic curve centered on each set's weak threshold. A ten-point increase in the evidence score adds one to the log odds.
- These scores measure a particular candidate at a reviewed stop. They cannot tell you how often the whole ranking picked the correct business. The review queue favors uncertain stops, and a small sample can produce unstable scores.

To use the weights fitted on all eligible answers, run `crumbs calibrate --apply` and then `crumbs reconcile`. To return to hand-set weights, run `crumbs calibrate --reset` and then `crumbs reconcile`. Neither option changes owner answers.

## Repeated dish names

Choose **History → Photos → Repeated dishes**. Search within the names or leave the field empty for all repeats. Use the photo count button on a name to inspect the readings, then **See evidence** on a photo to check the source at its stop. **Back to dish names** returns to the previous list and scroll position.

`crumbs recurring-dishes` lists dish readings that appear in grouped food photos on two or more local dates. Give it a phrase such as `crumbs recurring-dishes 'tea cake'` to match words in the name. The count of dates comes first, with the newest supporting photo breaking ties. Ten photos on the same day contribute one date.

The [meal evidence rules](#possible-meals) apply to each photo. A reading can qualify at any hour. The grouping ignores case, character width and extra whitespace but preserves spelling and punctuation differences. It does not combine translations or establish what anyone ate, ordered or liked.

The owner API accepts `/v1/photos?scope=recurring` with optional `q` and `offset`. Each of up to 24 results includes a representative photo and a `dish` summary. Add `dish=ID` using the summary's `id` to page through matching photos from newest to oldest. The detail response shows the reading from each photo. The archive must still contain supporting evidence on two dates for that selection.

Try asking “Which dishes appear most often?”, “Repeated dishes in 2025-11” or “What dishes did I photograph most often on my last trip?”. These owner lookups run locally even with agent mode enabled. Ask returns up to six names and cites the earliest and latest supporting photos for each. A question about eating still gets photo evidence only.

Choose a dish in Ask to open the supporting photos or **Open matching dish names** to see the full ranked list. The period and trip stay in effect while searching the list. **All dates and trips** clears those limits and keeps the words in the search field.

Use the returned `dish_filters` with `/v1/photos` to see the complete selection. `period` accepts YYYY or YYYY-MM. `trip` is the current trip membership key. Crumbs counts distinct local dates after filtering by period and trip stops. A regrouped trip with different members requires a fresh lookup.

## Possible meals

Open **See evidence** on a stop to look for a meal suggestion above its photos. `crumbs meals` counts tentative types and unknowns. `crumbs meals 2025-03-01` lists the suggestions, supporting photo IDs, local times and visible dish readings on one day.

The rule requires a food classification and a dish marked visible in the same photo. It skips indeterminate readings, menu, receipt and document photos, and detailed evidence tags that omit a dish. Older classifications without detailed tags still need an explicit visual reading. The clock comes from the supporting photos.

- If all eligible names match a short English and Japanese drinks list, the suggestion is drinks. Recognized snacks, alone or with those drinks, suggest a snack.
- Otherwise, all supporting local times must fall within one period. The windows start at 05:00 for breakfast, 11:00 for lunch and 17:00 for dinner. They end before 11:00, 15:00 and 22:00 respectively. Gaps and conflicting windows remain unknown.

These are heuristics. They can miss late meals, misinterpret an unfamiliar drink name, or inherit a bad camera clock. They do not establish an order, who ate the dish or the venue. They have no effect on place scores.

Try asking “What did I have for lunch in Kyoto on 2025-11-24?” or “Where did I have noodles for dinner in 2025-03?” The built-in search can filter possible breakfasts, lunches, dinners, snacks or drinks by local date, month, year and approximate area. Use the meal after the dish name and put any area and date at the end. Results show the latest matching moment per stop. The dish words must match one visible dish. Menus alone cannot satisfy this filter. With agent mode selected, the model can request the same filter or inspect the timeline and explain its uncertainty.

## Owner API

`GET /v1/videos` lists up to 24 clips and their frame offsets per page. Use `scope=undated` to narrow the list and pass `next` as `offset` to continue. `GET /v1/videos/{id}/frames/{at_ms}` returns a checked JPEG for a listed offset, or 404 if it is missing or damaged. Neither route returns a source path or coordinates.

`GET /v1/history` returns summary groups and cover photo IDs. Pass one selector to open a timeline, for example `?day=2025-11-24`, `?trip=5` or `?place=p1`. Use the keys returned by the index. A place key is opaque. Follow `next` as the next `offset` until it is null. The response contains up to 16 stops with the same evidence cards as Ask. Use `?visit=1` to include the photo-level evidence and moment boundaries for a single stop.

The first page of `?trip=5` also returns `trip_days` with counts of photo stops, photos in those stops, check-ins and overnight records. Select a date with `?trip=5&on=2025-11-24`. This filters the stops before pagination. The first page includes `trip_day.checkins` and that night's lodging evidence, even when the stop list is empty. A missing UTC interval makes the check-in count and list null. Every page includes the current `trip_key` so a client can detect regrouping.

The day of a stop is the local date of its first photo. A night uses the previous evening's date for the local 03:00 observation. A check-in must fall between the first and last stop in UTC, inclusive. Its date uses the recorded offset, or UTC if missing. That date may lie outside the camera dates. Time overlap alone cannot identify a stop or establish that the venue was part of the trip. The full calendar (`?day=…`) is independent of trip membership.

`GET /v1/photos?q=soup&scope=all` searches up to 160 characters across current readings with an in-memory index. Results include at most 24 photos per page, newest first and undated last. Send `next` or `previous` as `offset`. Other scopes are `caption`, `text`, `privacy`, `uncertain`, `recovered`, `ungrouped`, `estimated`, `adjusted`, `no-offset`, `date-only` and `undated`. Only the active vision model, checkpoint and description version contribute captions.

`scope=uncertain` selects items with `uncertain_reading: true`. An abstention with no supporting text, names or dishes stays outside this scope. `scope=recovered` selects items with `classification_recovered: true`. Both flags refer to active records. You can see them in ordinary search too. These filters run offline and leave the saved results intact.

With `grouped=1`, only groups that match in full are folded before pagination. `matched` counts all matching photos and `total` counts tiles. Each cover includes `burst.photos` and the minimum pairwise cosine in `burst.minimum`. By default `grouped=0`.

### Photo offsets

In **History → Photos**, choose **Set offset** on a photo with a missing or estimated offset. Check the local time. Enter the UTC offset in effect at capture, including any daylight saving adjustment, such as `+05:45`, `-03:30` or `Z` for UTC. Check the UTC date and time in the preview before choosing **Save offset and rebuild**. Closing before saving leaves the photo unchanged.

After the app reloads, choose **Saved offsets → Review offset** to revise or clear a correction. The dialog shows what will apply after clearing. A recorded offset or a date without a time cannot be edited.

`GET /v1/media/{id}/offset` returns the local time, active offset and its source, the automatic estimate, any saved owner offset and an opaque key. Only photos with a time of day and no recorded offset accept a new value. `POST` to that path with the latest `key` and `offset_min` in minutes east of UTC, from −720 to +840. Send an explicit `null` to clear the saved value. A stale request returns 409.

An owner offset applies only to this photo at this camera time. It never propagates to another photo. A newly recovered camera offset takes priority. `GET /v1/photos?scope=adjusted` finds all saved offsets, even if no longer active. Saving or clearing an offset also refreshes pending offline stages in one transaction. Stop and trip membership can change. Reload after saving. A photo batch cannot be withdrawn until its saved offsets are cleared.

The API requires the owner token when authentication is configured. It returns local IDs, never raw check-in identifiers or original file paths. Stop, trip and segment IDs can change on regrouping.

## Source dates

In Calendar, dots mark photos, videos, check-ins, travel records, estimated visits and GPS history. Choose a date for details. Stops appear by the local date of the first photo in each visit. Photos taken after midnight also appear on their own dates, with the visit date shown. Photos outside visits have their own viewer, including ones dated only by folder. Completely undated photos and videos are counted separately.

The calendar preserves the clock each source provides. Dates can differ across sources for the same instant.

| Source | Calendar date |
| --- | --- |
| Photos | Camera, filename or folder date. A folder date has no time of day. |
| Videos | Capture metadata, filename or folder date. A container creation header alone leaves the clip undated. |
| Foursquare | Provider offset applied to UTC when known. Otherwise UTC, labeled accordingly. |
| [Google Timeline](pipeline.md#google-timeline-visits) | Start of the estimated visit at the source offset, or UTC for epoch clocks. The interval can cross midnight. |
| Wanderings and owner device | UTC. Separate counts and time spans for each source. No coordinates in the day response. |
| TripIt and [other iCalendar events](itineraries.md#other-icalendar-events) | Start date as recorded in the active plan. Floating clocks stay unresolved. |
| [Booking email](msgvault.md#import-booking-plans-into-crumbs) | Start date in the active structured reservation. The message date only orders revisions. |
| Flighty | Exported departure day. The detail separates scheduled and actual airport clocks. |

The `source_events` view links each current fact to its source record and import. It excludes superseded check-in versions and canceled travel records. Travel records alone cannot establish attendance. Days with GPS observations alone can be browsed.

Use `crumbs events` for an aggregate inventory or `crumbs events 2025-03-01` for private details. The owner’s `GET /v1/events` adds the daily counts. The first page of `GET /v1/history?day=2025-03-01` includes `events` alongside the paged visits. Refresh Calendar after an import. Source records appear before any model processing.

## Private home periods

Open **History → Trips → Review home periods** to see the approximate areas. The app fetches this list only when you open the window and clears it when you close it. **Confirm home** records your answer. **Exclude period** lets you review the effect before rebuilding trips. **Clear answer** returns to the estimate. If the active periods change, closing this window reloads the app.

Crumbs estimates a home baseline from local nights with observations between 22:00 and 06:00. A night counts once, in its most frequently observed grid cell. Each month needs at least four nights near the strongest cell. Adjacent months within 2 km can form one period. A single month needs at least ten nights. A long stay away can look like a move.

The owner-only `GET /v1/home-periods` returns dates, supporting night counts, approximate offline areas and decisions. No home coordinates or individual night records are included. The read-only agent cannot use this endpoint. A period is a baseline for estimating travel, and cannot establish an address.

To edit, send the period’s `key` and `revision` to `POST /v1/home-periods` with `decision` set to `confirm`, `exclude` or `clear`.

- A confirmation keeps the period active. Clearing an answer restores the inferred baseline.
- Excluding a period retains its evidence and removes it from travel calculations. Dates without a baseline use the preceding active period or, if there is none, the first active period. With all periods excluded, trips and away-night suggestions disappear until a period is reactivated. Photos, visits and owner answers remain.
- Changes to the active periods refresh trips and legs in the same transaction. They can leave a trip name or overnight answer unmatched. Reload the map after a change. If the baseline is stale, rebuild the pending stages in Status before editing.
- Each answer follows the same dates, estimated center, night count, months and algorithm. A changed estimate can leave an earlier answer detached. Crumbs retains that answer and reports the detached count. It never transfers the answer to different evidence.

## Trip names

In **History → Trips**, open a trip and choose **Rename trip** or **Name this trip**. Edit the title and select **Save name**. Search Trips by either name. **Edit trip name** lets you restore the suggestion. If two tabs disagree, reload the trips and review the latest name before editing again.

If a rebuild changes a trip’s photo set, **Unmatched trip names** appears in Trips. You can reuse a name on the appropriate trip, keep it for the original group or clear it.

Crumbs suggests a title using the most frequently observed towns and countries on away stops. An owner name takes precedence in History, Stays and the private map. It leaves the original suggestion, trip boundaries, source data and scoring untouched. The read-only agent and `export-spike` do not receive owner names.

The first page of `GET /v1/history?trip=5` includes `trip_name` with `name`, `suggested` and `source`. To save a title, send its `trip_id`, `key` and `revision` to `POST /v1/trip-name` with `name` set to a printable string up to 160 characters. Send `name: null` to restore the generated name. The server returns 409 if the trip or answer changed.

Names follow the exact photo set across rebuilds. A split, merge or other membership change can leave a saved name unmatched. `GET /v1/history` lists these under `detached_trip_names`. To clear one, send its `key` and `revision` with `trip_id: null` and `name: null`. Changes append to local history. An active owner name protects its photos from import removal, even while unmatched.

## Ask about trips

Try an explicit trip question in the owner app or CLI. These questions stay local with or without agent mode. The read-only agent token cannot access them.

```sh
crumbs ask "Show my trips in 2025"
crumbs ask "My latest trip to Kyoto in March 2025"
crumbs ask "Trip timeline called Tea trail"
crumbs ask "Trip #5"
```

Search the current title after “called” or “named”. For geographic searches use “to” or “in” followed by an approximate offline area. An optional year, month and year, `YYYY-MM` or `YYYY-MM-DD` at the end filters by [trip dates](#trip-dates), including check-ins and overnight records. A combined area and date search still needs a photo stop matching both. Missing observations can leave a trip out.

You can also ask “Where did I stay on my last trip?”, “My confirmed stays during my trip to Kyoto” or “Flights from JFK on trip #5”. If several trips match, Ask lists the trips so you can choose one by number. Overnight answers use the same [night associations](#ask-about-nights-away) as History. Flight records must overlap the trip in time. The photo timeline may miss a flight just before the first stop or after the last.

Ask returns up to six matching trips. The date range uses the first and last photo stops. Check-in totals count time overlaps. GPS night counts include overnight evidence even if the owner rules out a hotel. A single result includes the first six distinct dates of the whole trip in order of the first contributing record. The same date can recur after a time zone change. Its stops are counted together. Areas come from the available trip legs. Choose **Open trip** for the complete History view. Trip numbers can change after a rebuild. A button from an old answer checks the photo set before showing the current trip.

## Stop boundaries

Choose **History → See evidence → Split or join stops**. On an edited stop the button says **Review edited boundaries**. Compare the photos around each gap. Filter by date, time or an exact photo ID such as `#42`. Choose **Split here**, **Join stops** or **Undo edit**, read the effect, then choose **Cancel** or **Apply and rebuild stops**. Close the dialog to reload the app.

**History → Calendar → Stop edits** lists active and unmatched decisions. You can clear an edit there even if the original stop is no longer visible.

Crumbs orders timed photos by UTC, then by local photo ID for identical timestamps. An owner can separate two consecutive photos or join two neighboring photo stops. A shared timestamp does not establish which photo was taken first. The original clocks and positions stay unchanged.

The owner-only `GET /v1/stop-boundaries?visit=ID` shows internal and adjacent boundaries. Compare `stop_key` with the key on the single stop returned by `GET /v1/history?visit=ID`. Each option has a pair of camera-local times and photo IDs, elapsed seconds measured in UTC, a distance when both positions are known, and an action. A large gap or a jump in location deserves a closer look before joining.

Send the option's `key`, the response's `state` and the action as `decision` to `POST /v1/stop-boundaries`. The actions are `split`, `join` and `clear`. A successful edit replaces the affected stops and their place candidates, then updates dependent stages in one local transaction. The response includes the current `before` and `after` stop IDs when the boundary is present. IDs, days, trip groupings and rankings can change. Reopen History after an edit. A stale view, pending reconstruction or a concurrent archive update can return 409.

Each edit depends on the complete original groups, photo IDs, clocks and positions. `GET /v1/stop-boundaries` without a selector lists active decisions. A changed group can leave a decision `detached`. It can apply again if the original evidence returns. An owner can clear it from this list. A [trip edit](#trip-boundaries) can similarly detach when stops change. Place answers only follow an exact photo set. A changed set goes back to review.

## Trip boundaries

In **History → Trips**, open a trip and choose **Split or join trips**. If you've changed the trip, choose **Review edited boundaries**. Filter by date, place or trip name. Compare the photos, local times and elapsed gap. Select **Split here**, **Join trips** or **Undo edit** to see the effect. **Cancel** leaves everything as it was. **Apply and rebuild trips** saves the change. Close the dialog to reload the app and its map.

From the Trips list, **Trip edits** shows active changes and earlier decisions that no longer match. You can undo a change here even after the original trip disappears. A long gap alone cannot tell you whether trips belong together. Check the dates before joining them.

The owner-only `GET /v1/trip-boundaries?trip=KEY` uses the current `trip_name.key` to list possible edits. Each row shows the adjacent stops in camera local time, their approximate nearby towns when known and the gap in seconds measured in UTC. An edit never divides a stop. A split creates separate trip intervals. A join combines consecutive trips and can include intervening nights or plans. Visits previously outside those trips stay outside.

To apply an option, send the response's `state`, the option's `key` and its `action` as `decision` to `POST /v1/trip-boundaries`. Actions are `split`, `join` and `clear`. A successful change rebuilds trips and legs in the same transaction. Trip IDs, names and map groupings can change. History returns `boundary_source` to distinguish edits from inferred groups. A pending rebuild affecting trips, a concurrent update or an old view can return 409.

`GET /v1/trip-boundaries` without a trip lists current changes. An unmatched change remains visible as `detached` and accepts `clear`. [The original evidence](pipeline.md) determines when a rule can apply again. A restored photo group can recover an earlier owner title.

## Trip dates

In **History → Trips**, open a trip and expand **Trip dates**. Each recorded date shows counts for photo stops, their photos, Foursquare check-ins and overnight GPS records. Dates with no records are omitted. Long trips can be filtered by month. Use **Only dates without photo stops** to find check-ins and overnight evidence outside the photo timeline.

Open a date to see its check-ins, overnight evidence and stops. **Previous date** and **Next date** follow the current filters. **Back** returns to the selected date in the list. The full Calendar can include other events on the same date. Check-ins here fall inside the trip's time window and may be unrelated to the photo stops. See [the source clock rules](#owner-api).

## Trip legs

Open **History → Trips** and select a trip. Expand **Trip legs** to open an approximate area and see just its visits and overnight evidence. Longer outlines have a filter for area names and displayed dates. A GPS night means the location track covered 03:00. Confirmed stays have a separate count. A leg with no photos can still have a GPS night.

The mini-map numbers the legs in time order. Select a number to open that leg. A **+** groups nearby markers at the current screen size. Select it to narrow the list, then choose **Show all** to restore the full outline. Dashed lines indicate consecutive mapped legs. They break at unknown or unmapped legs and can omit a connection at the edge of the projection. They cannot tell you how you traveled.

Each mapped leg has a known area and a timed photo stop. The owner response includes a `point` in longitude, latitude order, rounded to a tenth of a degree from the first stop. This is approximate and remains private. Legs supported only by GPS nights have no marker. The [coastline](https://github.com/topojson/world-atlas) ships with the app and works independently of the main map tiles.

`crumbs run --no-inference` builds the outline locally. Within a trip, the stage orders timed stops and overnight points by UTC. A leg follows the first point within 25 km, in the same estimated country and time zone. A gap over 36 hours, an unknown area or a change in these bounds breaks the grouping. Untimed visits stay in the full trip. Dates span camera days and the evening labels of overnight points.

The label uses the most frequent area at overnight points, or at stops if there are no such nights. Crumbs uses the offline GeoNames town within 15 km or its region within 40 km. Otherwise the area stays unknown. The radius, time gap and approximate names are heuristics. The outline cannot establish a route or an exact municipal boundary.

The first page of `GET /v1/history?trip=5` includes `segments`. Pass a returned ID as `?segment=1` to open that leg. After input changes, outlines stay hidden until the segment stage runs again.

## Inspect detected regions

When [saved SAM regions](regions.md#inspect-a-region) exist for a photo, the viewer can outline the best detection for each prompt. **Zoom to region** shows an enlarged crop and whether the original or the analysis copy supplied the pixels.

## Visually similar photos

Open an evidence photo or a map preview and choose **Similar photos**. The viewer shows up to 12 nearest images, including photos without GPS. Move between matches with the arrow keys or thumbnail strip. **Back to original** returns to your starting image. A high cosine score indicates similar image features. It cannot establish a venue or meal.

The local API caches up to 256 MiB of vectors, IDs and norms for one embedding model and dimension after the first request. Editing the embeddings invalidates this index. Larger collections use the same exact cosine search in streaming batches. The viewer and Ask share the index within one server. Photo dates and visit assignments always come from the current database snapshot.

The comparison uses stored DINOv3 vectors locally and needs no inference server. Run `crumbs embed` with a local checkpoint first if the archive has no vectors. Only the same embedding label and dimension are compared. Keep `DINOV3_LABEL` distinct for different checkpoints.

- `crumbs similar --photo 1` returns the nearest photos for media ID 1.
- `crumbs similar --threshold 0.98` counts all near-duplicate pairs and prints up to 25.
- `GET /v1/media/1/similar?limit=12` is owner-only and accepts limits from 1 to 50.
- The Ask tool `similar_photos` starts from a photo ID already returned by another lookup and shows visual matches with a visit. As with any hosted Ask session, tool results can be sent to the configured provider.

## Plans and overnight evidence

**Plans** lists [imported itinerary events](itineraries.md), including events outside the photo timeline. Trips show overlapping plans. Timed overlap uses UTC. Date-only or floating entries are compared with the trip's local dates or clock times. This association is inferred. Plans cannot change a trip’s dates.

**Possible flight connections** links a trip to the photo stops just before departure and after arrival. Open either stop to inspect its evidence. The times are local to each airport, with a UTC offset. A Flighty record with actual times takes precedence over its schedule, and diversions require actual times. Separate reports remain separate. These links cannot establish that you boarded.

To suggest a connection, Crumbs looks for consecutive stops in UTC bracketing a flight of at most 24 hours. Each stop must be within 12 hours of its end of the flight and within 50 km of that airport, closer to it than the opposite airport. One stop can fall outside the trip if it belongs to no other trip. Conflicting stops, missing locations, uncertain times, cancellations and tentative bookings can prevent a link. There is no change to trip boundaries or source records.

**Stays** shows overnight stops more than 75 km from the [active home baseline](#private-home-periods) for that night. A dwell must span 03:00 in a known time zone. Its label is the previous evening's date. Each such night is counted separately, even in a multiday dwell. The location track can contain gaps, so this does not establish that anyone slept there. A night appears on a trip only if that instant falls inside exactly one inferred trip.

**Planned stays** in this tab also works without a home baseline or GPS history. It lists paired TripIt markers and named, confirmed email reservations separately. Each card spans check-in through the night before checkout. Overlapping plans stay visible with a warning. The summary counts each planned night date once across all sources. A location label is an offline estimate from the TripIt coordinates. Use **Compare nearby check-ins** to see names that agree or differ. Related GPS dates can open the source timeline. These plans are unverified even when the owner has reviewed a nearby GPS night.

Select **Review this plan** to record whether you stayed at that property for the full interval. **Stayed as planned** confirms exactly those dates and that property. **Different or cancelled** records that the plan does not describe the full stay. It does not establish what happened instead. **Change answer → Clear answer** removes the current decision. None of these actions changes the source booking, GPS night reviews or trip dates.

Answers apply to the specific version of each source event, including both TripIt markers. If an event changes, gets cancelled or pairs with another marker, the old answer appears under **Answers to changed or inactive plans**. Clear it there if needed. Withdrawing an update can bring the original version and its answer back. Active and detached answers protect the original import until cleared.

`crumbs lodging` reports counts for plans, distinct planned dates, overlaps, GPS night links and answers. The private `GET /v1/lodging` response includes individual `scheduled` records, a `planned_dates` count and `detached_plans`. The owner can send the review key, revision and decision (`stay`, `dismiss` or `clear`) to `POST /v1/lodging/plans`. A changed version or concurrent answer can return 409. No planned night is added to the GPS count.

Evidence within 150 m is shown by source. A lodging-category check-in or a GPS photo classified as lodging can be linked up to 12 hours before or six hours after the overnight instant. Nearby map listings are alternatives, with at most three shown. Other lodging check-ins during trips are shown separately.

- TripIt plans pair adjacent check-in and checkout markers with the same normalized name, positions within 150 m and one to 60 nights between them. Known instants use the estimated time zone at the lodging coordinates for this pairing. The plan must include that night and be within 150 m of the dwell.
- A [booking email](msgvault.md) has no coordinates in Crumbs. It appears beside a night only if it reports a confirmed reservation for one to 60 nights covering that date and exactly one nearby lodging check-in has the same distinctive normalized name. An interval with clock times must include the 03:00 observation, using UTC when possible and local times for floating clocks. The property can still be wrong. Only the owner can confirm a stay.

Choose **Review this night** in Stays or in a trip. Confirm a stay with or without a name, mark the stop **Not a stay**, or clear a previous answer. The optional name field offers suggestions from the evidence. It starts empty. Each save appends an owner decision for just that night. Confirming a stay does not confirm a booking, check-in or map entry. Dismissing one leaves the evidence available.

The night follows unchanged GPS dwell times, center, local night, overnight instant and time zone through a rebuild, independent of a stay or trip ID. A changed dwell, time zone or home baseline can leave an answer without a matching night. The answer remains in the store and does not transfer automatically. Refresh Stays before answering again after another edit.

The owner can send `POST /v1/lodging` with `key` and `revision` from the night’s `review`, `decision` set to `stay`, `dismiss` or `clear`, and an optional `name` for a confirmed stay. An outdated answer or missing night returns HTTP 409. The read-only agent cannot fetch or save lodging judgments.

Run `crumbs lodging` for aggregate counts, including confirmed and dismissed nights. The owner's `GET /v1/lodging` shows the evidence without home coordinates, file paths or provider account IDs. `GET /v1/history` includes plans. A trip's first page includes overlapping events and overnight evidence. These results are computed locally on demand and do not require another inference run.

### Ask about nights away

To search the plans themselves, try **My planned stays**, **Hotel bookings at North Wind Inn in 2025**, **Scheduled stays in Kyoto on 2025-03-01** or **Hotel reservations on my last trip**. These questions return up to six plans, latest arrival first, with any owner answers shown separately. First and last refer to arrival. A date matches any planned night, excluding checkout. Trip scope uses overlap with the trip’s local calendar dates. Area searches require TripIt coordinates. Email plans can match by date or property name. The owner can open nearby Foursquare evidence from a TripIt result.

Try **Where did I stay in Kyoto in March 2025?**, **My last confirmed stay**, **When did I stay at North Wind Inn?** or `crumbs ask 'Where did I stay on 2025-03-01?'`. Use the date of the evening. Ask uses approximate offline areas and searches only your confirmations by property name. Unnamed stays remain unnamed. Unreviewed plans and check-ins can appear as clues for a possible night. Nearby listings, dismissed nights and rejected plans stay out of the answer.

A plan you marked **Stayed as planned** supplies one confirmed night for each date before checkout, even when no GPS data exists. The summary counts each night date once. Multiple sources, including any differing confirmed names, appear as separate records. First and last refer to evening dates. Ask shows up to six records with confirmations first. **See night** opens the GPS evidence. **See plan** opens the specific booking, with a warning if its version or answer changed after the question.

These explicit English stay questions run on the owner’s machine even with `--agent`. The read-only agent token cannot use this lookup. Other free-form questions can still reach the configured Ask model.

## Check-in history

**Check-ins** shows the most recent version of every imported Foursquare observation, including those with no photos or known venue. Search by venue, category or date, filter by year, and use **Older** or **Newer** for the next page. A repeat count opens all visits to that same Foursquare venue across all dates, even if its displayed name changed. Identically named branches with different provider IDs remain separate.

Search also checks earlier recorded names for the same check-in. A result shows the current name and up to three earlier entries. The interface flags a differing venue ID. This documents a difference in the source records, which can happen for reasons other than a rename. Earlier names do not transfer to other visits. Repeat counts, dates, area and venue filters always use current observations.

Change **Newest check-ins** to **Venues · most check-ins** to group the filtered results by Foursquare venue ID. **Venues · multiple dates** keeps only venues with matches on two or more dates and ranks by distinct dates. Counts, date ranges and photo stop links cover just the matches. The latest matching check-in supplies the name and category. Unknown offsets use UTC, marked in the row. Observations without a venue ID are omitted from both rankings. **See check-ins** opens the underlying records with the same filters. **Back to venues** restores the previous page.

Choose **Check-in stops** for [possible stops without a photo match](foursquare.md#check-in-stops-without-a-photo-match). Each row shows the matching check-in times and any nearby GPS dwell that overlaps a check-in. The times do not establish visit duration. **How stops are counted** explains grouping and exclusions. **See day** opens the source date. **Show matching check-ins** returns to individual records with the same filters, including matches set aside from the stop count.

Switch **All possible stops** to **GPS support** for groups with at least one matching observation near a GPS dwell during its recorded interval. **Multiple check-ins** requires two or more matching observations within one group. The totals in this selector reflect your other filters. **Show check-ins without stop filters** keeps those other filters and returns to the timeline.

The owner endpoint `GET /v1/checkins` accepts `view=venues` and `view=returns` for the two rankings. `total` counts venues. `matching_checkins` includes all observations that passed the search filters, including those counted in `without_venue_id` and ones that appear on a single date. Use a row’s `id` as `venue_at` with the original search filters and omit `view` to see those observations.

Use **All directory evidence** to filter on shared IDs, possible or ambiguous matches, conflicts and missing coordinates. Each row shows up to three local map entries and the distance between the venue positions. A match explains why the same place may appear under another name. It cannot establish that a photo was taken there.

Times use the check-in's recorded offset. When it is missing, the page explicitly marks UTC and filters on that date. **Related photo stop** opens the evidence from a match in time and distance. Rejecting a link leaves the original check-in in this view. The header shows the last successful sync and any difference between the reported total and the last full scan.

Choose **See day** for the source timeline on the displayed date. **Back** returns to the same filters and page. Use **All photo evidence** or the owner endpoint's `photos` parameter to narrow the list.

| Filter | API value | Includes |
|---|---|---|
| Linked to a photo stop | `linked` | A current link to a stop, inferred or confirmed |
| No photo stop link | `unlinked` | No such link, including rejected or ambiguous associations |
| Near a stop, no link | `overlap` | Unlinked check-ins within 150 m and 30 minutes of a photo stop |
| Photos on date, no link | `same-day` | Unlinked observations with an imported photo dated that day |
| No photos on date | `no-photos` | No imported photo with that date, even a date from a folder |

The date comparison uses camera or folder dates. Stop links use UTC intervals and distance. A link can cross a date boundary. Run `crumbs run --no-inference` after importing to refresh stop links. None of these filters can establish what happened at the venue.

Choose **Near a stop, no link** for [possible overlaps](foursquare.md#explain-unlinked-photo-overlaps). Use **Inspect photo stop** to compare check-ins with the photos and competing venues. The times on a photo stop use the camera clock. The time gap uses UTC. **Back** restores the same page and filters.

The owner endpoint `GET /v1/checkins` returns up to 40 observations per page ordered by UTC time, newest first. Use `q`, `area`, `year`, `month` (01 through 12), `offset` and optionally `venue_at` (a local observation ID) to filter. The optional `directory` values are `linked`, `suggested`, `ambiguous`, `conflict` and `unlocated`. A venue can have more than one kind of evidence. An area filter requires a known venue position. Follow `next` or `previous` as an offset. Reopen after a sync to refresh the list. Provider IDs and exact coordinates stay out of this response. [Check-in questions](foursquare.md#use-check-ins-in-ask) in Ask can open the same filters.

### Saved and liked venues

In **History → Check-ins**, choose **Save venue** to keep a place for later or **Like** to say you liked it. Choose **Saved** or **Liked** again to undo that choice. Change **All preferences** to **Saved venues** or **Liked venues** to review them. Switch to **Venues · most check-ins** for one row per venue and use **See check-ins** for the underlying dates. On phones, **More filters** reveals area, month, year and photo and directory evidence. Collapsing the filters keeps them in effect.

A saved venue belongs on your private shortlist. A like records an explicit preference. Either, both or neither may apply. A repeat check-in never sets either choice. These choices cover all dates at the same Foursquare venue ID, including future check-ins and name changes. A different branch with the same name has its own choices.

Try [asking](foursquare.md#use-check-ins-in-ask) “My shortlist in Kyoto” or “Which places did I like on my last trip?” and choose **Open matching venues** to see the results here.

If **Inactive choices** appears, a source edit left some choices without a current check-in. Open it to inspect the earlier venue names and use **Clear choices** to remove both preferences for one of those venues.

On `GET /v1/checkins`, use `preference=saved` or `preference=liked` with the usual filters, including `view=venues`. Rows with a venue ID include a `preference` object with an opaque `key` and booleans `saved` and `liked`. Post that object with the desired two booleans to `/v1/checkins/{id}/preference` using the row's local ID. A stale key or unchanged request returns 409. These routes require owner access. No choices are sent to a provider or used in place rankings.

When a sync changes venue IDs, `inactive` counts choices that no longer match any current check-in. Request `?preference=inactive` with only an optional page `offset` to inspect the original names. You can clear both flags on an inactive choice. A later check-in at the original venue ID makes an uncleared choice active again. Clear choices based on an import before withdrawing it.

## Ask about an area

Try `crumbs ask "What did I eat in New York City, USA?"` or `crumbs ask "Have I been to 京都 in November 2025?"`. The parser and Ask tools share a local index of stops with GPS centers. Names can be cities, regions or countries. When two regions have a town of the same name, add a comma followed by the region or country. A city takes precedence over a region of the same name containing that city. Append "region" to ask for the wider area.

[GeoNames](https://www.geonames.org/) data (CC BY 4.0) comes from the installed reverse geocoder and [geonamescache](https://pypi.org/project/geonamescache/). The nearest town on an approximately 1 km grid supplies a city name within 15 km, and region and country within 40 km. Larger settlements also have overlapping search radii of 3–25 km depending on population, including alternate spellings and names in other scripts. Area names are approximate. Boundaries, sparse data and distant fixes can affect the results. An empty lookup cannot establish that you never went there.

No geocoding request leaves the machine. The model tool descriptions omit the list of areas in the store. As with any hosted Ask query, the model can receive the question and matching evidence.
