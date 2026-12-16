"""Bounded InfluxQL reads and verified writes using the HA connection."""

import json
import logging
import ssl
from functools import partial
from time import monotonic

from aiohttp import BasicAuth, ClientTimeout
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .errors import classify
from .overview import classify_indexes

_LOGGER = logging.getLogger(__name__)


def quote(value):
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def string(value):
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def target(tags, entity, policy, measurement, cutoff):
    domain, name = entity.split(".", 1)
    filters = dict(tags, domain=domain, entity_id=name)
    conditions = [f"{quote(k)} = {string(v)}" for k, v in filters.items()]
    conditions.append(f"time <= {string(cutoff)}")
    prefix = quote(policy) + "." if policy else ""
    return f"FROM {prefix}{quote(measurement)} WHERE " + " AND ".join(conditions)


def chunks(seq, size=16):
    for i in range(0, len(seq), size):
        yield seq[i : i + size]


def entries(hass):
    return {
        e.entry_id: e
        for e in hass.config_entries.async_entries("influxdb")
        if e.state.value == "loaded" and str(e.data.get("api_version", "1")) == "1"
    }


class Influx:
    def __init__(self, hass, entry, tags, checkpoint):
        self.requests = self.response_bytes = 0
        self.entry = entry
        self.data = d = entry.data
        self.tags = tags
        self.checkpoint = checkpoint
        self.hass = hass
        host = d.get("host", "localhost")
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        scheme = "https" if d.get("ssl") else "http"
        path = (d.get("path") or "").strip("/")
        self.url = f"{scheme}://{host}:{d.get('port') or 8086}" + ("/" + path if path else "")
        self.db = d.get("database", "home_assistant")
        self.auth = BasicAuth(d["username"], d.get("password") or "") if d.get("username") else None
        self.session = async_get_clientsession(hass, verify_ssl=d.get("verify_ssl", True))
        self.context = None
        self.policies = []
        self.types = {}
        self.metadata = {}

    def check(self):
        self.checkpoint()
        current = entries(self.hass).get(self.entry.entry_id)
        if current is not self.entry or current.data != self.data:
            raise ValueError("changed")

    async def request(self, route, data, params=None, *, diagnostics=False):
        if (
            self.context is None
            and self.data.get("verify_ssl", True)
            and self.data.get("ssl_ca_cert")
        ):
            self.context = await self.hass.async_add_executor_job(
                partial(ssl.create_default_context, cafile=self.data["ssl_ca_cert"])
            )
        self.check()
        self.requests += 1
        started = monotonic()
        async with self.session.post(
            self.url + route,
            data=data,
            params=params,
            auth=self.auth,
            ssl=self.context if self.context else True,
            timeout=ClientTimeout(total=8 if diagnostics else 100, connect=6),
            allow_redirects=False,
        ) as response:
            raw = await response.read()
            self.response_bytes = len(raw)
            _LOGGER.debug(
                "InfluxDB %s HTTP %s %.2fs", route, response.status, monotonic() - started
            )
            if response.status != (204 if route == "/write" else 200):
                if diagnostics:
                    return {}
                self.error(raw.decode(errors="replace"), response.status)
            if route == "/query":
                return await self.hass.async_add_executor_job(json.loads, raw)

    def error(self, detail, status=200):
        text = str(detail)[:1000]
        if self.data.get("password"):
            text = text.replace(self.data["password"], "***")
        if status == 400 and "error parsing query: retention policy not supported" in text.lower():
            raise ValueError("qualified_delete_unsupported")
        _LOGGER.error("InfluxDB HTTP %s: %s", status, classify(status, text))
        raise ValueError(classify(status, text))

    async def query(self, statements):
        response = await self.request(
            "/query", {"db": self.db, "epoch": "ns", "q": ";".join(statements)}
        )
        results = response.get("results", [])
        if len(results) != len(statements):
            self.error(response.get("error", "Incomplete response"))
        for i, result in enumerate(results):
            if "error" in result:
                self.error(result["error"])
            if (
                result.get("statement_id") != i
                or result.get("partial")
                or any(s.get("partial") for s in result.get("series", []))
            ):
                self.error("Incomplete series")
        return [r.get("series", []) for r in results]

    async def index_status(self):
        # SHOW STATS and SHOW SHARDS may require admin. Only retain a status.
        try:
            response = await self.request(
                "/query",
                {"db": self.db, "q": "SHOW STATS FOR 'shard';SHOW SHARDS"},
                diagnostics=True,
            )
            results = response.get("results", [])
            if len(results) != 2 or any(
                r.get("statement_id") != i
                or r.get("error")
                or r.get("partial")
                or any(s.get("partial") for s in r.get("series", []))
                for i, r in enumerate(results)
            ):
                return "unknown"
            return classify_indexes(self.db, *(r.get("series", []) for r in results))
        except Exception:
            self.check()
            _LOGGER.debug("Optional shard diagnostics unavailable", exc_info=True)
            return "unknown"

    async def retention(self):
        (policies,) = await self.query(["SHOW RETENTION POLICIES ON " + quote(self.db)])
        return [row[s["columns"].index("name")] for s in policies for row in s["values"]]

    async def index(self):
        db = quote(self.db)
        self.policies = await self.retention()
        if not self.policies:
            raise ValueError("permission")

        def statement(key, tags):
            where = " AND ".join(f"{quote(k)}::tag = {string(v)}" for k, v in tags.items())
            return f"SHOW TAG VALUES ON {db} WITH KEY = {quote(key)}" + (
                " WHERE " + where if where else ""
            )

        def values(series):
            for s in series:
                idx = s["columns"].index("value")
                for row in s["values"]:
                    yield s["name"], row[idx]

        domains = sorted(
            {v for _, v in values((await self.query([statement("domain", self.tags)]))[0])}
        )
        measurements = {}
        for group in chunks(domains):
            results = await self.query(
                [statement("entity_id", dict(self.tags, domain=d)) for d in group]
            )
            for domain, series in zip(group, results, strict=True):
                for measurement, name in values(series):
                    measurements.setdefault(domain + "." + name, set()).add(measurement)
        return measurements

    def clause(self, item):
        return target(
            self.tags, item["entity"], item["policy"], item["measurement"], item["cutoff"]
        )

    async def edges(self, items, order):
        # Keep the original integer timestamps inside Python (JS numbers round ns).
        for group in chunks(items):
            results = await self.query(
                [f"SELECT *::field {self.clause(i)} ORDER BY time {order} LIMIT 1" for i in group]
            )
            for item, series in zip(group, results, strict=True):
                for s in series:
                    for row in s["values"]:
                        if order == "DESC":
                            fields = dict(zip(s["columns"], row, strict=True))
                            self.metadata.setdefault(item["entity"], []).append(
                                {
                                    k: fields[k]
                                    for k in (
                                        "device_class",
                                        "state_class",
                                        "unit_of_measurement",
                                        "device_class_str",
                                        "state_class_str",
                                        "unit_of_measurement_str",
                                    )
                                    if fields.get(k)
                                }
                            )
                        yield item, row[s["columns"].index("time")]

    async def delete_verified(self, item, guard, verified, progress=None):
        """Remove only exact, matched keys. Never fall back to a range for merges."""
        from .copy_points import records

        if (
            not item.get("destination")
            or not verified
            or sum(map(len, verified.values())) != item["total"]
        ):
            raise ValueError("incomplete")
        old, new = item["entity"], item["destination"]
        measured = item["measurement"]
        dest_measure = new if old == measured else measured
        domain, entity_id = old.split(".", 1)
        required = dict(self.tags, domain=domain, entity_id=entity_id)
        if (
            old == new
            or not new.startswith(domain + ".")
            or any(not required.items() <= dict(tags).items() for tags in verified)
        ):
            raise ValueError("scope")
        removed = 0
        for pairs, stamps in verified.items():
            first = 0
            while first < len(stamps):
                batch = stamps[first : first + 64]
                guard()
                # 1.8 cannot qualify DELETE with a retention policy.
                if await self.retention() != [item["policy"]]:
                    raise ValueError("multi_policy")
                (series,) = await self.query(
                    ["SHOW TAG KEYS FROM " + quote(item["policy"]) + "." + quote(measured)]
                )
                keys = {row[s["columns"].index("tagKey")] for s in series for row in s["values"]}
                tags = dict(pairs)
                if not tags.keys() <= keys or "time" in keys:
                    raise ValueError("history_changed")
                # Match absent optional tags as well as populated ones.
                exact = {k: tags.get(k, "") for k in sorted(keys)}
                clause = target(exact, old, None, measured, item["cutoff"])
                destination = target(exact, new, None, dest_measure, item["cutoff"])
                bounds = f" AND time >= {batch[0]} AND time <= {batch[-1]} GROUP BY * ORDER BY time ASC LIMIT 65"
                # A long series can change during earlier DELETE batches. Recheck
                # each small slice immediately before submitting its point keys.
                source, target_rows = await self.query(
                    ["SELECT *::field " + q + bounds for q in (clause, destination)]
                )
                left = records(source)
                right = records(target_rows)
                dest_tags = tuple(sorted(dict(tags, entity_id=new.split(".", 1)[1]).items()))
                if set(left) != {(stamp, pairs) for stamp in batch}:
                    raise ValueError("history_changed")
                # Dense destination series can fill the page. Advance only
                # through the portion of the destination actually returned.
                if len(right) >= 65:
                    last = max((t for t, k in right if k == dest_tags), default=batch[0] - 1)
                    batch = [t for t in batch if t <= last]
                    if not batch:
                        raise ValueError("history_changed")
                for stamp in batch:
                    values = left[stamp, pairs]
                    other = right.get((stamp, dest_tags))
                    if (
                        not values
                        or values != other
                        or any(type(v) is not type(other[k]) for k, v in values.items())
                    ):
                        raise ValueError("history_changed")
                guard()
                await self.query([f"DELETE {clause} AND time = {stamp}" for stamp in batch])
                first += len(batch)
                removed += len(batch)
                if progress:
                    progress(removed)

    async def delete(self, item, guard):
        """Submit one precise DELETE. The engine verifies the group before continuing."""
        if item.get("destination") or item.get("mode") == "cleanup":
            raise ValueError("verify_first")
        try:
            if not getattr(self, "unqualified_only", False):
                try:
                    await self.query(["DELETE " + self.clause(item)])
                    return
                except ValueError as exc:
                    if str(exc) != "qualified_delete_unsupported":
                        raise
                    self.unqualified_only = True
            # InfluxDB 1.8 rejects an RP-qualified DELETE. Never broaden
            # the scope across policies. Re-check the actual DB at write time.
            if await self.retention() != [item["policy"]]:
                raise ValueError("multi_policy")
            self.check()
            guard()
            await self.query(
                [
                    "DELETE "
                    + target(self.tags, item["entity"], None, item["measurement"], item["cutoff"])
                ]
            )
        except Exception:
            _LOGGER.warning(
                "DELETE failed for %s / %s / %s",
                item["entity"],
                item["policy"],
                item["measurement"],
            )
            raise

    async def write(self, policy, lines):
        await self.request(
            "/write", "\n".join(lines).encode(), {"db": self.db, "rp": policy, "precision": "ns"}
        )
