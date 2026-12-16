# Changelog

## 1.0.0-beta.1

First public beta candidate. Try a read-only scan on a test installation first.

- Review missing and disabled IDs, ignore entries and track pending Recorder requests.
- Select states, statistics and optional InfluxDB 1.x history separately.
- Compare and copy InfluxDB history after a rename, verify and approve deletion separately.
- English and Polish setup, panel and terminal instructions. Minimum Core 2026.11.0.

- Recheck the entire selection before copying and detect backfilled samples behind the paging cursor.
- Delete verified InfluxDB points by tag set and nanosecond timestamp after a merge. Stop before Recorder cleanup if the recheck fails. Pause concurrent historical updates.
- Refresh the panel and language assets after a same-version rebuild.

**Back up every database before deleting.** Recorder history is never copied by Combine. HA OS index repair remains experimental. Distribution through HACS awaits validation.
