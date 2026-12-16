"""Install a temporary third dictionary without changing the shipped archive."""

from pathlib import Path
import tempfile
import subprocess
import shutil
import os
import json

with tempfile.TemporaryDirectory() as tmp:
    dest = Path(tmp)
    for name in ("tools", "tests", "custom_components"):
        shutil.copytree(name, dest / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("compose.yaml", "hacs.json"):
        shutil.copy(name, dest)
    base = dest / "custom_components/history_cleaner"
    version = json.loads((base / "manifest.json").read_bytes())["version"]
    (base / "translations/de.json").write_text(
        '{"config":{"step":{"recorder":{"title":"Lokaler Test"}}}}'
    )
    (base / "ui/translations/de.json").write_text('{"title":"Lokaler Test","scan":"Testlauf"}')
    subprocess.run(["python3", "tools/release.py", version], cwd=dest, check=True)
    subprocess.run(
        ["timeout", "360", "bash", "tools/lab.sh"],
        cwd=dest,
        env=dict(os.environ, MODE="locale", DB="sqlite", INFLUX="off", HA="2026.11.0"),
        check=True,
    )
