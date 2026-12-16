"""Start separate HA processes over the same temporary config before and after upgrade."""

import asyncio
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from aiohttp import web
from core10 import DOMAIN, ISSUE, influx
from homeassistant import bootstrap, runner
from homeassistant.helpers import issue_registry as ir


async def run(path, phase):
    influx.deleted = influx.reject = False
    server = web.Application()
    server.router.add_route("*", "/{tail:.*}", influx)
    api = web.AppRunner(server)
    await api.setup()
    await web.TCPSite(api, "127.0.0.1", 18974).start()
    ha = await bootstrap.async_setup_hass(runner.RuntimeConfig(path, skip_pip=True))
    assert ha and not ha.config.recovery_mode
    await ha.async_start()
    try:
        ce = ha.config_entries
        if phase == "old":
            f = ce.flow
            r = await f.async_init("influxdb", context={"source": "user"})
            r = await f.async_configure(r["flow_id"], {"next_step_id": "configure_v1"})
            r = await f.async_configure(
                r["flow_id"],
                {"url": "http://127.0.0.1:18974", "database": "lab", "verify_ssl": False},
            )
            key = r["result"].entry_id
            await ha.async_block_till_done()
            r = await f.async_init(DOMAIN, context={"source": "user"})
            for body in [{"entry": key}, {"mode": "private"}, {}]:
                r = await f.async_configure(r["flow_id"], body)
            await ha.async_block_till_done()
        (entry,) = ce.async_entries(DOMAIN)
        c = entry.runtime_data
        assert c.settings["scope"]["mode"] == "private"
        if phase == "old":
            c.settings["ignored"].append("sensor.old_ignored")
            c.settings["pairs"]["sensor.past"] = dict(
                destination="sensor.current", id=None, scope=c.settings["scope"]
            )
            await c.store.async_save(c.settings)
            ha.states.async_set("sensor.backup_check", "42")
            await ha.async_block_till_done()
        else:
            assert not ir.async_get(ha).async_get_issue(DOMAIN, ISSUE)
            assert c.availability == "ready"
            assert "sensor.old_ignored" in c.settings["ignored"]
            assert c.settings["pairs"]["sensor.past"]["destination"] == "sensor.current"
            assert len(c.state("lab")["jobs"]) == (1 if phase in ("restart", "recovered") else 0)
            if phase == "rollback":
                return
            if phase == "recovered":
                assert c.state("lab")["interrupted"] and not c.owner
                assert not c.views.get("lab", {}).get("plan")
                await c.scan({})
                assert not c.state("lab")["interrupted"] and not c.state("lab")["jobs"]
                print("PASS interrupted request verified after Core restart", flush=True)
                return
            if phase == "restart":
                assert c.state("lab")["write_verified"]
                await c.scan({})
                assert not c.state("lab")["jobs"]
                from homeassistant.components import recorder

                from custom_components.history_cleaner import recorder_io as rec_io

                entity = "sensor.lab_interrupted"
                ha.states.async_set(entity, "1")
                await ha.async_block_till_done()
                ha.states.async_remove(entity)
                await ha.async_block_till_done()
                await recorder.get_instance(ha).async_block_till_done()
                v = c.views.setdefault("lab", {})
                await c.scan(v)
                await c.plan(v, dict(mode="delete", selection={entity: ["states"]}))
                with patch.object(rec_io, "present", side_effect=asyncio.CancelledError):
                    try:
                        await c.apply(v, v["plan"]["ops"])
                    except asyncio.CancelledError:
                        assert c.state("lab")["interrupted"] and c.state("lab")["jobs"]
                    else:
                        raise AssertionError("Expected interrupted verification")
                await recorder.get_instance(ha).async_block_till_done()
            else:
                ha.states.async_set("sensor.lab_restart", "1")
                await ha.async_block_till_done()
                ha.states.async_remove("sensor.lab_restart")
                await ha.async_block_till_done()
                from homeassistant.components import recorder

                await recorder.get_instance(ha).async_block_till_done()
                v = c.views.setdefault("lab", {})
                await c.scan(v)
                await c.plan(
                    v,
                    dict(
                        mode="delete",
                        selection={
                            "sensor.lab_orphan": ["influx"],
                            "sensor.lab_restart": ["states"],
                        },
                    ),
                )
                await c.apply(v, v["plan"]["ops"], recorder_no_wait=True)
                assert c.state("lab")["write_verified"] and c.state("lab")["jobs"]
        print("PASS", phase, flush=True)
    finally:
        await ha.async_stop(force=True)
        await api.cleanup()


if __name__ == "__main__":
    if sys.argv[1] == "--phase":
        with asyncio.Runner(loop_factory=runner.create_event_loop) as loop:
            loop.run(run(sys.argv[2], sys.argv[3]))
    else:
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as backup:
            cfg = Path(root) / "configuration.yaml"
            cfg.write_text(
                "homeassistant:\n  name: Lab\n  latitude: 0\n  longitude: 0\n  elevation: 0\n  unit_system: metric\n  time_zone: UTC\n  country: PL\nhttp:\n  server_host: 127.0.0.1\n  server_port: 18973\nfrontend:\nrecorder:\n  commit_interval: 0\nrepairs:\n"
            )
            for phase, archive in zip(
                ("old", "new", "restart", "recovered"), [sys.argv[1], sys.argv[2], None, None]
            ):
                if archive:
                    with ZipFile(archive) as z:
                        z.extractall(root)
                subprocess.run(
                    [sys.executable, __file__, "--phase", root, phase], check=True, timeout=45
                )

                if phase == "old":
                    shutil.copytree(root, Path(backup) / "snapshot")
            restored = Path(backup) / "restored"
            shutil.copytree(Path(backup) / "snapshot", restored)
            with sqlite3.connect(restored / "home-assistant_v2.db") as db:
                assert (
                    db.execute(
                        "SELECT COUNT(*) FROM states JOIN states_meta USING(metadata_id) WHERE states_meta.entity_id='sensor.backup_check' AND state='42'"
                    ).fetchone()[0]
                    > 0
                )
            subprocess.run(
                [sys.executable, __file__, "--phase", str(restored), "rollback"],
                check=True,
                timeout=60,
            )
            print("PASS restored SQLite and old installation")
