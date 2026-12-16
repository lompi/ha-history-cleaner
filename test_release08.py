"""Offline regression tests for the shipped modules with no HA or real DB access."""

import importlib
import re
import sys
import unittest
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

PKG = "hc_lab"
root = ModuleType(PKG)
root.__path__ = [str(Path(__file__).parent / "custom_components" / "history_cleaner")]
tasks = NS(PurgeEntitiesTask=lambda *a: a)
stubs = {
    PKG: root,
    PKG + ".config_flow": NS(binding=lambda entry: "test"),
    "homeassistant.core": NS(callback=lambda f: f),
    "homeassistant.helpers": NS(entity_registry=None),
    "homeassistant.helpers.storage": NS(Store=None),
    "homeassistant.util": NS(dt=None),
    "homeassistant.components": NS(recorder=NS(get_instance=lambda h: h), energy=None),
    "homeassistant.components.recorder.tasks": tasks,
    "homeassistant.helpers.aiohttp_client": NS(async_get_clientsession=None),
    "sqlalchemy": NS(text=None, bindparam=None),
    "aiohttp": NS(BasicAuth=None, ClientTimeout=None),
}
with patch.dict(sys.modules, stubs):
    engine = importlib.import_module(PKG + ".engine")
    influx = importlib.import_module(PKG + ".influx")
    points = importlib.import_module(PKG + ".copy_points")
    stubs.update({k: v for k, v in sys.modules.items() if k.startswith(PKG + ".")})


class MemoryDB:
    def __init__(self, n=936, dense=False):
        self.old = set(range(2, 2 * n + 1, 2))
        self.new = set(range(1, 2 * n, 2)) if dense else set()
        self.conflicts = set()
        self.types = {("autogen", "state"): {"v": {"integer"}}}
        self.tags = {}
        self.counts = Counter()
        self.response_bytes = 0

    async def query(self, sql):
        (q,) = sql
        self.counts["read"] += 1
        key = "old" if "'old'" in q else "new"
        stamps = getattr(self, key)
        for op, t in re.findall(r"time (>=|<=|>|=) (\d+)", q):
            t = int(t)
            stamps = [
                x for x in stamps if {"=": x == t, ">": x > t, ">=": x >= t, "<=": x <= t}[op]
            ]
        vals = [
            [x, 2 if key == "new" and x in self.conflicts else 1]
            for x in sorted(stamps)[: int(q.split()[-1])]
        ]
        return [
            [dict(tags=dict(domain="sensor", entity_id=key), columns=["time", "v"], values=vals)]
            if vals
            else []
        ]

    async def write(self, policy, lines):
        self.counts["write"] += 1
        stamps = {int(line.split()[-1]) for line in lines}
        assert not stamps.intersection(self.new)
        self.new.update(stamps)


def item(e="sensor.old"):
    return dict(
        entity=e,
        source="influx",
        measurement="state",
        policy="autogen",
        cutoff="2026-01-01T00:00:00Z",
    )


class Operations(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(sys.modules, stubs))
        self.c = c = engine.Cleaner.__new__(engine.Cleaner)
        c.guard = Mock()
        c.cancel = False
        c.availability = "ready"
        c.fingerprint = None
        self.enterContext(patch.object(engine.rec, "require_compatible"))
        self.enterContext(patch.object(engine.rec, "database_key", return_value="local"))
        self.enterContext(
            patch.object(engine.queue, "dt_util", NS(utcnow=lambda: datetime.now(UTC)))
        )
        c.hass = NS(queue_task=Mock(), async_clear_statistics=Mock())
        c.settings = dict(pairs={}, scope={}, ignored=[], renames={})
        c.blocked = {}
        c.writes = set()
        c.store = NS(async_save=AsyncMock())

        self.db = db = influx.Influx.__new__(influx.Influx)
        db.tags = {}
        db.delete_verified = AsyncMock()
        db.query = AsyncMock(side_effect=lambda sql: [[] for q in sql])
        self.enterContext(patch.object(engine.rec, "protected", AsyncMock(return_value=set())))
        self.enterContext(patch.object(engine.rec, "asyncio", NS(sleep=AsyncMock())))

    def view(self, n, sources):
        ids = ["sensor.test_" + str(i) for i in range(n)]
        v = dict(
            _identities={e: ["absent"] for e in ids},
            selected="x",
            scan="s",
            _before=datetime.now(UTC),
            _times={s: {} for s in sources},
            _db=self.db,
            status=dict(influx="ok", states="ok", stats="ok"),
            _items={e: [item(e)] for e in ids},
            _checks={},
            _suggestions={},
            active={},
            rows={
                e: dict(
                    sources=sources.copy(),
                    times={},
                    recent=False,
                    reused=False,
                    checks=[],
                    suggestions=[],
                )
                for e in ids
            },
        )
        self.c.views = {"u": v}
        return v

    async def test_late_backfill_behind_cursor(self):
        for phase in ("preflight", "verify"):
            db = MemoryDB()
            db.new.update(db.old)

            def inject(total):
                if total == 512:
                    db.old.add(3)

            keys = {}
            with self.assertRaisesRegex(ValueError, "history_changed"):
                await points.transfer(
                    db,
                    dict(item(), destination="sensor.new"),
                    phase,
                    lambda: None,
                    inject,
                    keys if phase == "verify" else None,
                )
            self.assertFalse(keys)
            self.assertFalse(db.counts["write"])

    async def test_replaced_point_same_count(self):
        db = MemoryDB()
        db.new.update(db.old)

        def inject(total):
            if total == 512:
                db.old.remove(2)
                db.old.add(3)

        with self.assertRaisesRegex(ValueError, "history_changed"):
            await points.transfer(
                db, dict(item(), destination="sensor.new"), "verify", lambda: None, inject
            )

    async def test_single_conflict_after_user_preview_writes_nothing(self):
        v = self.view(1, ["influx"])
        db = v["_db"] = MemoryDB()
        v["active"] = {"sensor.new": None}
        op = dict(item(), destination="sensor.new", mode="copy")
        op["total"], op["missing"] = await points.transfer(db, op, "preflight", lambda: None)
        db.new.add(1800)
        db.conflicts.add(1800)
        with self.assertRaises(points.Conflict):
            await self.c.apply(v, [op])
        self.assertEqual(db.new, {1800})
        self.assertFalse(db.counts["write"])
        self.c.hass.queue_task.assert_not_called()

    async def test_reject_range_fallback_for_merge(self):
        op = dict(item(), mode="cleanup", destination="sensor.new", total=1)
        with self.assertRaisesRegex(ValueError, "verify_first"):
            await self.db.delete(op, lambda: None)
        for keys, code in [
            ({}, "incomplete"),
            ({(("domain", "sensor"), ("entity_id", "other")): [100]}, "scope"),
        ]:
            with self.assertRaisesRegex(ValueError, code):
                await influx.Influx.delete_verified(self.db, op, lambda: None, keys)
        self.db.query.assert_not_called()

    async def test_second_retention_policy_blocks_exact_delete(self):
        self.db.retention = AsyncMock(return_value=["autogen", "extra"])
        keys = {(("domain", "sensor"), ("entity_id", "old")): [100]}
        with self.assertRaisesRegex(ValueError, "multi_policy"):
            await influx.Influx.delete_verified(
                self.db, dict(item(), destination="sensor.new", total=1), lambda: None, keys
            )
        self.db.query.assert_not_called()

    async def test_dense_and_wide(self):
        for dense, size in [(False, 0), (True, 0), (True, 2000000)]:
            db = MemoryDB(dense=dense)
            db.response_bytes = size
            op = dict(item(), destination="sensor.new")
            for phase in ("preflight", "copy", "verify"):
                result = await points.transfer(db, op, phase, lambda: None)
                self.assertEqual(result, (936, 0 if phase == "verify" else 936))
            self.assertTrue(db.old <= db.new)
            self.assertLess(db.counts["read"], 120 if size else 20)
            self.assertEqual(db.counts["write"], 4 if size else 2)

    async def test_dense_conflict_late(self):
        db = MemoryDB(dense=True)
        db.new.update(db.old)
        db.conflicts.add(1800)
        with self.assertRaises(points.Conflict):
            await points.transfer(
                db, dict(item(), destination="sensor.new"), "preflight", lambda: None
            )
        self.assertFalse(db.counts["write"])

    async def test_stage_counts(self):
        sources = ["stats", "influx"]
        v = self.view(56, sources)
        await self.c.plan(v, dict(mode="delete", selection=dict.fromkeys(v["rows"], sources)))
        counts = []

        def snapshot(*args, **kwargs):
            p = self.c.progress
            counts.append((p["source"], p["step"], p["steps"], p["done"], p["total"]))

        self.c.hass.async_clear_statistics.side_effect = snapshot
        self.db.delete = AsyncMock(side_effect=snapshot)
        await self.c.apply(v, v["plan"]["ops"], recorder_no_wait=True)
        self.assertEqual(
            counts,
            [("stats", 1, 2, 0, 56), ("stats", 1, 2, 32, 56)]
            + [("influx", 2, 2, i, 56) for i in range(1, 57)],
        )

    def merge_fixture(self):
        v = self.view(1, ["states", "stats", "influx"])
        old = "sensor.test_0"
        dest = old + "_new"
        v["active"] = {dest: None}
        op = dict(item(old), destination=dest, mode="verify", total=1, missing=0, check="copied")
        self.c.owner = None
        return v, old, op

    async def test_merge_confirmed_scope_and_order(self):
        v, old, op = self.merge_fixture()
        v["_items"][old].append(dict(item(old), policy="other"))
        await self.c.prepare(v, [op, dict(op, policy="other")], "verify")
        self.assertEqual(len(v["verification"]), 2)
        self.assertEqual(
            [o["source"] for o in v["plan"]["ops"]], ["influx", "influx", "states", "stats"]
        )
        body = dict(id=v["plan"]["id"], confirm=True)
        for flag in (None, False, "true"):
            with self.assertRaisesRegex(ValueError, "selection"):
                self.c.start("u", "apply", dict(body, confirm_recorder=flag))
        jobs = []
        self.c.hass.async_create_task = lambda job, name: jobs.append(job)
        events = []
        self.db.delete_verified = AsyncMock(
            side_effect=lambda o, guard, verified, progress: events.append(o["policy"])
        )
        self.c.hass.queue_task.side_effect = lambda task: events.append("states")
        self.c.hass.async_clear_statistics.side_effect = lambda *a, **kw: events.append("stats")
        with (
            patch.object(engine, "transfer", AsyncMock(return_value=(1, 0))),
            patch.object(engine.rec, "present", AsyncMock(return_value={})),
        ):
            self.c.start("u", "apply", dict(body, confirm_recorder=True))
            await jobs[0]
        self.assertEqual(events, ["autogen", "other", "states", "stats"])
        self.assertFalse(v["rows"])
        self.assertEqual(self.c.hass.async_clear_statistics.call_args.args[0], [old])
        matcher = self.c.hass.queue_task.call_args.args[0][0]
        self.assertTrue(matcher(old))
        self.assertFalse(matcher(op["destination"]))

    async def test_remaining_backfill_stops_recorder_cleanup(self):
        v, old, op = self.merge_fixture()
        await self.c.prepare(v, [op], "verify")
        self.db.query.side_effect = lambda sql: [[{"columns": ["time"], "values": [[3]]}]]
        with patch.object(engine, "transfer", AsyncMock(return_value=(1, 0))):
            with self.assertRaisesRegex(ValueError, "history_changed"):
                await self.c.apply(v, v["plan"]["ops"])
        self.assertEqual(v["results"][0]["result"], "history_changed")
        self.assertFalse(v["results"][0]["copied"])
        self.assertIn(old, self.c.settings["pairs"])
        self.c.hass.queue_task.assert_not_called()
        self.c.hass.async_clear_statistics.assert_not_called()

    async def test_merge_failure_never_submits_recorder(self):
        v, old, op = self.merge_fixture()
        await self.c.prepare(v, [op], "verify")
        self.db.delete_verified = AsyncMock(side_effect=ValueError("permission"))
        with patch.object(engine, "transfer", AsyncMock(return_value=(1, 0))):
            with self.assertRaisesRegex(ValueError, "permission"):
                await self.c.apply(v, v["plan"]["ops"])
        self.c.hass.queue_task.assert_not_called()
        self.c.hass.async_clear_statistics.assert_not_called()

    async def test_merge_copy_then_queue(self):
        v, old, op = self.merge_fixture()
        with patch.object(engine, "transfer", AsyncMock(return_value=(1, 0))):
            await self.c.apply(v, [dict(op, mode="copy", missing=1)])
            self.c.hass.queue_task.assert_not_called()
            self.c.hass.async_clear_statistics.assert_not_called()
            self.assertEqual(v["plan"]["mode"], "cleanup")
            self.assertTrue(v["plan"]["copied_now"])
            jobs = []
            self.c.hass.async_create_task = lambda job, name: jobs.append(job)
            self.c.start(
                "u",
                "apply",
                dict(
                    id=v["plan"]["id"], confirm=True, confirm_recorder=True, recorder_no_wait=True
                ),
            )
            await jobs[0]
        self.assertEqual(v["rows"][old]["queued"], ["states", "stats"])
        self.assertEqual([o["result"] for o in v["results"]], ["success", "queued", "queued"])

    async def test_merge_excludes_queued_and_protected(self):
        v, old, op = self.merge_fixture()
        v["rows"][old]["queued"] = ["states"]
        with patch.object(engine.rec, "protected", AsyncMock(return_value={old})):
            await self.c.prepare(v, [op], "verify")
        self.assertEqual(v["plan"]["already_queued"], [dict(entity=old, source="states")])
        self.assertEqual(v["plan"]["ops"][1]["skip"], "energy")
        with patch.object(engine, "transfer", AsyncMock(return_value=(1, 0))):
            await self.c.apply(v, v["plan"]["ops"])
        self.assertEqual(v["rows"][old]["sources"], ["states", "stats"])
        self.c.hass.queue_task.assert_not_called()
        self.c.hass.async_clear_statistics.assert_not_called()

    async def test_merge_incomplete_scan(self):
        v, old, op = self.merge_fixture()
        v["status"]["states"] = "connection"
        await self.c.prepare(v, [op], "verify")
        self.assertEqual(v["error"], "recorder_scan")
        self.assertNotIn("plan", v)

    async def test_batches(self):
        sources = ["states", "stats", "influx"]
        v = self.view(100, sources)
        await self.c.plan(v, dict(mode="delete", selection=dict.fromkeys(v["rows"], sources)))
        with patch.object(engine.rec, "present", AsyncMock(return_value={})):
            await self.c.apply(v, v["plan"]["ops"])
        self.assertEqual(self.db.query.await_count, 107)
        self.assertEqual(self.c.hass.queue_task.call_count, 4)
        self.assertEqual(self.c.hass.async_clear_statistics.call_count, 4)
        self.assertEqual(v["rows"], {})

    async def test_pending_recorder(self):
        v = self.view(40, ["states"])
        ops = [dict(entity=e, source="states") for e in v["rows"]]
        with patch.object(
            engine.rec, "present", AsyncMock(return_value={"sensor.test_0": 1})
        ) as read:
            with self.assertRaisesRegex(ValueError, "pending"):
                await self.c.apply(v, ops)
            self.assertEqual(read.await_args.args[-1], ["sensor.test_0"])
        self.assertEqual(self.c.hass.queue_task.call_count, 1)
        self.assertEqual(
            Counter(o["result"] for o in v["results"]), dict(success=31, pending=1, waiting=8)
        )

    async def test_slow_recorder(self):
        read = AsyncMock(side_effect=[{"sensor.test_0": 1}] * 7 + [{}])
        with patch.object(engine.rec, "present", read):
            await self.c.apply(
                self.view(1, ["states"]), [dict(entity="sensor.test_0", source="states")]
            )
        self.assertEqual(read.await_count, 8)
        self.assertEqual(self.c.hass.queue_task.call_count, 1)

    async def test_partial_delete(self):
        v = self.view(20, ["influx"])
        self.db.query.side_effect = lambda sql: (
            [[]]
            if len(sql) == 1
            else [[{"columns": ["time"], "values": [[1]]}]] + [[] for _ in sql[1:]]
        )
        with self.assertRaisesRegex(ValueError, "pending"):
            await self.c.apply(v, [item(e) for e in v["rows"]])
        self.assertEqual(
            Counter(o["result"] for o in v["results"]), dict(success=15, pending=1, waiting=4)
        )

    async def test_confirmation_and_last_conflict(self):
        v = self.view(3, ["influx"])
        ops = [
            dict(item(e), destination=e + "_new", mode="copy", missing=1, total=1)
            for e in v["rows"]
        ]
        v["active"] = {o["destination"]: None for o in ops}
        with patch.object(engine, "transfer", AsyncMock(return_value=(1, 0))):
            await self.c.apply(v, ops)
        self.assertEqual(v["plan"]["mode"], "cleanup")
        self.assertNotIn("results", v)
        self.db.query.assert_not_called()
        with patch.object(
            engine, "transfer", AsyncMock(side_effect=[(1, 0), ValueError("collision")])
        ):
            with self.assertRaisesRegex(ValueError, "collision"):
                await self.c.apply(v, v["plan"]["ops"])
        self.db.query.assert_not_called()

    async def test_lazy_dates(self):
        v = self.view(1, ["influx"])
        key = next(iter(v["rows"]))
        v.update(
            _first={},
            _last={key: 100},
            _measures={"sensor.new": ["state"]},
            _suggestions={key: ["sensor.new"]},
            cutoff="2026-01-01",
            needs_match=True,
        )
        self.db.policies = ["autogen"]
        self.db.query.side_effect = lambda sql: [[{"columns": ["time"], "values": [[10]]}]]
        await self.c.match_times(v)
        self.assertFalse(v["needs_match"])
        self.assertEqual(v["rows"][key]["checks"], ["sensor.new"])

    async def test_changed_source_blocks_delete(self):
        v = self.view(1, ["influx"])
        op = dict(item("sensor.test_0"), destination="sensor.new", mode="cleanup", total=2)
        v["active"] = {"sensor.new": None}
        with patch.object(engine, "transfer", AsyncMock(return_value=(3, 0))):
            with self.assertRaisesRegex(ValueError, "changed"):
                await self.c.apply(v, [op])
        self.db.query.assert_not_called()

    async def test_verified_delete_order(self):
        v = self.view(3, ["influx"])
        ops = [dict(item(e), destination=e + "_new", mode="cleanup", total=1) for e in v["rows"]]
        v["active"] = {o["destination"]: None for o in ops}
        events = []

        async def verify(db, op, phase, *args):
            events.append((phase, op["entity"]))
            return 1, 0

        async def delete(op, guard, verified, progress):
            events.append(("delete", op["entity"]))

        self.db.delete_verified = delete
        with patch.object(engine, "transfer", verify):
            await self.c.apply(v, ops)
        self.assertEqual({e for phase, e in events[:3]}, set(o["entity"] for o in ops))
        for i, (phase, e) in enumerate(events):
            if phase == "delete":
                self.assertEqual(events[i - 1], ("verify", e))
        self.assertEqual(len(events), 8)

    async def test_cancel_during_recorder_wait(self):
        def stop():
            if self.c.hass.queue_task.called:
                raise ValueError("cancelled")

        with self.assertRaisesRegex(ValueError, "cancelled"):
            await engine.rec.purge(
                self.c.hass, "states", ["sensor.test_0"], datetime.now(UTC), stop, Mock()
            )
        self.c.hass.queue_task.assert_called_once()

    async def test_no_wait_mixed_batch(self):
        sources = ["states", "stats", "influx"]
        v = self.view(33, sources)
        await self.c.plan(v, dict(mode="delete", selection=dict.fromkeys(v["rows"], sources)))
        with patch.object(engine.rec, "present", AsyncMock()) as poll:
            await self.c.apply(v, v["plan"]["ops"], recorder_no_wait=True)
            poll.assert_not_awaited()
        self.assertEqual(self.c.hass.queue_task.call_count, 2)
        self.assertEqual(self.c.hass.async_clear_statistics.call_count, 2)
        self.assertEqual(self.db.query.await_count, 36)
        self.assertEqual(Counter(o["result"] for o in v["results"]), dict(queued=66, success=33))
        row = v["rows"]["sensor.test_0"]
        self.assertEqual(row["queued"], ["states", "stats"])
        self.assertEqual(row["sources"], row["queued"])
        with self.assertRaisesRegex(ValueError, "pending"):
            await self.c.plan(v, dict(mode="delete", selection={"sensor.test_0": ["states"]}))

    async def test_no_wait_is_explicit_and_scoped(self):
        self.c.owner = None
        for source, flag in (("states", "false"), ("influx", True)):
            v = self.view(1, [source])
            await self.c.plan(v, dict(mode="delete", selection={"sensor.test_0": [source]}))
            with self.assertRaisesRegex(ValueError, "selection"):
                self.c.start(
                    "u", "apply", dict(id=v["plan"]["id"], confirm=True, recorder_no_wait=flag)
                )
            self.assertIn("plan", v)

    async def test_no_wait_protected(self):
        v = self.view(1, ["stats"])
        with patch.object(engine.rec, "protected", AsyncMock(return_value={"sensor.test_0"})):
            with self.assertRaisesRegex(ValueError, "energy"):
                await self.c.apply(
                    v, [dict(entity="sensor.test_0", source="stats")], recorder_no_wait=True
                )
        self.c.hass.async_clear_statistics.assert_not_called()
        self.assertNotIn("_queued", v)

    async def test_no_wait_apply_command(self):
        for flag in (True, False):
            self.c.owner = None
            self.c.hass.async_create_task = lambda job, name: jobs.append(job)
            jobs = []
            v = self.view(1, ["states"])
            await self.c.plan(v, dict(mode="delete", selection={"sensor.test_0": ["states"]}))
            body = dict(id=v["plan"]["id"], confirm=True)
            if flag:
                body["recorder_no_wait"] = True
            with patch.object(engine.rec, "present", AsyncMock(return_value={})) as poll:
                self.c.start("u", "apply", body)
                await jobs[0]
                self.assertEqual(poll.await_count, int(not flag))
            self.assertEqual(v["results"][0]["result"], "queued" if flag else "success")

    def queued_fixture(self):
        v = self.view(1, ["states", "stats"])
        self.c.identity = Mock(return_value=["absent"])
        self.c.hass.is_running = True
        before = v["_before"].isoformat()
        self.c.settings["requests"] = {
            k: dict(
                entity="sensor.test_0",
                source=k,
                cutoff=before,
                submitted=before,
                attempts=1,
                database="local",
                identity=["absent"],
            )
            for k in ("states", "stats")
        }
        return v

    async def test_old_cutoff_newer_history_per_source(self):
        v = self.queued_fixture()
        v["status"] = {"states": "ok", "stats": "ok"}
        v["_times"] = {
            k: {"sensor.test_0": v["_before"].timestamp() * 1000 + 10000}
            for k in ("states", "stats")
        }
        with patch.object(
            engine.rec, "present", AsyncMock(side_effect=[{}, {"sensor.test_0": 1}])
        ) as read:
            self.assertEqual(await engine.queue.verify(self.c, ["states", "stats"], v), {"states"})
            self.assertEqual(read.await_args.args[2], v["_before"])
        self.assertEqual(list(engine.queue.jobs(self.c)), ["stats"])

    async def test_partial_read_or_different_db_keeps_jobs(self):
        v = self.queued_fixture()
        v["status"] = {"states": "connection", "stats": "ok"}
        engine.queue.jobs(self.c)["stats"]["database"] = "other"
        self.assertFalse(await engine.queue.verify(self.c, ["states", "stats"], v))
        self.assertEqual(len(engine.queue.jobs(self.c)), 2)

    async def test_retry_uses_fixed_range_and_rotates_ids(self):
        v = self.queued_fixture()
        req = dict(ids=["states"], confirm=True)
        with patch.object(engine.rec, "present", AsyncMock(return_value={"sensor.test_0": 1})):
            await engine.queue.handle(self.c, v, "retry_jobs", req)
            with self.assertRaisesRegex(ValueError, "selection"):
                await engine.queue.handle(self.c, v, "retry_jobs", req)
        job = next(j for j in engine.queue.jobs(self.c).values() if j["source"] == "states")
        self.assertEqual(job["attempts"], 2)
        self.assertEqual(self.c.hass.queue_task.call_args.args[0][1], v["_before"])
        self.c.hass.queue_task.assert_called_once()

    async def test_retry_blocks_reactivation_and_forget_is_metadata_only(self):
        v = self.queued_fixture()
        self.c.identity.return_value = None
        req = dict(ids=["states", "stats"], confirm=True)
        with patch.object(engine.rec, "present", AsyncMock(return_value={"sensor.test_0": 1})):
            with self.assertRaisesRegex(ValueError, "changed"):
                await engine.queue.handle(self.c, v, "retry_jobs", req)
        await engine.queue.handle(self.c, v, "forget_jobs", req)
        self.assertFalse(engine.queue.jobs(self.c))
        self.c.hass.queue_task.assert_not_called()
        self.c.hass.async_clear_statistics.assert_not_called()

    async def test_recorder_only_never_touches_influx(self):
        self.c.availability = "absent"
        self.c.views = {}
        self.c.revision = 0
        self.c.changes = {}
        self.c.hass.is_running = True
        self.c.hass.states = Mock()
        self.c.owner = None
        v = {}
        with (
            patch.object(engine, "dt_util", NS(utcnow=lambda: datetime.now(UTC))),
            patch.object(engine.rec, "present", AsyncMock(return_value={})),
            patch.object(engine, "Influx", side_effect=AssertionError),
            patch.object(engine, "rank", side_effect=AssertionError),
        ):
            await self.c.scan(v)
        self.c.hass.states.async_all.assert_not_called()
        self.assertEqual(v["status"], {"states": "ok", "stats": "ok"})
        for action in ("match", "recheck", "plan"):
            with self.assertRaisesRegex(ValueError, "selection"):
                self.c.start("u", action, dict(mode="verify"))
        v = self.view(1, ["states", "influx"])
        with self.assertRaisesRegex(ValueError, "selection"):
            await self.c.plan(
                v, dict(mode="delete", selection={"sensor.test_0": ["states", "influx"]})
            )
        self.c.hass.queue_task.assert_not_called()
        self.db.query.assert_not_called()

    async def test_real_guard_reactivation_between_batches(self):
        c = self.c
        v = self.view(33, ["states"])
        v["_mark"] = 0
        c.changes = {}
        c.hass.is_running = True
        c.identity = Mock(return_value=["absent"])
        c.guard = engine.Cleaner.guard.__get__(c)
        await c.plan(v, dict(mode="delete", selection=dict.fromkeys(v["rows"], ["states"])))

        def reactivate(task):
            c.changes["sensor.test_32"] = 1

        c.hass.queue_task.side_effect = reactivate
        with self.assertRaisesRegex(ValueError, "changed"):
            await c.apply(v, v["plan"]["ops"], recorder_no_wait=True)
        self.assertEqual(len(engine.queue.jobs(c)), 32)
        c.hass.queue_task.assert_called_once()
        self.assertTrue(c.settings["interrupted"])

    async def test_admin_lock_disconnect_and_no_replay(self):
        c = self.c
        v = self.view(1, ["states"])
        c.owner = None
        await c.plan(v, dict(mode="delete", selection={"sensor.test_0": ["states"]}))
        c.views["second"] = {"scan": "prior", "plan": dict(v["plan"])}
        body = dict(id=v["plan"]["id"], confirm=True, recorder_no_wait=True)
        jobs = []
        c.hass.async_create_task = lambda job, name: jobs.append(job)
        c.start("u", "apply", body)
        self.assertTrue(c.state("u", brief=True)["mine"])
        self.assertEqual(c.state("second", brief=True)["progress"], {})
        with self.assertRaisesRegex(ValueError, "busy"):
            c.start("second", "apply", body)
        c.start("second", "cancel", {})
        self.assertFalse(c.cancel)
        # Task completion does not depend on a tab polling the server.
        await jobs[0]
        self.assertNotIn("scan", c.views["second"])
        for user in ("u", "second"):
            with self.assertRaisesRegex(ValueError, "expired"):
                c.start(user, "apply", body)
        c.hass.queue_task.assert_called_once()

    async def test_scan_invalidates_stale_admin_results_after_verification(self):
        c = self.c
        v = self.queued_fixture()
        c.views["second"] = {"scan": "previous", "plan": {"id": "stale"}}
        c.availability = "absent"
        c.revision = 0
        c.changes = {}
        with (
            patch.object(engine, "dt_util", NS(utcnow=lambda: datetime.now(UTC))),
            patch.object(engine.rec, "present", AsyncMock(return_value={})),
        ):
            await c.scan(v)
        self.assertFalse(engine.queue.jobs(c))
        self.assertNotIn("plan", c.views["second"])
        self.assertNotIn("scan", c.views["second"])
        self.assertIn("scan", v)


class Compatibility(unittest.TestCase):
    def test_require_compatible(self):
        with patch.dict(
            sys.modules, stubs | {"homeassistant.const": NS(MAJOR_VERSION=2026, MINOR_VERSION=11)}
        ):
            check = importlib.import_module(PKG + ".recorder_io").require_compatible
            inst = NS(
                engine=NS(dialect=NS(name="mysql", is_mariadb=True)),
                async_clear_statistics=lambda start_time, end_time: None,
            )
            check(inst, "stats")
            for name in ("mysql", "postgresql", "mariadb", "other"):
                inst.engine.dialect = NS(name=name)
                with self.assertRaisesRegex(ValueError, "incompatible"):
                    check(inst, "stats")
            inst.engine.dialect = NS(name="sqlite")
            inst.async_clear_statistics = lambda: None
            for source in ("stats", "states", "unknown"):
                with self.assertRaisesRegex(ValueError, "incompatible"):
                    check(inst, source)
