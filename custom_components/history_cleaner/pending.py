"""Outstanding Recorder requests only. No history values or completed jobs."""

import secrets
from collections import defaultdict
from datetime import datetime

from homeassistant.util import dt as dt_util

from . import recorder_io as rec


def jobs(cleaner):
    return cleaner.settings.setdefault("requests", {})


def index(cleaner):
    result = defaultdict(list)
    for job in jobs(cleaner).values():
        result[job["entity"]].append(job["source"])
    return result


def eligible(cleaner, job, database=None):
    entity = job["entity"]
    return (
        bool(job["database"])
        and job["database"] == (database or rec.database_key(cleaner.hass))
        and entity not in cleaner.settings["ignored"]
        and entity not in cleaner.settings.get("reused", {})
        and not job.get("changed")
        and cleaner.identity(entity) == job["identity"]
    )


def public(cleaner):
    if not jobs(cleaner):
        return []
    database = rec.database_key(cleaner.hass)
    return [
        dict(
            id=key,
            allowed=eligible(cleaner, job, database),
            **{k: job[k] for k in ("entity", "source", "cutoff", "submitted", "attempts")},
        )
        for key, job in jobs(cleaner).items()
    ]


async def remember(cleaner, view, group, before, previous=None):
    now = dt_util.utcnow().isoformat()
    database = rec.database_key(cleaner.hass)
    for item in group:
        entity = item["entity"]
        job = dict(
            entity=entity,
            source=item["source"],
            cutoff=before.isoformat(),
            submitted=now,
            attempts=1,
            database=database,
            identity=view["_identities"][entity],
        )
        if previous:
            prior = jobs(cleaner).pop(previous)
            job["attempts"] += prior["attempts"]
        jobs(cleaner)[secrets.token_hex(16)] = job
    await cleaner.store.async_save(cleaner.settings)


async def verify(cleaner, keys, scan=None):
    """Reuse a scan when decisive. Newer samples require a bounded second lookup."""
    groups = defaultdict(list)
    completed = set()
    database = rec.database_key(cleaner.hass)
    for key in keys:
        job = jobs(cleaner)[key]
        entity, source = job["entity"], job["source"]
        if not job["database"] or job["database"] != database:
            continue
        before = datetime.fromisoformat(job["cutoff"])
        if scan is not None:
            if scan["status"].get(source) != "ok":
                continue
            latest = scan["_times"][source].get(entity)
            if latest is None and scan["_before"] >= before:
                completed.add(key)
                continue
            if latest is not None and latest + 1 <= before.timestamp() * 1000:
                continue
        groups[source, before].append(key)
    for (source, before), batch in groups.items():
        for offset in range(0, len(batch), 200):
            cleaner.checkpoint()
            part = batch[offset : offset + 200]
            ids = [jobs(cleaner)[k]["entity"] for k in part]
            remaining = await rec.present(cleaner.hass, source, before, ids)
            completed.update(k for k in part if jobs(cleaner)[k]["entity"] not in remaining)
    for key in completed:
        del jobs(cleaner)[key]
    if completed:
        await cleaner.store.async_save(cleaner.settings)
    return completed


async def handle(cleaner, view, action, body):
    keys = body.get("ids")
    if (
        not isinstance(keys, list)
        or not keys
        or not all(isinstance(k, str) and k in jobs(cleaner) for k in keys)
        or len(keys) != len(set(keys))
        or (action != "check_jobs" and body.get("confirm") is not True)
    ):
        raise ValueError("selection")
    if not cleaner.hass.is_running:
        raise ValueError("changed")
    for other in cleaner.views.values():
        other.pop("plan", None)
    view.pop("results", None)
    view.pop("verification", None)
    if action == "forget_jobs":
        for key in keys:
            del jobs(cleaner)[key]
        await cleaner.store.async_save(cleaner.settings)
        return
    completed = await verify(cleaner, keys)
    if completed:
        # Cached rows may now represent newer data. Require a fresh scan.
        for other in cleaner.views.values():
            other.pop("scan", None)
    view["checked_jobs"] = [len(completed), len(keys)]
    if action == "check_jobs":
        return
    pending = [k for k in keys if k not in completed]
    if any(not eligible(cleaner, jobs(cleaner)[k]) for k in pending):
        raise ValueError("changed")
    view["results"] = []
    for i, key in enumerate(pending):
        job = jobs(cleaner)[key]
        entity, source = job["entity"], job["source"]
        before = datetime.fromisoformat(job["cutoff"])
        cleaner.progress = dict(stage="recorder_submit", done=i, total=len(pending))

        def guard():
            cleaner.checkpoint()
            if not cleaner.hass.is_running or not eligible(cleaner, job):
                raise ValueError("changed")

        async def submitted():
            await remember(cleaner, {"_identities": {entity: job["identity"]}}, [job], before, key)

        await rec.purge(
            cleaner.hass, source, [entity], before, guard, None, wait=False, submitted=submitted
        )
        view["results"].append(dict(entity=entity, source=source, result="queued"))
