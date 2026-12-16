"""Indexed reads and bounded jobs on the current Recorder."""

import asyncio
import hashlib
import inspect
from datetime import UTC, datetime

from homeassistant.components import energy, recorder
from sqlalchemy import bindparam, text


async def protected(hass):
    manager = await energy.async_get_manager(hass)

    def strings(value):
        if isinstance(value, dict):
            for key, child in value.items():
                yield key
                yield from strings(child)
        elif isinstance(value, list):
            for child in value:
                yield from strings(child)
        elif isinstance(value, str):
            yield value

    return set(strings(manager.data))


def require_compatible(instance, source):
    """Fail closed for unknown backends, older Core and changed Recorder APIs."""
    from homeassistant.components.recorder.tasks import PurgeEntitiesTask
    from homeassistant.const import MAJOR_VERSION, MINOR_VERSION

    try:
        if (MAJOR_VERSION, MINOR_VERSION) < (2026, 11):
            raise ValueError
        dialect = instance.engine.dialect
        if dialect.name != "sqlite" and not (
            dialect.name in ("mysql", "mariadb") and getattr(dialect, "is_mariadb", False) is True
        ):
            raise ValueError
        if source == "stats":
            params = inspect.signature(instance.async_clear_statistics).parameters
            if not {"start_time", "end_time"} <= params.keys():
                raise ValueError
        elif source == "states":
            if not callable(instance.queue_task) or list(
                inspect.signature(PurgeEntitiesTask).parameters
            )[:2] != ["entity_filter", "purge_before"]:
                raise ValueError
        else:
            raise ValueError
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("incompatible") from exc


def read_latest(instance, source, before, ids=None):
    """One indexed seek per metadata row and table. No history aggregation."""
    if source == "states":
        column = "m.entity_id"
        query = """SELECT m.entity_id,
            (SELECT s.last_updated_ts FROM states s WHERE s.metadata_id=m.metadata_id
             AND s.last_updated_ts < :cut ORDER BY s.last_updated_ts DESC LIMIT 1)
            FROM states_meta m WHERE 1=1"""
    else:
        column = "m.statistic_id"
        query = """SELECT m.statistic_id,
            (SELECT s.start_ts FROM statistics s WHERE s.metadata_id=m.id
             AND s.start_ts < :cut ORDER BY s.start_ts DESC LIMIT 1),
            (SELECT s.start_ts FROM statistics_short_term s WHERE s.metadata_id=m.id
             AND s.start_ts < :cut ORDER BY s.start_ts DESC LIMIT 1)
            FROM statistics_meta m WHERE m.source='recorder'"""
    params = {"cut": before.timestamp()}
    if ids is not None:
        if not ids:
            return {}
        statement = text(query + f" AND {column} IN :ids").bindparams(
            bindparam("ids", expanding=True)
        )
        params["ids"] = ids
    else:
        statement = text(query)
    with instance.get_session() as session:
        result = {}
        for entity, *times in session.execute(statement, params):
            latest = max((t for t in times if t is not None), default=None)
            if latest is not None:
                result[entity] = int(latest * 1000)
        return result


async def present(hass, source, before, ids=None):
    instance = recorder.get_instance(hass)
    require_compatible(instance, source)
    return await instance.async_add_executor_job(read_latest, instance, source, before, ids)


def database_key(hass):
    instance = recorder.get_instance(hass)
    if not instance.engine:
        return None
    url = instance.engine.url
    return hashlib.sha256(url.render_as_string(hide_password=True).encode()).hexdigest()


async def purge(hass, source, ids, before, guard, progress, *, wait=True, submitted=None):
    from homeassistant.components.recorder.tasks import PurgeEntitiesTask

    instance = recorder.get_instance(hass)
    require_compatible(instance, source)
    if source == "stats" and set(ids).intersection(await protected(hass)):
        raise ValueError("energy")
    guard()
    if source == "states":
        instance.queue_task(PurgeEntitiesTask(frozenset(ids).__contains__, before))
    else:
        instance.async_clear_statistics(
            ids, start_time=datetime(1970, 1, 1, tzinfo=UTC), end_time=before
        )
    if submitted:
        await submitted()
    if not wait:
        return
    # Once queued, a Recorder task can outlive our wait. Only poll the IDs
    # still present and never resubmit a task on timeout.
    pending = ids
    for delay in (0.2, 0.5, 1, 2, 4, *([8] * 14)):
        remaining = delay
        while remaining > 0:
            guard()
            step = min(remaining, 1)
            await asyncio.sleep(step)
            remaining -= step
        guard()
        pending = list(await present(hass, source, before, pending))
        progress(pending)
        if not pending:
            return
    raise ValueError("pending")
