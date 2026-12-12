# Crumbs web app

Start `crumbs serve` in the project environment. In another terminal run these commands from the repository root.

```sh
npm --prefix web ci
npm --prefix web run dev
```

Open [Crumbs](http://127.0.0.1:5173/). The default API is on loopback port 8770. When using an owner bearer token, set the browser's `localStorage.crumbsToken` on this origin and reload. A different local API address can be selected with `localStorage.crumbsApi`. Keep these values out of source, browser screenshots and logs.

- **Map** switches between globe and flat projections, trip trails, a heatmap and clustered photo points. Select a cluster, visit, trip or the photos in view to open its gallery. Points with only a date, a local clock without an offset or no capture date stay in the gallery after the timed points. **Play trail** and the time slider use only known UTC instants, including [estimated offsets](../docs/pipeline.md#camera-clocks-and-gps). Only points assigned to a trip can form a trail.
- **History** shows [places, days, trips, plans and overnight evidence](../docs/history.md). The photo viewer links to visit evidence and visually similar photos.
- **Review places** lets the owner check the evidence before accepting, rejecting or naming a stop. Choose **Label photos** here for an evaluation sample with predictions hidden. Choose **Label photo** in any live photo viewer to annotate or revise that image. See [scoring and collection methods](../docs/model-endpoints.md#collect-owner-labels).
- **Search offline directory** in a review or under **History → See evidence** finds [listings near a photo stop](../docs/history.md#search-beyond-the-ranked-candidates) by name, alias or category. Use **Confirm this place** only when you recognize the listing.
- **Review places → Check one cue** asks the same visual question across photos. **All photos** samples independently of predictions. **Mixed predictions** helps inspect rare cues. Use **Unsure** to record uncertainty, **Skip** to move ahead without recording an answer, and **My previous answers** to revise. [Check the scores locally](../docs/model-endpoints.md#check-a-single-cue) with `crumbs score`.
- **Status → Sources → [Import a file](../docs/pipeline.md#preview-a-structured-file)** previews Foursquare, Swarm, Wanderings, Google Timeline, calendar, TripIt and Flighty exports up to 16 MiB before saving. Both steps send the file to the displayed Crumbs API. Choose one `checkins1.json` or similar part for Swarm. Use the [local CLI](../docs/foursquare.md#compare-a-personal-swarm-download) for the full account ZIP.
- **Status → [Storage and backups](../docs/pipeline.md#back-up-the-archive)** shows space estimates and can create a verified database backup on the server. Keep a separate copy on another device. Use the CLI to include images.
- **Status → Sources → [Inspect import batches](../docs/pipeline.md#remove-an-import)** shows what each import retained. Preview removal to see affected records and dependencies. **Check storage and backups** closes the preview without changing the archive. Removing a batch requires its number and a separate confirmation.
- **Status** reports sources, processing gaps and model settings for the owner. It includes the last Foursquare sync and any gap between the most recent full scan and the count reported by the service. Opening this dialog uses stored data. **[Sync Foursquare](../docs/foursquare.md#sync-from-the-owner-app)** contacts Foursquare using the server credential. Separately, the header checks Ask model availability while the page is visible.
- **Ask** uses stored records and an optional [model agent](../docs/model-endpoints.md). The built-in parser can run while the model is unavailable. If Ask or its vision tool uses a remote endpoint, the browser starts with the agent off. The checkbox controls only this page. API clients and the CLI make their own choice.

Only the owner API supplies personal photos and map records. If access fails, the map stays empty. [Sample mode](http://127.0.0.1:5173/?sample=1) shows generated photos with no owner API calls. The separate `?demo=1` presentation layout hides controls and still loads the owner's archive unless `sample=1` is also present.

## Local maps and privacy

The bundled map shows approximate coastlines and your photo clusters. For detailed maps, run `sh web/tools/fetch-tiles.sh` from the repository root before starting the development server or building the app.

If the browser cannot start WebGL, Crumbs opens a gallery with the same geotagged photos, trip selector and timed playback. **History → Photos** includes the rest of the archive. Ask, review, Status and the trip mini-maps remain available. Enable WebGL and reload to use the main map.

`tools/fetch-tiles.sh` downloads a global Protomaps PMTiles archive through zoom 5 and detail through zoom 15 for the demo regions in `tools/demo-regions.geojson`. It also downloads fonts and sprites. The first fetch needs internet access. The browser reads these files using same-origin requests, including HTTP byte ranges. Street detail outside the selected regions is unavailable offline. Use `PROTOMAPS_BUILD` to select a published daily build. The script uses an installed pmtiles CLI or downloads the pinned Linux x86-64 executable. The map uses © OpenStreetMap contributors data and Protomaps styles.

Crumbs starts with the local map on each page load. The header checks that the map reader can read the globe and regional archives. A missing file, an HTML fallback or a server without range support can prevent loading. If either archive is unavailable, the app uses the bundled coastline and keeps any readable tiles. If the coastline also fails, photo points remain available.

The desktop **Basemap** menu marks each hosted map as online. Choosing **Use online map** in the dialog lets the selected service and its map providers see the areas you view, including automatic map movements to photos or trips. **Cancel** keeps the previous style. While online, choose **Use local map** in the header to stop using that service. This control also remains visible when resizing to a phone screen.

The main map and [trip mini-map](../docs/history.md#trip-legs) share a fixed same-origin copy of [Natural Earth land](https://www.naturalearthdata.com/about/terms-of-use/) from [world-atlas](https://github.com/topojson/world-atlas), decoded with [topojson-client](https://github.com/topojson/topojson-client). These npm packages use the ISC license. The credits below the trip map include both license notices. The route and markers work without the coastline or any tile download.

Vite serves and packages only the map assets under ignored `basemap/` alongside the app code. Do not put personal exports, photos or credentials under the web root. Keep any private GeoJSON exports under ignored `data/` in the repository root. Earlier builds under `spike/map-globe/` could contain personal snapshots or thumbnails. Do not serve or publish those builds. Check the contents of any old copies before sharing them.

## Verification

```sh
npm --prefix web test
npm --prefix web run build
npm --prefix web run preview
```

Preview serves the production build on [loopback port 4173](http://127.0.0.1:4173/). The [browser smoke test](../tests/browser.py) runs against an isolated synthetic store and needs Chromium plus the Python development dependencies. After building, run `PYTHONPATH=. python tests/browser.py` from the repository root.
