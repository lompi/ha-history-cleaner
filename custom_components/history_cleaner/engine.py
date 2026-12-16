"""Per-user scan and single-use plans. One modifying job at a time."""

import asyncio
import logging
import re
import secrets
from time import monotonic

from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import pending as queue
from . import recorder_io as rec
from .config_flow import binding
from .const import STORAGE_VERSION
from .copy_points import next_step, transfer
from .influx import Influx, chunks, entries
from .matching import compatible, metadata_compatible, rank
from .overview import activity

_LOGGER = logging.getLogger(__name__)
ERRORS = {
    "multi_policy",
    "history_changed",
    "incompatible",
    "recorder_scan",
    "reused",
    "verify_first",
    "mixed_indexes",
    "changed",
    "permission",
    "pending",
    "collision",
    "incomplete",
    "energy",
    "influx_error",
    "scope",
    "selection",
    "cancelled",
    "overlap",
    "unit",
    "busy",
    "expired",
    "duplicate",
}


def reason(exc):
    if isinstance(exc, ValueError) and str(exc) in ERRORS:
        return str(exc)
    _LOGGER.warning("History operation failed: %s", type(exc).__name__)
    return "connection"


class Cleaner:
    def __init__(self, hass):
        self.hass = hass
        self.registry = er.async_get(hass)
        self.store = Store(hass, STORAGE_VERSION, "history_cleaner")
        self.views = {}
        self.changes = {}
        self.revision = 0
        self.owner = None
        self.cancel = False
        self.progress = {}
        self.settings = {}
        self.blocked = {}
        self.writes = set()
        self.availability = "absent"
        self.fingerprint = None

    async def load(self, entry):
        self.settings = await self.store.async_load() or {"renames": {}, "ignored": [], "scope": {}}
        # Keep v1 compatible with manual installs. Only additive defaults.
        for key, default in (("renames", {}), ("ignored", []), ("scope", {})):
            if not isinstance(self.settings.setdefault(key, default), type(default)):
                raise ValueError("Invalid history cleaner storage")
        self.blocked = self.settings.setdefault("index_blocks", {})
        self.settings.setdefault("pairs", {})
        # Keep registry IDs in memory. Persist only IDs observed being retired.
        started = monotonic()
        self.registry_ids = {row.entity_id: row.id for row in self.registry.entities.values()}
        _LOGGER.debug(
            "HA registry: %d entries in %.3fs", len(self.registry_ids), monotonic() - started
        )
        retired = self.settings.setdefault("retired", {})
        for entity in retired.keys() & self.registry_ids.keys():
            if retired[entity] != self.registry_ids[entity]:
                self.flag_reuse(entity)
        for entity in list(self.settings["pairs"]):
            if self.registry.async_get(entity) or self.hass.states.get(entity):
                del self.settings["pairs"][entity]
        if "scope" in entry.options:
            self.settings["scope"] = dict(entry.options["scope"])
        elif self.settings["scope"]:
            self.hass.config_entries.async_update_entry(
                entry, options={"scope": self.settings["scope"]}
            )
        for old in list(self.settings["renames"]):
            if self.registry.async_get(old) or self.hass.states.get(old):
                del self.settings["renames"][old]
        await self.store.async_save(self.settings)
        for event in ("entity_registry_updated", "state_changed"):
            entry.async_on_unload(self.hass.bus.async_listen(event, self.changed))

    def flag_reuse(self, entity):
        self.settings.setdefault("reused", {})[entity] = True
        if entity in self.settings["ignored"]:
            self.settings["ignored"].remove(entity)
        self.settings["retired"].pop(entity, None)

    @callback
    def changed(self, event):
        data = event.data
        if data.get("old_state") is not None and data.get("new_state") is not None:
            return
        entity, old = data.get("entity_id"), data.get("old_entity_id")
        self.revision += 1
        for key in (old, entity):
            if key:
                self.changes[key] = self.revision
        if data.get("new_state") or data.get("action") in ("create", "remove") or old:
            for job in queue.jobs(self).values():
                if job["entity"] in (old, entity) and not job.get("changed"):
                    job["changed"] = True
                    self.store.async_delay_save(lambda: self.settings, 2)
        renames = self.settings["renames"]
        dirty = False
        retired = self.settings["retired"]
        if data.get("action") in ("create", "update", "remove"):
            removed = entity if data["action"] == "remove" else old
            if removed and (previous := self.registry_ids.pop(removed, None)):
                retired[removed] = previous
                dirty = True
            if row := self.registry.async_get(entity):
                self.registry_ids[entity] = row.id
                if entity in retired and retired[entity] != row.id:
                    self.flag_reuse(entity)
                    dirty = True
        if entity in renames and (
            data.get("new_state") or data.get("action") in ("create", "update")
        ):
            del renames[entity]
            dirty = True
        if old and (row := self.registry.async_get(entity)):
            renames[old] = row.id
            dirty = True
        if entity in self.settings["pairs"] and (
            data.get("new_state") or data.get("action") in ("create", "update")
        ):
            del self.settings["pairs"][entity]
            dirty = True
        if dirty:
            self.store.async_delay_save(lambda: self.settings, 2)

    def state(self, user, brief=False):
        result = dict(
            busy=bool(self.owner),
            mine=self.owner == user,
            progress=self.progress if self.owner == user else {},
        )
        if self.owner == user:
            result["progress"] = dict(self.progress, elapsed=int(monotonic() - self.started))
        if brief and self.owner:
            return result
        view = self.views.get(user, {})
        dbs = entries(self.hass) if self.availability == "ready" else {}
        result.update(availability=self.availability, jobs=queue.public(self))
        result.update({k: v for k, v in view.items() if not k.startswith("_")})
        selected = view.get("selected") or self.settings["scope"].get("entry")
        db = dbs.get(selected)
        result.update(
            addon=bool(db and db.data.get("host") == "a0d7b954-influxdb"),
            delete_blocked=bool(db and self.blocked.get(selected) == binding(db)),
            write_verified=selected in self.writes,
        )
        result.update(
            ignored=self.settings["ignored"],
            scope={k: v for k, v in self.settings["scope"].items() if k != "binding"},
            interrupted=self.settings.get("interrupted", False),
            databases={k: e.title for k, e in dbs.items()},
        )
        return result

    def checkpoint(self):
        if self.cancel:
            raise ValueError("cancelled")

    def identity(self, entity):
        if self.hass.states.get(entity) is not None:
            return None
        row = self.registry.async_get(entity)
        if row is None:
            return ["absent"]
        if row.disabled_by:
            return ["disabled", row.id, row.disabled_by, row.unique_id, row.platform]
        return None

    def guard(self, view, items):
        self.checkpoint()
        if not self.hass.is_running:
            raise ValueError("changed")
        for item in items:
            entity = item["entity"]
            if (
                self.changes.get(entity, 0) > view["_mark"]
                or entity in self.settings["ignored"]
                or self.identity(entity) != view["_identities"][entity]
            ):
                raise ValueError("changed")
            if item["source"] == "influx":
                if self.availability != "ready":
                    raise ValueError("changed")
                view["_db"].check()
            if dest := item.get("destination"):
                row = self.registry.async_get(dest)
                state = self.hass.states.get(dest)
                if (
                    self.changes.get(dest, 0) > view["_mark"]
                    or not state
                    or state.state in ("unknown", "unavailable")
                    or (row and row.disabled_by)
                    or state.attributes.get("unit_of_measurement") != item.get("unit")
                    or (row.id if row else None) != view["active"][dest]
                ):
                    raise ValueError("changed")

    def start(self, user, action, body):
        if action == "cancel":
            if self.owner == user:
                self.cancel = True
            return
        if self.owner:
            raise ValueError("busy")
        view = self.views.setdefault(user, {})
        if self.availability != "ready" and (
            action in ("match", "recheck") or (action == "plan" and body.get("mode") == "verify")
        ):
            raise ValueError("selection")
        if action == "apply":
            plan = view.get("plan")
            if (
                not plan
                or body.get("id") != plan["id"]
                or body.get("confirm") is not True
                or monotonic() >= view["_expires"]
            ):
                raise ValueError("expired")
            if (
                plan["mode"] == "cleanup"
                and any(o["source"] != "influx" and not o.get("skip") for o in plan["ops"])
                and body.get("confirm_recorder") is not True
            ):
                # Older panels only describe the InfluxDB deletion.
                raise ValueError("selection")
            no_wait = body.get("recorder_no_wait", False)
            if type(no_wait) is not bool or (
                no_wait
                and (
                    plan["mode"] not in ("delete", "cleanup")
                    or not any(
                        o["source"] in ("states", "stats") and not o.get("skip")
                        for o in plan["ops"]
                    )
                )
            ):
                raise ValueError("selection")
            body = view.pop("plan")
            body["recorder_no_wait"] = no_wait
            view.pop("scan", None)
        elif action == "plan":
            view.pop("results", None)
            view.pop("verification", None)
            if not view.get("scan") or view["scan"] != body.get("scan"):
                raise ValueError("expired")
            view.pop("plan", None)
        elif action in ("recheck", "retry_sources", "match"):
            if not view.get("scan") or view["scan"] != body.get("scan"):
                raise ValueError("expired")
        elif action == "dismiss":
            if not view.get("plan") or view["plan"]["id"] != body.get("id"):
                raise ValueError("expired")
            view.pop("plan")
            view.pop("verification", None)
            view.pop("results", None)
            return
        elif action not in ("scan", "ignore", "check_jobs", "forget_jobs", "retry_jobs"):
            raise ValueError("selection")
        self.started = monotonic()
        self.owner = user
        self.cancel = False
        self.progress = {"stage": action}
        self.hass.async_create_task(self.worker(view, action, body), "History Cleaner")

    async def worker(self, view, action, body):
        view.pop("error", None)
        view.pop("rechecked", None)
        view.pop("checked_jobs", None)
        if action in ("recheck", "retry_sources", "ignore"):
            view.pop("results", None)
            view.pop("verification", None)
        db = view.get("_db")
        requests = getattr(db, "requests", 0)
        try:
            if action in ("check_jobs", "forget_jobs", "retry_jobs"):
                try:
                    await queue.handle(self, view, action, body)
                finally:
                    self.sync_jobs()
            elif action == "match":
                if view.get("needs_match") and view.get("status", {}).get("influx") in (
                    "ok",
                    "preview",
                ):
                    await self.match_times(view)
            elif action in ("recheck", "retry_sources"):
                failed = {
                    k
                    for k, v in view["status"].items()
                    if v not in ("ok", "preview", "off", "unsupported", "choose")
                }
                if action == "recheck":
                    failed = {"influx"}
                if not failed:
                    raise ValueError("selection")
                view.pop("plan", None)
                view.pop("verification", None)
                view.pop("scan", None)
                await self.scan(view, failed)
            elif action == "ignore":
                ids = body.get("entities", [body.get("entity")])
                ignored = set(self.settings["ignored"])
                if not isinstance(ids, list) or not ids or not all(isinstance(e, str) for e in ids):
                    raise ValueError("selection")
                if body.get("restore") is True:
                    if not set(ids) <= ignored:
                        raise ValueError("selection")
                    ignored.difference_update(ids)
                else:
                    if not view.get("scan") or not set(ids) <= view.get("rows", {}).keys():
                        raise ValueError("selection")
                    ignored.update(ids)
                self.settings["ignored"] = sorted(ignored)
                await self.store.async_save(self.settings)
                for other in self.views.values():
                    other.pop("plan", None)
                    other.pop("verification", None)
            elif action == "scan":
                view.clear()
                await self.scan(view)
            elif action == "plan":
                await self.plan(view, body)
            elif action == "apply":
                await self.apply(view, body["ops"], recorder_no_wait=body["recorder_no_wait"])
        except Exception as exc:
            view["error"] = reason(exc)
            _LOGGER.warning("History Cleaner %s: %s", action, view["error"])
        finally:
            current = view.get("_db")
            _LOGGER.debug(
                "%s finished in %.2fs, %d InfluxDB requests",
                action,
                monotonic() - self.started,
                getattr(current, "requests", 0) - (requests if current is db else 0),
            )
            self.owner = None

    def sync_jobs(self):
        queued = queue.index(self)
        for view in self.views.values():
            for entity, row in view.get("rows", {}).items():
                row["queued"] = queued.get(entity, [])

    async def scan(self, view, retry=None):
        if not self.hass.is_running:
            raise ValueError("changed")
        if retry is None:
            started = monotonic()
            now = dt_util.utcnow()
            view.update(
                _mark=self.revision,
                _before=now,
                active={},
                status={},
                _times={},
                _items={},
                cutoff=now.isoformat(),
                _db=None,
            )
            for state in self.hass.states.async_all() if self.availability == "ready" else ():
                row = self.registry.async_get(state.entity_id)
                if state.state not in ("unknown", "unavailable") and not (row and row.disabled_by):
                    view["active"][state.entity_id] = row.id if row else None
            _LOGGER.debug(
                "HA active entities: %d in %.3fs", len(view["active"]), monotonic() - started
            )
        now = view["_before"]
        for source in ("states", "stats"):
            if retry is not None and source not in retry:
                continue
            self.checkpoint()
            self.progress = dict(stage=source)
            started = monotonic()
            try:
                before = (
                    now if source == "states" else now.replace(minute=0, second=0, microsecond=0)
                )
                view["_times"][source] = await rec.present(self.hass, source, before)
                view["status"][source] = "ok"
            except Exception as exc:
                view["_times"][source] = {}
                view["status"][source] = reason(exc)
            finally:
                _LOGGER.debug("Recorder scan %s: %.3fs", source, monotonic() - started)
        if queue.jobs(self) and (retry is None or retry.intersection({"states", "stats"})):
            try:
                view.pop("queue_read_failed", None)
                completed = await queue.verify(self, list(queue.jobs(self)), view)
                if completed:
                    for other in self.views.values():
                        if other is not view:
                            other.pop("plan", None)
                            other.pop("scan", None)
                    self.sync_jobs()
            except ValueError:
                raise
            except Exception:
                _LOGGER.warning("Unable to verify older Recorder requests", exc_info=True)
                view["queue_read_failed"] = True
        queued = queue.index(self)
        if self.availability == "ready" and (retry is None or "influx" in retry):
            for key in ("_checks", "_suggestions", "_last", "_first", "database", "indexes"):
                view.pop(key, None)
            view.update(_items={}, _db=None, needs_match=False)
            view["_times"]["influx"] = {}
            started = monotonic()
            await self.load_influx(view)
            _LOGGER.debug("Influx scan including suggestions: %.3fs", monotonic() - started)
        self.checkpoint()
        view.update(rows={}, _identities={})
        sources = {}
        for source, timestamps in view["_times"].items():
            for entity, stamp in timestamps.items():
                sources.setdefault(entity, {})[source] = stamp
        for entity in sorted(sources):
            if not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", entity):
                continue
            identity = self.identity(entity)
            if not identity or self.changes.get(entity, 0) > view["_mark"]:
                continue
            view["_identities"][entity] = identity
            row = self.registry.async_get(entity)
            view["rows"][entity] = dict(
                sources=list(sources[entity]),
                times=sources[entity],
                kind=identity[0],
                queued=queued.get(entity, []),
                name=(row.name or row.original_name) if row else None,
                reused=entity in self.settings.get("reused", {}),
                pending="influx" in sources[entity]
                and self.settings["pairs"].get(entity, {}).get("scope") == self.settings["scope"],
                checks=view.get("_checks", {}).get(entity, []),
                evidence=view.get("_evidence", {}).get(entity, {}),
                known="influx" in sources[entity] and entity in self.settings["renames"],
                suggestions=view.get("_suggestions", {}).get(entity, []),
            )
            activity(view["rows"][entity], int(now.timestamp() * 1000))
        view["scan"] = secrets.token_hex(16)
        if self.settings.get("interrupted") and all(
            view["status"].get(k) == "ok"
            or (k == "influx" and self.availability in ("absent", "skipped"))
            for k in self.settings.get("unfinished", ())
        ):
            self.settings.pop("unfinished", None)
            self.settings.pop("interrupted")
            await self.store.async_save(self.settings)

    async def load_influx(self, view):
        dbs = entries(self.hass)
        scope = self.settings["scope"]
        selected = scope.get("entry") or (next(iter(dbs)) if len(dbs) == 1 else None)
        entry = dbs.get(selected)
        view["selected"] = selected
        configured = self.hass.config_entries.async_entries("influxdb")
        view["status"]["influx"] = "choose" if dbs else ("unsupported" if configured else "off")
        if scope.get("mode") == "off":
            view["status"]["influx"] = "off"
        elif scope.get("entry") and (not entry or scope.get("binding") != binding(entry)):
            view["status"]["influx"] = "choose"
        elif entry:
            confirmed = scope.get("binding") == binding(entry) and scope.get("entry") == selected
            writable = confirmed and scope.get("mode") in ("private", "shared")
            db = Influx(
                self.hass, entry, scope.get("tags", {}) if confirmed else {}, self.checkpoint
            )
            view["_db"] = db
            view["database"] = db.db
            try:
                view["indexes"] = await db.index_status()
                if view["indexes"] == "mixed":
                    self.blocked[selected] = binding(entry)
                    self.writes.discard(selected)
                    self.settings.pop("verified", None)
                    await self.store.async_save(self.settings)
                elif view["indexes"] in ("tsi1", "inmem") and selected in self.blocked:
                    self.blocked.pop(selected)
                    await self.store.async_save(self.settings)
                await self.scan_influx(view, db)
                view["status"]["influx"] = "ok" if writable else "preview"
                view["_times"]["influx"] = {k: v // 1000000 for k, v in view["_last"].items()}
            except Exception as exc:
                view["status"]["influx"] = reason(exc)
        self.checkpoint()

    async def scan_influx(self, view, db):
        self.progress = dict(stage="influx")
        measures = await db.index()

        def scopes(ids):
            return [
                dict(entity=e, measurement=m, policy=p, cutoff=view["cutoff"], source="influx")
                for e in ids
                for m in sorted(measures.get(e, ()))
                for p in db.policies
            ]

        candidates = [
            e for e in measures if re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", e) and self.identity(e)
        ]
        items = scopes(candidates)
        last = {}
        for index, group in enumerate(chunks(items)):
            self.progress = dict(stage="influx", done=index * 16, total=len(items))
            async for item, ts in db.edges(group, "DESC"):
                entity = item["entity"]
                view["_items"].setdefault(entity, []).append(item)
                last[entity] = max(last.get(entity, ts), ts)
        old = [
            e
            for e in last
            if self.identity(e) == ["absent"] and e not in self.settings.get("reused", {})
        ]
        view["_measures"] = measures
        view["_last"] = last
        self.progress = dict(stage="matching")
        started = monotonic()
        ranked = await self.hass.async_add_executor_job(
            rank, old, view["active"], dict(self.settings["renames"]), measures
        )
        _LOGGER.debug("Ranked %d aliases in %.3fs", len(old), monotonic() - started)
        paired = {}
        for old_id in old:
            saved = self.settings["pairs"].get(old_id)
            if not saved or saved["scope"] != self.settings["scope"]:
                continue
            dest = saved["destination"]
            if dest in view["active"] and saved["id"] == view["active"][dest]:
                paired[old_id] = dest
                ranked[old_id] = list(dict.fromkeys([dest, *ranked.get(old_id, [])]))
        evidence = view["_evidence"] = {}
        for old_id, names in ranked.items():
            kept = []
            history = db.metadata.get(old_id, ())
            for name in names:
                state = self.hass.states.get(name)
                if state is None or not all(
                    metadata_compatible(data, state.attributes) for data in history
                ):
                    continue
                kept.append(name)
                reasons = []
                for key, label in (
                    ("unit_of_measurement", "sameUnit"),
                    ("device_class", "sameType"),
                ):
                    value = state.attributes.get(key)
                    if value and any(
                        (data.get(key) or data.get(key + "_str")) == value for data in history
                    ):
                        reasons.append(label)
                if reasons:
                    evidence.setdefault(old_id, {})[name] = reasons
            ranked[old_id] = kept
        # Keep candidates protected against bulk deletion, even before the
        # first visit to the merge tab. No queries for destination dates here.
        view["_first"] = {}
        view["_checks"] = {e: [n] for e, n in paired.items()}
        view["_suggestions"] = {
            e: [n for n in names if paired.get(e) != n] for e, names in ranked.items()
        }
        view["needs_match"] = any(view["_suggestions"].values())

    async def match_times(self, view):
        db = view["_db"]
        targets = {
            n
            for e, names in view["_suggestions"].items()
            if e in view["rows"] and "influx" in view["rows"][e]["sources"]
            for n in names
        }
        items = [
            dict(entity=e, measurement=m, policy=p, cutoff=view["cutoff"])
            for e in sorted(targets)
            for m in sorted(view["_measures"].get(e, ()))
            for p in db.policies
        ]
        first = {}
        for index, group in enumerate(chunks(items)):
            self.checkpoint()
            self.progress = dict(stage="matching", done=index * 16, total=len(items))
            async for item, ts in db.edges(group, "ASC"):
                entity = item["entity"]
                first[entity] = min(first.get(entity, ts), ts)
        self.checkpoint()
        view["_first"].update(first)
        for e, names in view["_suggestions"].items():
            row = view["rows"].get(e)
            if not row or "influx" not in row["sources"]:
                continue
            checks = list(
                dict.fromkeys(
                    [
                        *row["checks"],
                        *(n for n in names if n in first and view["_last"][e] > first[n]),
                    ]
                )
            )
            row["checks"] = view["_checks"][e] = checks
            row["suggestions"] = view["_suggestions"][e] = [
                n
                for n in names
                if n not in checks and (n in first or e in self.settings["renames"])
            ]
        view["needs_match"] = False

    def count_points(self, total):
        self.progress["points"] = total

    async def plan(self, view, body):
        mode = body.get("mode")
        selection = body.get("selection")
        if mode not in ("delete", "verify") or not isinstance(selection, dict) or not selection:
            raise ValueError("selection")
        ops = []
        targets = set()
        for entity, choice in selection.items():
            row = view["rows"].get(entity)
            if not row or entity in self.settings["ignored"]:
                raise ValueError("selection")
            sources = choice if mode == "delete" else ["influx"]
            if (
                not isinstance(sources, list)
                or not sources
                or not set(sources) <= set(row["sources"])
            ):
                raise ValueError("selection")
            if set(sources).intersection(row.get("queued", ())):
                raise ValueError("pending")
            if "influx" in sources and self.availability != "ready":
                raise ValueError("selection")
            for source in sorted(set(sources)):
                if source != "influx":
                    ops.append(self.recorder_op(view, entity, source))
                    continue
                if view["status"]["influx"] != "ok":
                    raise ValueError("scope")
                if self.is_blocked(view) and mode == "delete":
                    raise ValueError("mixed_indexes")
                items = [dict(item) for item in view["_items"][entity]]
                if (
                    mode == "delete"
                    and entity in self.settings["pairs"]
                    and self.settings["pairs"][entity]["scope"] == self.settings["scope"]
                ):
                    raise ValueError("verify_first")
                if mode != "delete":
                    if row["reused"]:
                        raise ValueError("reused")
                    if (
                        row["kind"] != "absent"
                        or choice not in view["active"]
                        or not compatible(entity, choice)
                    ):
                        raise ValueError("selection")
                    if choice in targets:
                        raise ValueError("duplicate")
                    targets.add(choice)
                    state = self.hass.states.get(choice)
                    if state is None:
                        raise ValueError("changed")
                    if not all(
                        metadata_compatible(data, state.attributes)
                        for data in view["_db"].metadata.get(entity, ())
                    ):
                        raise ValueError("unit")
                    unit = state.attributes.get("unit_of_measurement")
                    if choice not in view["_first"]:
                        scopes = [
                            dict(entity=choice, measurement=m, policy=p, cutoff=view["cutoff"])
                            for m in view["_measures"].get(choice, ())
                            for p in view["_db"].policies
                        ]
                        times = [ts async for _, ts in view["_db"].edges(scopes, "ASC")]
                        if times:
                            view["_first"][choice] = min(times)
                    first = view["_first"].get(choice)
                    for item in items:
                        if unit and item["measurement"] not in (unit, entity, "state"):
                            raise ValueError("unit")
                        item["unit"] = unit
                        item["overlap"] = first is not None and first < view["_last"][entity]
                        item["old_end"] = view["_last"][entity] // 1000000
                        item["new_start"] = first // 1000000 if first is not None else None
                        item["destination"] = choice
                        item["mode"] = mode
                ops.extend(items)
        self.guard(view, ops)
        if mode == "verify":
            for index, op in enumerate(ops):
                self.progress = dict(stage="verify", done=index, total=len(ops))
                try:
                    total, missing = await transfer(
                        view["_db"],
                        op,
                        "preflight",
                        lambda op=op: self.guard(view, [op]),
                        self.count_points,
                    )
                except ValueError as exc:
                    if str(exc) != "collision":
                        raise
                    op["check"] = "collision"
                    if hasattr(exc, "stamp"):
                        op["conflict_at"] = exc.stamp // 1000000
                    continue
                op.update(
                    total=total,
                    missing=missing,
                    check="copied"
                    if not missing
                    else "missing"
                    if missing == total
                    else "incomplete",
                )
        await self.prepare(view, ops, mode)

    @staticmethod
    def recorder_op(view, entity, source):
        before = view["_before"]
        if source == "stats":
            before = before.replace(minute=0, second=0, microsecond=0)
        return dict(entity=entity, source=source, cutoff=before.isoformat())

    async def protect_energy(self, ops):
        if any(o["source"] == "stats" for o in ops):
            try:
                protected = await rec.protected(self.hass)
            except Exception:
                protected = None
            for op in ops:
                if op["source"] == "stats" and (protected is None or op["entity"] in protected):
                    op["skip"] = "energy"

    def is_blocked(self, view):
        # A previous failure with unavailable diagnostics is a warning. A new
        # explicitly confirmed operation may retry, never a background DELETE.
        return view.get("indexes") == "mixed"

    async def prepare(self, view, ops, mode):
        self.guard(view, ops)
        if mode == "verify":
            view.pop("results", None)
            view["verification"] = ops
            mode = next_step(ops, self.is_blocked(view))
            if not mode:
                return
            for op in ops:
                op["mode"] = mode
        already_queued = []
        if mode == "cleanup":
            if any(view["status"].get(k) != "ok" for k in ("states", "stats")):
                view["error"] = "recorder_scan"
                return
            # Verification and copying remain strictly Influx-only. One Recorder
            # operation per old ID, even across several retention policies.
            ops = list(ops)
            queued = queue.index(self)
            for entity in dict.fromkeys(o["entity"] for o in ops):
                row = view["rows"][entity]
                for source in ("states", "stats"):
                    if source not in row["sources"]:
                        continue
                    if source in queued[entity] or source in row.get("queued", ()):
                        already_queued.append(dict(entity=entity, source=source))
                        continue
                    ops.append(self.recorder_op(view, entity, source))
        await self.protect_energy(ops)
        self.guard(view, ops)
        view["plan"] = dict(
            id=secrets.token_hex(16),
            ops=ops,
            mode=mode,
            already_queued=already_queued,
            reused=sorted({o["entity"] for o in ops if view["rows"][o["entity"]]["reused"]}),
            recent=sorted({o["entity"] for o in ops if view["rows"][o["entity"]]["recent"]}),
            retry_delete=mode != "copy"
            and any(o["source"] == "influx" for o in ops)
            and view["selected"] in self.blocked,
        )
        view["_expires"] = monotonic() + 900

    async def apply(self, view, ops, *, recorder_no_wait=False):
        self.guard(view, ops)
        if any(
            o["source"] == "influx" and o.get("mode") != "copy" for o in ops
        ) and self.is_blocked(view):
            raise ValueError("mixed_indexes")
        for key in {o["source"] for o in ops if o["source"] != "influx" and not o.get("skip")}:
            rec.require_compatible(rec.recorder.get_instance(self.hass), key)
        statuses = ["energy" if op.get("skip") else "waiting" for op in ops]
        view["results"] = [dict(op, result=status) for op, status in zip(ops, statuses)]
        self.settings["unfinished"] = sorted({o["source"] for o in ops if not o.get("skip")})
        for op in ops:
            if dest := op.get("destination"):
                self.settings["pairs"][op["entity"]] = dict(
                    destination=dest, id=view["active"][dest], scope=self.settings["scope"]
                )
        view.pop("verification", None)
        self.settings["interrupted"] = True
        await self.store.async_save(self.settings)
        for other in self.views.values():
            other.pop("plan", None)
            other.pop("scan", None)
        done = 0
        # All copies must verify before removing the first source, even with multiple measurements.
        copies = [o for o in view["results"] if o.get("destination")]
        # Recheck the whole selection after user confirmation, even for one long series.
        if copies and copies[0]["mode"] == "cleanup":
            phases = ("verify",) if len(copies) > 1 else ()
        else:
            phases = ("preflight", "copy", "verify")
        if not copies:
            phases = ()
        deleting = [
            o for o in view["results"] if o["result"] == "waiting" and o.get("mode") != "copy"
        ]
        # No Recorder writes until all Influx originals have been verified and removed.
        order = ("influx", "states", "stats") if copies else ("states", "stats", "influx")
        originals = {o["entity"]: o for o in copies}
        stages = [key for key in order if any(o["source"] == key for o in deleting)]
        steps = len(phases) + len(stages)
        for step, phase in enumerate(phases, 1):
            # During cleanup the first item is verified immediately before
            # deletion below. Check all others first, so none is skipped.
            checking = copies[1:] if copies and copies[0]["mode"] == "cleanup" else copies
            for index, op in enumerate(checking):
                self.progress = dict(
                    stage=phase, done=index, total=len(checking), step=step, steps=steps
                )
                try:
                    if phase == "copy" and not op.get("missing"):
                        continue
                    total, missing = await transfer(
                        view["_db"],
                        op,
                        phase,
                        lambda op=op: self.guard(view, [op]),
                        self.count_points,
                    )
                    if phase == "preflight" and missing > op.get("missing", 0):
                        raise ValueError("history_changed")
                    if total != op["total"]:
                        raise ValueError("changed")
                except Exception as exc:
                    op["result"] = reason(exc)
                    raise
                if phase == "verify":
                    op.update(copied=True, check="copied", total=total, missing=0)
                if phase == "verify" and op["mode"] == "copy":
                    op["result"] = "success"
                    done += 1
        for step, source in enumerate(stages, len(phases) + 1):
            stage_started = monotonic()
            pending = [o for o in deleting if o["source"] == source]
            start = done
            batch_size = (1 if copies else 16) if source == "influx" else 32
            for group in chunks(pending, batch_size):
                offset = done - start
                self.progress = dict(
                    stage=source,
                    source=source,
                    done=offset,
                    total=len(pending),
                    step=step,
                    steps=steps,
                )

                def guard():
                    self.guard(view, group)
                    if originals and source != "influx":
                        self.guard(view, [originals[o["entity"]] for o in group])

                def recorder_progress(remaining):
                    for item in group:
                        if item["entity"] not in remaining:
                            item["result"] = "success"
                    self.progress.update(
                        done=offset + len(group) - len(remaining), stage="recorder_wait"
                    )

                current = None
                try:
                    guard()
                    if source == "influx":
                        db = view["_db"]
                        for index, current in enumerate(group):
                            self.progress.update(stage="influx", done=offset + index + 1)
                            verified = None
                            if current.get("destination"):
                                verified = {}
                                self.progress["stage"] = "verify"
                                total, _ = await transfer(
                                    db, current, "verify", guard, self.count_points, verified
                                )
                                if total != current["total"]:
                                    raise ValueError("changed")
                                current["copied"] = True
                                self.progress["stage"] = "influx"
                            self.guard(view, [current])
                            if self.is_blocked(view):
                                raise ValueError("mixed_indexes")
                            current["result"] = "pending"
                            if verified is None:
                                await db.delete(current, guard)
                            else:
                                self.progress["points"] = 0
                                await db.delete_verified(
                                    current, guard, verified, self.count_points
                                )
                        current = None
                        self.progress.update(stage="checking_delete", done=offset + len(group))

                        def scope(item):
                            return item["entity"], item["measurement"], item["policy"]

                        remaining = {scope(item) async for item, _ in db.edges(group, "ASC")}
                        for item in group:
                            if scope(item) not in remaining:
                                item["result"] = "success"
                        if remaining:
                            if copies:
                                for item in group:
                                    if scope(item) in remaining:
                                        item["result"] = "history_changed"
                                        item["copied"] = False
                                raise ValueError("history_changed")
                            raise ValueError("pending")
                        if self.availability != "ready":
                            raise ValueError("changed")
                        self.writes.add(view["selected"])
                        if self.fingerprint:
                            self.settings["verified"] = self.fingerprint
                            await self.store.async_save(self.settings)
                        self.blocked.pop(view["selected"], None)
                    else:
                        before = view["_before"]
                        if source == "stats":
                            before = before.replace(minute=0, second=0, microsecond=0)
                        self.progress["stage"] = (
                            "recorder_submit" if recorder_no_wait else "recorder_wait"
                        )

                        async def submitted():
                            if recorder_no_wait:
                                self.progress["done"] = offset + len(group)
                            await queue.remember(self, view, group, before)
                            self.sync_jobs()

                        await rec.purge(
                            self.hass,
                            source,
                            [o["entity"] for o in group],
                            before,
                            guard,
                            recorder_progress,
                            wait=not recorder_no_wait,
                            submitted=submitted,
                        )
                        if recorder_no_wait:
                            # Preserve the snapshot until a full scan. Never mark submission as removal.
                            for item in group:
                                item["result"] = "queued"
                            done += len(group)
                            await asyncio.sleep(0)
                            continue
                except Exception as exc:
                    error = reason(exc)
                    if source == "influx" and (
                        current is None
                        or current.get("result") == "pending"
                        or error == "mixed_indexes"
                    ):
                        self.writes.discard(view["selected"])
                        self.settings.pop("verified", None)
                        await self.store.async_save(self.settings)
                    if error == "mixed_indexes":
                        for other in self.views.values():
                            if other.get("selected") == view["selected"]:
                                other["indexes"] = "mixed"
                        self.blocked[view["selected"]] = binding(view["_db"].entry)
                        self.writes.discard(view["selected"])
                        await self.store.async_save(self.settings)
                    if current is not None:
                        if error == "history_changed":
                            current["copied"] = False
                        current["result"] = error
                    elif source != "influx":
                        for item in group:
                            if item["result"] != "success":
                                item["result"] = error
                    if source != "influx":
                        await self.complete_requests(group)
                    _LOGGER.warning("Stopped %s for %s: %s", source, group[0]["entity"], error)
                    raise
                if source != "influx":
                    await self.complete_requests(group, all_done=True)
                for item in group:
                    item["result"] = "success"
                    entity = item["entity"]
                    row = view["rows"][entity]
                    if source == "influx":
                        view["_items"][entity].remove(
                            {
                                k: item[k]
                                for k in ("entity", "source", "measurement", "policy", "cutoff")
                            }
                        )
                        if view["_items"][entity]:
                            continue
                        self.settings["pairs"].pop(entity, None)
                    row["sources"].remove(source)
                    row["times"].pop(source, None)
                    view["_times"][source].pop(entity, None)
                    if source == "influx":
                        row.update(pending=False, checks=[], suggestions=[])
                        view.get("_checks", {}).pop(entity, None)
                        view.get("_suggestions", {}).pop(entity, None)
                    activity(row, int(view["_before"].timestamp() * 1000))
                    if not row["sources"]:
                        del view["rows"][entity]
                done += len(group)
            _LOGGER.debug(
                "Cleanup %s: %d operations in %.3fs",
                source,
                len(pending),
                monotonic() - stage_started,
            )
        queued_count = sum(item["result"] == "queued" for item in view["results"])
        # Keep the original snapshot boundary and invalidate every other administrator's plan.
        if copies and copies[0]["mode"] == "copy":
            # Never continue from a copy into deletion without a new, single-use confirmation.
            view["scan"] = secrets.token_hex(16)
            for op in copies:
                row = view["rows"][op["entity"]]
                row["pending"] = True
                row["checks"] = list(dict.fromkeys([op["destination"], *row["checks"]]))
                row["suggestions"] = [s for s in row["suggestions"] if s != op["destination"]]
                view["_checks"][op["entity"]] = row["checks"]
                view["_suggestions"][op["entity"]] = row["suggestions"]
            verified = [
                {k: v for k, v in op.items() if k not in ("result", "copied")} for op in copies
            ]
            await self.prepare(view, verified, "verify")
            if view.get("plan", {}).get("mode") == "cleanup":
                view["plan"]["copied_now"] = True
        else:
            # The source-specific postcondition checks already refreshed the
            # affected rows. Retain the cutoff and all other source snapshots.
            view["scan"] = secrets.token_hex(16)
        self.settings.pop("unfinished", None)
        self.settings["interrupted"] = False
        await self.store.async_save(self.settings)
        _LOGGER.info(
            "History Cleaner verified %s operations, submitted %s without verification",
            done - queued_count,
            queued_count,
        )

    async def complete_requests(self, group, all_done=False):
        done = {(o["entity"], o["source"]) for o in group if all_done or o["result"] == "success"}
        requests = queue.jobs(self)
        for key, job in list(requests.items()):
            if (job["entity"], job["source"]) in done:
                del requests[key]
        self.sync_jobs()
        await self.store.async_save(self.settings)
