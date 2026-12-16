"""Conservative name matching. Time windows are checked separately."""

import re
from collections import defaultdict
from difflib import SequenceMatcher

ALIASES = {"temp": "temperature", "hum": "humidity", "batt": "battery"}
SUFFIXES = (
    "apparent_temperature",
    "battery_level",
    "energy_today",
    "energy_total",
    "power_factor",
    "dew_point",
    "signal_strength",
    "wind_speed",
    "wind_direction",
    "carbon_dioxide",
    "carbon_monoxide",
    "air_quality",
    "water_consumption",
)
MEASURES = set(
    [
        "temperature",
        "humidity",
        "battery",
        "energy",
        "power",
        "voltage",
        "current",
        "frequency",
        "illuminance",
        "pressure",
        "speed",
        "level",
        "errors",
        "rx",
        "tx",
        "download",
        "upload",
        "occupancy",
        "motion",
        "opening",
        "moisture",
        "co2",
        "pm25",
        "pm10",
        "distance",
        "lux",
        "status",
        "state",
        "consumption",
    ]
)


def parts(entity):
    domain, name = entity.split(".", 1)
    for suffix in SUFFIXES:
        if name.endswith("_" + suffix):
            return domain, suffix, name[: -len(suffix) - 1]
    match = re.search(r"_(voltage|power|current|energy)_(l[123]|phase_[123])$", name)
    if match:
        return domain, match[0][1:], name[: match.start()]
    base, _, suffix = name.rpartition("_")
    kind = ALIASES.get(suffix, suffix)
    return domain, kind if kind in MEASURES else None, base


def compatible(old, new):
    od, ok, _ = parts(old)
    nd, nk, _ = parts(new)
    return od == nd and (not ok or not nk or ok == nk)


def match_key(entity):
    domain, kind, base = parts(entity)
    if kind:
        return (domain, kind), base
    # Unknown suffixes must match after group qualifiers are removed.
    # Index the normalized name once rather than comparing every pair.
    tokens = tuple(t for t in base.split("_") if t not in ("grupa", "group"))
    return (domain, entity.rsplit("_", 1)[-1], tokens), base if tokens else ""


def rank(rows, active, renames, measures):
    groups = defaultdict(list)
    by_id = {}
    for entity, registry_id in active.items():
        key, base = match_key(entity)
        if base:
            groups[key].append((entity, base))
        if registry_id:
            by_id[registry_id] = entity
    result = {}
    for old in rows:
        known = by_id.get(renames.get(old))
        if known:
            result[old] = [known] if compatible(old, known) else []
            continue
        key, base = match_key(old)
        if not base:
            continue
        matches = []
        exported = measures.get(old, set())
        for new, other in groups.get(key, ()):
            target = measures.get(new, ())
            if exported.isdisjoint(target) and not (old in exported and new in target):
                continue
            if len(key) == 3 or base == other:
                matches.append((1, new))
                continue
            if 2 * min(len(base), len(other)) < 0.66 * (len(base) + len(other)):
                continue
            score = SequenceMatcher(None, base, other, autojunk=False).ratio()
            if score >= 0.66:
                matches.append((score, new))
        result[old] = [name for _, name in sorted(matches, reverse=True)[:3]]
    return result


def metadata_compatible(history, active):
    """Compare attributes only where both exports supply them."""
    for key in ("device_class", "state_class", "unit_of_measurement"):
        previous = history.get(key) or history.get(key + "_str")
        current = active.get(key)
        if previous and current and previous != current:
            return False
    return True
