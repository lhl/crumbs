# Browse history

Run `crumbs serve`, open the [web app](../spike/map-globe/README.md) and choose **History**. This view needs the local API and owner access. It works with stored results while the model server is offline.

- **Places** groups visits by registry record, check-in venue, or the same owner-entered label. Repeated labels can refer to different branches. Groups can include suggested visits, with owner confirmations counted separately. Visits without a name remain on the calendar.
- **Calendar** shows stop counts on the local date recorded for each visit. The month controls move between months with visits. Photos without usable times remain outside the stop timeline.
- **Trips** shows the inferred away-from-home runs. Local outings can appear only on the calendar and place pages. Stop order uses the UTC instant when available. Dates and clock times are local.
- **See evidence** shows the ranking and reasons, linked dwell stays, and individual photos grouped into moments. Photos without GPS can still appear here. Readings include the model and checkpoint. Dish labels distinguish what looks visible from names read on a menu or receipt. They do not prove an order.

Use the review form on a stop to confirm, reject, skip, or name the place when a question is open. The owner’s answer takes precedence in the title. The original map ranking remains visible for comparison. Reopen History after a new import or reconstruction.

## Owner API

`GET /v1/history` returns summary groups and cover photo IDs. Pass one selector to open a timeline, for example `?day=2025-11-24`, `?trip=5` or `?place=p1`. Use the keys returned by the index. A place key is opaque. Follow `next` as the next `offset` until it is null. The response contains up to 16 stops with the same evidence cards as Ask. Use `?visit=1` to include the photo-level evidence and moment boundaries for a single stop.

The API requires the owner token when authentication is configured. It returns local IDs, never raw check-in identifiers or original file paths. Stop and trip IDs can change on regrouping.

## Visually similar photos

Open an evidence photo or a map preview and choose **Similar photos**. The viewer shows up to 12 nearest images, including photos without GPS. Move between matches with the arrow keys or thumbnail strip. **Back to original** returns to your starting image. A high cosine score indicates similar image features. It cannot establish a venue or meal.

The comparison uses stored DINOv3 vectors locally and needs no inference server. Run `crumbs embed` with a local checkpoint first if the archive has no vectors. Only the same embedding label and dimension are compared. Keep `DINOV3_LABEL` distinct for different checkpoints.

- `crumbs similar --photo 1` returns the nearest photos for media ID 1.
- `crumbs similar --threshold 0.98` counts all near-duplicate pairs and prints up to 25.
- `GET /v1/media/1/similar?limit=12` is owner-only and accepts limits from 1 to 50.
- The Ask tool `similar_photos` starts from a photo ID already returned by another lookup and shows visual matches with a visit. As with any hosted Ask session, tool results can be sent to the configured provider.
