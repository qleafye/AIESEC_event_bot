"""Recover one release from pinned Git objects. Does not change a running service."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
TARGETS = json.loads((HERE / "targets.json").read_text("utf-8"))
BASE = "python:3.11-slim@sha256:9534e5a8e315485d4061ed659af0fd78a284c015f9b73661b41d6bab25604534"
APP = ("assets", "config.py", "dashboard", "database", "deploy", "domain", "handlers",
       "keyboards", "main.py", "miniapp", "requirements.txt", "scripts", "services", "shared", "tools")
DASH = ("dashboard", "shared", "miniapp/static/pattern")


def safe(path):
    if (not path or "\\" in path or ":" in path or "\0" in path
            or any(p in ("", ".", "..", ".git") for p in path.split("/"))):
        raise ValueError(f"unsafe path {path!r}")
    return path


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def write(folder, name, data):
    path = folder / safe(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def render_sheet(settings):
    values = json.loads(settings.read_text("utf-8"))
    template = (HERE / "mcp_sheet.py.in").read_bytes().decode()
    def replace(match):
        key = match.group(1)
        value = values[key]
        if key in ("MAIN_TITLE", "WORKBOOK"):
            return json.dumps(value, ensure_ascii=False)[1:-1]
        if not re.fullmatch(r"[1-9][0-9]*|0", value):
            raise ValueError(key)
        return value
    text = re.sub(r"@@([A-Z_]+)@@", replace, template)
    compile(text, "mcp_sheet.py", "exec")
    return text.encode()


def context(name, folder, assets):
    target = TARGETS[name]
    dashboard = name.endswith("-dashboard")
    src = DASH if dashboard else APP
    recipe = "dashboard/Dockerfile" if dashboard else "Dockerfile"
    rev = target["commit"]
    if not re.fullmatch("[0-9a-f]{40}", rev):
        raise ValueError("Full commit required")
    archive = subprocess.check_output(
        ["git", "-c", "core.autocrlf=false", "archive", rev, "--", *src, recipe], cwd=REPO)
    files = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar:
            if member.isdir():
                continue
            if not member.isfile():
                raise ValueError(member.name)
            files[safe(member.name)] = tar.extractfile(member).read()
    dockerfile = files[recipe].decode()
    if not dashboard:
        del files[recipe]
    if target["assets"]:
        if assets is None:
            raise ValueError("NatCo requires a local --assets zip")
        with zipfile.ZipFile(assets) as z:
            for path, digest in target["assets"].items():
                data = z.read(safe(path))
                if checksum(data) != digest:
                    raise ValueError("Asset mismatch: " + path)
                files[path] = data
    hashes = {p: hashlib.sha1(f"blob {len(b)}\0".encode() + b).hexdigest() for p, b in files.items()}
    if checksum(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()) != target["tree"]:
        raise ValueError("Unverified build inputs for " + name)
    for path, data in files.items():
        write(folder, path, data)
    lock = (HERE / ("dashboard.lock" if dashboard else "app.lock")).read_bytes()
    write(folder, "dependencies.lock", lock)
    if dockerfile.count("FROM python:3.11-slim") != 1 or dockerfile.count("RUN pip install") != 1:
        raise ValueError("Unexpected Dockerfile")
    dockerfile = dockerfile.replace("FROM python:3.11-slim", "FROM " + BASE)
    dockerfile = dockerfile.replace("RUN pip install", "COPY dependencies.lock /tmp/release.lock\n"
                                    "RUN pip install -c /tmp/release.lock")
    write(folder, "Dockerfile", dockerfile.encode())
    print(name, rev, len(files), "verified")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=[*TARGETS, "mcp"])
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--settings", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--build", action="store_true")
    args = parser.parse_args()
    if args.target == "mcp":
        if not args.settings or not args.output or args.build:
            parser.error("Use mcp --settings LOCAL_JSON --output NEW_SCRIPT")
        with args.output.open("xb") as f:
            f.write(render_sheet(args.settings))
        return
    if args.settings or args.output:
        parser.error("--settings and --output only apply to mcp")
    with tempfile.TemporaryDirectory() as work:
        context(args.target, Path(work), args.assets)
        if args.build:
            rev = TARGETS[args.target]["commit"]
            tag = f"restore/{args.target}:{rev[:12]}"
            subprocess.run(["docker", "build", "--platform=linux/amd64",
                            "--build-arg", "GIT_SHA=" + rev, "-t", tag, work], check=True)
            print(tag)


if __name__ == "__main__":
    main()