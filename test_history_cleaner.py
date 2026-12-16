"""Regression cases for the standalone integration, without importing HA Core."""

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).parent / "custom_components" / "history_cleaner"


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


matching = module("matching")
points = module("copy_points")


class HistoryCleanerTests(unittest.TestCase):
    def test_incompatible_pairs(self):
        for left, right in [
            ("rx", "tx"),
            ("voltage_l1", "voltage_l2"),
            ("power", "energy"),
            ("temperature", "apparent_temperature"),
            ("energy_total", "energy_today"),
        ]:
            self.assertFalse(matching.compatible("sensor.room_" + left, "sensor.room_" + right))
        self.assertFalse(matching.compatible("sensor.room_temp", "binary_sensor.room_temp"))

    def test_network_name_is_not_enough(self):
        old = "sensor.vps_example_org_vethabc0003_rx"
        candidates = {
            "sensor.vps_example_org_eth0_tx": "tx",
            "sensor.vps_example_org_vethabc0004_rx": "rx",
        }
        measures = {e: {"MB/s"} for e in [old, *candidates]}
        self.assertEqual(matching.rank([old], candidates, {}, measures)[old], [list(candidates)[1]])

    def test_registry_identity_survives_chain(self):
        active = {"sensor.office_temperature": "key"}
        old = {"sensor.a_temp": "key", "sensor.b_temp": "key"}
        self.assertEqual(matching.rank(old, active, old, {}), {e: list(active) for e in old})

    def test_unknown_suffix_and_units(self):
        for kind in ("temperature", "opaque"):
            old, new = "sensor.labeast_" + kind, "sensor.labeast2_" + kind
            measures = {old: {"°C"}, new: {"°F" if kind == "temperature" else "°C"}}
            self.assertFalse(matching.rank([old], {new: None}, {}, measures).get(old))

    def test_metadata(self):
        self.assertFalse(
            matching.metadata_compatible({"device_class_str": "energy"}, {"device_class": "power"})
        )
        self.assertFalse(
            matching.metadata_compatible(
                {"unit_of_measurement": "kW"}, {"unit_of_measurement": "W"}
            )
        )
        self.assertTrue(matching.metadata_compatible({}, {"device_class": "humidity"}))

    def test_nanoseconds(self):
        t = 1797100000123456789
        series = [
            {"tags": {"room": "a"}, "columns": ["time", "val"], "values": [[t, 2], [t + 1, 3]]}
        ]
        self.assertEqual(len(points.records(series)), 2)
        with self.assertRaises(ValueError):
            points.records(series + series)

    def test_field_types(self):
        self.assertEqual(points.literal(1, "float"), "1.0")
        self.assertEqual(points.literal(1, "integer"), "1i")
        self.assertEqual(points.literal(False, "boolean"), "false")
        with self.assertRaises(ValueError):
            points.literal("bad\nline", "string")


class DiagnosisTests(unittest.TestCase):
    def test_mixed_indexes_are_not_permission_failure(self):
        classify = module("errors").classify
        self.assertEqual(
            classify(
                200, "cannot delete data. DB contains shards using both inmem and tsi1 indexes."
            ),
            "mixed_indexes",
        )
        self.assertEqual(classify(403, "not authorized"), "permission")
        self.assertEqual(classify(200, "unexpected response"), "influx_error")


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def test_group_rename(self):
        old = "binary_sensor.labwest_allwindows"
        dest = "binary_sensor.labwest_grupa_allwindows"
        active = {
            dest: None,
            "binary_sensor.labeast_grupa_allwindows": None,
            "sensor.labwest_grupa_allwindows": None,
        }
        for measures in ({e: {"state"} for e in [old, *active]}, {e: {e} for e in [old, *active]}):
            self.assertEqual(matching.rank([old], active, {}, measures)[old], [dest])

    async def test_preflight_does_not_write(self):
        from unittest.mock import AsyncMock, patch

        db = AsyncMock()
        pages = [
            {"next": 22, "lines": ["missing"], "count": 3},
            {"next": 24, "lines": [], "count": 2},
            {"next": None, "lines": []},
        ]
        with patch.object(points, "copy_page", side_effect=pages):
            self.assertEqual(await points.transfer(db, {}, "preflight", lambda: None), (5, 1))
        with patch.object(points, "copy_page", side_effect=pages):
            with self.assertRaisesRegex(ValueError, "incomplete"):
                await points.transfer(db, {}, "verify", lambda: None)
        with patch.object(points, "copy_page", return_value=pages[-1]):
            with self.assertRaisesRegex(ValueError, "changed"):
                await points.transfer(db, {}, "verify", lambda: None)
        db.write.assert_not_awaited()


class GuidedMergeTests(unittest.TestCase):
    full = {"check": "copied", "total": 180, "missing": 0}
    partial = {"check": "incomplete", "total": 180, "missing": 179}
    empty = {"check": "missing", "total": 180, "missing": 180}

    def test_batch_never_deletes_partially_verified_data(self):
        for blocked in (True, False):
            for check in (self.partial, self.empty):
                self.assertEqual(points.next_step([self.full, check], blocked), "copy")
            self.assertIsNone(points.next_step([self.full, {"check": "collision"}], blocked))

    def test_requires_positive_verification_and_no_block(self):
        self.assertEqual(points.next_step([self.full], False), "cleanup")
        self.assertIsNone(points.next_step([self.full], True))
        for checks in (
            [],
            [{}],
            [{"check": "copied", "total": 0, "missing": 0}],
            [self.partial, {}],
        ):
            self.assertIsNone(points.next_step(checks, False))

    def test_conflict_time_keeps_nanoseconds(self):
        error = points.Conflict(1797100000123456789)
        self.assertEqual(str(error), "collision")
        self.assertEqual(error.stamp, 1797100000123456789)


overview = module("overview")


class OverviewTests(unittest.TestCase):
    def stats(self, *types):
        return [
            {"name": "shard", "tags": {"database": "home", "id": str(i), "indexType": kind}}
            for i, kind in enumerate(types, 1)
        ]

    shards = [{"columns": ["id", "database"], "values": [[1, "home"], [2, "home"], [3, "other"]]}]

    def test_only_complete_uniform_diagnostics_clear_block(self):
        for kind in ("tsi1", "inmem"):
            self.assertEqual(
                overview.classify_indexes("home", self.stats(kind, kind), self.shards), kind
            )
            self.assertEqual(
                overview.classify_indexes("home", self.stats(kind), self.shards), "unknown"
            )
        self.assertEqual(overview.classify_indexes("home", [], []), "unknown")
        self.assertEqual(
            overview.classify_indexes("home", self.stats("tsi1", "other"), self.shards), "unknown"
        )

    def test_mixed_and_unrelated_index(self):
        stats = self.stats("inmem", "tsi1")
        self.assertEqual(overview.classify_indexes("home", stats, self.shards), "mixed")
        stats[0]["tags"]["database"] = "other"
        self.assertEqual(overview.classify_indexes("home", stats, self.shards), "unknown")

    def test_recent_in_any_source_and_boundary(self):
        row = {"times": {"stats": 1, "influx": 100, "states": 2}}
        overview.activity(row, overview.RECENT_MS + 100)
        self.assertTrue(row["recent"])
        del row["times"]["influx"]
        overview.activity(row, overview.RECENT_MS + 100)
        self.assertEqual(row["last"], 2)
        self.assertFalse(row["recent"])

    def test_missing_time_is_protected(self):
        row = {"times": {}}
        overview.activity(row, 0)
        self.assertTrue(row["recent"])
