"""Prepare the MoviePilot V2 manifest and package the built CloudSubscribe plugin."""

import argparse
import ast
import json
import os
import re
import subprocess
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path("plugins.v2/cloudsubscribe")
ENTRY = ROOT / "__init__.py"
MANIFEST = Path("package.v2.json")
PREFIX = "CloudSubscribe_v"


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def prepare():
    raw = MANIFEST.read_text()
    entry = ENTRY.read_text()
    start = re.search(r'"CloudSubscribe"\s*:\s*(?=\{)', raw).end()
    plugin, length = json.JSONDecoder().raw_decode(raw[start:])
    version = plugin["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or not plugin.get("release"):
        raise ValueError("Invalid CloudSubscribe release metadata")
    code = ast.parse(entry)
    cls = next(node for node in code.body if isinstance(node, ast.ClassDef) and node.name == "CloudSubscribe")
    field = next(n for n in cls.body if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
                 and n.targets[0].id == "plugin_version")
    if ast.literal_eval(field.value) != version:
        raise ValueError("Plugin and manifest versions differ")
    head = git("rev-parse", "HEAD")
    tag = PREFIX + version
    if git("tag", "--list", tag) and git("rev-list", "-1", tag) != head:
        major, minor, patch = map(int, version.split("."))
        version = f"{major}.{minor}.{patch + 1}"
        tag = PREFIX + version
        if git("tag", "--list", tag):
            # A retry after the version commit and tag were pushed must reuse that commit.
            if git("rev-parse", tag + "^") != head or git("show", "-s", "--format=%s", tag) != f"chore(cloudsubscribe): release {version}":
                raise ValueError(f"Version already in use: {tag}")
            subprocess.run(["git", "checkout", "--detach", tag], check=True)
        else:
            lines = entry.splitlines(keepends=True)
            lines[field.lineno - 1] = lines[field.lineno - 1].replace(plugin["version"], version, 1)
            note = git("show", "-s", "--format=%s", "HEAD")
            block = raw[start:start + length]
            block = re.sub(r'("version"\s*:\s*")[^"]+', lambda m: m[1] + version, block, count=1)
            block = re.sub(r'("history"\s*:\s*\{\n)(\s*)', lambda m: m[1] + m[2] +
                           json.dumps("v" + version) + ": " + json.dumps(note, ensure_ascii=False) + ",\n" + m[2],
                           block, count=1)
            assert json.loads(block)["history"]["v" + version] == note
            MANIFEST.write_text(raw[:start] + block + raw[start + length:])
            ENTRY.write_text("".join(lines))
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print(f"version={version}\ntag={tag}\nasset={tag.lower()}.zip", file=output)


def archive(destination):
    dist = ROOT / "dist/assets"
    if not (dist / "remoteEntry.js").is_file():
        raise ValueError("Build the Vue frontend first")
    source = [Path(p) for p in git("ls-files", str(ROOT)).splitlines()]
    with ZipFile(destination, "w", ZIP_DEFLATED) as bundle:
        for path in sorted(set(source) | {p for p in dist.rglob("*") if p.is_file()}):
            bundle.write(path, path.relative_to(ROOT.parent))
    with ZipFile(destination) as bundle:
        assert bundle.testzip() is None
        assert "cloudsubscribe/__init__.py" in bundle.namelist()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    if args.archive:
        archive(args.archive)
    else:
        prepare()
