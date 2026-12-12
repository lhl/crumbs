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

For the original 9,669-photo collection, three overlapping saved batches yielded 6,178 current boxes on 4,327 photos. Of the 3,478 photos with sign, menu or receipt evidence, 1,602 had an active extraction. These counts measure overlap, with no judgment of reading quality or the value of additional calls.
