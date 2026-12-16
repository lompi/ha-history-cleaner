"""Generate pasteable terminal blocks. Translation values never become shell code."""

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
src = root / "tools"
base = src / "terminal"
out = root / "custom_components/history_cleaner/ui"
template = (src / "napraw-influx.sh.in").read_text()
english = json.loads((base / "en.json").read_bytes())
token = re.compile(r"\$\(\(free/1024\)\)|\$\w+")


def render(values, key):
    msg = values[key]
    if (
        not msg.strip()
        or any(ord(x) < 32 for x in msg)
        or token.findall(msg) != token.findall(english[key])
    ):
        raise ValueError(f"Bad substitutions: {key}")
    if key == "107" and (
        msg.count("%s") != 4
        or "%" in msg.replace("%s", "")
        or msg.count("\\") != 1
        or not msg.endswith("\\n")
    ):
        raise ValueError("Invalid report format")
    if key == "116" and "NAPRAW $db" not in msg:
        raise ValueError("Missing confirmation")
    return "".join(
        '"' + x + '"' if i % 2 else shlex.quote(x)
        for i, x in enumerate(re.split("(" + token.pattern + ")", msg))
        if x
    )


for f in base.glob("*.json"):
    lang = f.stem
    assert re.fullmatch("[a-z0-9-]+", lang)
    values = english | json.loads(f.read_bytes())
    assert values.keys() == english.keys()
    block = re.sub(r"""(['"])@@(\w+)@@\1""", lambda m: render(values, m[2]), template)
    assert "@@" not in block
    for name, args in [("diagnostyka", ""), ("naprawa", " --napraw")]:
        text = (
            f"bash /dev/fd/3{args} 3<<'KONIEC_SKRYPTU_INFLUXDB'\n{block}KONIEC_SKRYPTU_INFLUXDB\n"
        )
        subprocess.run(["bash", "-n"], input=block.encode(), check=True)
        path = out / f"influxdb-{name}{'-' + lang if lang != 'en' else ''}.txt"
        if "--check" in sys.argv:
            assert path.read_text() == text, path
        else:
            path.write_text(text)
