# History Cleaner for Home Assistant

🌐 **README language** · 🇬🇧 **English (EN)** · [🇵🇱 Polski (PL)](README.pl.md)

[Compatibility](#compatibility) · [Contributing](CONTRIBUTING.md) · [MIT](LICENSE)

Find history left by disabled entities and IDs missing from Home Assistant. Review individual states and statistics before deciding what to keep. InfluxDB is optional. **A scan never deletes data.**

I built this for my own home and share it in case it helps yours. I maintain it in my spare time, without guaranteed updates or response times. If Core covers the same needs, I may recommend switching to it. — Lompi

I used AI to help write the code, tests and documentation. [Development tools and credits](docs/credits.md)

![Cleanup with example entities in a Recorder-only installation](docs/overview-en.png)

## Before you start

**1.0.0-beta.1 is a test build.** HACS installation has not been verified yet. Use an isolated installation first. You need a Home Assistant administrator account. Make a separate backup of every affected database, including external databases. Keep it off the host and test that you can restore it. There is no undo button.

## Install

- **Manual ZIP** — verify the supplied checksum with `sha256sum -c history-cleaner-1.0.0-beta.1.zip.sha256`. Extract into the Home Assistant configuration directory. Check for `custom_components/history_cleaner/manifest.json` next to your other integration folders.
- **HACS pilot after publication** — in HACS, open Custom repositories, add `https://github.com/lompi/ha-history-cleaner` as **Integration** and select the pre-release when available. Stop if the expected version is missing. This is separate from the default catalog.
- Restart Core. Under **Settings → Devices & services → Add integration**, search for **History Cleaner**. Open the administrator panel from the sidebar. No separate app or YAML entry is required.
- To switch from manual installation, finish outstanding jobs, back up configuration and storage, move the manual folder outside `custom_components`, download through HACS and restart. Keep the existing configuration entry. Verify scope, ignored IDs and pending requests before continuing.

## First five minutes

1. Scan history. **Missing from HA** can mean a rename, removal or a temporarily missing integration. **Disabled** means the entity is still registered. Investigate recent entries and reused IDs.
2. Ignore IDs you want to keep. This hides them for all administrators. You can restore them to the list later.
3. Pick one source for one disposable ID. Column headers select a page. Filters may hide earlier selections. Check the preview and cutoff, then cancel your first preview.
4. Only confirm a deletion when the scope is correct. Scan again. Requests submitted without waiting remain pending until checked. Closing the browser does not cancel them.

| Selection | Example | What disappears |
| --- | --- | --- |
| States | A window opened at 08:15 | Individual state changes. Saved statistics remain. |
| Statistics | Hourly temperature or accumulated energy | Short- and long-term summaries. Charts can show gaps. Statistics linked to Energy or of uncertain Energy use are protected. |
| InfluxDB | A point used by Grafana | Matching data in the selected database and tag scope. Recorder is separate. |

![Preview before deleting a single state history](docs/preview-en.png)

The entity, device and automations remain. The preview limits deletion to older history. Statistics use the start of the scan hour. Removing history may take time and may not immediately reduce file size.

## After a rename

**Only InfluxDB 1.x points are copied. Any Recorder states or statistics you also approve for deletion are lost from Recorder. An InfluxDB copy cannot restore them.**

Select the detected HA InfluxDB connection. For a shared database choose a unique installation tag present throughout the relevant history. If unsure, choose preview only or skip. This uses the credentials configured in HA. Reading requires read access. Copying and deletion also require write access.

In Combine, compare the old ID (for example `sensor.lab_temp`) with the current one (`sensor.lab_temperature`). Check the device yourself. A suggestion or overlapping timestamps cannot prove identity. Copy missing points, verify them and either keep the original or review the separate deletion request. After a conflict or interruption, compare again before retrying. Never delete on the strength of the suggestion alone.

Pause historical imports, corrections and restores affecting either ID until the operation finishes. Each confirmation starts a fresh comparison. A conflict found during this check prevents the copy from starting. A later interruption can leave a partial copy. Rescan and compare before retrying.

After a merge, InfluxDB cleanup targets individual verified timestamps and tag sets. It requires a single matching retention policy. Large histories can take longer. If points remain, Recorder cleanup stops. InfluxDB reads and writes are separate requests, so another writer replacing an existing point at the same timestamp between checks and a write can still cause data loss. Keep a tested backup.

## Compatibility

- Minimum Core 2026.11.0. Tested on 2026.11.0, 2026.11.3, 2026.12.0 and 2026.12.2 with SQLite and MariaDB 11.4, with and without InfluxDB 1.8.10. Other releases can change internal Recorder APIs.
- MySQL and PostgreSQL are blocked. InfluxDB 2.x and 3.x are outside scope. If InfluxDB rejects retention-policy-qualified deletion, the fallback requires exactly one matching policy.
- Tested terminal logic uses simulated apps. **Real HA OS index repair and backup recovery are still unverified.** See [recovery](docs/recovery.md).

## If something goes wrong

- **Incomplete scan** — check the failing source, Core version, permissions and integration logs. An unavailable source is not an empty database. Reconfigure if HA detects a changed InfluxDB connection.
- **Pending** — rescan after Recorder finishes. Check retained data before retrying. A request can still be running.
- **Delete rejected** — check write privileges and database scope. For mixed index types, leave deletion paused and read [recovery](docs/recovery.md).
- **Unexpected deletion** — stop further operations, preserve backups and restore the affected database from a tested copy. Rolling back the integration cannot restore history.

Report bugs in English or Polish with anonymous examples. Keep credentials and database files private. See [Security](SECURITY.md) for sensitive reports.
