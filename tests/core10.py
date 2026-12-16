"""Run a release ZIP with standalone HA Core, temporary SQLite and loopback HTTP."""

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import tempfile
from zipfile import ZipFile

from aiohttp import web
from homeassistant import bootstrap, runner
from homeassistant.components import recorder
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.helpers import issue_registry as ir

if "--no-browser" not in sys.argv and __name__ == "__main__":
    from lab_browser import capture

ORIGIN = "http://127.0.0.1:18971"
DOMAIN = "history_cleaner"
ISSUE = "configure_influx"


async def influx(request):
    if request.path == "/query":
        data = await request.post()
        query = data.get("q", request.query.get("q", ""))
        if query.startswith("SHOW TAG KEYS"):
            return web.json_response(
                {
                    "results": [
                        {
                            "statement_id": 0,
                            "series": [{"columns": ["tagKey"], "values": [["instance"]]}],
                        }
                    ]
                }
            )
        if query.startswith("SHOW TAG VALUES"):
            values = {"instance": "demo", "domain": "sensor", "entity_id": "lab_orphan"}
            key = next(k for k in values if "KEY = " + chr(34) + k + chr(34) in query)
            return web.json_response(
                {
                    "results": [
                        {
                            "statement_id": 0,
                            "series": [
                                {
                                    "name": "state",
                                    "columns": ["key", "value"],
                                    "values": [[key, values[key]]],
                                }
                            ],
                        }
                    ]
                }
            )
        if query.startswith("DELETE "):
            assert "lab_orphan" in query and "time <=" in query
            if influx.reject:
                return web.Response(status=403)
            influx.deleted = True
        if query.startswith("SELECT ") and not influx.deleted:
            return web.json_response(
                {
                    "results": [
                        {
                            "statement_id": 0,
                            "series": [
                                {
                                    "name": "state",
                                    "columns": ["time", "value"],
                                    "values": [[1700000000000000000, 1]],
                                }
                            ],
                        }
                    ]
                }
            )
        if query.startswith("SHOW RETENTION"):
            return web.json_response(
                {
                    "results": [
                        {
                            "statement_id": 0,
                            "series": [{"columns": ["name"], "values": [["autogen"]]}],
                        }
                    ]
                }
            )
        return web.json_response(
            {"results": [{"statement_id": i} for i, _ in enumerate(query.split(";"))]}
        )
    return web.Response(status=204, headers={"X-Influxdb-Version": "1.8.10"})


async def run(path):
    ha = await bootstrap.async_setup_hass(runner.RuntimeConfig(str(path), skip_pip=True))
    assert ha and not ha.config.recovery_mode
    await ha.async_start()
    influx.reject = influx.deleted = False
    server = web.Application()
    server.router.add_route("*", "/{tail:.*}", influx)
    api = web.AppRunner(server)
    await api.setup()
    await web.TCPSite(api, "127.0.0.1", 0).start()
    try:
        user = await ha.auth.async_create_user("Lab", group_ids=["system-admin"], local_only=True)
        # Simulate the completed initial wizard in this temporary in-memory test fixture.
        ha.data["onboarding"].onboarded = True
        from homeassistant.components.http import async_get_and_load_store

        http_store = await async_get_and_load_store(ha)
        if http_store.pending:
            await http_store.async_promote_pending()
        refresh = await ha.auth.async_create_refresh_token(user, client_id=ORIGIN + "/")
        token = ha.auth.async_create_access_token(refresh)
        screenshots = Path(sys.argv[1]).resolve().parent
        ce = ha.config_entries
        flow = ce.flow
        r = await flow.async_init(DOMAIN, context={"source": "user"})
        assert r.get("step_id") == "recorder", r
        r = await flow.async_configure(r["flow_id"], {})
        await ha.async_block_till_done()
        entry = r["result"]
        assert entry.state.value == "loaded", entry.state
        from custom_components.history_cleaner import asset_id

        expected = await ha.async_add_executor_job(asset_id)
        assert len(expected) == 12 and entry.runtime_data.panel_version.endswith(
            ".build-" + expected
        )
        if "--locale" in sys.argv:
            from homeassistant.helpers.translation import async_get_translations
            from custom_components.history_cleaner.config_flow import ui_text

            titles = await async_get_translations(ha, "de", "config", {DOMAIN})
            assert "Lokaler Test" in titles.values(), list(titles)[:5]
            words = await ui_text(
                NS(config=NS(language="de-AT"), async_add_executor_job=ha.async_add_executor_job)
            )
            assert words["scan"] == "Testlauf" and words["warningTitle"].startswith("WARNING")
            print("PASS third language and regional fallback")
        from custom_components.history_cleaner import command
        from homeassistant.exceptions import Unauthorized

        try:
            command(ha, NS(user=NS(is_admin=False)), {"id": 1, "action": "apply", "body": {}})
        except Unauthorized:
            print("PASS denied non-admin command")
        else:
            raise AssertionError("Expected admin guard")

        def issue():
            return ir.async_get(ha).async_get_issue(DOMAIN, ISSUE)

        c = entry.runtime_data
        assert not issue() and c.availability == "absent"
        view = {}
        await c.scan(view)
        if "--negative" in sys.argv:
            assert view["status"] == dict(states="incompatible", stats="incompatible"), view[
                "status"
            ]
            print("PASS older Core blocked")
            return
        assert view["status"] == dict(states="ok", stats="ok"), view["status"]
        if "--smoke" in sys.argv:
            print("PASS setup and scan")
            return
        assert await ce.async_reload(entry.entry_id)
        c = entry.runtime_data
        lab = "sensor.hc_lab_retired"
        ha.states.async_set(lab, "1")
        await ha.async_block_till_done()
        ha.states.async_remove(lab)
        await ha.async_block_till_done()
        rec = recorder.get_instance(ha)
        await rec.async_block_till_done()
        v = c.views.setdefault("lab", {})
        await c.scan(v)
        assert lab in v["rows"], v["rows"].keys()
        await c.plan(v, dict(mode="delete", selection={lab: ["states"]}))
        await c.apply(v, v["plan"]["ops"], recorder_no_wait=True)
        assert len(c.state("lab")["jobs"]) == 1
        await rec.async_block_till_done()
        assert await ce.async_reload(entry.entry_id)
        c = entry.runtime_data
        assert len(c.state("lab")["jobs"]) == 1
        for _ in range(20):
            await c.scan(v := {})
            if not c.state("lab")["jobs"] and lab not in v["rows"]:
                break
            await asyncio.sleep(0.2)
        assert not c.state("lab")["jobs"] and lab not in v["rows"], (
            v["status"],
            v["rows"],
            c.state("lab")["jobs"],
        )
        print("PASS isolated state purge, queued storage across reload and reconciliation")
        print("PASS Recorder wizard, scan and reload", flush=True)
        from database_cases import influx_case, statistics_case

        await statistics_case(ha, rec)
        from database_cases import state_boundary

        await state_boundary(ha, rec)
        if os.getenv("HC_INFLUX") == "v1":
            await influx_case(ha)
        if os.getenv("HC_INFLUX") == "off":
            return
        if "--no-browser" not in sys.argv:
            for fixture in ("sensor.temperatura_biuro", "binary_sensor.okno_kuchnia"):
                ha.states.async_set(fixture, "1")
                await ha.async_block_till_done()
                ha.states.async_remove(fixture)
                await ha.async_block_till_done()
            await rec.async_block_till_done()
            await ha.async_add_executor_job(capture, token, screenshots, False)
        r = await flow.async_init("influxdb", context={"source": "user"})
        r = await flow.async_configure(r["flow_id"], {"next_step_id": "configure_v1"})
        r = await flow.async_configure(
            r["flow_id"],
            {
                "url": f"http://127.0.0.1:{api.addresses[0][1]}",
                "database": "lab",
                "verify_ssl": False,
            },
        )
        assert r["type"] == "create_entry", r
        db = r["result"]
        await ha.async_block_till_done()
        assert issue(), db.state
        if "--no-browser" not in sys.argv:
            await ha.async_add_executor_job(capture, token, screenshots, True)
        manager = repairs_flow_manager(ha)

        async def repair():
            return await manager.async_init(DOMAIN, context={"issue_id": ISSUE})

        r = await repair()
        assert r["step_id"] == "sources", r
        manager.async_abort(r["flow_id"])
        assert issue()
        r = await repair()
        r = await manager.async_configure(r["flow_id"], {"entry": db.entry_id})
        r = await manager.async_configure(r["flow_id"], {"mode": "preview"})
        assert r.get("step_id") == "confirm", r
        await manager.async_configure(r["flow_id"], {})
        await ha.async_block_till_done()
        assert not issue() and entry.runtime_data.availability == "ready"
        await entry.runtime_data.scan(view := {})
        assert view["status"]["influx"] == "preview", view["status"]
        print("PASS add, cancel repair, configure preview, rescan", flush=True)

        async def options(mode):
            wizard = ce.options
            r = await wizard.async_init(entry.entry_id)
            r = await wizard.async_configure(r["flow_id"], {"entry": db.entry_id})
            r = await wizard.async_configure(r["flow_id"], {"mode": mode})
            if mode == "shared":
                r = await wizard.async_configure(r["flow_id"], {"key": "instance"})
                r = await wizard.async_configure(r["flow_id"], {"value": "demo"})
            assert r["step_id"] == "confirm", r
            await wizard.async_configure(r["flow_id"], {})
            await ha.async_block_till_done()

        await options("shared")
        assert entry.runtime_data.settings["scope"]["tags"] == {"instance": "demo"}
        await options("off")
        assert entry.runtime_data.availability == "skipped" and not issue()
        assert await ce.async_reload(entry.entry_id)
        assert entry.runtime_data.availability == "skipped" and not issue()
        await options("private")
        assert entry.runtime_data.availability == "ready"

        async def delete_trial():
            c = entry.runtime_data
            v = c.views.setdefault("lab", {})
            await c.scan(v)
            await c.plan(v, dict(mode="delete", selection={"sensor.lab_orphan": ["influx"]}))
            await c.apply(v, v["plan"]["ops"])

        await delete_trial()
        assert entry.runtime_data.state("lab")["write_verified"]
        assert await ce.async_reload(entry.entry_id)
        assert entry.runtime_data.state("lab")["write_verified"]
        influx.deleted = False
        influx.reject = True
        try:
            await delete_trial()
        except ValueError as exc:
            assert str(exc) == "permission", exc
        else:
            raise AssertionError("Expected simulated permission denial")
        assert not entry.runtime_data.state("lab")["write_verified"]
        assert await ce.async_reload(entry.entry_id)
        assert not entry.runtime_data.state("lab")["write_verified"]
        print(
            "PASS shared scope, successful DELETE, reload, simulated 403 restores help", flush=True
        )
        from custom_components.history_cleaner.discovery import detect

        other = NS(entry_id="other", data={"api_version": "1"}, state=db.state)
        fake = NS(config_entries=NS(async_entries=lambda _: [other, db]))
        assert detect(fake, entry.runtime_data.settings["scope"]) == ("ready", db)
        assert detect(fake, {}) == ("setup", None)
        other.data["api_version"] = "2"
        fake.config_entries.async_entries = lambda _: [other]
        assert detect(fake, {}) == ("unsupported", None)
        print("PASS synthetic multiple entries and unsupported version")
        await ce.async_unload(db.entry_id)
        await ha.async_block_till_done()
        assert entry.runtime_data.availability == "unavailable" and not issue()
        await ce.async_setup(db.entry_id)
        await ha.async_block_till_done()
        assert entry.runtime_data.availability == "ready"
        c = entry.runtime_data
        v = c.views.setdefault("lab", {})
        await c.scan(v)
        await c.plan(v, dict(mode="delete", selection={"sensor.lab_orphan": ["influx"]}))
        plan_id = v["plan"]["id"]
        ce.async_update_entry(db, data={**db.data, "database": "changed"})
        await ha.async_block_till_done()
        assert issue() and entry.runtime_data.availability == "setup"
        try:
            c.start("lab", "apply", {"id": plan_id, "confirm": True})
        except ValueError as exc:
            assert str(exc) == "expired"
        else:
            raise AssertionError("Stale plan accepted")
        print("PASS skip, reenable, outage, recovery, changed database", flush=True)
        await ce.async_remove(db.entry_id)
        await ha.async_block_till_done()
        assert not issue() and entry.runtime_data.availability == "absent"
        print("PASS removal", flush=True)
    finally:
        await ha.async_stop(force=True)
        await api.cleanup()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        path = Path(root)
        with ZipFile(sys.argv[1]) as z:
            z.extractall(root)
        (path / "configuration.yaml").write_text(
            "homeassistant:\n  name: Lab\n  language: pl\n  latitude: 0\n  longitude: 0\n  elevation: 0\n  unit_system: metric\n  time_zone: UTC\n  country: PL\nhttp:\n  server_host: 127.0.0.1\n  server_port: 18971\nfrontend:\nrecorder:\n  commit_interval: 0\nrepairs:\n"
        )
        if os.getenv("HC_DB") == "mariadb":
            cfg = path / "configuration.yaml"
            url = "mysql://lab:" + os.environ["HC_PASS"] + "@maria/lab?charset=utf8mb4"
            cfg.write_text(
                cfg.read_text().replace("recorder:\n", "recorder:\n  db_url: " + url + "\n")
            )
        with asyncio.Runner(loop_factory=runner.create_event_loop) as loop:
            loop.run(run(path))
