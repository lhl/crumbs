#!/usr/bin/env python3
"""Build a new offline, entirely fictional archive through the Crumbs CLI.

All geography represents public transit stations or central city coordinates.
The people, check-ins, trip and named businesses are fictional. No inputs are
read from an existing store. Run this as its own process from the checkout.
"""
import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

HOME = (35.6812, 139.7671)  # Tokyo Station
CAFE = (35.0116, 135.7681)  # central Kyoto
INN = (34.9858, 135.7588)  # Kyoto Station
DINER = (34.7025, 135.4959)  # Osaka Station
JST = timezone(timedelta(hours=9))
STOPS = [
    ("menu", "03-01 12:00", CAFE, "Violet Harbor Cafe", "Cafe"),
    ("sign", "03-01 20:00", INN, "North Wind Inn", "Hotel"),
    ("blank", "03-02 09:00", INN, None, None),
    ("receipt", "03-02 17:30", DINER, "Golden Kite Diner", "Restaurant"),
]


def _time(stamp):
    return datetime.fromisoformat("2025-" + stamp).replace(tzinfo=JST)


def _photos(root):
    from PIL import Image
    from crumbs import model_check

    photos, masks = root / "photos", root / "sam/masks"
    photos.mkdir()
    masks.mkdir(parents=True)
    rows = []
    for prompt, stamp, (lat, lon), _, _ in STOPS:
        path = photos / (prompt + ".jpg")
        model_check._draw(path, model_check.CASES[prompt][0])
        subprocess.run(["exiftool", "-q", "-overwrite_original",
                        "-DateTimeOriginal=" + _time(stamp).strftime("%Y:%m:%d %H:%M:%S"),
                        "-OffsetTimeOriginal=+09:00", f"-GPSLatitude={lat}", "-GPSLatitudeRef=N",
                        f"-GPSLongitude={lon}", "-GPSLongitudeRef=E", str(path)], check=True, capture_output=True)
        digest = sha256(path.read_bytes()).hexdigest()
        # Hand-built rectangles simulate the runner's file format. No SAM inference.
        key = "sign" if prompt == "blank" else prompt
        hit = {"n": 0}
        if prompt != "blank":
            hit = {"n": 1, "coverage": 0.8, "top": 0.9}
            mask = Image.new("L", (960, 540))
            mask.paste(255, (0, 54, 960, 486))
            mask.save(masks / f"{digest}__{key}.png")
        rows.append(json.dumps({"file": f"{digest}.jpg", "prompts": {key: hit}}))
    (root / "sam/results.jsonl").write_text("\n".join(rows) + "\n")


def _locations(root):
    features = []

    def point(at, pos):
        features.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": list(reversed(pos))},
                         "properties": {"ts": int(at.timestamp() * 1000), "acc": 10}})

    for day in range(12, 28):
        point(_time(f"02-{day} 23:00"), HOME)
    for stamp, position in [("02-28 20:00", HOME), ("03-01 12:00", CAFE), ("03-01 20:00", INN),
                            ("03-02 01:00", INN), ("03-02 04:00", INN), ("03-02 08:30", INN),
                            ("03-02 17:30", DINER), ("03-02 21:00", HOME)]:
        point(_time(stamp), position)
        point(_time(stamp) + timedelta(minutes=35), position)
    (root / "track.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": features}))
    checks, segments = [], []
    for key, stamp, (lat, lon), name, kind in STOPS:
        if name:
            checks.append({"id": f"test-{key}", "createdAt": int(_time(stamp).timestamp()), "timeZoneOffset": 540,
                           "venue": {"id": f"venue-{key}", "name": name, "categories": [{"name": kind}],
                                     "location": {"lat": lat, "lng": lon}}})
        if kind in ("Cafe", "Restaurant"):
            segments.append({
                "startTime": (_time(stamp) - timedelta(minutes=5)).isoformat(),
                "endTime": (_time(stamp) + timedelta(minutes=40)).isoformat(),
                "startTimeTimezoneUtcOffsetMinutes": 540, "endTimeTimezoneUtcOffsetMinutes": 540,
                "visit": {"topCandidate": {"placeId": f"fiction-{key}", "probability": 0.8,
                                           "placeLocation": {"latLng": f"{lat}°, {lon}°"}}},
            })
    (root / "timeline.json").write_text(json.dumps({"semanticSegments": segments}))
    (root / "checkins.json").write_text(json.dumps(checks))
    previous = checks[0] | {"venue": checks[0]["venue"] | {"name": "Harbor Tea Room"}}
    (root / "earlier.json").write_text(json.dumps([previous]))


def _places(root):
    import duckdb

    (root / "places.osm").write_text(f"""<osm version="0.6">
      <node id="1" lat="{INN[0]}" lon="{INN[1]}"><tag k="name" v="North Wind Inn"/>
        <tag k="tourism" v="hotel"/></node>
      <node id="2" lat="{DINER[0]}" lon="{DINER[1]}"><tag k="name" v="Golden Kite Diner"/>
        <tag k="amenity" v="restaurant"/></node></osm>""")
    with duckdb.connect() as d:
        d.sql("""SELECT 'generated' AS id, ? AS geometry,
                 {'primary':'Violet Harbor Cafe','common':map(['en'],['Violet Harbor'])} AS names,
                 {'primary':'cafe','hierarchy':['food_and_drink','cafe']} AS taxonomy,
                 'cafe' AS basic_category,
                 [{'dataset':'Foursquare','record_id':'venue-menu','property':''}] AS sources""",
              params=[struct.pack("<BIdd", 1, 1, *reversed(CAFE))]).write_parquet(str(root / "places.parquet"))


def _plans(root):
    plans = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Generated//EN"]
    for key, day, title in [("in", 1, "Check-in"), ("out", 2, "Check-out")]:
        plans.extend(["BEGIN:VEVENT", f"UID:fiction-{key}@tripit.invalid", "DTSTAMP:20250201T000000Z",
                      f"DTSTART;VALUE=DATE:2025030{day}", f"DTEND;VALUE=DATE:2025030{day + 1}",
                      f"SUMMARY:{title}: North Wind Inn", f"GEO:{INN[0]};{INN[1]}", "END:VEVENT"])
    plans.append("END:VCALENDAR")
    (root / "plans.ics").write_bytes(("\r\n".join(plans) + "\r\n").encode())
    (root / "calendar.ics").write_bytes(("\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Generated//EN", "BEGIN:VEVENT",
        "UID:fictional-workshop", "DTSTAMP:20250201T000000Z", "DTSTART;TZID=Asia/Tokyo:20250301T140000",
        "DTEND;TZID=Asia/Tokyo:20250301T150000", "SUMMARY:Kite workshop", "END:VEVENT", "END:VCALENDAR", "",
    ])).encode())
    (root / "flights.csv").write_text(
        "Date,Airline,Flight,From,To,Canceled,Gate Departure (Scheduled),Gate Arrival (Scheduled)\n"
        "2025-03-01,ZZ,123,HND,ITM,false,2025-03-01T08:00,2025-03-01T09:05\n")


def _video(path):
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=240x160:r=4:d=4",
        "-c:v", "mpeg4", "-g", "4", "-threads", "1", "-movflags", "use_metadata_tags",
        "-metadata", "creation_time=2025-03-01T04:30:00Z",
        "-metadata", "com.apple.quicktime.creationdate=2025-03-01T13:30:00+0900",
        "-metadata", "com.apple.quicktime.location.ISO6709=+35.0000+135.0000/",
        "-metadata", "com.apple.quicktime.content.identifier=11111111-1111-1111-1111-111111111111",
        "-metadata", "title=Fictional video", str(path),
    ], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="a new directory for synthetic inputs and the store")
    root = parser.parse_args().destination.expanduser().absolute()
    try:
        root.mkdir(mode=0o700, parents=True)
    except FileExistsError:
        parser.error("Use a new directory. Existing directories are never reused.")
    root = root.resolve()
    for key in list(os.environ):
        if key.startswith(("CRUMBS_", "GLIMMER_", "DINOV3_")):
            del os.environ[key]
    os.environ["CRUMBS_DATA_DIR"] = str(root / "store")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from crumbs import cli, config

    if config.DB_PATH != root / "store/crumbs.db":
        parser.error("Run the generator in a new process.")
    _photos(root)
    _locations(root)
    _places(root)
    _plans(root)
    for name, command in [
        ("photos", "import-photos"), ("track.geojson", "import-locations"),
        ("places.osm", "import-places"), ("places.parquet", "import-places"),
        ("checkins.json", "import-foursquare"), ("earlier.json", "import-foursquare --historical"),
        ("plans.ics", "import-tripit"), ("flights.csv", "import-flighty"), ("sam", "import-sam"),
        ("calendar.ics", "import-calendar"), ("timeline.json", "import-timeline"),
    ]:
        if cli.main([*command.split(), str(root / name)]):
            raise SystemExit(f"Could not complete {command}")
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        _video(root / "pattern.mov")
        if cli.main(["import-videos", str(root / "pattern.mov")]):
            raise SystemExit("Could not import generated clip")
    return cli.main(["run", "--no-inference"])


if __name__ == "__main__":
    raise SystemExit(main())
