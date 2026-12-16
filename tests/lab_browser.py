"""Optional screenshots of the disposable test instance, using its local test owner."""

import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ORIGIN = "http://127.0.0.1:18971"


def capture(token, folder, repairs):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", chromium_sandbox=True)
        page = browser.new_page(viewport={"width": 1340, "height": 920}, locale="pl-PL")
        page.on("pageerror", lambda e: print("BROWSER", str(e)[:160], flush=True))
        page.route(
            "**/*",
            lambda route: (
                route.continue_() if route.request.url.startswith(ORIGIN + "/") else route.abort()
            ),
        )
        modules = []
        if not repairs:

            def stale_once(route):
                modules.append(route.request.url)
                if len(modules) == 1:
                    response = route.fetch()
                    route.fulfill(
                        response=response,
                        body=response.text().replace(
                            "const panelVersion =", 'const panelVersion = "previous" ||'
                        ),
                    )
                else:
                    route.continue_()

            page.route("**/history_cleaner_files/panel.js?*", stale_once)
        data = dict(
            access_token=token,
            token_type="Bearer",
            expires_in=1800,
            expires=int(time.time() * 1000) + 1800000,
            hassUrl=ORIGIN,
            clientId=ORIGIN + "/",
        )
        page.add_init_script(
            "if(location.origin==="
            + json.dumps(ORIGIN)
            + "){localStorage.setItem('hassTokens',JSON.stringify("
            + json.dumps(data)
            + "));localStorage.setItem('selectedLanguage','pl')}"
        )
        page.goto(
            ORIGIN + ("/config/repairs" if repairs else "/history-cleaner"),
            wait_until="domcontentloaded",
        )
        page.wait_for_timeout(2400)
        if not repairs:
            button = page.locator("history-cleaner-panel #scan")
            button.wait_for(timeout=6000)
            assert len(modules) == 2 and all("v=1.0.0-beta.1" in url for url in modules), modules
            assert "v=1.0.0-beta.1" in page.locator("history-cleaner-panel link").get_attribute(
                "href"
            )
            print("PASS automatic reload from stale panel", flush=True)
            if button.count():
                button.click(timeout=3000)
                page.wait_for_timeout(1500)
        if repairs:
            page.get_by_text("Skonfiguruj obsługę InfluxDB", exact=True).first.wait_for(
                timeout=4000
            )
        else:
            assert not page.locator("history-cleaner-panel [data-mode=combine]").count()
            assert page.locator("history-cleaner-panel tbody tr").count() >= 2
        name = "naprawa" if repairs else "recorder-ha"
        page.screenshot(path=str(Path(folder) / (name + "-1.0.0-beta.1.png")))
        print(
            "LAB",
            name,
            page.url.split("?")[0],
            page.locator("history-cleaner-panel").count(),
            flush=True,
        )
        if not repairs:
            panel = page.locator("history-cleaner-panel")
            assert panel.locator(".sourceStatus > b + .connection.good").count() == 1
            panel.locator("#gotIt").click(timeout=3000)
            panel.locator('th.source .info[data-tip="tip_states"]').click(timeout=3000)
            assert (
                panel.locator("#tip:popover-open").count()
                and not panel.locator("[data-all]:checked").count()
            )
            page.screenshot(path=str(Path(folder) / "tooltip-ha-1.0.0-beta.1.png"))
            page.keyboard.press("Escape")
            for entity in ("sensor.temperatura_biuro", "binary_sensor.okno_kuchnia"):
                panel.locator(f'[data-id="{entity}"][data-source="states"]').check(timeout=3500)
            panel.locator("#preview").click(timeout=4000)
            panel.locator("#confirm").wait_for(timeout=5000)
            page.screenshot(path=str(Path(folder) / "review-ha-1.0.0-beta.1.png"))
            panel.locator("#confirm").check(timeout=5000)
            panel.locator("#apply").click(timeout=3000)
            panel.locator("#backList").wait_for(timeout=10000)
            assert "2" in panel.locator("#outcome h2").inner_text()
            panel.locator("#backList").click()
            panel.locator(".blank.clean").wait_for(timeout=3000)
            assert not panel.locator("nav,table,.filterBox").count()
            page.screenshot(path=str(Path(folder) / "clean-ha-1.0.0-beta.1.png"))
            print("PASS UI fixture cleanup and empty state", flush=True)
        browser.close()
