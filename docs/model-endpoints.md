# Configure model endpoints

Crumbs defaults to Muse Glimmer on `http://127.0.0.1:18080`. Existing `GLIMMER_URL` and `GLIMMER_MODEL` settings still work for self-hosted Glimmer. There is no automatic fallback to a hosted model.

## Run Glimmer locally

Use a compatible [llama.cpp release](https://github.com/ggml-org/llama.cpp/releases/tag/b13171) and put the Q4_K_M model and matching vision projector from [Muse Glimmer 30B](https://huggingface.co/meta-models/Muse-Glimmer-30B-GGUF) in the ignored `models/glimmer/` directory. Check the file digests against the publisher's before use. The two files take about 18.2 GB. These instructions use the Vulkan build on a Strix Halo machine with a Radeon 8060S. Check available shared memory before starting.

```sh
llama-server --host 127.0.0.1 --port 18080 --offline --jinja \
  -m models/glimmer/Muse-Glimmer-30B-KQuant-17GB-Q4_K_M.gguf \
  --mmproj models/glimmer/mmproj-Muse-Glimmer-30B-Q4_K_M.gguf \
  --alias muse-glimmer-30b --parallel 1 -c 16384 -ngl 99 -fa on \
  -b 512 -ub 256 --threads 6 --threads-batch 8 --fit off \
  --no-context-shift --cache-ram 0 --no-cache-prompt --verbosity 2 \
  --no-ui --no-slots --no-agent --no-webui-mcp-proxy
```

This starts one local server. Stop it with Ctrl+C to release memory. In a second terminal, use the local profile with `GLIMMER_MODEL` unset and no model role overrides. Run `crumbs status` to confirm the expected models and zero remote batch servers. Use `crumbs check-models` for generated cards or [check the context window](#measure-how-much-ask-evidence-fits). After reviewing [pending photo counts](pipeline.md#check-batch-size-before-sending-photos), `crumbs run --workers 1` fills missing results.

### Local classification and retries

The loopback Glimmer GGUF prompt asks for visible cues separately from the category. A travel photo can show a readable sign. A heading on a menu belongs to the menu. The classifier should ignore incidental details and leave uncertain cues empty. See [the local comparison](#local-glimmer-cue-comparison) for the cost and coverage tradeoff.

Crumbs allows 1,024 output tokens for a local GGUF classification. If that limit is reached it retries once, asks for a concise response and uses repetition control with a 2,048-token budget. New decisions record `classify-v3-local` or `classify-v3-dry-long` on retry. Existing classifications, including comparison results, keep their original methods and count toward the same checkpoint cache. A prompt change does not trigger an archive rerun.

If a photo reading hits its 1,100-token limit or fails field validation, Crumbs tries once more with 4,096 tokens. A refusal or content filter stops the read. For the loopback Glimmer GGUF server, the second request asks for each line once and uses [llama.cpp DRY sampling](https://github.com/ggml-org/llama.cpp/blob/b13171/tools/server/README.md) to reduce repetition. A successful retry appears as `extract-v2-dry-long` in [stop evidence](history.md). The extra sampling parameters stay off hosted and FP8 requests.

An interrupted answer can contain valid-looking JSON. Crumbs discards it and leaves the photo eligible for a later run. A complete response can still omit text or misread it. Check the photo itself before relying on a name.

For a [selected classification](pipeline.md#classify-selected-photos) or [selected reading](pipeline.md#read-selected-photos) on hosted Shisa, verify the store with `crumbs-shisa status` and check the photo IDs there. Then use `crumbs-shisa classify-photos 12 17` for missing or recovered decisions or `crumbs-shisa read-photos 12 17` for missing text and dish readings. Both send images to the configured provider. Neither starts a full checkpoint batch.

## Use Shisa API

This is a post-hackathon option. The provider receives analysis images (including any readable faces, signs, or receipts) during triage and extraction. When you use the Ask agent, it receives your question and text from matching local records. An Ask photo lookup sends selected analysis images to the vision endpoint. Crumbs does not upload original photo files, raw location history, or the database through these model calls. If you don't want to share this material, keep the local defaults.

New analysis images have metadata removed after orientation. Before sending any image to a non-loopback endpoint, including a LAN Glimmer server, Crumbs re-encodes the JPEG in memory with metadata stripped. This also covers existing analysis copies that retain EXIF or XMP. Conversion failures stop that image request. Visible content can still reveal locations or identities.

Install with `pip install -e '.[shisa]'`. Use `crumbs-shisa` in place of `crumbs` to enable both hosted settings for one command. For example, `crumbs-shisa init-db` creates a separate store in `data/crumbs-shisa/`. Explicit `CRUMBS_DATA_DIR` and `CRUMBS_DB` settings still take precedence. Check those settings before running a batch.

`status` and `compare-models` work offline without a model key. Fully cached `classify`, `classify-labeled` and `extract` batches also return zero work without a key. If any photos need processing, Crumbs checks credentials for the configured servers before starting requests. Use `check-models` with generated images to verify a live connection.

To use the profile with the regular `crumbs` command, choose a data directory explicitly. In the shell or service environment that runs Crumbs, provide `SHISA_API_KEY` through your secret manager or an ignored `.env` file you load explicitly. Crumbs does not automatically load `.env`. Then run:

```sh
export CRUMBS_DATA_DIR=data/crumbs-shisa
export CRUMBS_MODEL_PROFILE=shisa
export CRUMBS_ALLOW_REMOTE_MODELS=1
```

| Role | Used by | Shisa model ID |
| --- | --- | --- |
| Decision | `crumbs classify`: category and evidence types | `shisa-ai/shisa-de-2.1` |
| Vision | `crumbs extract`, `crumbs describe` and Ask photo lookups | `office-pool/Qwen4-35B-A3B-Unbound` |
| General | `crumbs ask --agent` and the API/PWA Ask agent: tool planning and answers | `office-pool/Qwen4-35B-A3B-Unbound` |

The profile uses `https://api.shisa.ai/openai/v1`. Shisa DE uses typed image decisions, not generated JSON; its SDK downloads a tokenizer on first use. Triage can make several billed reads per photo. Test on a small, separate store before running an entire library. Set the same environment for the CLI and API, and restart the API after changing settings.

Model requests retry a failed HTTP 502, 503 or 504 once after one second unless the service specifies a different wait. A 429 retries only with a short numeric `Retry-After`. Waits over ten seconds or unrecognized delays stop that request. Shisa DE retries the failed subrequest and can retry a connection attempt once. Repeated requests can incur charges. Authentication errors stop work on that server after in-flight requests. Resolve access or rate limits and repeat the command to resume missing work.

Changing the decision or vision model selects its own stored results. Each connection selects its own models. Classification and extraction append model-specific evidence. The derived candidates, review queue and resolutions are shared within a database, so use separate stores for independent pipelines.

Run `crumbs-shisa status` to [check batch size](pipeline.md#check-batch-size-before-sending-photos) before sending photos. `crumbs-shisa run` fills gaps and rebuilds derived records. The individual `classify` and `extract` commands can select more photos after a checkpoint change. Review `standalone_pending` first. Old model rows remain stored. Plain `crumbs ask` still uses the deterministic parser.

## Check Ask evidence

One question can trigger up to ten tool calls over five planning rounds. The vision model can read up to three distinct images, using only IDs already returned to the planner in an earlier round. Failed image reads count toward that limit. These limits count logical requests. A transient HTTP failure may still cause a retry.

The Ask agent must cite visits or photos returned by its lookups. Crumbs can show up to six cited records. When a reply has no citations, includes an unavailable reference or exceeds the card limit, Crumbs reports an unknown answer and withholds the model's prose. It also discards incomplete answers and tool requests, even when their citations or arguments look valid. Failed photo reads contribute no observations. You can still open the related records. The reference check cannot verify that every claim follows from the cited evidence.

The local parser remains available without `--agent`. If the configured model fails before finding any records, Ask falls back to that parser. Explicit owner queries about [check-ins](foursquare.md#use-check-ins-in-ask), lodging, [trips](history.md#ask-about-trips) and [flights](itineraries.md#ask-about-flights) use local lookups even with `--agent`.

### Measure how much Ask evidence fits

Run `crumbs check-context` with `GLIMMER_URL` pointing to a loopback llama.cpp server. Leave `GLIMMER_MODEL` unset. Use one slot, a tool-capable chat template and a build with [chat input token counting](https://github.com/ggml-org/llama.cpp/blob/b13171/tools/server/README.md). The command opens no archive. It uses generated conversations with the same Ask instructions, tools and moment fields as the planner.

The four cases cover a first question, six moments, a full day of 18 moments and four such days. The server counts the input first. Where the prompt fits, Crumbs disables prompt caching for the request and asks for one output token to time the prefill. It discards the output. Large contexts can take several minutes and compete with regular inference.

- `input_tokens` includes the rendered chat template. `fits_with_answer` checks whether the input leaves room for Ask’s 4,096-token response budget. A mismatch with server-reported usage gives an unknown result.
- `request_s` measures elapsed time through the local API. If the server supplies timings, `prefill_ms` and `prefill_tokens` describe prompt processing alone. Prompts too large for the configured window have no timing.
- A successful command means the measurements completed. Inspect each case for capacity. Use `crumbs check-models` to check actual reading and answering on generated examples.

One local Glimmer Q4_K_M run on the Radeon 8060S with llama.cpp b13171 and a 16,384-token window produced these measurements. Prefill times exclude answer generation.

| Generated planner request | Input tokens | Prefill time | Tokens left |
| --- | ---: | ---: | ---: |
| Question and tools | 2,529 | 10.3 s | 13,855 |
| Six moments | 3,345 | 13.0 s | 13,039 |
| 18 moments | 4,425 | 17.2 s | 11,959 |
| Four days of 18 moments | 9,873 | 39.1 s | 6,511 |

The 18-moment case plus the full answer budget exceeds an 8,192-token window. To check actual day lengths, we also counted the tokens for a generated question, one generated search hit and one real day timeline at a time on the local server. Across 1,117 nonempty days, the inputs ranged from 2,838 to 4,344 tokens. Three exceeded 8,192 with the answer budget included. The busiest day had 14 eligible moments, within the current limit of 18.

Use the tested 16,384-token setting for more room. Real text lengths and the number of earlier tool calls vary. During startup the system-wide AMDGPU `mem_info_gtt_used` counter rose by about 17.7 GiB on a shared machine. This is an approximate change in GPU memory use, excluding other host memory requirements.

## Check document reading

Run `crumbs-shisa check-documents` to test the hosted vision endpoint or `crumbs check-documents` to test your configured vision model. The command generates seven fictional image cards locally and sends them to that endpoint. It opens no archive. The report lists failed field names and exits unsuccessfully if a card fails.

The checks cover a boarding pass, a train ticket, a lodging confirmation, two receipts, a menu with misleading instructions and a blank card. The boarding pass has distinct boarding and departure times. One receipt has an ambiguous numeric date and a currency symbol without a currency code. Both fields should stay unknown. Clear generated text is a limited capability check. It cannot measure accuracy on real documents.

### Read selected documents

`crumbs read-documents 12 17` requests a structured reading for each listed photo ID. Use `crumbs-shisa` with the same arguments to send those analysis images to Shisa. Check the IDs in the intended store first. A hosted model sees the visible image, including any personal information on a ticket or receipt. Metadata removal and asking the model to omit names and booking references cannot protect text in the pixels. Only select images you want that provider to process.

The command requires individual IDs. It rejects `all` and never runs as part of `crumbs run`. It reports counts and saves each validated result privately by photo, vision model, checkpoint and reader version. Rerun to resume a partial batch. A saved unknown is a completed reading. Removing a photo import also removes its readings.

Use the same profile and store to inspect results offline. `crumbs documents` counts readings by kind. `crumbs documents 12` displays private inferred fields for a single photo, including any receipt total. Check the original before relying on a reading. Missing years, ambiguous numeric dates and currencies indicated only by symbols should stay unknown. A document does not establish travel, payment or attendance.

The single-photo view also [compares current travel plans and check-ins](itineraries.md#compare-documents) locally. These structured fields do not feed place ranking, ordinary photo search or Ask. Other photo readers can independently encounter the same visible text.

## Describe selected photos

`crumbs describe 12 17` requests captions and multiple labels for those local media IDs from the configured vision model. It prints the stored result per photo. Try it on the [generated archive](development.md#build-a-synthetic-archive) first. The following example sends generated analysis images to Shisa.

```sh
env -u CRUMBS_DB CRUMBS_DATA_DIR=data/example/store .venv/bin/crumbs-shisa describe 1 2
```

The optional `describe all` command processes **every** missing description in the selected store and prints aggregate counts. Check the data directory and endpoint before running it. Each new photo uses one vision request for the caption and all fields, subject to the same retry policy as extraction. Use `--workers` to set the total concurrency (default 2). Interrupted runs resume by photo, model, checkpoint and description version.

Fields include subjects, visible dishes, food setting and serving, text types, lodging details, transport modes, a visible train or flight number, and possible privacy cues. Fields can be unknown. Descriptions are unverified model readings. Dish or meal cues do not establish what someone ordered or ate. Missing privacy cues give no assurance that an image is safe to share. Inspect images yourself before sharing.

`crumbs run` never requests descriptions. Saved descriptions leave classification, extraction and place scoring unchanged.

With `crumbs ask --agent` or **Use the Ask agent** as the owner, try “Which photo captions mention a blue plate?” The `search_photos` tool searches current categories, captions and selected visual labels by keyword. It matches all words in a single photo, optionally filtering by area or local date. It shows up to six recent matches attached to stops. **History → Photos** also covers ungrouped photos.

The planner can receive matched fields, dates and record IDs. The tool omits structured service numbers, privacy flags and document readings. Visible words or personal information can still appear in captions. A cited photo shows its **Model clues** next to the evidence. The read-only agent token cannot use this tool.

## Use your own endpoints

For each role (`DECISION`, `VISION`, `GENERAL`), set `CRUMBS_<ROLE>_BASE_URL` and `CRUMBS_<ROLE>_MODEL` independently. Base URLs accept the prefix with or without `/v1`; Crumbs adds it when absent. `CRUMBS_<ROLE>_API_KEY_ENV` names an environment variable containing a bearer token. The default protocol for custom endpoints in the local profile is OpenAI-compatible chat completions. Set `CRUMBS_DECISION_PROVIDER=shisa-de` for a server hosting Shisa DE and `CRUMBS_DECISION_PROVIDER=openai` for a chat model. Vision and decision chat models must accept image data URLs; the general model must support tool calls. The Ask health indicator checks the general model through `GET /v1/models` on custom endpoints.

Custom non-loopback endpoints require `CRUMBS_ALLOW_REMOTE_MODELS=1`; endpoints sending credentials off-machine must use HTTPS. Overrides of the Shisa base URL do not implicitly send `SHISA_API_KEY` to the new URL. `CRUMBS_PRODUCTION_MODEL` remains a legacy override that pins both database views to the same stored model; leave it unset to follow the configured roles.

## Distribute a photo batch

Use replicas only when the additional servers run the same model, checkpoint and protocol as the primary. The model identity in the database comes from the primary settings. Crumbs does not verify the weights on each server.

For example, with Glimmer running locally on ports 18080 through 18082, use the following configuration.

```sh
export CRUMBS_DECISION_REPLICAS='[{"base_url":"http://127.0.0.1:18081"},{"base_url":"http://127.0.0.1:18082"}]'
export CRUMBS_VISION_REPLICAS="$CRUMBS_DECISION_REPLICAS"
crumbs status
crumbs check-models
crumbs run --workers 6
```

The JSON arrays contain additional servers only. A replica requiring its own credential can name an environment variable with `api_key_env`. No key is inherited from the primary. Non-loopback replicas require explicit remote opt-in and credentials require HTTPS off-machine. Every enabled replica can receive photos. Ask uses the primary endpoints only. The CLI and owner Status report counts of total and remote batch servers.

`--workers` is the total number of photos in flight across servers per stage. Each completed result is saved independently. If a server becomes unavailable the remaining servers process new photos. Failed requests stay pending until the next run. An incomplete run exits unsuccessfully. The per-server stats are ordered with the primary first, followed by replicas in configuration order.

## Compare saved decisions offline

`crumbs score` scores the active decision model against the latest owner labels. `crumbs compare-models` compares all stored decision checkpoints. To include saved JSONL prediction files without writing to the store, give each one a name.

```sh
crumbs compare-models hosted=data/crumbs/compare/de21.jsonl local=data/crumbs/compare/de21-local.jsonl
```

Each JSON line contains `file` (the analysis JPEG named by content hash) and `category`, `pred` or `parsed.category`. Only the filename stem is used to join the prediction to a label. Conflicting predictions for the same photo in one file are rejected. Database comparisons take the latest category within each model, checkpoint and role. Neither command calls a model.

For database results, `decision_methods` counts the methods behind the latest decisions in each category comparison. It includes explicit abstentions and marks older decisions with no recorded method as `unrecorded`. Check for mixed versions before attributing a score to a particular prompt. External files have no database method history.

The report includes all labeled photos and the intersection with predictions from every compared system. Missing reads are distinct from explicit `unknown` abstentions. Both reduce food recall if the owner labeled the photo as food. Decided-only category accuracy excludes both. Metrics with no denominator are null. Treat suggested labels cautiously because they can favor the model that supplied the suggestions. The historical sample's food positives were individually reviewed. See [model measurements](../MODELS.md) for context.

### Check food probability calibration

New Shisa DE image reads save the category distribution and the individual evidence scores already returned by the decision SDK. These are uncalibrated. The displayed decision confidence stays low. Earlier rows without scores remain usable and Crumbs does not reread those photos automatically.

For decisions with `category_probs`, `crumbs compare-models` also reports `food_probability`. The optional JSON object maps known categories to values from zero to one. Include the selected category and food. The sum must be within 0.001 of one to allow rounded exports.

- The Brier score averages the squared difference between the model's food probability and the food label (one or zero). Lower is better. Each nonempty bin compares the mean food score with the observed fraction of food photos. Bins are 0.2 wide and include the lower boundary. A score of one goes in the last bin.
- `all` uses available scores and counts missing ones separately. `common` uses photos scored by every run that has probabilities. A run with hard decisions alone still contributes to the category comparison. `sample` separately measures photos last labeled in the unassisted sample, when available.
- A model can abstain on category and still provide a food probability. The comparison uses those scores. It leaves routing, thresholds and stored labels unchanged.

On the historical set of 440 photos with 61 food positives, saved Shisa DE scores had a food Brier score of 0.01873 for the API and 0.02303 locally. Four food positives fell below 0.2 for the API and eight locally. Each middle bin contained just two to six photos. These measurements describe one historical set with no independent sample labels.

### Collect owner labels

The [web app](../web/README.md) offers **Review places → Label photos**. This walks unlabeled images in content hash order, independent of model results, with no suggestions or preselected category. Skip advances until you reopen the queue. The initial label is recorded as `sample`. The photo viewer's **Label photo** action records a `viewer` pass. The keyboard-oriented `crumbs label` tool shows model suggestions and records an `assisted` pass. Older rows have an unrecorded method. Each save appends a full revision including optional evidence, dishes and place. Photo labels are separate from place confirmations.

`crumbs score` breaks down category results by the latest pass on each image, including decided-only accuracy and counts for each reported confidence level. A missing confidence is unspecified. The buckets measure agreement and do not assign probabilities. `crumbs compare-models` includes a separate sample score per model when available. Skips, earlier viewing and excluding previously labeled photos can still bias the sample. A later viewer edit moves that example to the viewer group.

### Score visible evidence

Select the visible evidence you can verify. Leave **I checked all visible evidence options** unchecked for a partial review. To mark the unselected standard options absent, review the entire list and check the box. You can do this with no options selected. Both labelers store a new revision. The API field `evidence_complete` defaults to false. Each complete revision records the vocabulary reviewed at that time.

`crumbs score` measures evidence overall and by collection method. Custom labels stay in the archive. The score covers the standard options.

- Recall counts hits among all explicitly marked positives, including partial reviews. A missing read cannot earn a hit.
- Precision and the confusion counts use only reviewed options with a model decision. An unmarked option in a partial review is unknown. Historical reviews lack an explicit completeness marker, so they contribute no negatives.
- Where numeric evidence probabilities exist, the report gives a per-option Brier score and reliability bins on reviewed options. A hard decision alone supplies no probability. `reviewed` counts individual option judgments, while `complete_media` counts photos.

`crumbs compare-models` compares eight shared evidence questions on photos where each participating run recorded cue decisions. These are dish, menu, receipt, sign, storefront, interior, lodging and landmark. The `common_evidence` report excludes older category-only imports with empty placeholder arrays and files containing only embedding similarities. It accepts `evidence_types` lists and historical Shisa `evidence` lists of selected label objects. The selected objects cannot supply probabilities for the missing options.

On the 440-photo comparison set, 73 photos had 91 positive marks for these cues. The active Glimmer classification recovered 34, hosted Shisa DE recovered 76, and local Shisa DE recovered 78. For the 41 photos marked “dish”, the counts were 4, 31 and 32 respectively. All 41 were classified as food by the active model. These positive-only comparisons cannot measure how often models predict extra cues incorrectly.

### Check a single cue

Choose **Review places → Check one cue** to judge one question across photos without assigning a category, confirming a place or invoking a model. Choose the cue and sample, then answer from what you can see. Use **Unsure** if the photo is inconclusive or **Skip** to move on without an answer.

In the owner API, `GET /v1/cues?cue=evidence_types.dish&mode=sample` returns the available questions and a photo ID without predictions. To skip, request the same question with `after` set to that ID. `POST /v1/cues/{id}` takes the returned `cue`, `mode`, `revision` and `ticket` with a `verdict` of `yes`, `no` or `unsure`. A changed photo or answer invalidates the ticket.

- `sample` starts with the full archive in content hash order. Skipped photos are available again on restart.
- `stratified` includes only photos with a current read. It mixes up to five model positives, five negatives and five abstentions per block. It overrepresents rare predictions, so its accuracy cannot estimate archive-wide accuracy. Both queues exclude photos already judged for that question.
- `review` revisits previous answers. Saving moves that photo's latest judgment into the review group.

`crumbs score` reports `cue_checks` separately by question and collection method. The classifier supplies `evidence_types` and optional photo descriptions supply the other questions. An empty list is a negative. A null field counts as abstention, and a missing read is counted separately. Owner uncertainty is excluded from the judged denominator. Coverage counts decisions per judgment. Precision, recall and accuracy cover decisions only. Service numbers and identifiable dishes measure presence, without checking the specific text or dish. Privacy cues cannot establish that a photo is safe to share.

`crumbs compare-models` also reports `cue_checks` from saved reads, including photos with only a cue judgment. Each cue and collection method gets its own comparison. For each run, `all` uses every answer in that group and `common` uses photos read by every participating run. Counts include uncertain answers, which are then excluded from the scored judgments. The category comparison still requires category labels.

- Classifier comparisons keep production, comparator and file runs distinct. Historical files participate only on the eight shared fields. A file row with `evidence_types` and a complete `evidence_probs` object covering all twelve options supports the other fields and probability scoring. These are independent probabilities, each between zero and one.
- Description comparisons keep model, checkpoint and prompt version separate. Missing reads lower coverage. Null fields count as abstentions even on a photo in the common set.

### Estimate extraction workload

The `routing` part of `crumbs compare-models` simulates the same eligibility rule as `crumbs extract`. It counts photos eligible before checking the extraction cache. The comparison uses photos with an active decision and evidence decisions from every participating run. `sample_routing` restricts the comparison to independent sample labels when present. To measure the effect of adding saved SAM boxes, including how many added photos already have an active extraction, use [`crumbs evaluate-regions`](regions.md#estimate-additional-extraction-reads).

- `active` and `candidate` count the photos each run would send to extraction. `added` and `lost` describe a switch. `union` shows the workload if either model can request extraction.
- `marked` counts owner food labels and positive marks for dish, menu, receipt, sign or storefront. The production rule can also route documents. The historical runs lacked that question so a document mark alone is outside this reference set. Missing marks leave the usefulness of many reads unknown.

`incremental_reads` shows how much work would remain for `crumbs run` if you changed only the decision model. It uses the same comparison photos and holds the active vision model fixed. `sample_incremental_reads` covers the independent sample.

- `cached` and `unread` split the comparison photos by whether the active vision model already has a reading. A production reading from an earlier checkpoint counts. A comparison run or a different vision model does not.
- `active`, `candidate`, `added`, `lost` and `union` here count only unread photos. `targets` counts photos with an owner food label or a mark for any current extraction cue, including documents. A model can select a target for a different reason than the owner. Changing the vision model too can make more readings necessary.

On the historical set of 440 photos, 122 had active readings, covering all 75 owner targets including documents. The following comparison used saved Shisa DE decisions offline.

| Decision source | Eligible before cache | Marked under shared cues | New reads with existing vision model |
| --- | ---: | ---: | ---: |
| Active Glimmer | 117 | 69 of 71 | 0 |
| Hosted Shisa DE | 195 | 67 of 71 | 86 |
| Local Shisa DE | 195 | 67 of 71 | 87 |

Combining either Shisa run with the active decisions selected 206 photos and covered all 71 shared targets before checking the cache. The additional unread photos need direct review to assess their value.

### Local Glimmer cue comparison

After trying two prompts on 24 photos, we tested the selected prompt on a separate 123 photos from the historical labels. The test included the remaining 59 photos marked for food or an extraction cue and 64 other photos selected in content-hash order. This deliberately emphasizes marked evidence. It cannot predict how many reads a full archive would require. Older category suggestions may have influenced the labels.

| Decisions | Category correct / 123 | Food found / 52 | Cues found / 63 | Targets selected / 59 | Other selections / 64 | New reads |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Saved local Glimmer GGUF | 108 | 52 | 9 | 55 | 0 | 0 |
| Saved active Glimmer FP8 | 91 | 52 | 20 | 55 | 10 | 0 |
| Saved hosted Shisa DE | 78 | 47 | 49 | 53 | 18 | 10 |
| Saved local Shisa DE | 71 | 44 | 50 | 53 | 19 | 11 |
| Local Glimmer GGUF v3 prompt | 102 | 51 | 55 | 57 | 23 | 14 |

The cue counts include documents and allow multiple marks per photo. A target can qualify for reading through any cue or food. New reads hold the active vision model and its cache fixed. The Shisa rows use saved decisions offline. No new private photos went to a hosted model.

The new prompt matched all 11 marked signs, 34 of 37 dishes, seven of eight menus, three of five storefronts and neither of two documents. There were no marked receipts in this test. Against the saved local GGUF decisions, it selected three previously missed targets and missed one food photo they selected. It proposed 102 cue tags. The other tags and selections lack complete negative judgments, so precision remains unknown.

On Strix Halo, 123 local classifications finished in 3,712 seconds with a median of 29.45 seconds per photo, including one retry in the batch. These timings exclude extraction. The prompt only affects future loopback GGUF decisions. FP8, hosted services, non-loopback replicas and extraction rules keep their existing behavior.

The live `crumbs check-models` run on generated cards passed 15 of 15 checks in 272 seconds. The previous prompt passed 14 of 15, missing the hotel sign during classification. These checks exercise the pipeline with generated text, so the counts above are more informative about actual photo coverage.

### Run a decision comparison

`crumbs classify-labeled` **calls the configured decision model** for every photo with an owner category label and no comparison read for that checkpoint. This includes assisted and historical labels. With a hosted endpoint, the corresponding image pixels leave the machine. Run it only on a store whose labeled photos you want to send. In a separate Shisa store containing approved test images and labels, [preview the selection](pipeline.md#check-batch-size-before-sending-photos) with `crumbs-shisa status`. Check `comparison_pending.category` before running `crumbs-shisa classify-labeled` and then `crumbs-shisa compare-models`.

To select a different set of photos by one question from **Check one cue**, use `crumbs-shisa classify-labeled --cue menu` in the approved store. This can send photos that have no category label. It selects photos whose latest answer to the menu question was yes or no, across all three collection methods. Category labels and ordinary evidence checkboxes do not select photos in this mode. Other answers and skips send nothing. The decision model still reads the full set of classifier fields for each selected photo. Description questions are outside this command.

The comparison is resumable. Its rows have the `comparator` role. A comparison read at the same checkpoint can be reused across questions. These rows never satisfy a production read, alter the active evidence views or invalidate the review queue, even with an identical model and checkpoint. `crumbs status` counts them separately. `classify`, `extract` and `run` write production rows.

## Try the configured endpoints with synthetic inputs

Use `crumbs check-models` for your current profile or `crumbs-shisa check-models` for the hosted profile. This command contacts the configured endpoints and can incur charges. It needs ImageMagick and the DejaVu Sans font. It generates a menu, receipt, sign and blank JPEG in a temporary directory. An isolated in-memory database supplies an invented stop and dish. The command never opens your archive.

The report checks routing into extraction, title transcription, place text, menu and receipt dish provenance, abstention on a blank, and two Ask tool flows. It runs extraction on all four inputs, even the blank. Each additional batch server receives the generated menu for a routing or reading check. The Ask checks require a dated citation to the right record and an empty result on an absent venue. The command exits nonzero on a failed expectation or unavailable endpoint. Model outputs can vary. This is an integration check on printed text, which is much easier than a real photograph. Use `compare-models` for saved predictions against owner labels.

## Score visible venue names

Use **Venue name visible in the photo** in either labeling tool to transcribe a single legible name. If several venues are visible, select the clearest intended target or skip scoring. A place you remember goes in **Place, if known**. The two answers can differ. Check **No legible venue name** only when you have checked the photo. Leaving both controls empty excludes the photo from this task.

The owner label API uses `visible_name` with a string for the transcription, an empty string for explicitly absent, and null or omitted for unscored. A new full label revision replaces the previous judgment.

`crumbs score` reports `visible_names` overall and by labeling method. It compares current extractions with the latest judgments.

- Name recall asks whether any proposed name equals the transcription after Unicode normalization, case folding and punctuation handling. It does not test whether every additional candidate is correct.
- Transcription recall checks whether the name appears in visible text, with word boundaries for non-CJK targets.
- Abstention recall credits a read with no proposed name when none is legible. The report counts spurious names separately. Missing extractions never earn credit.
- Balanced recall averages name and abstention recall equally. It requires both positive and negative labels.

[Compare crops](regions.md#compare-venue-name-readings) to score the same vision model on three views of each image. Use `crumbs-shisa compare-crops --synthetic` for generated scenes only.

## Evaluate visual search on labeled photos

`crumbs evaluate-image-search` tests [OpenAI CLIP ViT-L/14](https://huggingface.co/openai/clip-vit-large-patch14) on the CPU. This research command uses eight fixed English prompts and the same visual cues as the [saved decision comparison](#score-visible-evidence). It reads analysis images for photos with an owner category label. It saves no vectors and makes no changes to photo search or model routing.

Install the `models` extra with a compatible CPU PyTorch build and Transformers 5. Supply a trusted local snapshot with `config.json`, `model.safetensors` and the tokenizer files including `tokenizer.json`. It uses the [224-pixel preprocessing defaults](https://huggingface.co/openai/clip-vit-large-patch14/blob/main/preprocessor_config.json). Optional `NAME=FILE` arguments read the same saved classification files as `compare-models`. They make no API calls.

```sh
OMP_NUM_THREADS=6 MKL_NUM_THREADS=6 crumbs evaluate-image-search models/clip
```

For each prompt, the command ranks all labeled photos by cosine similarity, breaking ties by content hash. `top1`, `top5` and `top24` count explicitly marked matches in that many results. A photo marked for two questions can contribute to both. The report also shows how many of the top 24 matches per prompt were missing from each classifier's tags. These comparisons only count photos for which the classifier supplied an evidence decision. A partial label supplies no negative evidence.

On 440 labeled photos with 91 marks, CLIP recovered 42 marks across eight lists of 24 results. This included 20 of 41 dish marks, six of seven storefronts and one of 13 interiors. There were no marked landmarks. The results included 26 marks missed by the active Glimmer tags, six missed by saved hosted Shisa DE tags and four missed by local Shisa DE tags. Taggers can select any number of photos. These counts measure overlap on this sample and cannot establish precision. The Strix Halo CPU run took 68 seconds including startup, with a peak resident size of 2.8 GiB.

## Evaluate cross-language retrieval

`crumbs evaluate-text` compares text embeddings against known target phrases in English, Japanese, Chinese and Korean. It runs on CPU with local files. It uses no photo pixels or hosted services, including under the Shisa profile. No weights ship with Crumbs.

Install the [PyTorch build for your machine](https://docs.pytorch.org/get-started/locally/) and the `text` extra. Obtain a trusted, complete [Sentence Transformers](https://sbert.net/docs/package_reference/sentence_transformer/model.html) checkpoint with a safetensors model and tokenizer under its publisher’s terms. Set `CRUMBS_TEXT_MODEL` to the local directory or put it at `models/text` in an editable checkout. Use an empty store for just the synthetic comparison.

```sh
pip install -e '.[text]'
export CRUMBS_TEXT_MODEL=~/models/embeddinggemma-300m
crumbs evaluate-text
```

- `from_english` and `to_english` test 48 invented phrase pairs in both directions. Each query has 48 candidate readings. Top counts show how often the paired phrase appears in the first 1, 5 or 24 results.
- `dish_readings` uses these examples plus 50 additional pairs. Each query needs at least one expected translation in the active extracted dish names. Ranking uses distinct terms after Unicode width, case and whitespace normalization. `nonliteral` leaves out terms containing all query words. The best rank of any listed target counts. The report contains only counts, ranks, precision and timings.
- This is a retrieval check. The phrase list is incomplete. A result ranked above the target could be another valid translation, and the photo model could have read the target incorrectly. No score confirms a meal.

On a Strix Halo CPU with eight threads and bfloat16, 97 queries had a target among 11,579 distinct dish readings. Each run used its model’s query and document encoders and cosine similarity over all 768 dimensions.

| Local model | First of 48 from English | First of 48 to English | Top 24, archive | Top 24, nonliteral | Nonliteral median rank | Archive seconds |
|---|---:|---:|---:|---:|---:|---:|
| [EmbeddingGemma 300M](https://huggingface.co/google/embeddinggemma-300m) | 42 | 43 | 55 | 67 | 4 | 33.2 |
| [Granite Embedding 278M Multilingual](https://huggingface.co/ibm-granite/granite-embedding-278m-multilingual) | 19 | 18 | 25 | 29 | 187 | 17.9 |

Timings exclude startup and the synthetic test. The evaluator uses bfloat16 when PyTorch reports AVX-512 BF16 support, float32 otherwise. No search results, place scores or production model settings change during this comparison.

After adding 56 terms, the local EmbeddingGemma index covered 11,635 terms. All 97 original queries kept the same top-24 hit or miss outcome for nonliteral matches. Two additional queries gained target readings. Neither reached the first 24 results. The expanded test therefore found 67 of 99 targets within 24 nonliteral results.

## Index dish readings and captions

Set up [a local text encoder](#evaluate-cross-language-retrieval) first. Use the same archive and model settings when building and searching.

```sh
crumbs index-text
crumbs related-photos "grilled eel"
```

`index-text` uses the current extraction’s dish names and the selected description model’s captions and visible dishes. It reads no pixels and makes no requests to a hosted model. Raw OCR blocks and place names remain available through ordinary photo search. The index is optional. `crumbs run` does not build it.

`related-photos` returns up to 24 different phrases and photos, ordered by cosine similarity. It excludes phrases that contain every search word. Use literal search to find those. For a repeated phrase, the command shows one example, preferring a visible dish, and the number of indexed photos with that reading. A result can come from a menu, a receipt, a model’s visual guess or a caption. Even an unrelated query can have a nearest match. Cosine is a similarity score and cannot establish an order or visit. Command output is private.

- Run `index-text` again after changes. Unchanged phrases reuse their vectors. A query only uses indexed readings still active on the same photo. If `indexed` is smaller than `expected`, some current photo and phrase combinations are missing.
- For a phrase within the 160-character search limit on two or more photos, indexing also prepares its query vector. This uses the query prompt separately from the document prompt. A search for that phrase can skip loading the model runtime. `recurring_encoded` and `recurring_removed` count changes to these prepared vectors. They come from the archive’s readings. Searching adds no entries to the index.
- The database holds one private text index per store. Changing model weights, tokenizer, prompts or precision requires a rebuild. Reindexing replaces obsolete vectors after checking the input revision. Withdrawing a photo batch removes its vectors.
- Vectors, term digests and backups of them are personal data. Protect them along with the rest of the store.

### Related photos in the owner API

`GET /v1/photos` reports `related_available` when vectors and local checkpoint files are present. `GET /v1/photos?scope=related&q=grilled+eel` loads the local encoder on demand and returns photo cards with the specific `related` reading, evidence type, source, cosine and number of photos. It accepts a phrase of up to 160 characters. It has no paging or burst grouping. Compare `related.indexed` with `related.expected` to check coverage. A 409 indicates the model or index needs attention. Restart the API after switching checkpoints.

An uncertain dish match carries `uncertain_reading: true` on the `related` result and in `crumbs related-photos`. The warning belongs to the example reading. A separate caption on the same photo does not inherit it. The current record supplies the warning even if the vector already existed. See [photo filters](history.md#owner-api) to inspect uncertain readings across the archive.

This search is owner-only. It is absent from the read-only agent contract. Ordinary photo searches and prepared recurring phrases do not load the encoder.
