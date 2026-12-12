"""Offline cross-provider identity evidence from the local place directory."""
from collections import defaultdict
import json


def source_ids(conn):
    """Current Overture records that credit Foursquare for the entire feature.

    Discard superseded extracts and property-level attributions. The same
    provider ID may appear on more than one directory row, or vice versa.
    Both ambiguities matter when interpreting an apparent identity match.
    """
    ids = defaultdict(set)
    for pid, attribution in conn.execute(
            """SELECT s.place_id, s.attribution_json FROM place_sources s
               JOIN places p ON p.id=s.place_id WHERE p.source='overture'
               AND s.attribution_json LIKE '%foursquare%'
               AND s.import_id=(SELECT max(t.import_id) FROM place_sources t WHERE t.place_id=s.place_id)"""):
        for source in json.loads(attribution).get("sources") or ():
            if (isinstance(source, dict) and source.get("dataset") == "Foursquare"
                    and source.get("property") in ("", None) and isinstance(source.get("record_id"), str)
                    and source["record_id"]):
                ids[source["record_id"]].add(pid)
    return dict(ids)
