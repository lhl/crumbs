# Saved SAM regions

Import the photos first. The SAM 3.1 reader consumes a saved batch directory locally. It needs analysis JPEGs to check the aspect ratio. It does not load model weights, run segmentation or send photos anywhere.

```sh
crumbs import-sam data/segmentation
crumbs sources
```

## Expected layout

- `results.jsonl` contains one object per photo. Its `file` field is the lowercase SHA-256 of the original followed by `.jpg`. The `prompts` object has entries for any of `sign`, `menu`, `receipt`, `dish` and `storefront`. Each has a nonnegative integer `n` giving the detection count. When positive, `top` is the best score and `coverage` is the fraction of the image occupied by that best mask. Both fractions must be in [0, 1].
- `masks/<hash>__<prompt>.png` is the best binary mask for each positive prompt. It must use the same orientation as the analysis JPEG. The reader accepts grayscale values 0 and 255 or a one-bit image. It checks the mask against the reported coverage rounded to four decimal places. Masks are limited to 4096 pixels per side and 8 MiB each.

The reader ignores extra PNGs, numbered auxiliary frames and photos absent from this store. Invalid records or duplicate filenames fail the batch before it writes. An empty, unreadable or inconsistent mask gets a diagnostic in the prompt scan and contributes no box. Fix the input and rerun. Identical validated scans are reused.

## Stored evidence

Each valid box records the mask dimensions, pixel bounds (right and bottom exclusive), mask digest, score, coverage and scan. The scan keeps the model, prompt outcomes, import and run. The original masks remain in the ignored directory. They are unnecessary for displaying boxes. When batches overlap, `current_regions` prefers the largest validated mask resolution for each photo, model and prompt, then the higher score, then the newer row.

A box is an inference. The geometry checks cannot establish what the pixels represent. A sign may be unreadable, and a menu need not belong to the place visited. Importing regions leaves normal extraction, ranking and the set of model requests unchanged.

For the original 9,669-photo collection, three overlapping saved batches yielded 6,178 current boxes on 4,327 photos. Of the 3,478 photos with sign, menu or receipt evidence, 1,606 had an active extraction. These counts measure overlap, with no judgment of reading quality or the value of additional calls.

## Estimate additional extraction reads

`crumbs evaluate-regions` runs offline. It compares the existing extraction rule with adding saved boxes. It neither schedules reads nor changes the archive. Optional `NAME=FILE` inputs use the same [saved classification format](model-endpoints.md#score-visible-evidence) as `compare-models`.

```sh
crumbs evaluate-regions
crumbs evaluate-regions candidate=data/compare/decisions.jsonl
```

Each prompt counts every scanned photo once. A positive detection without a usable mask is reported separately from a scan with no detection. The routing groups cover sign alone, text (sign, menu, receipt and storefront), and any of the five prompts including dish. Each group requires an active classification and scans for every prompt in that group. A single current box at or above the threshold can add a photo.

- `active` counts photos eligible by the current extraction rule. `marked` counts photos with a food category label or a positive owner mark for one of the five prompts. Many photos have no judgment. Unmarked photos may still be useful.
- In each threshold row, `added` counts photos outside the active rule and `marked` counts known targets among those additions. `unread` excludes those with an existing active extraction. `unread_marked` is the remaining known target count.
- `common_sign` compares boxes alone with additionally requiring the sign cue from a classifier. It covers category-labeled photos shared by participating classifiers with a sign scan and an active classification. `sample_sign` restricts this to independent sample labels when available. The numbers exclude the cost of obtaining classifier and segmentation results.

On 9,669 scanned photos, the current rule selected 3,169. Adding every usable sign box would add 1,795 eligible photos, of which 1,791 lacked an active extraction. On the 440 shared labeled photos, the current rule missed two of 71 marked targets. Both now have readings. [Selecting individual photos](pipeline.md#read-selected-photos) changes the remaining work without changing the routing comparison.

| Minimum SAM sign score | Additional photos on the 440 | Also require hosted Shisa DE sign | Also require local Shisa DE sign | Known targets retained by all three |
|---|---:|---:|---:|---:|
| Any usable box | 105 | 60 | 56 | 2 |
| 0.7 | 79 | 53 | 52 | 2 |
| 0.8 | 54 | 41 | 41 | 1 |
| 0.9 | 18 | 17 | 17 | 0 |

At the lowest threshold, 101, 58 and 54 photos respectively would need new reads. The saved labels have no recorded collection method. Two known targets give too little evidence to choose a threshold. These estimates do not measure extraction quality.

## Inspect a region

Open a photo in the viewer. When saved boxes exist, select a prompt from **SAM 3.1** to outline the predicted area. The number is the segmentation score. Choose **Zoom to region** to view a padded crop and **Whole photo** to restore context.

Crumbs checks the original against its stored SHA-256 before decoding the first frame with the same orientation as photo import. It crops before resizing, adds 8% padding on each side where possible and limits the longest output edge to 1,024 pixels. Unavailable or changed originals, unsupported formats, decoding errors and large files (over 128 MiB, 65 megapixels or 16,384 pixels per side) can trigger a labeled analysis-copy fallback. A fallback cannot recover detail absent from the analysis JPEG.

The owner routes are `GET /v1/media/{id}/regions` for normalized boxes and `GET /v1/media/{id}/regions/{region_id}` for a stripped JPEG. Each region must belong to the requested photo and still be current. The `X-Crumbs-Crop-Source` header indicates `original` or `analysis`. The read-only agent token cannot request these routes. Crops are generated on demand with at most two concurrent conversions per API instance. Text and people can still be visible in the pixels.

## Compare venue-name readings

```sh
crumbs-shisa compare-crops --synthetic
crumbs compare-crops
```

Both commands **call the configured vision endpoint**. The first uses Shisa with four generated scenes and known rectangles. It never opens an archive. The second reads the selected store. When using a remote model on a store, the provider receives full analysis images and crops, which may contain higher-resolution personal details. The owner labels themselves stay local.

For each [visible-name judgment](model-endpoints.md#score-visible-venue-names) with a valid sign, menu, receipt or storefront region, Crumbs chooses the highest-scoring such region without looking at the answer. It makes three reads using the same prompt, model and checkpoint.

1. The whole analysis JPEG.
2. A fixed crop covering the middle half of the width and height.
3. The selected region crop with padding.

Only complete sets contribute to scores. The two crops must use the same source. The report separates original and analysis-copy results, counts failed and unavailable examples, and reports total reading time per condition, excluding crop preparation. A read can retry. Model replies stay out of production evidence, and temporary files are discarded. Running again repeats the calls.

In one Shisa check, whole images and supplied boxes each recovered three of three generated names. The center crop recovered one. All three conditions avoided naming a place on the blank image. The generated example tests the workflow, with no evidence yet about whether SAM improves extraction in a personal archive. The test excludes photos without regions and does not measure missed detections.
