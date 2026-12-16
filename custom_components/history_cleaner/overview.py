"""Read-only classification of shard diagnostics and history activity."""

RECENT_MS = 30 * 24 * 3600 * 1000


def classify_indexes(database, stats, shards):
    """Only trust a uniform index when every shard of this database is accounted for."""
    observed = {}
    kinds = set()
    for series in stats:
        tags = series.get("tags", {})
        if tags.get("database") != database or series.get("name") != "shard":
            continue
        kind = tags.get("indexType")
        if kind not in ("tsi1", "inmem") or not tags.get("id"):
            return "unknown"
        observed[str(tags["id"])] = kind
        kinds.add(kind)
    if len(kinds) > 1:
        return "mixed"
    expected = set()
    for series in shards:
        for values in series.get("values", []):
            row = dict(zip(series["columns"], values, strict=True))
            if row["database"] == database:
                expected.add(str(row["id"]))
    return kinds.pop() if expected and expected == set(observed) else "unknown"


def activity(row, cutoff_ms):
    times = row["times"]
    row["last"] = max(times.values(), default=None)
    row["recent"] = row["last"] is None or row["last"] >= cutoff_ms - RECENT_MS
