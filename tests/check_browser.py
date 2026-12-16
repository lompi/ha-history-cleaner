"""Offline smoke tests for the unpacked panel in a fresh Chromium profile."""

import sys
import tempfile
from pathlib import Path
from shutil import copyfile
from zipfile import ZipFile

from playwright.sync_api import sync_playwright

target = Path(sys.argv[1])
with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    with ZipFile(target) as package:
        package.extractall(tmp)
    root = Path(tmp) / "tests"
    root.mkdir()
    (root.parent / "custom_components/history_cleaner/ui/translations/zz.json").write_text(
        '{"scan":"Demo scan"}'
    )
    browser = pw.chromium.launch(
        channel="chrome", args=["--allow-file-access-from-files"], chromium_sandbox=True
    )
    failed = []
    for name in ("panel", "recorder", "ux11", "ux12", "locale"):
        path = root / (name + ".html")
        copyfile(Path(__file__).with_name(path.name), path)
        for lang in ["pl", "en"] if name not in ("panel", "locale") else ["pl"]:
            for width, height in [(1280, 900), (390, 844)]:
                page = browser.new_page(viewport={"width": width, "height": height}, offline=True)
                page.on("pageerror", lambda e: print(e))
                page.on(
                    "console",
                    lambda msg: (
                        print(width, msg.text, flush=True) if msg.text.startswith("BENCH") else None
                    ),
                )
                page.goto(
                    path.as_uri()
                    + "?view="
                    + ("combine" if name == "recorder" else "delete")
                    + "&lang="
                    + lang
                )
                page.wait_for_function("document.title!=='WAIT'", timeout=24000)
                title = page.title()
                print(name, lang, width, title, flush=True)
                if title != "PASS":
                    failed.append(title)
                    print(page.locator("body").inner_text()[-450:])
                elif name == "recorder":
                    if width == 1280:
                        page.set_viewport_size({"width": 1280, "height": 1600})
                        page.locator("main").screenshot(
                            path=str(target.parent / f"overview-{lang}.png")
                        )
                    page.screenshot(
                        path=str(
                            target.parent
                            / f"recorder-{lang}-{target.stem.split('-')[-1]}-{width}.png"
                        )
                    )
                if name == "recorder" and width == 1280 and title == "PASS":
                    page.locator("[data-all=states]").click()
                    page.evaluate(
                        """() => {const panel=document.querySelector("history-cleaner-panel");panel.data.plan={mode:"delete",ops:[{entity:"sensor.lab_4",source:"states",cutoff:panel.data.cutoff}],recent:["sensor.lab_4"]};panel.review();panel.shadowRoot.querySelector(".scopeDetails").open=true;}"""
                    )
                    page.locator("#work").screenshot(
                        path=str(target.parent / f"preview-{lang}.png")
                    )
                if name == "panel" and title == "PASS":
                    page.goto(path.as_uri() + "?view=delete&layout=1#preview")
                    page.wait_for_function("document.title==='PREVIEW'", timeout=24000)
                    page.screenshot(
                        path=str(target.parent / f"panel-{target.stem.split('-')[-1]}-{width}.png")
                    )
                page.close()
    browser.close()
    assert not failed, failed
