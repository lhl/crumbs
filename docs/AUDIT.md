# Crumbs — Post-Hackathon Audit

Audit date: 2026-11-06. Baseline: tag `hackathon-submission` (commit `b00f953`). Work branch: `20261106-post-hack-refactor`.

This document reviews what was built during the hackathon and plans the work after it, in three separate lists:

1. **[Bugs and errata](#2-bugs-and-errata)** (`BUG-nn`): code that is wrong today, plus docs and claims that don't match the code.
2. **[Stubs, shortcuts, and refactoring](#3-stubs-shortcuts-and-refactoring)** (`REF-nn`): code that works but was done quickly, or is in the wrong place, for a maintainable and extendable project.
3. **[New features](#4-new-features)** (`FEAT-xx-nn`): new capability, including the multi-resolution schema, better models, new sources, stays, and trips.

[Section 5](#5-roadmap) orders the work into phases, and [section 6](#6-decisions-and-open-questions) records the lead's decisions. This is a planning document, not a claim about what is built; README.md remains the product page.

Measured figures come from the local database (`python3 -m crumbs.cli stats` plus read-only SQL against the ignored `data/crumbs/crumbs.db`) and the test run on 2026-11-06. Statements about export formats for sources not yet imported are **unverified** until a real export is inspected (AGENTS.md "Handling Blockers").

## Progress

Section 1 is the audit-day snapshot; this table tracks fixes since then. The corpus grew to 53,652 photos (2020 onward) after the audit; see the worklog for that processing.

| Commit | Fixed |
|---|---|
| `1ebee1e` | BUG-17, BUG-18, BUG-19, BUG-20 (local-page guards, labeler token, threaded API). Also adds Glimmer state to `/v1/health`, preview sizes, and `/v1/map`. |
| `264fd50` | Web app: photo gallery and viewer for clusters, map view, trips, points, and Ask cards; API/Glimmer status pills; live data from `/v1/map`. Part of FEAT-UI. |
| `87d00d3` | BUG-01 (`corrections` table, re-projected after regrouping; part of REF-03), BUG-03/04 (production-model views; REF-06), BUG-06 (`timeutil`; part of REF-04). Also fixes signage matching that depended on the configured checkpoint. |
| `267adcc` | BUG-23, BUG-26, BUG-27, BUG-28. |
| `2f06bb7` | BUG-02 and REF-12 (area-keyed place cache, offline `candidates` stage), BUG-25. |
| `0f14ebb` | Web app: All / Food / Not food filter on every gallery. Part of FEAT-UI. |
| `3d469a7` | BUG-22 measured and closed without the proposed change: temperature 0 is worse for Glimmer (see the BUG-22 row). |
| `ff8402f` | BUG-30 (IMPLEMENTATION.md marked historical), BUG-32 (the commit title can't change; `agent._vision` already documents the 1024 px analysis copy), BUG-33 (fixed by the `places.py` rewrite in `2f06bb7`), BUG-35 (PLAN.md historical; BRAINSTORMING.md points here). |
| `1229410` | REF-01 (versioned migrations), REF-02 (`runs` table; a stage replaces every version of its rows), BUG-05, BUG-07, BUG-08, BUG-09, BUG-10, BUG-31, BUG-29 (`.venv` rebuilt locally with uv). Also completes REF-04. |
| `0c79e7e` | BUG-13 (specific, normalized, whole-word name matching; OSM alternate names), BUG-24 (per-photo, incremental, bbox-indexed). Fixes sign-text candidates being lost on regroup. Transliteration remains in FEAT-PLC-02. |
| `dbfbc21` | BUG-11 (visits are single stops with a local day), BUG-12 (home periods; trips are away-from-home runs with offline names). GPS 0,0 treated as no fix. |
| `2f1462e` | BUG-15 (ranked, budgeted questions of three kinds). BUG-14: mechanism only (`crumbs calibrate`); at that point there were no owner answers or check-ins. |
| `2ce3d8d` | BUG-16 (stays v2: median anchor, hysteresis, gap tolerance, local time, overnight), BUG-21 (current location persisted). |
| `c2f438b` | BUG-36 (stage tests: importer, tz, group, stays, reconcile, places, signage), BUG-37 (synthetic end-to-end test), BUG-34 (README describes the post-hackathon state and points to the submission tag). |
| `cf5b9b4`, `c29c5e4`, `dbc17a8`, `50314cb`, `3f82ab2` | Per-role local or hosted models, connection-specific active evidence, metadata stripping, comparison reports and a synthetic live model check. |
| `c67f576`, `8e39da4`, `a01fb04` | Durable answers, conflict handling, batched evidence and owner review inbox. |
| `5098e5b`, `8287890` | Offline OSM and Overture readers, indexed places, nearest-neighbor and correlation improvements. FEAT-PLC-01 and part of REF-13. |
| `7d7631d`, `e68fd9b`, `7ea47d1`, `6158e28`, `5d529cb` | FEAT-SRC-01. Standalone Foursquare credential import and sync, observed history, proxy evaluation, inferred links, owner review and check-in timeline. |
| `2966f75`, `536acc8`, `8f93f0a` | Incremental runs, status, store-scoped map caching and DST-aware local nights. REF-05. |
| `ecbe497`, `df77e92`, `bfb33aa` | History, trip and evidence views, Ask matching and DINOv3 similarity. Parts of FEAT-UI-01/02 and FEAT-AGT-01. |
| `8914afe`, `68f6a72`, `f83ca3b`, `f967f64` | Safer staging, API-only live web app, isolated sample, locked extras, static analysis, browser checks and tighter privacy tiers. REF-14/15. |
| `f1fd23e`, `ba59a23`, `9574aba` | TripIt calendar and Flighty CSV imports, linked plans, overnight evidence and stay candidates. Parts of FEAT-SRC-02/03 and FEAT-STY-01. |
| `617aa9d`, `35a44eb` | Owner labeling in the main app, shared stripped previews, atomic revisions, prediction-free sampling and separate evaluation. The assisted keyboard labeler remains available. REF-09 and part of FEAT-MDL-08. |
| `1d6950d`, `f5b763e` | Offline multilingual area lookup and owner-only check-in questions even outside the photo timeline. REF-11 and part of FEAT-PLC-03. |
| `d66bc6a`, `efde80c`, `b24f185` | Explicit production and comparator evidence, labeled decision runs, bounded retries, sanitized diagnostics and model replicas. REF-10/18. |
| `de14c43`, `ea648db`, `087211d` | Repairable photo analysis copies, source-aware track identity, atomic validation and a common source registry. Part of REF-07 and FEAT-SCH-02. |
| `128448b`, `80815db`, `c402cd7` | Owner status, network warnings, labeler disconnect handling, FastAPI, Uvicorn and generated Muse contract. REF-08 and part of FEAT-UI-05. |
| `498dd92`, `9db40fd` | Owner-only permissions for new stores, validated sync credentials, replay and concurrency protections, and separate full and incremental coverage reports. |
| `4d4414e`, `1cd8bf7`, `bfcff8c`, `9082d8f` | Script comparisons, shared source attribution in the benchmark, offline venue identities, ambiguity filters and searchable aliases. Parts of FEAT-PLC-02/04. |
| `1a73f9e`, `7e52130`, `5c162db`, `7eebde1` | Saved SAM regions, original-resolution crops in the viewer, visible-name labels and controlled vision comparisons. Parts of FEAT-MDL-04/08. |
| `df27ebc`, `8c0807a`, `18b62ea` | Non-displacing historical check-in imports, searchable former names and owner-initiated web sync. FEAT-SRC-01. |
| `c4a5b30`, `858a3c0` | Generated synthetic archive through the source readers and a common event view with source dates in Calendar. REF-20 and part of FEAT-SCH-02. |
| `d0893b8`, `d8f8166`, `c5384e9` | Owner lodging judgments, local stay questions and browsable trip legs. Parts of FEAT-STY-01 and FEAT-TRP-03. |
| `2ddd162`, `f4e81f0`, `7cea8fe` | Photo inventory, verified alternate paths for moved files, preview checks and corrupt analysis copy repair. |
| `0558725`, `937db72` | Indexed exact visit radius search and privacy tiers applied to both ends of the search. REF-13. |
| `a57f58f`, `d130a27`, `1fdc482` | Place attribution on replay, expanded offline transport, shop and attraction coverage, and photo-level clues. |
| `600b6b6`, `908ab2d` | Opt-in descriptions, multiple labels, captions and owner photo search. Parts of FEAT-MDL-01/03. |
| `cfd1f44`, `3a4fbcc`, `3250bf1`, `94ebf8b` | Stored moments, dish provenance across boundaries, tentative meal inference and meal questions. FEAT-MDL-07 and part of FEAT-REC-01. |
| `865932b`, `d33f965`, `4ee814e` | Reversible grouping of similar shots, repeat venue retrieval comparisons and bounded in-memory search. Part of FEAT-MDL-05. |
| `9145171`, `0aa6698`, `c65ba59`, `729e936`, `4bb1a4a`, `c8492b0` | Import inventory, local rebuild from Status, preview and withdrawal of source batches with dependency checks and atomic reconstruction. Parts of FEAT-UI-03/05. |
| `6cac3b0`, `96c561e` | Preserve earlier offline directory observations and coverage credit when removing a source. |
| `a519df2`, `0e21ea7`, `fc74e5c`, `11b865b`, `5e81d34`, `858d418` | Owner trip names and home periods with trip-only refresh and local-day boundary fixes. Parts of FEAT-TRP-01/03. |
| `af83b3d`, `2e77791`, `4db8c93` | Split and join trips, inspect earlier choices and undo a boundary edit. Parts of FEAT-TRP-02 and FEAT-UI-04. |
| `972c5a8`, `95e0605`, `5b8cf2a`, `dca0ef3` | Private readings for selected travel documents and receipts, source comparisons and generated checks. Part of FEAT-MDL-06. |
| `4938e61`, `5ca13d6`, `a5a9501`, `32398c1`, `0cba104` | WebP, DNG, local video keyframes and Live Photo links in History. Part of FEAT-SRC-10. |
| `89c0571`, `8c99f66`, `9cd0ffa` | Single calendar events, isolated msgvault setup and selected structured email reservations. Parts of FEAT-SRC-06/07. |
| `bf193b4` | Staged-file checks for renamed imports, embedded camera metadata and credential-bearing URLs. |
| `0d8be50`, `617608e`, `4e2f29d`, `a128bea` | Compare booking evidence and rail tickets. Connect flights to adjacent stops and map approximate legs with offline coastlines. Parts of FEAT-UI-01 and FEAT-MDL-06. |
| `73ad823`, `d6a2e25`, `1a248fc`, `4f7410e` | Preview structured file imports and bind approval to a file and store. Parts of FEAT-UI-03/05. |
| `9b7cb3f`, `f078c92` | Verified private snapshots and recovery into a new directory. Part of FEAT-UI-05. |
| `37e5192`, `baefec5` | FEAT-SRC-08. Google Timeline visit estimates in Calendar, with both device and older Takeout formats in tests. |
| `687749c`, `fc2aa64`, `1ddead9`, `07dbc9a`, `30eab6b`, `b22ba32`, `a2d3e69` | Explicit calibration judgments, review filters, faster evidence reads, alternate venues and revisable decisions. Parts of FEAT-REC-03 and FEAT-UI-04. |
| `d85f18e`, `bfdf7be`, `3863428` | Compare a personal Swarm download and import new check-ins without displacing the current versions. FEAT-SRC-01. |
| `c687b75`, `ea2cc27`, `5902983` | Citation checks, per-question tool and vision budgets, and owner photo search with matched visual clues. Part of FEAT-AGT-01. |
| `fa8817b`, `7218e2e`, `992f05a`, `e98ec37` | Owner Ask can read flight records, trip days, overnight evidence and Foursquare history by trip. History can show check-ins during a trip without a photo link. Part of FEAT-AGT-01. |
| `21419f9`, `35658ac`, `c1e7cb9`, `8df52e8`, `5c2404d` | Probability scores, explicit reviewed absences, shared evidence comparisons and extraction workload estimates. Parts of FEAT-MDL-02/08. |
| `4d5dfbc`, `bed1463`, `43ab169`, `96fb476` | Independent visual questions in the owner viewer, per-question comparisons and optional comparator reads limited to one selected cue. Part of FEAT-MDL-08. |
| `a0abbdc` | FEAT-MDL-04 offline routing experiment using stored SAM regions and a second classifier. |
| `3a62f03`, `e9ad65c`, `9e33b38` | Trip dates include check-ins and overnight records without photo stops. History and owner Ask count each source date once. Parts of FEAT-UI-01 and FEAT-AGT-01. |
| `4cd5d63`, `eb33037`, `fb6c7c1` | Check-ins near flight times and TripIt lodging markers, with the source times and comparison limits visible on plan cards. Parts of FEAT-SRC-02/03. |
| `852e5b2`, `15a67ed`, `6fe581a` | Lower index overhead on rebuild, separate demo manifests and modular CLI registrations. REF-19 and part of REF-07. |
| `6ebf4c4`, `38dfb84` | Reversible splits and joins for consecutive photo stops. Parts of FEAT-REC-01 and FEAT-UI-04. |
| `6dd3b49`, `4925b7a` | Check-ins by photo coverage, venue frequency and distinct dates. Parts of FEAT-UI-02 and FEAT-AGT-01. |
| `3462be3`, `be06ade`, `d8fba43`, `5c3bca7` | Scheduled stays without GPS, reversible owner answers tied to booking versions and local stay questions. Parts of FEAT-STY-01 and FEAT-AGT-01. |
| `dfa282c`, `97f22a2` | Earlier check-ins as independent place clues, evaluated against later observations and visible in stop evidence. Parts of FEAT-REC-02 and FEAT-UI-02. |
| `a591232`, `f4e93b9`, `6f9749f`, `b4ace87` | Validate GPS and EXIF clocks, bound estimated offsets and keep date-only images out of timed playback. |
| `fe47e85`, `4aedc19`, `8823467` | Photo time provenance, uncertainty filters and owner corrections to individual UTC offsets. Part of FEAT-UI-04. |
| `5480d53`, `e1aebb6`, `233d757`, `2bc5b65` | Explicit saved and liked venues, private local shortlist questions and owner checks in the Python agent. Part of FEAT-AGT-04. |
| `c229de1`, `825300c`, `f8e5873` | Online basemap disclosure, bundled coastline fallback and a usable gallery without WebGL. Part of FEAT-UI-05. |
| `7654c3b`, `abf21d5`, `dfadf05`, `c57e90a`, `70f26f8` | Storage estimates, verified database backups and guarded removal from Status. Part of FEAT-UI-05. |
| `d8b775e`, `4623a88`, `6ca3b7f`, `190f8ba` | Standalone check-in stops with GPS and repeat evidence in the CLI, History and owner Ask. Parts of FEAT-SCH-01, FEAT-REC-01 and FEAT-AGT-01. |
| `3c44e3a`, `3f7e87b`, `62a30b6`, `5b94c22`, `52c0a19` | Compare nearby listings across sectors, search the directory during place review, retain judged names and prepare exact local Overture selections. Parts of FEAT-PLC-01/05 and FEAT-UI-04. |
| `d9ede51`, `2dff701`, `336efd0`, `5ed413c`, `256fff5`, `d3a9a29` | Explain competing check-ins, inspect each photo overlap and keep owner choices through sync and regrouping. Parts of FEAT-REC-01/03. |
| `820313a`, `04af048` | Restrict read-only Ask fields and stop distances to the selected privacy tier. |
| `7bc58f0`, `14f383e`, `531958c`, `60eb9cf`, `9e49b33`, `98fc517` | Local multilingual retrieval over dish names and captions with precomputed recurring queries. Separate evaluation of fixed visual searches. Parts of FEAT-MDL-05. |
| `269cb1b`, `1145f8c`, `8ac88eb`, `c327f39` | Browse repeated visible dish names by local date. Ask about a trip or period and open the supporting photos. Part of FEAT-AGT-04. |
| `cb5eec6`, `cc25adc`, `0ac8de4`, `4846015`, `3cb7282` | Test full archive recovery and expose batch size, progress and failures in Status and the CLI. Parts of FEAT-UI-03/05. |
| `74396cb`, `d1285d9`, `51194bc` | Reject incomplete replies and measure Ask context and prefill on Strix Halo. Part of FEAT-AGT-02. |
| `43d554a`, `68738aa` | Compare calibrated place scores on held-out listings and report active weights. Part of FEAT-REC-02. |
| `960dc60`, `4945c45`, `513329a`, `05e4b21`, `1c83130` | Validate readings, retain per-photo methods and batches, limit local retries and read selected photos. Part of FEAT-MDL-08. |
| `656c058`, `fb47356`, `1e142d2` | Show uncertainty and recovered evidence in review, History, Ask and Status. Parts of FEAT-UI-02/05. |
| `6bd53dd`, `56e729e`, `ee592f4`, `53e4d36`, `be22772` | Skip empty live import batches, report JSON counts and stop sync on contradictory check-in pages. FEAT-SRC-01. |
| `45444bb`, `2d10305` | Find uncertain readings and recovered labels in Photos. Request classifications for individual photos. Parts of FEAT-UI-02 and FEAT-MDL-08. |
| `cd79915` | Measure the Ask context budget over every nonempty day in the local store. FEAT-AGT-02. |
| `60af44d`, `2d902d8`, `6515865` | Recover originals by selected file, protect clock backfill from concurrent changes and check suspect GPS times against local offsets. |
| `4c216a8`, `1f0900e` | Compare remaining photo reads offline and preview category and cue batches before sending photos. Parts of FEAT-MDL-08 and FEAT-UI-05. |
| `31039e1`, `959f92d`, `d80d4c6`, `3215eb0` | Report JSON stage counts, guard in-flight photo results against archive edits and skip credential checks for fully cached work. |
| `0f23d44` | Verify offline DINOv3 embeddings with the current processor, skip cached work and protect concurrent writes. FEAT-MDL-05. |
| `643a8c9` | Measure the local Glimmer prompt on Strix Halo and report the decision methods behind each comparison. FEAT-MDL-08. |

### Current priorities

Sections 1–6 preserve the audit-day findings and proposed designs. Read the progress table and the following priorities alongside the [product page](../README.md) and [processing guide](pipeline.md).

#### 1. Close source gaps

- [x] Finish the 12 pending reads and check saved results against the pre-run backup.
- [ ] [Reconnect the missing originals](pipeline.md#reconnect-moved-originals). A search by content recovered 43 renamed originals. Of 53,652 photos, 483 had a verified original and 53,169 still need their source files. All analysis copies decoded.
- [ ] Compare the missing check-ins with a personal Swarm download when available.
- [Clock recovery](pipeline.md#camera-clocks-and-gps) filled 255 missing GPS timestamps from verified originals. GPS time now supports 249 offsets previously estimated from the local zone. All 3,639 estimated offsets and 51,518 photo assignments stayed the same. Another 30 timed photos have no supported offset.
- The local archive has 53,652 classified and embedded photos, 17,736 active extractions and no missing reads for [incremental processing](pipeline.md#check-batch-size-before-sending-photos). Of those readings, four were [selected individually](pipeline.md#read-selected-photos). One invalid earlier record got a new reading while retaining the original.
- [Format checks](pipeline.md#check-stored-photo-readings) passed for every active reading. The model returned clues alongside an explicit abstention on 7,941 photos. Separately, 9,230 classifications came from partial replies recovered by an older process. Keep these caveats visible when reviewing a match.
- The last full [Foursquare sync](foursquare.md) returned 11,313 of 11,376 reported check-ins. A second pagination method returned the same IDs. Incremental sync brought the totals to 11,315 of 11,378. Use [the Swarm comparison](foursquare.md#compare-a-personal-swarm-download) to investigate the difference of 63 records when a personal download is available. The cause is unknown.

#### 2. Gather judgments before changing scoring

- [ ] Collect at least 30 usable place judgments with confirmations and rejections.
- There are 50 open questions (32 directory, 17 check-in, one sign) and zero owner place answers. The owner can [revise decisions](history.md#revise-an-answer-or-a-skip) or start a review from a stop. Keep the hand-set weights until there are usable answers for [held-out evaluation](history.md#calibrate-place-rankings).
- Two new sign matches moved stops from unknown to strong candidates. Neither has a check-in link. There are 527 strong candidates, 982 weak candidates and 5,129 unknown stops. The new readings left all 962 inferred check-in links, 50 open questions and 40 itinerary events unchanged.
- [Visible-name evaluation](model-endpoints.md#score-visible-venue-names) also needs explicit positive and negative labels.

#### 3. Measure venue retrieval

- [x] Evaluate earlier visits and additional offline directory sectors against the same check-in references.
- Of 562 food-stop references, 544 have map candidates, 168 have a strict name and distance match, and 92 agree at rank one. Broader name forms increase matches to 189 and rank-one agreements to 101, with 13 multiple matches instead of 12. The [benchmark](foursquare.md#compare-place-guesses) separates the 34 candidate sets sharing an explicit source ID.
- [Earlier check-ins](foursquare.md#compare-earlier-check-ins) within 150 m include the reference venue ID for 225 of 962 stops, including 120 of the 562 food stops. The nearest earlier venue agrees for 177 stops overall. These are proxy comparisons.
- Across 446,462 offline listings there are 341 [shared venue identities](foursquare.md#link-venues-across-sources). Keep these distinct from an observed visit. [Exact point selection](offline-places.md#prepare-a-local-overture-extract) recovered 79 eligible listings missed at grid boundaries. The replay preserved every stop's ranking and status.
- [All-sector directory search](offline-places.md#measure-directory-coverage-at-photo-stops) found a strict match for 276 of 962 stops, including 106 beyond the current candidates. There were 65 sets with an explicit shared venue ID. The owner can search listings during review without automatically promoting them into a ranking.

#### 4. Review and expand inputs

- [x] Keep a separate copy of the analysis images.
- [ ] Check representative Flighty, lodging and Timeline exports.
- Status supports [file previews](pipeline.md#preview-a-structured-file), [batch inspection](pipeline.md#inspect-import-batches) and [local reconstruction](pipeline.md#rebuild-from-status). Both Status and the CLI [preview dependencies](pipeline.md#remove-an-import) before withdrawing a batch and can [back up the database](pipeline.md#back-up-the-archive).
- The latest database snapshot on a second local drive matched all 3,150,391 rows across 76 tables. It includes 962 inferred associations between check-ins and stops. A [recovery test](pipeline.md#restore-images-from-a-separate-snapshot) checked the restored database against an earlier [image backup](pipeline.md#back-up-the-archive). All 53,652 JPEGs decoded and the combined checksum matched. Of these, 53,557 older copies have metadata. Both snapshots are private and unencrypted. Original photos and source exports need separate protection.
- The [fixture](development.md#build-a-synthetic-archive) covers the main import sequence. [Booking email](msgvault.md) was exercised separately with generated mail. No personal mail is configured.
- The main archive now includes 40 [TripIt records](itineraries.md) on 19 dates. These predate the current photo trips. [Airport comparisons](itineraries.md#check-ins-near-flight-times) yielded 58 nearby check-in matches across 22 planned departures and ten arrivals. Four of five [scheduled stays](itineraries.md#check-ins-near-a-planned-stay) had nearby lodging check-ins, with no exact normalized name match. Proximity cannot verify boarding or a particular stay.
- The general iCalendar checks used an isolated store. Flighty, lodging-provider and Google Timeline coverage still need selected exports.
- Of 483 reachable photo originals, 376 had distinct [Live Photo identifiers](pipeline.md#match-live-photos). No imported clips matched.

#### 5. Extend reconstruction

- [ ] Compare trip boundaries to recorded transport when flight and rail history overlaps the photos.
- The current archive has 8,314 moments, 6,638 photo stops, 48 trips and 678 approximate legs. [Meal inference](history.md#possible-meals) suggests a type for 675 of 2,807 food moments.
- [Repeated dishes](history.md#repeated-dish-names) found 264 names on at least two dates in 626 supporting photos. These are model readings, with no implication about taste.
- Owners can [review home periods](history.md#private-home-periods), [name trips](history.md#trip-names), edit [stop](history.md#stop-boundaries) and [trip boundaries](history.md#trip-boundaries), [correct photo offsets](history.md#photo-offsets) and review each night.
- Across 41 nonempty [trip windows](foursquare.md#browse-check-ins-during-a-trip), 1,955 check-ins fell within the photo timeline and 676 had a link to a stop in the same trip.
- Of 608 [trip dates](history.md#trip-dates), 52 dates without photo stops contained 118 check-ins. One more date had only overnight evidence. Keep time-only overlap distinct from a venue link.
- Flighty and booking email comparisons still need representative personal imports.

#### 6. Assess stops without photo matches

- [x] Separate possible repeats from ambiguous overlaps and enable review of each candidate association.
- [ ] Obtain owner decisions on ambiguous overlaps before counting them as links.
- The 244 [unlinked overlaps](foursquare.md#explain-unlinked-photo-overlaps) comprise 221 with competing venues, 15 with several stops and eight with both. These yield 273 possible associations across 150 stops. History offers an explicit choice during review.
- Of 11,315 check-ins, 962 had inferred photo links, another 244 had possible overlaps and one lacked venue details. The remaining 10,108 formed 10,011 [possible stops](foursquare.md#check-in-stops-without-a-photo-match). Of these, 90 grouped multiple observations and 68 had time and distance support from GPS dwells.
- This count cannot establish the number of distinct visits. Keep inferred groups separate from [explicit preferences](history.md#saved-and-liked-venues).

#### 7. Evaluate models on representative inputs

- [x] Compare the local GGUF prompt on Strix Halo and run the generated model checks.
- [ ] Collect explicit positive and negative decisions for signs, documents and other cues before expanding automatic photo reading.
- The [new local Glimmer prompt](model-endpoints.md#local-glimmer-cue-comparison) found 55 of 63 marked cues on 123 held-out photos, compared with nine in saved local GGUF decisions. It selected 57 of 59 target photos and 23 others. Category agreement fell from 108 to 102. All 15 generated checks passed. No stored decisions were replaced.
- The saved [Shisa DE comparisons](model-endpoints.md#estimate-extraction-workload) would require 86 additional readings with hosted decisions or 87 with local decisions on the same 440 labeled photos, holding the current vision model fixed. All 75 marked photos already have readings. Use [Status](pipeline.md#check-batch-size-before-sending-photos) to check the size of an actual request.
- [6,178 usable SAM boxes](regions.md) are available. [Crop comparison](regions.md#compare-venue-name-readings) and [captioning](model-endpoints.md#describe-selected-photos) ran on generated Shisa examples. The main store has no captions.
- [Per-cue evaluation](model-endpoints.md#check-a-single-cue) supports 68 visual questions with independent and prediction-guided samples.
- Requiring a hosted Shisa sign prediction alongside a [SAM sign box](regions.md#estimate-additional-extraction-reads) reduced extra extraction candidates on the 440 labeled photos from 105 to 60. The active rule missed two of 71 targets marked for food or one of the five SAM cues. Both now have readings, as do all four additional targets marked for documents.
- On 38 [repeat visits with competing venues](foursquare.md#compare-repeat-visits), nearest GPS agreed with the reference 29 times and DINOv3 agreed 28 times. A bounded NumPy index preserved the existing scores and outperformed the tested sqlite-vec setup.
- [Local text retrieval](model-endpoints.md#index-dish-readings-and-captions) indexed 16,001 readings from 5,025 photos, covering 11,635 distinct terms. In 99 translation probes with known target readings, 67 targets ranked within 24 nonliteral results. Indexing precomputes 1,392 recurring terms without saving searches.
- On 440 labeled photos, [eight fixed visual queries](model-endpoints.md#evaluate-visual-search-on-labeled-photos) retrieved 42 of 91 marks within the first 24 results per query. Six of these marks were absent in saved hosted Shisa DE tags and four in local Shisa DE tags. This remains an offline experiment.
- The value of additional readings still needs owner review. Measure new model candidates on Strix Halo before changing routing or scoring weights.

---

## 1. Snapshot

### What exists at `hackathon-submission`

| Layer | Modules | State |
|---|---|---|
| Photo import | `importer.py`, `exif.py` | Recursive scan, sha256 dedupe, exiftool batch EXIF, 1024 px analysis JPEGs via ImageMagick (HEIC first frame). Stills only (`.heic/.jpg/.jpeg/.png`). |
| Location history | `locations.py` | Wanderings GeoJSON only. Raw points stored `observed`, deduped on `(ts, lat, lon)`. Dwell stays (150 m / 20 min greedy). Track-matched camera UTC offset per photo. Visit↔stay correlation. |
| Grouping | `group.py` | `group-v1`: a 6 h time gap or 50 km GPS jump starts a new visit; a 4-day gap starts a new trip. Camera-local time. |
| Classification | `classify.py` | Glimmer triage: 5 categories + 12 evidence types + confidence. PE-Core and Glimmer-DE comparator rows sit in the same table. |
| Extraction | `extract.py` | Selective Glimmer pass: visible text, dish candidates (seen/menu/receipt), place-name candidates. Sign names are fuzzy-matched to registry places within 500 m. |
| Places | `places.py` | OSM Overpass lookup around food visits (network), cached in SQLite. Nearby and name search are linear scans. |
| Reconcile + review | `reconcile.py`, `review.py` | Hand-weighted evidence score → strong / weak / unknown, plus one review question per weak food visit. User answers are separate `created_by='user'` rows. |
| Ask | `ask.py`, `moments.py`, `agent.py`, `skills/recall.md` | Deterministic intent parser (fallback) and a Glimmer tool-calling agent with 8 tools. Citations are limited to what tools returned. The agent re-reads photos at analysis resolution to check names. |
| API | `api.py` | stdlib `http.server`: reads, review answers, current location. A token is required off loopback; a read-only agent token gets redacted tiers. Serves an OpenAPI spec and skill doc for Muse. |
| UI | `spike/map-globe/` | Vite + MapLibre globe/map PWA, local PMTiles, photo heatmap, Ask panel, review answering. |
| Labeling + scoring | `label_server.py`, `score.py` | Phone-friendly labeler. Scores models against owner labels. |
| Demo tooling | `demo.py`, `demo/tools/*` | Demo manifest/verdict builder and video assembly scripts. |
| Tests | `tests/` (5 files) | 39 pass (`python3 -m pytest -q tests`, 3.5 s). Covered: agent, API, ask/review, demo, model-output parsing. |

### Local data state (aggregate counts only)

| Table | Rows | Note |
|---|---:|---|
| `media_items` | 14,847 | Three photo imports. The third (6,010 photos, 2026-11-05) has no embeddings, classifications, or visits yet. |
| `classifications` | 29,708 | Glimmer FP8 (9,669), Glimmer-DE raw read (9,669), PE-Core L14 (9,665), Glimmer Q4 sample (440), and a partial FP8 run (265). |
| `extractions` | 3,649 | Covers 3,275 distinct photos. |
| `visits` / `trips` | 590 / 20 | All `group-v1`. 6,572 photos are in no visit (the third import plus untimed photos). |
| `places` | 1,619 | All `osm-overpass`. |
| `visit_place_candidates` | 6,502 | Only 8 have `signage-text` evidence; the rest are GPS proximity. |
| `visit_resolutions` | 590 | 8 strong, 80 weak, 502 unknown. No user answers yet. |
| `review_questions` | 335 | All open. |
| `location_records` / `stays` | 25,165 / 554 | 59 visit↔stay links. |
| `labels` | 590 | Owner labels; strict ground truth only for the 61 food photos. |
| `embeddings` | 9,669 | DINOv3 only. |

**Main finding:** reconstruction barely resolves places. Only 8 of 590 visits (1.4%) reach `candidate-strong`, and each of those depends on a sign-text match. The demo works mainly because the Ask agent reads extracted text and photos directly. Better place resolution (more sources, better matching, check-ins) is where we can gain the most.

---

## 2. Bugs and errata

Each item gives the location, what goes wrong, and the fix. Severity: **S1** loses data, breaks provenance, or exposes private data · **S2** wrong results · **S3** fragile, slow, or misleading.

### 2.1 Data integrity and provenance

| ID | Sev | Where | Defect | Fix |
|---|---|---|---|---|
| BUG-01 | S1 | `group.py:66-69` | Re-running `group` deletes every `visit_resolutions` and `review_questions` row for `group-v1` visits, with no `created_by` filter. That includes user confirmations and answered questions. Nothing has been lost yet (0 user rows), but the first regroup after real review use would wipe them. | Key user corrections to stable ids (media, place, source record) and re-project them onto visits after each regroup (REF-03). Until then, refuse to regroup while user rows exist. |
| BUG-02 | S1 | `group.py`, `places.py`, `extract.py` | Regrouping deletes `visit_place_candidates`, and the rest of the pipeline doesn't rebuild them in a defined order. `places-fetch` skips "done" visits by `visit_id`, but every visit is new after a regroup, so it **re-queries Overpass for every food visit**. Signage candidates only return if `extract` is re-run. | Cache place lookups by area, not by visit (REF-12). Make candidate generation a pure stage over cached places and stored extractions, run after every regroup (REF-05). |
| BUG-03 | S2 | Readers in `ask.py:133`, `api.py:268/325/368`, `export_spike.py`, `label_server.py:244`, `score.py:70`, `demo.py`, `places.food_visits`, `reconcile.py:82` | "Latest classification" is `MAX(id)` across all models, and the food filters accept `category='food'` from any model, PE-Core included (precision 0.735 / F1 ≈ 0.53 on the verified food slice). Today the newest row happens to be Glimmer, but the next comparator run would silently change categories everywhere. | A `classification_current` view (or config) naming the production model and checkpoint. Every reader uses it; comparator rows never affect product output. |
| BUG-04 | S2 | `ask._latest_extractions` | Same problem for extractions: `MAX(id)` across checkpoints (Q4 sample vs FP8 full run). | Same fix: an `extraction_current` view. |
| BUG-05 | S2 | `locations.estimate_timezones`, `db.tz_estimates` | `tz_estimates` is keyed by `media_id` alone and written with `INSERT OR REPLACE`, so a second tz algorithm overwrites the first instead of being versioned alongside it. | Key by `(media_id, created_by)` and read through a "current" view, like other derived rows. |

### 2.2 Time and timezone

| ID | Sev | Where | Defect | Fix |
|---|---|---|---|---|
| BUG-06 | S2 | `reconcile._track_near_visit` | Parses `started_at`, subtracts the offset estimate, then `.replace(tzinfo=utc)`. For an offset-aware timestamp (e.g. `+09:00`) this moves the instant by the offset. Only 1 stored timestamp is aware today, but iPhone exports with `OffsetTimeOriginal` would trigger it. | One shared `to_utc(captured_at, tz_estimate)` helper (REF-04), tested on aware, naive, and DST-boundary cases. |
| BUG-07 | S2 | `importer.py` | `OffsetTimeOriginal` is read by exiftool but never used: the offset is neither stored nor applied, so aware and naive timestamps are mixed in `captured_at`. | Store `captured_local`, `captured_offset`, `captured_utc`, and `tz_source` as separate columns. |
| BUG-08 | S2 | `estimate_timezones` | Only whole-hour offsets (−12…+14) are searched, so India (+5:30), Nepal (+5:45), and similar zones misfit. Estimates are per photo and never smoothed, so one noisy match gets its own offset. | Search 15-minute steps. Smooth per trip or day, and use IANA zones from GPS (offline tz-boundary data) as a prior. Flights and check-ins (FEAT-SRC) add more anchors. |
| BUG-09 | S2 | `group.py`, `moments.py`, `ask.py` | Grouping and moments use camera-local wall time, so a camera clock left on home time while travelling, or a timezone crossing mid-trip, gives wrong gaps, wrong "lunch", and wrong day boundaries. | Group on UTC once BUG-07/08 land; display in local time. |
| BUG-10 | S3 | `importer.py`, docs | `captured_at_source` is documented as `exif | filename | file_mtime`, but only `exif` and `none` are implemented. About 760 untimed photos are dropped from grouping. | Implement the filename/mtime fallbacks with lower trust, or fix the docs. |

### 2.3 Grouping, reconciliation, place matching

| ID | Sev | Where | Defect | Fix |
|---|---|---|---|---|
| BUG-11 | S2 | `group.py` | A "visit" is really a day segment. With a 6 h gap, a full day of sightseeing and three meals is one visit (median ≈ 15 photos), and its GPS center averages several venues, which is part of why place resolution is weak. | The multi-resolution hierarchy (FEAT-SCH-01): visits become single stops. |
| BUG-12 | S2 | `group.py` | Trips are just 4-day photo gaps. Nothing knows where home is, so the 20 "trips" mix everyday life with travel. Trip names are always NULL. | Home detection and away-from-home trips (FEAT-TRP). |
| BUG-13 | S2 | `extract._name_sim` | Substring containment scores 0.9, so short generic names ("cafe", "bar", one CJK character) match any place containing them. `SequenceMatcher` on lowercased text misses kana↔romaji, simplified↔traditional, and legal names on receipts. | Normalized, script-aware matching (FEAT-PLC-02), a minimum name length or specificity, and OSM `name:*`/`alt_name` tags. |
| BUG-14 | S2 | `reconcile.py` | Weights (+50/+25/+15/+10/0–20/+5) and thresholds (45 / gap 10 / 30) are hand-set and never calibrated. The tier of any given visit is arbitrary. | Calibrate against ground truth: owner answers, and check-ins once imported (FEAT-REC-02). |
| BUG-15 | S3 | `reconcile.py` | Review questions are only generated for food visits, at most one per visit, worded around the top GPS candidate. 502 unknown visits produce no question. | Broader question generation with an information-gain ranking and a budget (FEAT-REC-03). |
| BUG-16 | S3 | `locations.derive_stays` | Greedy clustering with a running mean drifts on slow walks and splits a dwell whenever one point is noisy. Stays are UTC with no local time, and lodging/overnight is never distinguished. | Dwell detection v2 (hysteresis, gap-tolerant, overnight flag); lodging is separate (FEAT-STY). |

### 2.4 Security and privacy

| ID | Sev | Where | Defect | Fix |
|---|---|---|---|---|
| BUG-17 | S1 | `api.py` (`_json`, `do_OPTIONS`) | On loopback with no tokens configured, every request is treated as owner, and every response sends `Access-Control-Allow-Origin: *`. **Any web page open in the user's browser can read the whole archive** from `http://127.0.0.1:8770/v1/*` (search, visits, previews, exact coordinates at tier 2). | Always require a token (generated on first run), restrict CORS to the PWA origin, and check `Host` against DNS rebinding. |
| BUG-18 | S1 | `label_server.py`, `cli.py` (`label --host`) | The labeler has no authentication, and the CLI help suggests `--host 0.0.0.0` for phone use. That serves every photo preview, label, and GPS-derived context to anyone on the LAN. | Use the same token scheme as the API, or fold the labeler into the API and PWA (REF-09). |
| BUG-19 | S3 | `api.py` POST `/v1/current` | A missing or non-numeric `lat`/`lon` raises an uncaught `KeyError`/`ValueError`: the connection drops with no 400 response. | Validate the request body. |

### 2.5 Runtime and performance

| ID | Sev | Where | Defect | Fix |
|---|---|---|---|---|
| BUG-20 | S2 | `api.serve` | `HTTPServer` is single-threaded: one agent Ask call (tens of seconds) blocks every other request, including the photo previews for that same answer. | `ThreadingHTTPServer` with a connection per thread, or move to ASGI (REF-08). |
| BUG-21 | S3 | `api.CURRENT` | Current location is an in-memory global: lost on restart and shared across clients. | Persist it as an `observed` location record from the owner device. |
| BUG-22 | S2 | `config.glimmer_body` | Triage classification samples at temperature 0.8 (extraction retries at 0.2), so re-runs don't reproduce and agreement numbers are noisy. **Measured 2026-11-07, closed: keep 0.8.** On the 440 labeled photos (FP8 checkpoint, vLLM): two passes at 0.8 gave food F1 0.935 / 0.937 with 2 food/not-food flips between passes (5-way category agreement 83%) and 1 failed read. Temperature 0 gave food F1 0.653: greedy decoding loops, so 171/440 reads timed out or exhausted the token budget, and the pass took 6.7 h against 30–50 min. | Keep sampling. Repeatability belongs to the restricted readout (FEAT-MDL-02), which reads one constrained answer instead of sampling a long generation. |
| BUG-23 | S3 | `embed.similarity_report` | A Python double loop over n²/2 pairs (≈46M at 9,669 photos). | numpy upper-triangle mask, or the vector index (FEAT-MDL-05). |
| BUG-24 | S3 | `extract.match_place_names` | Rescans all extractions × all places with haversine on every `extract` run. | A spatial index (REF-13) and incremental matching. |
| BUG-25 | S3 | `places.nearby` | Full table scan for every query. | R*Tree or a bounding-box pre-filter (REF-13). |
| BUG-26 | S3 | `embed.py` | Hard-codes the `"cuda"` device, and `MODEL_LABEL` must be kept in sync with `DINOV3_MODEL` by hand. | Derive the label from the checkpoint config; pick the device from availability. |

### 2.6 Packaging and environment

| ID | Sev | Where | Defect | Fix |
|---|---|---|---|---|
| BUG-27 | S3 | `pyproject.toml` | No runtime deps declared, although `similar` needs numpy, and `[models]` lacks numpy. | Declare deps; lockfile (REF-14). |
| BUG-28 | S3 | `pyproject.toml` | No `testpaths`: a bare `pytest` also collects tests under the ignored `data/` tree (21 unrelated failures). | `testpaths = ["tests"]`. |
| BUG-29 | S3 | `.venv` | The checked-out venv points at the repo's previous path, so the `crumbs` entry point fails. | Recreate it; document `uv` or `pip -e` setup. |

### 2.7 Documentation errata

| ID | Where | Erratum | Fix |
|---|---|---|---|
| BUG-30 | `IMPLEMENTATION.md` | Almost every checkbox is unchecked, although many items are built (IMP-01, IMP-02 for Wanderings, IMP-03 v1, EMB-01, REC-01/02/07, AGT-01/02/04, API-01/02/05/08/09, PWA-05/06/09/10). The real status is in inline notes. | Retire it in favor of this audit's IDs (REF-16). |
| BUG-31 | `db.py` comments | `source_imports.kind` says `photos | foursquare | google`, and `location_records.source` says `wanderings | foursquare | google`. Only photos and Wanderings exist, and the tables can't represent a check-in. | Fix with FEAT-SCH-02. |
| BUG-32 | commit `8f5d718`, `agent._vision` | The commit title says "full-resolution look", but the agent reads the 1024 px analysis copy, not the original. README's "closer look" is accurate. | Note it here; FEAT-MDL-04 makes a real original-resolution crop path. |
| BUG-33 | `places.py` docstring | Describes "the shipped path" reading POIs from local PMTiles extracts as if it existed. No POI-reading code exists; PMTiles is only used for basemap rendering. | Reword it as planned; build FEAT-PLC-01. |
| BUG-34 | README | Cites 9,669 photos (correct for the submission). The DB now holds 14,847. | Update after the third import is processed (REF-17). |
| BUG-35 | `PLAN.md`, `BRAINSTORMING.md` | Still written as hackathon-period planning documents. | Turn BRAINSTORMING into post-hack direction once this audit is agreed; mark PLAN historical. |

### 2.8 Test gaps

| ID | Gap |
|---|---|
| BUG-36 | No tests for `group`, `locations` (stays, tz, correlate), `reconcile`, `places`, `importer`, or `extract.match_place_names`, which are the core reconstruction stages and where BUG-01/02/06/13 live. |
| BUG-37 | No synthetic end-to-end fixture: nothing runs import → group → reconcile → ask in CI-like fashion (DAT-05 / QA-02 were never built). |

---

## 3. Stubs, shortcuts, and refactoring

Work that functions today but was done quickly, sits in the wrong place, or blocks extension. None of it adds user-facing capability on its own.

### 3.1 Data layer

| ID | Item | Today | Target |
|---|---|---|---|
| REF-01 | Schema migrations | `CREATE TABLE IF NOT EXISTS` only; no version. | A `schema_version` table plus numbered migration scripts, each with a test on a fixture DB. Everything in §4.1 depends on this. |
| REF-02 | Derived-row versioning | Each stage does its own `DELETE … WHERE created_by = ?` and re-insert, and the delete rules vary (BUG-01/02/05). | One convention: a `runs` table (stage, algo, params, started/finished, input counts), derived rows carry `run_id`, and "current" views pick the active run per stage. Old runs stay queryable until pruned. |
| REF-03 | User corrections | Stored on `visit_resolutions` / `review_questions` keyed to `visit_id`, which is regenerated. | A `corrections` table keyed to stable targets (media set, place, source record, trip) and re-projected after every regroup. The basis for every correction feature. |
| REF-04 | Time handling | Each module parses timestamps its own way (`_naive`, `_epoch_ms`, `parse`, `_minutes` slicing strings). | One `crumbs/timeutil.py` with typed local/UTC/offset handling, used everywhere (BUG-06/07/09). |
| REF-05 | Stage dependencies | Stage order is implicit in the README and silently broken by reruns (BUG-02). | A stage DAG declaring inputs and outputs. `crumbs run` executes what's stale; each stage is idempotent and resumable (STO-05). |
| REF-06 | Production model selection | Readers use `MAX(id)` (BUG-03/04). | `classification_current` / `extraction_current` / `embedding_current` views driven by config. |

### 3.2 Code structure

| ID | Item | Today | Target |
|---|---|---|---|
| REF-07 | Package layout | Flat `crumbs/` with one module per stage, plus CLI dispatch as a long `if/elif` chain. | `crumbs/{sources,pipeline,models,resolve,query,api}`. Each source is a plugin implementing one importer interface (FEAT-SCH-02). The CLI is a subcommand table generated from the stage registry. |
| REF-08 | API server | Hand-rolled `http.server` with manual routing and auth. | FastAPI or Starlette (named in the INF-02 ADR as the revisit point): typed models produce the OpenAPI spec (replacing the hand-written `docs/muse/openapi.json`), plus auth middleware and async model calls. |
| REF-09 | Labeler | A separate HTML-in-Python server with its own preview logic. | Fold labeling into the PWA as a review/label mode over the same API and auth (fixes BUG-18). |
| REF-10 | Model client | Glimmer HTTP bodies are built in `config.py`, `agent._chat`, `classify`, `extract`, with per-call retry quirks. | One `models/glimmer.py` client: dialect (llama.cpp / vLLM / SGLang), retries, timeouts, structured output, batching across many endpoints (needed for multi-GPU runs). The same pattern applies to DINOv3, PE, and SAM. |
| REF-11 | Ask parser | Deterministic stopword/regex intent parser, plus the hard-coded `AREAS` list of 7 cities that also feeds the agent tool spec. | Keep the deterministic path as the no-model fallback, but stop growing it. Replace `AREAS` with an offline gazetteer (FEAT-PLC-03). |
| REF-12 | Place lookup cache | Overpass results cached as places, but "already fetched" is tracked per visit (BUG-02). | An area cache: `place_fetches(cell, source, radius, fetched_at)` over geohash/H3 cells. Lookups are read-through: once a cell is cached, nothing goes online. Online Overpass stays an opt-in flag (lead decision, §6). |
| REF-13 | Spatial queries | Python haversine scans everywhere. | SQLite R*Tree (or SpatiaLite) for places, location records, and visits; one `geo.py`. |
| REF-14 | Packaging | Empty deps, no lockfile, broken venv. | `uv` with a lockfile, extras split by role (`models-vision`, `models-glimmer`, `dev`), ruff + pyright in a check script. |
| REF-15 | UI location | The product PWA lives under `spike/map-globe/`, and `export-spike` / `crumbs-data.json` static dumps feed it. | Move to `web/`. Load everything through the API, and keep `data.js` synthetic data only as an explicit fixture. |
| REF-16 | Planning docs | IMPLEMENTATION / PLAN / BRAINSTORMING overlap and drift (BUG-30/35). | This audit's IDs become the backlog; IMPLEMENTATION.md is retired or marked historical. |
| REF-17 | Corpus processing | The third import is unprocessed. | Process it with the hardened pipeline (after Phase 0), then refresh README numbers. |
| REF-18 | Comparator residue | PE-Core, Glimmer-DE, Q4-sample, and partial-run rows sit beside production rows. | Keep them for evaluation but tag them `role='comparator'`, so the "current" views ignore them. |
| REF-19 | Demo tooling | `demo.py` and `demo/tools/*` live in the product tree, with demo-specific assumptions. | Keep them under `demo/` and outside the `crumbs` package import path; fine as is otherwise. |
| REF-20 | Tests and fixtures | Unit tests mock heavily; no fixture corpus. | A synthetic fixture generator (fake photos with EXIF/GPS, a fake Wanderings track, fake check-ins/bookings shaped like the inspected schemas) and an end-to-end test (BUG-36/37). |

---

## 4. New features

### 4.1 Schema: multiple resolutions of place and time (FEAT-SCH)

The current schema is photo-centric, with one level of "visit". Moving forward, records need to exist at several resolutions, and every source has to be able to contribute at whichever level it actually knows. A flight knows a trip boundary, a booking knows a stay, a check-in knows a venue at an instant, and a photo knows a moment.

**FEAT-SCH-01: Resolution hierarchy**

| Level | What it is | Typical evidence | Example question |
|---|---|---|---|
| L0 observation | Raw record: one photo, one GPS point, one check-in, one booking line, one calendar event, one email | All sources, verbatim (`source_records`) | (audit trail) |
| L1 moment | A short continuous run at one spot (minutes), e.g. one meal or one viewpoint | Photo runs, check-ins, short dwells | "What did I order?" |
| L2 visit | One stop at one venue or place (minutes to hours), possibly several moments | Moments + check-ins + dwells + reservations merged by time and distance | "What was that eel place?" |
| L3 day | A local calendar day of visits within a trip or at home | Derived | "What did I do the day of the garden?" |
| L4 stay | A lodging base over one or more nights | Bookings, overnight dwells, hotel check-ins, lodging photos | "Which hotel before the ferry?" |
| L5 segment | A city or region leg of a trip (e.g. Kyoto days, then Osaka days) | Stays + gazetteer + transport | "When were we in Osaka?" |
| L6 trip | An away-from-home span, bounded by transport | Flights, rail, stays, home detection | "Put together that trip" |
| L7 home period | Where home was, and when | Overnight frequency over months | (private; never exposed to agents) |

Design rules:
- Each level is its own table with `start_utc`, `end_utc`, `tz`, an optional `place_id` or area, `confidence`, `provenance`, and `run_id`. Membership tables link levels (moment→visit, visit→day, day→segment→trip, stay↔trip).
- Any level can exist without the levels below it. A booking-only stay with no photos, or a check-in-only visit, is valid ("dark visits/stays").
- **Places have resolutions too.** venue → address/building → neighborhood → city → region → country, from the gazetteer plus provider ids. A visit may only resolve to a neighborhood, and that is an honest answer.
- Uncertainty is explicit at every level: a visit can be "somewhere in this 300 m area, between these times", and a trip boundary can be "between Mar 3 and Mar 4".
- User corrections (REF-03) can target any level: merge/split visits, rename a stay, cut a trip, mark home.

**FEAT-SCH-02: Multi-source ingestion layer**
- `source_imports` (one per file/export handed to us, with scope and consent note) → `source_records` (verbatim JSON per record: `source`, `source_record_id`, content hash, `observed_at`) → normalized `events` (kind: `photo` | `gps_point` | `checkin` | `flight` | `rail` | `lodging_booking` | `restaurant_reservation` | `ticket` | `calendar_event` | `email_booking`).
- Re-import is idempotent on `(source, source_record_id)`. Deleting an import removes its derived rows (IMP-04).
- `places` gains provider identity via `place_ids(place_id, provider, external_id)` and `place_links` (osm ↔ foursquare ↔ google ↔ booking property ↔ airport code) with match reasons and confidence.
- Provenance per event kind: a check-in is the user's own `observed` claim of presence; a booking or calendar entry is `observed` *intent*, which still needs corroboration (cancellations and changes happen); an email-parsed booking is `observed` when it comes from structured JSON-LD, and `inferred` when a model extracted it.

### 4.2 Sources (FEAT-SRC)

All exports need to be generated or re-generated (lead, §6). The first step for each source is: **request the export → inspect it → write an inspection note → synthetic fixture → importer**. Formats below are expectations, not verified facts.

| ID | Source | Expected export (verify) | What it contributes | Priority |
|---|---|---|---|---|
| FEAT-SRC-01 | Foursquare / Swarm | Personal data export, probably JSON: check-ins with venue id, name, category, lat/lon, time + tz offset, comments, photos. Older exports may differ from the current one; re-export. | **Named venues at known instants:** the strongest non-user evidence. Ground truth for evaluating the reconciler. Tz anchors. Venue categories (hotel, airport, station, restaurant). Dark visits. | 1 |
| FEAT-SRC-02 | Flighty | Flight CSV: airline, flight number, origin/destination, scheduled/actual times (check timezone semantics). | Hard trip boundaries; explains GPS jumps and camera-clock changes; links boarding-pass screenshots and airport photos. Airport places from OurAirports (public domain; confirm before vendoring). | 2 |
| FEAT-SRC-03 | TripIt | iCal feed (VEVENT per segment) and/or account data export. Avoid the OAuth API for v1. | Pre-assembled trips with flights, lodging, rail, car, restaurants, activities, and confirmation numbers. Fastest route to named stays and trip names. | 3 |
| FEAT-SRC-04 | Airbnb | Personal-data request export; confirmation emails as fallback. Check whether exact addresses are present. | Lodging stays with dates and listing name/location. | 4 |
| FEAT-SRC-05 | Booking.com | Personal-data request export; confirmation emails. | Lodging stays with property name/address and dates. | 4 |
| FEAT-SRC-06 | Email via msgvault | msgvault is not set up yet. Set it up locally, then confirm its storage format and its query interface (DB vs CLI/MCP). | Backfill bookings for every provider without an export: hotels, flights, trains, restaurant reservations, tickets. Parse schema.org JSON-LD (`FlightReservation`, `LodgingReservation`, `FoodEstablishmentReservation`, `EventReservation`) first; Glimmer text extraction only as fallback, with the message id kept. Import only travel/booking messages, selected by logged sender/subject rules, never the whole mailbox. | 5 |
| FEAT-SRC-07 | Calendars | ICS export (Google/Apple). | Weak intent: trip names ("Tokyo offsite"), reservation times, corroboration. Never proof of attendance. | 6 |
| FEAT-SRC-08 | Google Takeout location | Timeline / Semantic Location History. Google moved Timeline on-device, so old Takeout and new device exports differ; inspect which one we have. | Place visits with Google place ids; years of movement. | 6 |
| FEAT-SRC-09 | Wanderings (existing) | GeoJSON (already imported). | Move to the new ingestion layer; no new capability. | with SCH-02 |
| FEAT-SRC-10 | Photos v2 | — | Videos (keyframes), Live Photo pairs, `.webp`/`.dng`, and screenshots as a first-class document type (boarding passes, confirmations, maps, receipts). Apple Photos library metadata (albums, places) if available. | 3 |
| FEAT-SRC-11 | Garmin / fitness GPS | Inspect if wanted (BRAINSTORMING stretch). | Track coverage where Wanderings has gaps. | later |

Privacy for every source: prices, guest/host names, confirmation codes, and email bodies are personal data. Keep them in the raw layer; Ask and the agent tiers never surface them by default. Fixtures are synthetic only.

### 4.3 Places (FEAT-PLC)

| ID | Feature |
|---|---|
| FEAT-PLC-01 | **Offline POIs by default:** import OSM regional extracts (e.g. Geofabrik) and Overture Places (lead decision; record its license and attribution) for the regions the corpus covers into the area cache (REF-12). Online Overpass stays opt-in, used only for uncached cells, and once a cell is cached it is not queried again (refresh is explicit). |
| FEAT-PLC-02 | **Script-aware name matching:** NFKC normalization, kana↔romaji, simplified↔traditional, token-set similarity, generic-word penalties, multilingual OSM name tags, Foursquare venue names. Evaluate on the signage cases and on check-ins once imported. |
| FEAT-PLC-03 | **Offline gazetteer:** GeoNames (already used by the labeler) for neighborhoods, cities, regions, and countries. Feeds Ask, trip/segment naming, and the place-resolution hierarchy. |
| FEAT-PLC-04 | **Place identity across providers:** `place_links` merging OSM, Foursquare, Google, booking properties, and airports, with reasons. Repeat visits unify on one canonical place. |
| FEAT-PLC-05 | **Non-food places:** expand beyond food amenities to lodging (`tourism=hotel|guest_house|hostel|apartment`), attractions, stations, airports, and shops, so sightseeing and stays resolve too. |

### 4.4 Models: categorization, descriptions, SAM, embeddings (FEAT-MDL)

Compute assumption (lead, §6): the 4× RTX PRO 6000 box and a 4× H20 box are available, so full-corpus re-runs are cheap. We should re-run classification, extraction, SAM, and embeddings over the whole corpus whenever a schema or prompt version changes, and evaluate before switching. **Strix Halo is a hard requirement:** a model or variant is adopted only after a measured Strix Halo run. This rules out, for example, a DINOv3 size or a context length that doesn't fit or is too slow on Strix Halo.

| ID | Feature |
|---|---|
| FEAT-MDL-01 | **Triage v3 schema** (multi-label, each field abstainable): `subject` (food · drink · scenery/landmark · street/storefront · interior · lodging · transport · people · document/screenshot · other); `food_detail` (dishes, cuisine, meal cue, setting: restaurant / street stall / home / convenience store / market, packaged vs plated); `text_present` + `text_kind` (sign, menu, receipt, ticket, boarding pass, booking confirmation, map, label); `lodging_detail`; `transport_detail` (mode plus any visible flight/train number); `privacy` (people, faces, plates, screens with personal info). Category describes the photo; trip membership comes from reconstruction, so the old `trip` vs `sightseeing` split goes away. |
| FEAT-MDL-02 | **Determinism and calibration:** temperature 0 for closed-set fields, or a Glimmer-DE restricted readout for calibrated per-option probabilities (prefix-cached vLLM/SGLang removes the per-question image prefill cost measured on llama.cpp). Thresholds come from calibration (REC-06). |
| FEAT-MDL-03 | **Captions:** one factual sentence per photo (what is visible, never where), sharing the triage call's image prefill. Makes photos without text searchable, and gives text embeddings input. |
| FEAT-MDL-04 | **SAM 3.1 integration.** Measured: bf16, ≈0.5 s/prompt on Strix Halo, ≈12.6 photos/s across 3 dev-box servers at 640 px, full-corpus run done for sign/menu/receipt/dish/storefront, but the masks are not in the DB. Not measured: whether crops improve extraction (EXT-04). In priority order: (a) **crop-and-zoom from the original-resolution photo** for signs, menus, receipts, and sleeves, sent to Glimmer: run the EXT-04 comparison on labeled evidence photos and adopt it on a win; (b) **routing:** text-region masks as a cheap router into extraction, which today misses text photos; (c) **dish crops** for same-dish embeddings; (d) **privacy redaction** (faces, people, plates) for share cards and the public demo; (e) **lodging prompts** (room, bed, key card, lobby sign) for stays. Store a `regions` table (media, model, prompt, score, bbox, mask RLE or file in `data/`, run_id). Boxes are always stored; masks only where a stage uses them. |
| FEAT-MDL-05 | **Embeddings:** (a) DINOv3 (have it, unused by the pipeline) for burst collapse, best-photo selection, and same-place/same-storefront links across visits as reconcile evidence; evaluate larger DINOv3 variants against ViT-L, but adopt one only if it runs acceptably on Strix Halo. (b) A text-aligned image model (PE-Core, already run zero-shot but vectors not kept, or Meta CLIP 2 for multilingual queries) for text→photo search. (c) A local multilingual text-embedding model over extractions and captions ("eel" ↔ "unagi" ↔ "鰻"). (d) sqlite-vec index per model, keyed `(media_id, model, region_id NULL)` so crop embeddings sit beside whole-image ones. |
| FEAT-MDL-06 | **Document extraction:** per-type structured schemas for screenshots and photos of boarding passes, booking confirmations, tickets, and receipts (names, dates, codes, totals), linked to FEAT-SRC events by code/date. |
| FEAT-MDL-07 | **Meal inference:** breakfast/lunch/dinner/snack/drinks from local time (after BUG-07/08) plus content; no new model. |
| FEAT-MDL-08 | **Evaluation:** extend the labeler to stratified samples for each new field; extend `score` to report per-field accuracy and calibration; never switch production models without a scored comparison. |

### 4.5 Reconstruction (FEAT-REC, FEAT-STY, FEAT-TRP)

| ID | Feature |
|---|---|
| FEAT-REC-01 | **Moments and visits v2:** moments become a stored stage; visits merge moments + check-ins + dwells + reservations by time and distance, at venue resolution. |
| FEAT-REC-02 | **Reconcile v2:** moment/visit-level scoring with new evidence kinds (check-in, booking/reservation at that venue and time, DINOv3 same-place match to a resolved visit, script-aware sign match); weights calibrated on check-in overlap and owner answers. |
| FEAT-REC-03 | **Review queue v2:** questions at any level ("was this a hotel stay?", "one trip or two?", "is this home?", "which of these places?"), ranked by information gain, with a strict budget. |
| FEAT-STY-01 | **Lodging stays.** Evidence, strongest first: user confirmation → booking (Airbnb / Booking / TripIt / email) → hotel-category check-in → overnight dwells (roughly 00:00–06:00 local, repeated nights) → lodging photos and text (room, lobby, key card, hotel name) → nearby OSM lodging (candidate only). Output: a stay with nights, name and source, tier, and photos. Days start and end at the stay, which also constrains place resolution in between. |
| FEAT-TRP-01 | **Home detection:** the most frequent overnight base over a rolling window, allowing moves. Stored as private derived home periods, confirmable, never exposed through agent tiers. |
| FEAT-TRP-02 | **Trips v2:** away-from-home spans (over ~100 km, another metro, or an overnight elsewhere) bounded by flights/rail when known. Short gaps don't split a trip. Local outings stay visits outside trips. |
| FEAT-TRP-03 | **Segments and naming:** city/region legs from stays + gazetteer; trip names generated ("<City> & <City>, <Mon YYYY>"), overridable by TripIt trip names, calendar titles, or the user, with provenance per name. |

### 4.6 Product surfaces (FEAT-UI, FEAT-AGT)

| ID | Feature |
|---|---|
| FEAT-UI-01 | **Trip view:** days → stays → visits → moments, flights as connectors, mini-map (PWA-07). |
| FEAT-UI-02 | **Place page and visit card v2:** evidence by type, what was ordered, repeat visits, per-fact provenance, correction actions (PWA-08). |
| FEAT-UI-03 | **Import flow:** pick sources, show scope summary and per-stage progress (PWA-03, API-04). |
| FEAT-UI-04 | **Corrections:** merge/split/rename at every level, through REF-03. |
| FEAT-UI-05 | **Settings/privacy:** sources, network-call disclosure (Overpass opt-in), data location, export/delete. |
| FEAT-AGT-01 | **New agent tools:** `search_photos(text)`, `similar_photos(id)`, `stays(city|trip)`, `trip_timeline(trip)`, `flights(…)`, `checkins_at(place)`, gazetteer-backed areas. |
| FEAT-AGT-02 | **Larger context and better serving:** measure how much Glimmer context Strix Halo can serve beyond today's 8k (KV-cache memory, prefill speed), and size the agent's moment budget to fit. The GPU boxes can serve more, but Strix Halo sets the limit. |
| FEAT-AGT-03 | **Background organizer:** watch folders and new exports, then run the stale stages incrementally (AGT-06, IMP-05). |
| FEAT-AGT-04 | **Taste profile, shortlists, contextual surfacing, share cards** (AGT-05/07/08, PWA-11/12/13), with SAM redaction for shared images. |

---

## 5. Roadmap

Each phase ends in a working, committed state.

**Phase 0: Hardening.** BUG-01…06, BUG-17/18/19/20, BUG-22, BUG-27/28/29, BUG-36 (tests for the core stages), REF-01 (migrations), REF-02/03/04/06, REF-14, REF-20 (synthetic fixture + end-to-end test). Docs errata BUG-30…35.

**Phase 1: Restructure.** REF-05 (stage DAG + `crumbs run`), REF-07 (package layout + source plugin interface), REF-08 (FastAPI), REF-10 (model clients, multi-endpoint batching for the GPU boxes), REF-12/13 (area cache, spatial index), REF-15 (move the PWA), REF-18. Then REF-17: process the full corpus.

**Phase 2: Schema and first sources.** FEAT-SCH-01/02. Request every export now so they're waiting (Foursquare re-export, Flighty, TripIt, Airbnb, Booking.com, calendars, Google). FEAT-SRC-01 Foursquare → evaluation report for the current reconciler. FEAT-SRC-02 Flighty. FEAT-PLC-01/02/03.

**Phase 3: Better per-photo understanding (on the GPU boxes).** FEAT-MDL-01/02/03 full-corpus re-run with scored comparison. FEAT-MDL-04 EXT-04 and SAM integration. FEAT-MDL-05 embeddings + sqlite-vec. FEAT-MDL-06/07/08.

**Phase 4: Stays and trips.** FEAT-REC-01/02/03, FEAT-STY-01, FEAT-TRP-01/02/03, FEAT-SRC-03/04/05 (TripIt, Airbnb, Booking), FEAT-UI-01/02/04.

**Phase 5: Backfill and product.** FEAT-SRC-06 (set up msgvault, then the importer), FEAT-SRC-07/08/10, FEAT-AGT-01…04, FEAT-UI-03/05.

Phases 2 and 3 can run in parallel once Phase 1 is done.

---

## 6. Decisions and open questions

### Decided by the lead (2026-11-06)

- **Scope:** everything in this audit is in scope; the lists above are the backlog.
- **Exports:** all exports have to be generated or re-generated. Some Foursquare data exists but may need a fresh export.
- **msgvault:** not set up yet. Setting it up is part of FEAT-SRC-06.
- **Schema:** must cover multiple resolutions of locations, visits, and trips (FEAT-SCH-01).
- **Overpass:** opt-in online lookup. Once an area is cached it should not be needed again. That requires REF-12: today's cache is keyed per visit, so regrouping re-queries Overpass (BUG-02).
- **Compute:** the 4× RTX PRO 6000 and 4× H20 boxes can be made available; plan for full-corpus re-runs.
- **API framework:** FastAPI is accepted (REF-08).
- **Offline POI source:** OSM regional extracts plus Overture Places (FEAT-PLC-01). Record Overture's license and attribution in the unit that imports it.
- **Strix Halo is a requirement:** every production model and stage must run on Strix Halo. The GPU boxes speed up re-runs and evaluation, but a model that only works there cannot be adopted. Any model or variant adopted in Phase 3 needs a measured Strix Halo run (speed, memory, quality versus the GPU result).

### Follow-up on the original questions

1. **Visit semantics** now use a single stop (L2). History exposes days (L3) separately. Tracking this here supersedes the audit-day question about implementation.
2. **Re-run hosting split:** which models run on which GPU box during full-corpus re-runs (e.g. Glimmer on PRO 6000, SAM/DINOv3/PE on H20). This is an operational choice and can be settled when Phase 3 starts.
