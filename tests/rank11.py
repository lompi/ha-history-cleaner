"""Measure suggestion matching separately from DB access using synthetic registry data."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from time import perf_counter

spec = spec_from_file_location(
    "matching", Path(__file__).parents[1] / "custom_components/history_cleaner/matching.py"
)
matching = module_from_spec(spec)
spec.loader.exec_module(matching)
for n in (1000, 5000, 10000):
    old = [f"binary_sensor.room_{i}_okna" for i in range(n)]
    new = [e.replace("_okna", "_grupa_okna") for e in old]
    measures = {e: {"state"} for e in old + new}
    active = dict.fromkeys(new)
    start = perf_counter()
    pairs = matching.rank(old, active, {}, measures)
    elapsed = perf_counter() - start
    assert all(pairs.get(a) == [b] for a, b in zip(old, new, strict=True))
    print("group", n, round(elapsed * 1000), "ms")
    # Same scale with multiple common measurement types and registry evidence.
    old = [f"sensor.room_{i}_temperature" for i in range(n)]
    new = [e.replace("_temperature", "_temp") for e in old]
    active = {e: str(i) for i, e in enumerate(new)}
    history = {e: str(i) for i, e in enumerate(old)}
    start = perf_counter()
    pairs = matching.rank(old, active, history, {})
    elapsed = perf_counter() - start
    assert all(pairs.get(a) == [b] for a, b in zip(old, new, strict=True))
    print("registry", n, round(elapsed * 1000), "ms")
