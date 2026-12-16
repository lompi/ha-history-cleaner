"""Copy one bounded page of historical points without replacing conflicting fields."""

import hashlib
import json
import logging
from array import array
from time import monotonic

_LOGGER = logging.getLogger(__name__)
PAGE = 512


class Conflict(ValueError):
    def __init__(self, stamp):
        super().__init__("collision")
        self.stamp = stamp


def token(value, extra):
    if not value or any(c in value for c in "\r\n"):
        raise ValueError("Invalid name or multiline tag")
    return "".join("\\" + c if c in "\\" + extra else c for c in value)


def literal(value, kind):
    if kind == "boolean" and type(value) is bool:
        return str(value).lower()
    if kind in {"integer", "unsigned"} and type(value) is int:
        return str(value) + ("i" if kind == "integer" else "u")
    if kind == "float" and type(value) in (float, int):
        return repr(float(value))
    if kind == "string" and isinstance(value, str) and not any(c in value for c in "\r\n"):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    raise ValueError("Cannot encode field losslessly")


def records(series):
    result = {}
    for s in series:
        tags = tuple(sorted((k, v) for k, v in s["tags"].items() if v != ""))
        for row in s["values"]:
            fields = dict(zip(s["columns"], row, strict=True))
            if len(fields) != len(row):
                raise ValueError("incomplete")
            stamp = fields.pop("time")
            if type(stamp) is not int or (stamp, tags) in result:
                raise ValueError("incomplete")
            result[stamp, tags] = {k: v for k, v in fields.items() if v is not None}
    return result


def fingerprint(digest, rows, end, verified=None):
    """Hash ordered rows independently of page boundaries. Keep only exact keys for DELETE."""
    for (stamp, tags), values in sorted(rows.items()):
        if stamp > end:
            break
        if not values:
            raise ValueError("incomplete")
        digest.update(json.dumps([stamp, tags, values], sort_keys=True, allow_nan=False).encode())
        if verified is not None:
            if tags not in verified:
                verified[tags] = array("q")
            verified[tags].append(stamp)


async def source_page(db, op, after, limit):
    times = "" if after is None else f" AND time > {int(after)}"
    from .influx import target

    clause = target(db.tags, op["entity"], op["policy"], op["measurement"], op["cutoff"])
    (series,) = await db.query(
        [f"SELECT *::field {clause}{times} GROUP BY * ORDER BY time ASC LIMIT {limit}"]
    )
    rows = records(series)
    if not rows:
        return {}, None, True
    stamps = sorted(t for t, _ in rows)
    end = stamps[min(limit, len(stamps)) - 1]
    complete = end == stamps[-1] and all(len(g["values"]) < limit for g in series)
    return rows, end, complete


async def confirm_source(db, item, limit, guard, expected):
    """Catch backfill and edits behind the paging cursor, including equal-count changes."""
    digest = hashlib.sha256()
    after = None
    while True:
        guard()
        rows, end, complete = await source_page(db, item, after, limit)
        if rows:
            fingerprint(digest, rows, end)
        if complete:
            break
        after = end
    if digest.digest() != expected:
        raise ValueError("history_changed")


async def copy_page(db, op):
    from .influx import quote, target

    old, new = op["entity"], op["destination"]
    if old == new or old.split(".")[0] != new.split(".")[0]:
        raise ValueError("Expected different IDs in the same domain")
    rp, measurement, cutoff = op["policy"], op["measurement"], op["cutoff"]
    dest_measure = new if measurement == old else measurement

    def select(entity, measure, times, limit):
        return (
            "SELECT *::field "
            + target(db.tags, entity, rp, measure, cutoff)
            + times
            + f" GROUP BY * ORDER BY time ASC LIMIT {limit}"
        )

    limit = op.get("_limit", PAGE)
    source, source_end, complete = await source_page(db, op, op.get("after"), limit)
    size = getattr(db, "response_bytes", 0)
    if not source:
        return {"next": None, "lines": []}
    begin = min(t for t, _ in source)
    end = source_end
    bounds = f" AND time >= {begin} AND time <= {end}"
    dest_series = (await db.query([select(new, dest_measure, bounds, limit + 1)]))[0]
    size = max(size, getattr(db, "response_bytes", 0))
    for group in dest_series:
        rows = group["values"]
        if len(rows) > limit:
            end = min(end, rows[limit][group["columns"].index("time")])
    if end < begin:
        raise ValueError("changed")
    complete = complete and end == source_end
    existing = records(dest_series)
    if (rp, measurement) not in db.types:
        fields = {}
        (series,) = await db.query(["SHOW FIELD KEYS FROM " + quote(rp) + "." + quote(measurement)])
        for s in series:
            for values in s["values"]:
                row = dict(zip(s["columns"], values))
                fields.setdefault(row["fieldKey"], set()).add(row["fieldType"])
        db.types[rp, measurement] = fields
    fields = db.types[rp, measurement]
    lines = []
    missing = 0
    for (stamp, tag_pairs), data in source.items():
        if stamp > end:
            continue
        tags = dict(tag_pairs)
        if (
            tags.get("entity_id") != old.split(".", 1)[1]
            or tags.get("domain") != old.split(".", 1)[0]
        ):
            raise ValueError("Missing timestamp or ambiguous point")
        tags["entity_id"] = new.split(".", 1)[1]
        previous = existing.get((stamp, tuple(sorted(tags.items()))))
        if any(len(fields.get(key, ())) != 1 for key in data):
            raise ValueError("Unexpected source tags")
        if previous is not None:
            if previous != data or any(type(previous[k]) is not type(v) for k, v in data.items()):
                raise Conflict(stamp)
            continue
        missing += 1
        if op.get("_phase") == "verify":
            raise ValueError("incomplete")
        if op.get("_phase") == "preflight":
            # Validate encodability before the batch starts, without building write payloads.
            token(dest_measure, " ,")
            for key, value in tags.items():
                token(key, " ,=")
                token(value, " ,=")
            for key, value in data.items():
                token(key, " ,=")
                literal(value, next(iter(fields[key])))
            continue
        series = token(dest_measure, " ,") + "".join(
            "," + token(k, " ,=") + "=" + token(v, " ,=") for k, v in sorted(tags.items())
        )
        encoded = ",".join(
            token(k, " ,=") + "=" + literal(v, next(iter(fields[k]))) for k, v in data.items()
        )
        lines.append(f"{series} {encoded} {stamp}")
    if (digest := op.get("_digest")) is not None:
        fingerprint(digest, source, end, op.get("_verified"))
    return {
        "next": end,
        "lines": lines,
        "count": sum(t <= end for t, _ in source),
        "missing": missing,
        "complete": complete,
        "bytes": size,
    }


async def transfer(db, item, phase, guard, progress=None, verified=None):
    """Preflight, copy and verify are separate passes. Source survives incomplete copies."""
    cursor = dict(item, _phase=phase, _limit=PAGE)
    if phase in ("preflight", "verify"):
        cursor["_digest"] = hashlib.sha256()
    if verified is not None:
        if phase != "verify" or verified:
            raise ValueError("selection")
        cursor["_verified"] = {}
    started = monotonic()
    pages = 0
    total = missing = 0
    while True:
        guard()
        page = await copy_page(db, cursor)
        if page["next"] is None:
            if not total:
                raise ValueError("changed")
            break
        total += page["count"]
        pages += 1
        missing += page.get("missing", len(page["lines"]))
        if page.get("bytes", 0) > 1024 * 1024:
            cursor["_limit"] = max(32, cursor["_limit"] // 2)
        if page["lines"]:
            if phase == "verify":
                raise ValueError("incomplete")
            if phase == "copy":
                guard()
                await db.write(item["policy"], page["lines"])
        if progress:
            progress(total)
        if page.get("complete"):
            break
        cursor["after"] = page["next"]
    if phase == "verify" or (phase == "preflight" and not missing):
        await confirm_source(db, item, cursor["_limit"], guard, cursor["_digest"].digest())
    if verified is not None:
        verified.update(cursor["_verified"])
    _LOGGER.debug(
        "Merge %s: %d points, %d pages, %d missing, %.2fs",
        phase,
        total,
        pages,
        missing,
        monotonic() - started,
    )
    return total, missing


def next_step(checks, blocked):
    """Offer one action for the whole selection. Never authorize a partial deletion."""
    if not checks or any(o.get("check") not in {"missing", "incomplete", "copied"} for o in checks):
        return None
    if any(o.get("missing", 0) > 0 for o in checks):
        return "copy"
    if blocked or not all(
        o["check"] == "copied" and o.get("total", 0) > 0 and o.get("missing") == 0 for o in checks
    ):
        return None
    return "cleanup"
