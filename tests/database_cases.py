"""Integration boundaries against disposable databases in the internal Compose network."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import patch


async def statistics_case(ha, rec):
    from homeassistant.components.recorder.db_schema import (
        Statistics,
        StatisticsMeta,
        StatisticsShortTerm,
    )
    from sqlalchemy import select

    from custom_components.history_cleaner import recorder_io as io

    stop = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    times = [stop.timestamp() + i for i in (-3600, 0, 3600)]

    def fixture():
        with rec.get_session() as s:
            for name in ("sensor.history_lab", "sensor.keep_lab"):
                meta = StatisticsMeta(statistic_id=name, source="recorder")
                s.add(meta)
                s.flush()
                for table in (Statistics, StatisticsShortTerm):
                    for t in times:
                        s.add(table(metadata_id=meta.id, start_ts=t, mean=5.0))
            s.commit()

    def verify():
        with rec.get_session() as s:
            for table in (Statistics, StatisticsShortTerm):
                for name, expected in [
                    ("sensor.history_lab", times[1:]),
                    ("sensor.keep_lab", times),
                ]:
                    result = list(
                        s.scalars(
                            select(table.start_ts)
                            .join(StatisticsMeta)
                            .where(StatisticsMeta.statistic_id == name)
                            .order_by(table.start_ts)
                        )
                    )
                    assert result == expected, (name, table, result, expected)

    await rec.async_add_executor_job(fixture)
    assert "sensor.history_lab" in await io.present(ha, "stats", stop)
    await io.purge(ha, "stats", ["sensor.history_lab"], stop, lambda: None, lambda n: None)
    await rec.async_block_till_done()
    await rec.async_add_executor_job(verify)
    print("PASS real Recorder statistics boundary", rec.engine.dialect.name, flush=True)


async def influx_case(ha):
    from custom_components.history_cleaner import influx as module
    from custom_components.history_cleaner.copy_points import transfer

    entry = NS(entry_id="fixture", data=dict(host="influx", database="lab"))
    op = dict(
        entity="sensor.old",
        destination="sensor.new",
        policy="autogen",
        measurement="state",
        cutoff="2026-01-01T00:00:00Z",
    )
    with patch.object(module, "entries", return_value={"fixture": entry}):
        db = module.Influx(ha, entry, {"instance": "a"}, lambda: None)
        t = 1767225600000000000
        await db.write(
            "autogen",
            [
                f"state,domain=sensor,entity_id=old,instance={tag} value={i}i {t + i}"
                for tag in "ab"
                for i in [-1, 0, 1]
            ],
        )
        assert "sensor.old" in await db.index()
        await db.write(
            "autogen",
            [
                f"state,domain=sensor,entity_id=new,instance=a value=-1i {t - 1}",
                f"state,domain=sensor,entity_id=other,instance=a value=33i {t}",
            ],
        )
        assert await transfer(db, op, "preflight", db.check) == (2, 1)
        for dest, phase, err in [
            ("sensor.new", "verify", "incomplete"),
            ("sensor.other", "preflight", "collision"),
        ]:
            try:
                await transfer(db, dict(op, destination=dest), phase, db.check)
            except ValueError as exc:
                assert str(exc) == err, repr(exc)
            else:
                raise AssertionError("Unexpected successful verification")
        print("PASS real partial copy and conflict")
        assert await transfer(db, op, "copy", db.check) == (2, 1)
        assert await transfer(db, op, "verify", db.check) == (2, 0)
        assert await transfer(db, op, "copy", db.check) == (2, 0)
        verified = {}
        op["total"] = 2
        assert await transfer(db, op, "verify", db.check, verified=verified) == (2, 0)
        await db.write(
            "autogen",
            [
                f"state,domain=sensor,entity_id=old,instance=a value=-2i {t - 2}",
                f"state,domain=sensor,entity_id=old,instance=a,lane=second value=9i {t}",
            ],
        )
        await db.delete_verified(op, db.check, verified)
        (left,) = await db.query(["SELECT value FROM state WHERE lane='second'"])
        assert left[0]["values"] == [[t, 9]], left
        print("PASS preserved concurrent series")
        for tag, name, expected in [
            ("a", "old", [-2, 1]),
            ("a", "new", [-1, 0]),
            ("b", "old", [-1, 0, 1]),
        ]:
            (result,) = await db.query(
                [
                    f"""SELECT value FROM state WHERE "instance"='{tag}' AND "entity_id"='{name}' AND lane=''"""
                ]
            )
            assert result[0]["values"] == [[t + i, i] for i in expected], result
        # Exercise paging, dense target-only points and an edit after verification.
        large = dict(op, entity="sensor.long", destination="sensor.long_new", total=936)
        await db.write(
            "autogen",
            [
                f"state,domain=sensor,entity_id=long,instance=a value={i}i {t - 10000 + i * 4}"
                for i in range(936)
            ],
        )
        await db.write(
            "autogen",
            [
                f"state,domain=sensor,entity_id=long_new,instance=a value=1i {t - 9999 + i * 4}"
                for i in range(936)
            ],
        )
        assert await transfer(db, large, "copy", db.check) == (936, 936)
        keys = {}
        assert await transfer(db, large, "verify", db.check, verified=keys) == (936, 0)

        async def change(value):
            await db.write(
                "autogen",
                [f"state,domain=sensor,entity_id=long,instance=a value={value}i {t - 10000}"],
            )

        await change(999)
        try:
            await db.delete_verified(large, db.check, keys)
        except ValueError as exc:
            assert str(exc) == "history_changed"
        else:
            raise AssertionError("A changed value must block delete")
        await change(0)
        from time import monotonic

        started = monotonic()
        await db.delete_verified(large, db.check, keys)
        print(
            "PASS exact cleanup of 936 points",
            round(monotonic() - started, 2),
            "seconds",
            flush=True,
        )
        assert not (await db.query(["SELECT value FROM state WHERE entity_id='long'"]))[0]
        (saved,) = await db.query(["SELECT count(value) FROM state WHERE entity_id='long_new'"])
        assert saved[0]["values"][0][1] == 1872
        ordinary = {k: v for k, v in op.items() if k not in ("destination", "total")}
        await db.delete(ordinary, db.check)
        (left,) = await db.query(["SELECT value FROM state WHERE instance='a' AND entity_id='old'"])
        assert left[0]["values"] == [[t + 1, 1]], left
        await db.query(['CREATE RETENTION POLICY "extra" ON "lab" DURATION INF REPLICATION 1'])
        try:
            await db.delete(ordinary, db.check)
        except ValueError as exc:
            assert str(exc) == "multi_policy"
        else:
            raise AssertionError("Multiple policies should prevent deletion")
        print(
            "PASS real InfluxDB, copy, repeat, verification, DELETE, time and tag scope", flush=True
        )


async def state_boundary(ha, rec):
    from homeassistant.components.recorder.db_schema import States, StatesMeta
    from sqlalchemy import select

    from custom_components.history_cleaner import recorder_io as io

    old, control = "sensor.hc_boundary", "sensor.hc_control"
    for name in (old, control):
        ha.states.async_set(name, "before")
    await ha.async_block_till_done()
    await rec.async_block_till_done()
    cutoff = datetime.now(UTC)
    ha.states.async_set(old, "after")
    await ha.async_block_till_done()
    await rec.async_block_till_done()
    assert old in await io.present(ha, "states", cutoff)
    await io.purge(ha, "states", [old], cutoff, lambda: None, lambda _: None)

    def remaining():
        with rec.get_session() as s:
            return set(
                s.execute(
                    select(StatesMeta.entity_id, States.state)
                    .join(StatesMeta, States.metadata_id == StatesMeta.metadata_id)
                    .where(StatesMeta.entity_id.in_([old, control]))
                )
            )

    rows = await rec.async_add_executor_job(remaining)
    assert rows == {(old, "after"), (control, "before")}, rows
    print("PASS state cutoff and control", flush=True)
