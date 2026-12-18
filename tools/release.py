"""Build and verify a reproducible manual install from the HACS source tree."""

import json
import hashlib
import re
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile, ZipInfo

if not __debug__:
    raise SystemExit("Package checks require Python assertions. Disable optimization.")

root = Path("custom_components/history_cleaner")


def unique(items):
    assert len(items) == len(dict(items)), "duplicate JSON key"
    return dict(items)


def read(p):
    return json.loads(p.read_bytes(), object_pairs_hook=unique)


def strings(obj, key=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from strings(v, key + "/" + k)
    else:
        assert isinstance(obj, str) and obj.strip(), key
        yield key, sorted(re.findall(r"\{[\w]+\}", obj))


manifest = read(root / "manifest.json")
version = manifest["version"]
assert version == sys.argv[1] and re.fullmatch(r"\d+\.\d+\.\d+(-(beta|rc)\.\d+)?", version)
assert manifest["domain"] == root.name and manifest["codeowners"] == ["@lompi"]
repository = "https://github.com/lompi/ha-history-cleaner"
assert manifest["documentation"] == repository
assert manifest["issue_tracker"] == f"{repository}/issues"
assert read(Path("hacs.json"))["homeassistant"] == read(Path("tests/matrix.json"))["minimum"]
assert read(root / "strings.json") == read(root / "translations/en.json")
assert (root / "__init__.py").read_text().count("panel.js?v={cleaner.panel_version}") == 1
for d in [root / "translations", root / "ui/translations", Path("tools/terminal")]:
    base = dict(strings(read(d / "en.json")))
    assert (d / "pl.json").exists()
    for p in d.glob("*.json"):
        assert re.fullmatch("[a-z]{2,3}(-[a-z0-9]{2,8})*", p.stem)
        data = dict(strings(read(p)))
        assert data and (p.stem not in ("en", "pl") or base.keys() == data.keys())
        for key, value in data.items():
            assert base[key] == value, (p, key)
for suffix, n in [("", 256), ("@2x", 512)]:
    icon = (root / f"brand/icon{suffix}.png").read_bytes()
    assert icon[16:24] == n.to_bytes(4, "big") * 2
files = {}
for f in sorted(root.rglob("*")):
    assert not f.is_symlink()
    if not f.is_file() or "__pycache__" in f.parts:
        continue
    rel = f.relative_to(root).as_posix()
    assert re.fullmatch(
        r"[a-z_]+\.py|(?:manifest|strings)\.json|(?:ui/)?translations/[a-z0-9-]+\.json|brand/icon(?:@2x)?\.png|ui/(?:panel\.js|style\.css|influxdb-(?:diagnostyka|naprawa)(?:-[a-z0-9-]+)?\.txt)",
        rel,
    ), rel
    files[str(f)] = f.read_bytes()
for p in [
    "__init__.py",
    "config_flow.py",
    "ui/panel.js",
    "ui/style.css",
    "ui/influxdb-naprawa.txt",
    "ui/influxdb-diagnostyka.txt",
]:
    assert str(root / p) in files
out = Path("dist")
out.mkdir(exist_ok=True)
target = out / f"history-cleaner-{version}.zip"
if "--verify" not in sys.argv:
    with ZipFile(target, "w") as archive:
        for path, body in files.items():
            item = ZipInfo(path)
            item.create_system = 3
            item.external_attr = 0o100644 << 16
            archive.writestr(item, body)
with ZipFile(target) as archive:
    assert archive.namelist() == list(files) and archive.testzip() is None
    assert all(archive.read(k) == v for k, v in files.items())
digest = hashlib.sha256(target.read_bytes()).hexdigest() + "  " + target.name + "\n"
checksum = target.with_suffix(".zip.sha256")
if "--verify" in sys.argv:
    assert checksum.read_text() == digest
else:
    checksum.write_text(digest)
print(digest)
if "--notes" in sys.argv:

    def git(*a):
        return subprocess.check_output(["git", *a], text=True).strip()

    assert not git("status", "--porcelain")
    assert set(git("ls-files", str(root)).splitlines()) == set(files)
    assert all(subprocess.check_output(["git", "show", f"HEAD:{k}"]) == v for k, v in files.items())
    notes = Path("CHANGELOG.md").read_text().split("## " + version + "\n", 1)[1].split("\n## ")[0]
    (out / "release.md").write_text(
        f"# History Cleaner {version}\n\nCommit `{git('rev-parse', 'HEAD')}` · planned tag `{version}`\n\n{digest}\nLocal release suite passed. Remote distribution checks are separate.\n"
        + notes
    )
