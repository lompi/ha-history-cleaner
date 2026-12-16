"""Run isolated Core tests, using at most two local workers."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from itertools import product

matrix = json.loads(Path("tests/matrix.json").read_bytes())
latest = matrix["latest"]
pairs = [("sqlite", "off"), ("mariadb", "v1")]
versions = [matrix["minimum"], latest]
if sys.argv[1] == "release":
    versions = [v for v in matrix["images"] if v != matrix["negative"]]
    pairs = list(product(("sqlite", "mariadb"), ("off", "v1")))
cases = [(v, d, i, "full") for v in versions for d, i in pairs]
cases.append((latest, "sqlite", "off", "upgrade"))
if sys.argv[1] == "release":
    cases.append((matrix["negative"], "sqlite", "off", "negative"))


def run(case):
    version, db, influx, mode = case
    label = f"make test-core HA={version} DB={db} INFLUX={influx} MODE={mode}"
    print(label, flush=True)
    env = dict(os.environ, HA=version, DB=db, INFLUX=influx, MODE=mode)
    env.pop("RUN_ID", None)
    r = subprocess.run(["timeout", "--kill-after=45", "360", "bash", "tools/lab.sh"], env=env)
    print("FAILED" if r.returncode else "PASS", label, flush=True)
    return r.returncode


with ThreadPoolExecutor(max_workers=2) as pool:
    sys.exit(int(any(list(pool.map(run, cases)))))
