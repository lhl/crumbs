# Incremental processing

```sh
crumbs sources
crumbs imports foursquare
crumbs status
crumbs run ~/Pictures/export
crumbs run
crumbs runs
```

`sources` lists the built-in readers, marks network commands, and reports record counts and the most recent import record (UTC) for each source. These counts reflect evidence retained in the store. For example, they count the latest version of each check-in, active TripIt plans and all Flighty flights including cancellations. Replaying a file may reuse the same record, and the device uses one record across posts. A live Foursquare sync starts a batch only when it saves a new or changed observation. Use `status` for the latest completed sync.

Source import commands such as `import-tripit`, `import-photos` and `import-foursquare` write one JSON object with their counts to standard output. `sync-foursquare` writes the final counts there too, with progress on standard error. Scripts that parsed the earlier command prefix and Python dictionary should read JSON instead. Check the exit code as well. A photo import can report individual analysis failures and exit unsuccessfully.

`run`, individual reconstruction stages such as `group`, and `embed`, `classify`, `classify-labeled` and `extract` also return JSON reports. The three classification and extraction commands write progress to standard error. On model request failures, they still report counts and exit with code 1. Check `failed` and `unattempted` before resuming. A setup error or a change to the selection can end the command with code 2 before it writes a report.

The registry in `crumbs/sources/` handles CLI registration and inventory. New readers accept a connection and parsed arguments, validate the source-specific format, own their transactions and return aggregate statistics. Attach a reader to a source with a count query, source import kinds, evidence description and explicit network setting. Keep private values out of both output and validation messages.

`status` reports the selected model roles, evidence counts, missing inferences, stale reconstruction stages and the latest unsuccessful or unfinished stage runs. It does not contact model servers.

## Check batch size before sending photos

Open **Status → Processing** for the server’s pending photo counts. When the individual commands would select a different number of photos, the app shows both counts. In the terminal, run `crumbs status` or `crumbs-shisa status` with the same archive and model settings as the intended command. The counts cover the photos currently in the archive.

| Command | Status field | Which photos qualify |
| --- | --- | --- |
| `run` | `pending.classify` and `pending.extract` | Missing a production result for the selected model, allowing any checkpoint |
| `classify` | `standalone_pending.classify` | Missing a production classification from the configured checkpoint |
| `extract` | `standalone_pending.extract` | Eligible under the current classifications and missing an extraction from the configured checkpoint |
| `classify-labeled` | `comparison_pending.category` | Owner category label and no comparison classification from this checkpoint |
| `classify-labeled --cue menu` | `comparison_pending.cues.menu` | Latest menu answer is yes or no and this checkpoint has no comparison classification |

Individual commands can select thousands of photos even if `run` has nothing left to do. Comparison results never satisfy production work. Check again after a scan or classification pass, which can change the extraction count. These figures count photos. Retries and multiple prompts can increase requests. In `batch`, a positive `remote` count means a batch can send photos off the server.

**Labeled comparison** appears in Status when a comparison would send photos. Its main count is for category labels. Each [cue option](model-endpoints.md#check-a-single-cue) is a separate selection and can include the same photos. Do not add the counts together. The first successful comparison saves a decision for that photo and checkpoint across all these options. Refresh the counts after each batch. The web app shows the server's configuration. Use `crumbs-shisa status` to preview the hosted launcher.

**Recovered classifications** in Status (`counts.recovered_classifications` in the CLI) counts active results explicitly marked as recovered from partial replies by an older reader. Some evidence labels may be missing, which can affect which photos get a text reading. They remain active until superseded. You can [classify individual photos](#classify-selected-photos) without starting the full checkpoint batch. When shown, classification confidence is the model's own estimate.

While photos are processing, refresh **Status** or check `unfinished_runs` in `crumbs status`. The latest unfinished classification, extraction, caption or document batch for each stage shows how many photos were saved and how many failed, with the time of the last update in UTC. Cached results do not count toward the batch. An interrupted process can leave a run marked `running`. Check the original terminal before restarting. For a failed batch, `crumbs runs` lists the recorded error.

Photo batches check the photo ID, content hash and eligibility before submitting each job and again while saving. If a photo changes or no longer qualifies, Crumbs stops scheduling work. It keeps other valid results already in flight. Removing an import cannot recall a request already sent. Check Status before resuming.

## Run incremental stages

`run` optionally scans a photo tree, deduplicating by content. It fills missing classifications and eligible extractions for the selected models. Embeddings are computed when `DINOV3_MODEL` is configured. A missing or failed model leaves completed work in place. Fix the service or input and repeat the command.

Use `crumbs run --no-inference` to process stored evidence without contacting models or creating embeddings. It leaves the missing reads in the status report. Explicit imports and syncs remain separate. The pipeline never calls Overpass or Foursquare on its own. `crumbs-shisa run` uses the [hosted profile](model-endpoints.md), which sends eligible photos to the provider. Check the data directory and pending work first.

The first run after migration rebuilds derived records. Later runs use database revision counters and algorithm versions to refresh only affected stages. For example, new photos can change time estimates, stops, trips, correlations, candidates and questions. New track points also invalidate dwell stays. A check-in sync with changed observations refreshes [venue links](foursquare.md#link-venues-across-sources), reconciliation and clock estimates. Status lists potentially affected stages. If estimates remain unchanged, the run skips grouping unless other inputs changed. A place import can also change candidate matching. Stages that rebuild a grouping or ranking can change IDs. Refresh open review pages before answering.

A directory scan rereads metadata and hashes files. There is no persistent directory watcher. Run again after adding photos, importing places, syncing check-ins or changing models.

### Embed photos locally

`crumbs status` reports missing vectors under `pending.embed`. `crumbs embed` fills those gaps using the analysis copies. It skips model loading when the selected label already covers every photo.

Install the `models` extra with matching PyTorch and Torchvision builds. Set `DINOV3_MODEL` to a trusted local DINOv3 ViT directory with safetensors weights, model configuration and image processor configuration. Crumbs loads these files offline. The default `DINOV3_LABEL` identifies ViT-L/16 trained on LVD-1689M. Choose a distinct label for any other checkpoint and keep it set for retrieval. Matching vector dimensions alone cannot establish that two checkpoints are compatible.

An invalid batch, a photo replacement or a competing write to the same vector stops the command. Previously completed batches stay saved. Check the configuration and `crumbs status` before resuming.

### Rebuild stops and trips

In `crumbs run`, the `group` stage builds photo stops. The `trips` stage then uses the stored stops, photo times and location observations to reconstruct home periods and trips. Changes confined to trip grouping refresh trips and legs without replacing stop IDs, place candidates or review questions. The standalone `crumbs group` command still rebuilds stops and trips together in one transaction.

For troubleshooting, `crumbs trips`, `crumbs moments`, `crumbs segments` and `crumbs place-links` each force a single stage using the inputs already present. They can leave dependent results stale. Use `crumbs run --no-inference` afterward to check dependencies and refresh the local archive. It can repeat a manually run stage to bring its recorded input and output versions up to date.

Each rebuild first infers groups, then applies owner splits and joins between consecutive stops with a positive UTC gap. Decisions depend on the original ordered photo sets, stop boundaries and clocks of the inferred trips involved. A change to that evidence detaches the decision. A later exact match can reactivate it. Joins extend the trip interval, so more nights or plans can overlap. Intervening stops outside the two trips stay outside. An active or detached edit protects its photos from batch removal until cleared.

The `moments` stage stores ordered membership within each stop. The [moment boundaries](history.md) depend only on photo times, offsets and visit membership. History and Ask use the same grouping rule on demand if the snapshot is missing or stale. They read the selected model’s evidence at query time. Rebuilding moments never changes a place or a correction.

The `segments` stage uses grouped stops, trips, home periods and overnight GPS dwells to build [trip legs](history.md#trip-legs). Owner stay answers update the confirmation counts when you read a trip. They do not change the movement observations.

### Import photo formats

Photo imports recognize JPEG, PNG, HEIC, WebP and DNG, including uppercase extensions. ExifTool reads the recorded image dimensions and available time and GPS fields. Analysis images are oriented for display.

- [WebP](https://developers.google.com/speed/webp/docs/riff_container) uses Pillow with WebP support. Only the first displayed frame is imported. Alpha is composited onto white. The decoder accepts up to 65 million pixels and 128 MiB per WebP file. Region crops use the same decoding path.
- [DNG](https://www.adobe.com/support/downloads/dng/dng_sdk.html) requires a working ImageMagick raw decoder. Compatibility and color rendering can vary by camera and local tools. The format check uses a generated uncompressed color filter array.

Photo imports keep observations in small batches. Conversion writes a stripped JPEG to a temporary file and publishes it after checking its size, metadata markers and ability to decode. A failed conversion keeps the source record and makes the import exit unsuccessfully. Fix the file or image tools and rescan the same directory. Importing the same original again can repair a missing, truncated or undecodable analysis image without creating another photo record.

## Import video keyframes

`crumbs import-videos exports/clips` accepts a directory or a single MOV, MP4 or M4V. Install [FFmpeg and ffprobe](https://ffmpeg.org/ffmpeg.html) and ExifTool first. Use local files you trust. The reader skips symlinks, takes no URLs and makes no model requests. An ordinary photo scan never imports clips.

- Each distinct file contributes one video record. The first video stream supplies up to four keyframes spaced by at least a quarter of its duration when known. Sparse keyframes can yield fewer pictures. Offsets are presentation times in milliseconds. Keyframes can miss important moments.
- The local database stores the private source path, content hash, available capture metadata and stripped JPEGs up to 1024 pixels on the long edge. Video and audio streams, titles and comments are excluded. Saved frames can contain visible personal information.
- A dedicated capture date takes precedence. Crumbs converts it to UTC only with a recorded offset. A filename time or day folder can provide a fallback. A generic [QuickTime creation header](https://github.com/exiftool/exiftool/blob/master/html/TagNames/QuickTime.html) alone never assigns a camera date.
- `crumbs events 2025-03-01` includes videos on their source day. Undated clips remain in the inventory. Frames never enter automatic classification, grouping, ranking or Ask. `crumbs imports videos` lists batches. Withdrawal also removes their stored frame rows. Original files stay untouched.
- A failure leaves no partial clip record. Other readable clips in that directory can still be saved. The command returns a nonzero exit status for failures. Fix the files or missing codecs and rescan. Already imported videos are skipped.

### Match Live Photos

Import the still images and clips separately in either order. For photos already in the archive, `crumbs index-live-photos` reads the missing [Apple maker notes](https://exiftool.sourceforge.net/TagNames/Apple.html) from originals that match their saved content hash, including relocated copies. It reports unavailable originals, new keys and the current number of pairs. It can run again after `crumbs relink-photos`.

Crumbs compares the [shared content identifier](https://developer.apple.com/documentation/avfoundation/avcapturephotosettings/livephotomoviemetadata) on the still and the movie. It stores a keyed digest scoped to this archive. Only a nonzero UUID shared by exactly one still and one movie makes a pair. Edited variants sharing the same identifier can prevent pairing. Filenames, GPS and timestamps play no part in the match. Removing or adding a resource updates the link automatically.

The two records retain their own source dates and import histories. `crumbs events DAY` includes a paired photo’s local ID on the video entry when available. Only the still participates in photo analysis.

## Preview a structured file

Open **Status → Sources → Import a file**. Check the displayed API destination, choose a format and select one export. The picker waits for **Preview import** before sending anything. Both preview and save send the full contents to the displayed server. Use an API you trust. Selecting **Clear**, changing the file or source, or closing the section discards the preview.

Review the counts before choosing **Save import**. For an older Foursquare snapshot, choose **Foursquare · older JSON** to keep the latest details. **Review pending stages** leads to the [local rebuild](#rebuild-from-status) when needed. Reopen History for updated records. If a connection drops during save, check [import batches](#inspect-import-batches) before retrying. For files over 16 MiB, use the CLI.

Use `crumbs import-file SOURCE PATH` to check an export before saving it. The command runs the actual reader locally against the selected archive and rolls back the transaction. It shows reader counts, how many observations would be written and the dates of those changes. It omits titles, places and identifiers. Counts include prior versions and cancellations. A replay with zero writes needs no confirmation.

| Source | Format | Dates of changes |
| --- | --- | --- |
| `foursquare` | Current check-in JSON | UTC |
| `foursquare-history` | [Older check-in JSON](foursquare.md) that should preserve newer versions | UTC |
| `swarm` | One [personal download part](foursquare.md#compare-a-personal-swarm-download) such as `checkins1.json` | UTC |
| `wanderings` | GeoJSON point export | UTC |
| `google-timeline` | [Timeline JSON](#google-timeline-visits) | Start date of the visit estimate |
| `tripit` | TripIt calendar (.ics) | Calendar start date |
| `calendar` | Other [single calendar events](itineraries.md) (.ics) | Calendar start date |
| `flighty` | Flighty CSV | Departure date |

For example, run `crumbs import-file foursquare-history data/earlier.json`. Review the counts and repeat the command with `--confirm CODE` using the returned `confirm` value. Crumbs checks the exact file, source, archive and import state again while holding the write lock. If any of those changed, preview again. The original `import-…` commands still save directly. After importing, run `crumbs run --no-inference` to refresh affected local stages.

### Owner file API

Send `POST /v1/imports/file?source=calendar`, substituting a source from the table, with `Content-Type: application/octet-stream` and the uncompressed bytes of one file. The limit is 16 MiB, including streamed requests. Use the CLI for larger exports. This is the only binary write route. It accepts no server path and needs owner access.

The preview returns `state=preview`, reader `stats`, proposed `writes`, date range, `basis` and a `confirm` code if there are changes. To save, send the same request again with the code in `X-Crumbs-Confirm`. A successful save returns `state=saved`. A 409 means the preview is stale or another operation is in progress. Wait for other writes to finish and preview again.

Both requests send the entire file to the configured Crumbs API. Use a trusted local server or a protected connection to your own server. The API does not cache the raw upload or call a provider during import. A preview rolls back database changes. Saving retains the normalized records, which can include personal locations or calendar titles.

## Google Timeline visits

Use a local JSON file. Select **Google Timeline · JSON** in [Import a file](#preview-a-structured-file), or run the commands below. The first command previews proposed changes. The second saves directly. Inspect the new dates in **History → Calendar**.

```sh
crumbs import-file google-timeline exports/timeline.json
crumbs import-timeline exports/timeline.json
crumbs imports google-timeline
```

Crumbs reads these layouts, checked against published examples.

- Older [semantic history](https://locationhistoryformat.com/reference/semantic/) files have `timelineObjects` with `placeVisit` intervals. Use one JSON file at a time. Coordinates use degrees multiplied by ten million. Timestamps can be ISO instants or epoch milliseconds.
- [Device exports](https://github.com/Freika/dawarich/blob/master/spec/fixtures/files/google/timeline_new_format.json) use `semanticSegments` with a `visit` and its top candidate. A second [array layout](https://github.com/Freika/dawarich/blob/master/spec/fixtures/files/google/location-history.json) uses `geo:` coordinates. Device timestamps must contain a UTC offset or `Z`. Conflicting nonzero offsets or malformed visits stop the import.

The private database keeps the interval, source format, available coordinates and an eligible place name. A keyed digest links repeated provider place IDs within an archive. Missing coordinates stay missing. The reader omits profile and home/work type labels, addresses, device identifiers, paths, raw signals, nested visits and alternative candidates. Some estimates have no place name. The owner calendar omits coordinates and place keys.

Google's estimate can be wrong. It does not create a GPS reading or change home periods, trips, photo stops or venue scores. Identical normalized estimates in the same layout are stored once. Different reports about an interval can coexist. The reader does not choose a winner. A file containing only tracks or activity segments has no supported visits. Use [batch removal](#remove-an-import) to withdraw records.

## Inspect import batches

Open **Status → Sources → Inspect import batches**. Choose a source or browse all batches, newest ID first. The same offline list is available as `crumbs imports` or `crumbs imports foursquare`. Use the source keys from `crumbs sources`.

- **Retained** counts rows attributed to this batch, including earlier versions of edited check-ins and plans. Place credits record which directory import supplied a listing. SAM boxes count stored detections before the current view chooses among competing scans.
- **Current events** and their first and last dates use [Calendar’s source dates](history.md#source-dates). A newer version can supersede an earlier event. Canceled travel records, map credits, detections and alternate paths have no current calendar event. An undated photo still counts.
- **No rows retained** can mean an empty import, a replay, or an interrupted attempt. The start time is in UTC. Check `crumbs runs` for recorded stage failures. Imported paths, free-form scope notes, digests and external IDs stay out of the report.

The owner-only `GET /v1/imports` returns up to 20 batches. Filter by `source` and pass `next_before` as `before` for older batches. The terminal command returns all matching batches.

## Back up the archive

Open **Status → Storage and backups** to estimate space for the database and the referenced analysis JPEGs on the server. The owner-only `GET /v1/storage` checks the default destination on demand and reports where the store is configured without returning paths. It identifies whether the database and backup destination share a volume.

Choose **Review database backup** to see the server and space requirement. **Cancel** returns to the estimate. **Create database backup** writes a database-only snapshot and verifies it. Keep the displayed folder name for recovery. Closing the app does not stop a backup already underway. Select **Refresh storage** or reopen the section to update the space report and check the last web result from this server session.

Use `crumbs storage` for the space report in the terminal, or `crumbs storage DIRECTORY` to check space on another device. These commands read the existing archive without migrating it and leave the destination untouched. A new directory uses the filesystem of its closest existing parent. Check that the intended drive is mounted first.

The owner API adds `database_backup` to the space report. Check `state` and `required_free_bytes` first. To create one database snapshot, send `POST /v1/backups` with `{"scope":"database","confirmation":"CODE"}` using the single-use code from `database_backup.confirmation`. The server only writes to its configured backup directory. It checks again for twice the live database size plus 64 MiB of available space to leave room for other writes. The code is absent or null during a backup or when space is low.

The response gives the verified snapshot name, sizes and counts. After an interrupted request, reopen storage and check `state` and `last_verified` before retrying. The latter describes the last successful web backup during this server session. It does not recheck those files. A reused code or busy archive returns 409. A failed space check returns 507. Use the CLI for another destination or for analysis images.

The estimate includes committed SQLite pages and the sizes of the referenced files. It excludes filesystem overhead and changes during copying. A compact snapshot can be smaller than the live database. A missing or linked JPEG makes the estimate with images incomplete. The space check does not decode images or verify a backup. `crumbs backup --with-analysis` stops early if copies are unavailable or the images alone exceed free space.

Run `crumbs backup` before a migration or a batch removal. It opens the configured database read-only and makes a private snapshot in a new directory under `CRUMBS_DATA_DIR/backups/`. Use `crumbs backup DIRECTORY` for another destination, such as a private external drive. Keep an independent copy on a separate device. The command prints the new folder name, sizes and counts. It never opens the active database for a schema migration.

- The default snapshot contains a compact SQLite database and a checksum manifest. The database includes your observations, location history, stored model results, video keyframes, corrections, private keys used to link records and original file paths. Keep it private. It is unencrypted.
- `crumbs backup DIRECTORY --with-analysis` also copies the referenced analysis JPEGs. It checks each image and reports how many contain older metadata. The command fails if a referenced copy is missing or unusable. Allow space for the database and all those images. Avoid rescanning photos while copying them.
- Neither mode includes original media, source exports, downloaded model weights, the separate msgvault database, environment files or cached web previews. Preserve original inputs separately. A database alone cannot recreate missing photos.

Run `crumbs verify-backup SNAPSHOT_DIRECTORY` after copying or moving a snapshot. It checks SHA-256 digests, SQLite integrity, foreign keys and any included image copies. The checks detect accidental damage. Only use snapshots you trust, since someone who can replace the files could also replace the manifest. Never open a backup as your working archive. Make a separate private working copy first. A folder missing `crumbs-snapshot.json` is incomplete.

The command uses SQLite [VACUUM INTO](https://www.sqlite.org/lang_vacuum.html#vacuum_with_an_into_clause) for a consistent snapshot of committed records, including changes in the write-ahead log. On POSIX, new snapshot directories are private to their owner and files are created with mode 600. Store snapshots under ignored `data/` or outside the checkout. Keep their contents out of public Git history.

### Restore to a new directory

Use `crumbs restore-backup SNAPSHOT_DIRECTORY NEW_DIRECTORY`. Crumbs checks available space for the database and selected images before copying. Leave extra room for filesystem overhead and future writes. It verifies the working copy against the manifest on the destination volume before creating the new directory. It refuses an existing destination, even an empty folder. It leaves the active store and the snapshot alone.

For a recovery test, set `SNAPSHOT` to your private snapshot directory. Choose an unused working directory on a volume with space for another copy of the database and any included images. Keep the same model profile for the checks and any subsequent work.

```sh
crumbs restore-backup "$SNAPSHOT" data/recovered
env -u CRUMBS_DB CRUMBS_DATA_DIR=data/recovered crumbs status
env -u CRUMBS_DB CRUMBS_DATA_DIR=data/recovered crumbs storage
env -u CRUMBS_DB CRUMBS_DATA_DIR=data/recovered crumbs serve
```

Compare the restored counts to the archive at backup time. For a snapshot with images, `analysis_referenced` should match the snapshot's `photos` and `analysis_unavailable` should be zero. Check a few photos and known records in History before relying on the recovered copy.

Use `crumbs-shisa` in place of `crumbs` for a Shisa archive. The explicit data directory selects the restored copy. An existing `CRUMBS_DB` would override the database selection. Opening the working copy may migrate its schema. To use both copies at once, choose a different API port.

The database retains its original source paths. If the originals moved, [relink photos](#verify-the-photo-archive) in the restored copy. A database-only snapshot needs matching [analysis images](#restore-images-from-a-separate-snapshot) or a rescan of available originals for photo previews. Restore does not switch profiles, update environment settings or place a credential file in the new directory. Preview proposed file imports and removals again in the new copy. Approval codes are specific to the database path.

#### Restore images from a separate snapshot

If you backed up the database in Status after making a full backup, you can restore later edits alongside the earlier photos. Use the database-only snapshot as `DATABASE` and the folder made with `backup --with-analysis` as `IMAGES`. Choose an unused destination outside both snapshots.

```sh
crumbs restore-backup "$DATABASE" data/recovered --analysis-from "$IMAGES"
env -u CRUMBS_DB CRUMBS_DATA_DIR=data/recovered crumbs storage
```

Crumbs takes the database from `DATABASE` and only the analysis JPEGs and their manifest information from `IMAGES`. The restored database must reference exactly the same set of photo hashes. Crumbs decodes each copied image and checks the combined digest of the hashes and JPEG bytes before publishing the working copy. A missing or substituted image fails the restore. If you added or removed photos, use a matching image backup or restore the database alone.

The report names both `snapshot` and `analysis_snapshot`. The image bytes are from the image backup date and may retain older metadata, even if you later replaced those copies. Keep the restored store private.

## Remove an import

In **Status → Sources → Inspect import batches**, select **Preview removal** on the intended batch. Check the dates, affected records, dependencies and archive server. A blocked preview lists the reasons and has no confirmation control. You can close any preview without making changes.

To proceed, [check your backup](#back-up-the-archive), type the exact batch number without the # sign, then select **Remove import**. Closing a successful removal reloads the app. If the archive has changed, refresh Status and preview the import again. If the connection drops during removal, check the batch list before retrying.

From the CLI, use `crumbs imports` to find the batch ID. Run `crumbs remove-import ID` in the same archive to preview the retained rows, current event dates, dependent links, open questions, cursor changes and any blockers. A preview leaves the import intact. The command handles Foursquare, TripIt, iCalendar, Flighty, [booking email](msgvault.md), saved SAM scans, video and photo imports, relocated paths, Google Timeline, Wanderings, device locations and offline place files.

**Applying a preview removes data from the selected database.** Check your [private backup](#back-up-the-archive) and review the preview before applying it. Run `crumbs remove-import ID --confirm CODE` with the printed confirmation code. It is specific to this store, batch and revision. If evidence changes, preview again.

The owner API uses the same checks. `GET /v1/imports/{id}/removal` returns the batch, effects, blockers and, only for an unblocked preview, a confirmation code. Review this before sending `POST` to the same path with the JSON body `{"action":"remove","confirmation":"CODE"}`. A stale preview, new blocker or concurrent archive update returns 409. An absent or already removed batch returns 404. Refresh the app after a successful removal. If the connection fails, check the batch list before retrying.

TripIt and booking email previews count `planned_stay_answers`. An active answer to a plan or an earlier version blocks withdrawal of the referenced events. Review the answer in [Stays](history.md#plans-and-overnight-evidence) before deciding whether to clear it and preview again.

- Only rows attributed to that batch are removed, including superseded versions. Original files and credentials remain on disk. Removing a relocated path detaches it from the photo. A saved scan removal also deletes that scan’s region boxes.
- [Offline place files](offline-places.md#withdraw-a-file) can share listings and coverage. The preview distinguishes listings that will disappear from ones that revert to a prior snapshot. Saved decisions can block changes to either.
- Photo withdrawal removes database rows for the photos and their model outputs, time estimates and sign matches. The app loses access to those photos. Original files, analysis JPEGs and cached previews remain on disk. A later import receives fresh photo IDs. The preview refuses removal if labels, owner decisions, other batches’ region scans or original paths, or stops outside automatic grouping depend on the photos. It lists the dependent import IDs.
- Active [stop edits](history.md#stop-boundaries) and [trip edits](history.md#trip-boundaries) protect the original photo groups from withdrawal, including when a decision is detached. Preview counts appear in `effects.stop_boundaries` and `effects.trip_boundaries`.
- `current_replacements` counts earlier or competing versions that become selected. This can reveal a previously canceled plan or flight. Historical-only Foursquare versions never become primary. A saved check-in judgment prevents removal of its evidence. Clear any [saved or liked venues](history.md#saved-and-liked-venues) that depend on this batch before removal.
- Removing a live sync batch or current check-ins clears saved sync coverage and the incremental cursor if present. A future sync will read available history again and can restore removed check-ins. Rebuilding alone never contacts Foursquare.
- Wanderings and device positions are separate sources. A device batch can include **all positions posted to the API**. `affects_current_position` indicates whether this batch owns the most recent device point. Removing it can clear or change the current location. Future posts can add new points.
- `effects.may_rebuild` lists potentially affected local stages, including any already stale. When necessary the command refreshes the archive within the removal transaction without network requests or model inference. `rebuilt` lists the stages that ran. An error rolls back both the removal and the rebuild. Removing history-only check-in versions leaves the active matches alone.
- GPS changes can change inferred offsets, stops, home periods, trips and overnight candidates. Owner decisions are retained, including decisions that no longer match a reconstructed night. Reload the app after removal.

The import ID stays reserved as an empty marker so run history cannot point to a different batch later. The marker drops the old source reference, kind, time and scope. Backups, SQLite journals, run logs and exported files can retain older information. This operation provides no secure erasure guarantee.

## Rebuild from Status

Grouping, candidate search and ranking temporarily request a 96 MiB SQLite page cache on the writer connection to reduce repeated index reads and writes. Larger existing budgets are left alone. Each stage restores the original setting on success or failure. This budget covers SQLite data pages only.

In the owner app, open **Status** and review the list under **Processing**. **Rebuild locally** runs the same stale stages as `crumbs run --no-inference`, using only stored evidence. It never scans a folder or contacts a provider. The **Refresh** button just rereads status. Close and reopen Status to check progress. When processing finishes, reload the app for the updated map, trip IDs and review questions.

`POST /v1/rebuild` takes `{"scope":"derived"}` and waits for the result. `GET /v1/rebuild` reports the active stage and completed stages for this server process. Both are owner-only. A rebuild and a web sync cannot run at the same time in one server. A competing request returns 409. Avoid changing the store from the terminal during a rebuild. If a stage fails, check `crumbs runs` and retry when other writes finish. Earlier completed stages can be reused.

## Classify selected photos

Use **History → Photos → Recovered labels** to find partial classifications. `classify-photos` accepts individual photo IDs, including photos that have no active classification. Check the store and [decision endpoint](model-endpoints.md) first. A hosted model receives image pixels.

```sh
crumbs status
crumbs classify-photos 12 17
crumbs run --no-inference
crumbs status
```

The command checks the full selection before inference, collapses duplicate IDs and skips existing classifications unless explicitly marked as recovered. An earlier checkpoint for the same model counts. Comparator rows do not. The command rejects `all`. Check `selected`, `cached`, `recovered_before`, `pending_before`, `classified`, `failed` and `unattempted` in its JSON output. `pending_before` counts selected photos that need a decision, including `recovered_before`.

Successful decisions append one at a time. A failure leaves the old record active. A concurrent change to the selected classification stops the write. Repeat the selection to resume. Check the method and run under **See evidence**. A new classification can change the category or which photos qualify for [reading](#read-selected-photos). The command leaves existing readings and owner labels intact. Rebuild locally and check the new counts before sending more photos.

## Read selected photos

When you spot a menu or sign that automatic classification missed, find the photo numbers under **History → Photos**. Check the archive and [vision endpoint](model-endpoints.md) before running the command. A hosted model receives the selected image pixels.

```sh
crumbs read-photos 12 17
crumbs run --no-inference
```

`read-photos` needs individual IDs. It validates the full selection before inference, ignores duplicates and skips any photo with an active reading, including an older checkpoint of the selected model. Comparison readings don't count. A photo can be read without a classification. The command sends one photo at a time, using the same extraction rules as `run`. Check `selected`, `cached`, `extracted`, `failed` and `unattempted` in the JSON report. A failed or interrupted batch keeps completed readings. Repeat the same selection to resume.

The original classifications and evaluation labels stay unchanged. **History → See evidence** marks these readings as **Extraction by request**. New readings can affect searches and place candidates. Rebuild locally as above, then update the [optional text index](model-endpoints.md#index-dish-readings-and-captions) if you use it.

## Check stored photo readings

`crumbs verify-extractions` checks active readings against the current extraction schema, offline. This can catch older results saved before validation was added, including photos which no longer qualify for a new read. It skips historical versions and comparison models. Exit code 1 means invalid readings remain. Passing this check says nothing about transcription accuracy.

`uncertain_before` counts valid readings that returned text, dishes or place names despite `cannot_determine: true`. This count is advisory. It doesn't trigger a reread or a failure. An empty reading with the same flag is a normal abstention. See the photo and any matched listings in [History](history.md).

After checking the count and [vision endpoint](model-endpoints.md), `crumbs verify-extractions --reread` sends just the photos with invalid active readings to that model, one at a time. A hosted endpoint receives image pixels. The writer must match the selected vision model. Each successful response appends a validated reading and preserves the old record. Failures leave the earlier reading active. If a different process changes the reading, the replacement stops. Check again before retrying.

After any replacements, run `crumbs run --no-inference` to refresh place suggestions. If using the [optional text index](model-endpoints.md#index-dish-readings-and-captions), run `crumbs index-text` too.

## Verify the photo archive

Run `crumbs verify-photos` for an offline, read-only inventory. It decodes every analysis JPEG and cached preview for the archive, checks their size limits and hashes reachable originals against the SHA-256 recorded at import. It prints counts only. Reading all the available originals can take time.

- `matched` means the source bytes still match. A missing original can be on disconnected storage. It is reported separately and does not fail the check. A mismatch means the path now contains different bytes.
- Analysis copies from older imports may contain EXIF, XMP, IPTC or comment markers. They count as `metadata` and must stay private. Crumbs strips images before non-loopback model requests and regenerates invalid or tagged web previews before serving them. Missing preview caches are normal.
- `issues` counts file checks that failed. A positive count causes exit status 1. An analysis JPEG can decode successfully even if its pixels have changed. Without a separate trusted file digest, decoding alone cannot verify its original contents.

### Reconnect moved originals

When an archive moves, give Crumbs one directory to scan. To check specific files in mixed folders, pass those paths together instead. Filenames can change.

```sh
crumbs relink-photos ~/Pictures/moved-library
crumbs relink-photos ~/Pictures/renamed.heic ~/Downloads/copy.jpg
crumbs verify-photos
```

Crumbs hashes supported files and remembers additional paths for exact matches. A directory scan skips individual symlinks. An explicit selection checks only the listed files, collapses repeated paths and rejects mixed directories, missing files, unsupported types and symlinks. Unrelated photos stay out of the store.

`matched` counts recognized files, `matched_photos` counts distinct photos they match and `linked` counts newly remembered paths. Two files can match the same photo. A replay adds no duplicate links. You can [withdraw a relocation batch](#remove-an-import) without deleting the files. A regular photo import can also remember paths to duplicate files, and will import new photos.

The first import path and capture facts stay intact. Verification, [region crops](regions.md) and `crumbs backfill-time` can use matching copies at their new locations. Backfill checks the digest before and after reading EXIF. If the file changes, Crumbs ignores its metadata and counts it under `unverified_original`. Filename and folder dates always use the original relative path.

Backfill reports progress on standard error and writes a JSON summary on success. If another process changes a clock record being filled, the current batch rolls back. Rerun after the other writer finishes. Run `crumbs run --no-inference` to update grouping after a successful time backfill.

### Camera clocks and GPS

For new photos, Crumbs validates the date and time before using `DateTimeOriginal` or, when unavailable, `CreateDate`. Each uses its [corresponding EXIF offset](https://github.com/exiftool/exiftool/blob/master/lib/Image/ExifTool/Exif.pm#L2273-L2296), `OffsetTimeOriginal` or `OffsetTimeDigitized`, then an offset in the timestamp itself. The modification offset `OffsetTime` is ignored. If neither clock is usable, a filename or dated folder can still supply evidence. Existing observed values remain as imported.

Recorded camera offsets take priority. For photos with time of day and no recorded offset, the `tz` stage compares the camera clock with the GPS fix in UTC. It rounds the difference to the nearest 15 minutes between UTC−12 and UTC+14. The difference must be within five minutes of the rounded offset.

When that offset disagrees with the offline time zone at the GPS position, the fix must fit within 30 seconds of the rounded offset to override the zone. For example, a fix from 13 minutes ago can look like a 15-minute offset change. The two-minute discrepancy would leave the zone estimate in place. A stale fix very close to a different offset can still mislead. The stored GPS time stays intact.

We compared the two estimates with recorded camera offsets in one archive. We chose the 30-second threshold on 13,710 photos. On 13,712 other photos, the two estimates disagreed 39 times. Preferring GPS time in every conflict disagreed with 11 recorded offsets. The 30-second rule disagreed with seven. The split used photo hashes, so related photos could appear in both sets. A camera setting can itself be wrong.

Other estimates can use track agreement or nearby timed photos. A folder date alone never supplies a time of day. Run `crumbs run --no-inference` after upgrading the time estimator to refresh offsets and dependent stages.

For photos lacking direct evidence, Crumbs looks for a timed photo with an offset within 24 hours of wall-clock time. It prefers a matching camera model when known. If there is no such photo, `checkin-bracket` requires Foursquare observations strictly before and after the photo with one consistent offset among all known source clocks within 12 hours on either side. This estimate assumes the camera followed local time. It implies no venue link. Only a known camera model can supply the final `camera-default` fallback.

When no offset is supported, the photo stays visible in Calendar and Photos with its local time. It cannot join a UTC-ordered stop. Syncing or removing check-ins and rebuilding can change these estimates.

Known UTC track readings are converted into the time zone at each position before evaluating home nights. Stays use the zone at the dwell center. When the zone is unknown, the UTC window remains available and local times stay empty. The overnight rule uses a real local 03:00 in the UTC interval. A skipped 03:00 contributes no night, and a repeated one contributes at most one.

`crumbs import-locations track.geojson` reads a Wanderings GeoJSON FeatureCollection with longitude and latitude in each Point, integer epoch milliseconds in `properties.ts` and optional accuracy in meters in `properties.acc`. The whole file must validate. Repeating a file reuses its content hash. An identical owner-device report keeps its own provenance and counts only once when deriving stays and home nights.
