"""Extract the production source set exactly as the pinned BAML launcher does."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
REVISION = "ee21f18d6ba65140c28d6db0c9d1dec782c93a68"
SOURCE = ROOT / ".tools" / "source"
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
        raise RuntimeError("Could not extract ts-baml at " + revision)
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


def sources():
    for name, digest in json.loads((ROOT / "port" / "sources.json").read_text()).items():
        path = SOURCE / "baml_src" / name
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Wrong source revision for {name}")
        yield name, data.decode()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path, nargs="?", default=ROOT.parent / "ts-baml")
    parser.add_argument("--revision", default=REVISION)
    args = parser.parse_args()
    extract(args.repo, args.revision)
