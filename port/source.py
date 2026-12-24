"""Extract the production source set exactly as the pinned BAML launcher does."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
REVISION = "ee21f18d6ba65140c28d6db0c9d1dec782c93a68"
SOURCE = ROOT / ".tools" / "source"
# Changes to the BAML source that only this port has.
CHANGES = ROOT / "port" / "changes.patch"
WORK = ROOT / "target" / "source"
ENTRIES = (
    "compile",
    "compiler_request",
    "fixture_assertions",
    "command_line_serve",
    "watch",
    "native_api",
    "native_api_command",
    "native_api_flags",
    "language_server",
)


def extract(repo, revision=REVISION):
    SOURCE.mkdir(parents=True, exist_ok=True)
    with subprocess.Popen(
        ["git", "-C", repo, "archive", revision, "baml_src", "scripts/baml_closure.py"],
        stdout=subprocess.PIPE,
    ) as archive:
        with tarfile.open(fileobj=archive.stdout, mode="r|") as tar:
            tar.extractall(SOURCE, filter="data")
    if archive.returncode:
        raise RuntimeError(f"Could not extract {revision} from {repo}")
    sys.path.insert(0, str(SOURCE / "scripts"))
    from baml_closure import closure

    src = SOURCE / "baml_src"
    entries = [src / "ns_cli" / (entry + ".baml") for entry in ENTRIES]
    files = closure(src, entries, include_interface_implementations=False)
    manifest = {str(p.relative_to(src)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    path = ROOT / "port" / "sources.json"
    if path.exists() and manifest != json.loads(path.read_text()):
        raise ValueError("Source selection or digest mismatch")
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"{len(files)} production files at {revision}")


def pinned():
    for name, digest in json.loads((ROOT / "port" / "sources.json").read_text()).items():
        path = SOURCE / "baml_src" / name
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Wrong source revision for {name}")
        yield name, data


def sources():
    """The pinned files with this port's own changes to them, and its added files."""
    files = dict(pinned())
    changed = re.findall(r"^diff --git a/(\S+) ", CHANGES.read_text(), re.M)
    with tempfile.TemporaryDirectory() as folder:
        for name in changed:
            path = Path(folder) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if name in files:
                path.write_bytes(files[name])
        subprocess.run(["git", "apply", "--allow-empty", CHANGES], cwd=folder, check=True)
        for name in changed:
            path = Path(folder) / name
            if path.exists():
                files[name] = path.read_bytes()
            else:
                del files[name]
    for name, data in files.items():
        yield name, data.decode()


def edit():
    """Lay the changed source out in a scratch repository whose first commit is the pinned one."""
    if WORK.exists():
        raise ValueError(f"{WORK} exists. Save or remove it first")
    for name, data in pinned():
        path = WORK / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    for command in (
        ["init", "-q"],
        ["add", "."],
        ["-c", "user.name=port", "-c", "user.email=port", "commit", "-qm", "pinned"],
        ["apply", "--allow-empty", CHANGES],
    ):
        subprocess.run(["git", *command], cwd=WORK, check=True)
    print(WORK)


def save():
    subprocess.run(["git", "add", "-A"], cwd=WORK, check=True)
    CHANGES.write_bytes(
        subprocess.run(["git", "diff", "--cached", "--no-renames"], cwd=WORK, check=True, capture_output=True).stdout
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path, nargs="?", help="Git checkout of the BAML source")
    parser.add_argument("--revision", default=REVISION)
    parser.add_argument("--edit", action="store_true", help=f"Lay the changed source out in {WORK}")
    parser.add_argument("--save", action="store_true", help=f"Write {WORK} back to {CHANGES}")
    args = parser.parse_args()
    if args.edit:
        edit()
    elif args.save:
        save()
    elif args.repo:
        extract(args.repo, args.revision)
    else:
        parser.error("Supply the checkout of the BAML source, --edit or --save")
