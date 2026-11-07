"""Helpers for synthetic test stores (no real data)."""


def finish_photos(c, offset_min=0):
    """Fill capture-time columns for fixture rows inserted with `captured_at`
    only, as the importer would for a camera that recorded `offset_min`."""
    c.execute(
        "UPDATE media_items SET captured_local = replace(substr(captured_at, 1, 19), 'T', ' '), "
        "captured_precision = 'second', captured_offset_min = ?, captured_at_source = 'exif' "
        "WHERE captured_at IS NOT NULL AND length(captured_at) >= 19 AND captured_local IS NULL", (offset_min,))
