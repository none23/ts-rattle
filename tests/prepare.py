"""Build Microsoft's Go compiler from the pinned commit, as target/ts-go."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TS = json.loads((ROOT / "UPSTREAM.json").read_text())["typescript_reference"]
TARGET = ROOT / "target"
REFERENCE = ROOT / ".tools/typescript"


def extract(repo, revision, out, *paths):
    with subprocess.Popen(
        ["git", "-C", repo, "archive", revision, *paths], stdout=subprocess.PIPE
    ) as process:
        with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
            archive.extractall(out, filter="data")
    if process.returncode:
        raise RuntimeError(f"Missing {revision} in {repo}")


def find_go(name):
    go = shutil.which(name)
    if not go:
        raise SystemExit("Install Go 1.27 or supply --go /path/to/go")
    return Path(go).resolve()


def go_environment():
    return dict(
        os.environ,
        GOENV="off",
        GOWORK="off",
        GOTOOLCHAIN="local",
        GOMAXPROCS="2",
        GOFLAGS="-mod=readonly",
        GOCACHE=str(ROOT / ".tools/go-cache"),
        GOMODCACHE=str(TARGET / "oracle/mod-cache"),
    )


def go_compiler(reference, go):
    """Build the compiler. Return the folder with its source and a function that builds more from there."""
    go, env = find_go(go), go_environment()
    print(subprocess.check_output([go, "version"], text=True, env=env).strip(), flush=True)
    out = TARGET / "oracle"
    out.mkdir(exist_ok=True, parents=True)
    root = out / ("typescript-" + TS["commit"])
    if not root.exists():
        with tempfile.TemporaryDirectory(dir=out) as directory:
            extract(reference, TS["commit"], directory, "tsc")
            (Path(directory) / "tsc").rename(root)

    def build(*args):
        print("Building", args[-1], flush=True)
        subprocess.run([go, *args], cwd=root, check=True, env=env)

    build("build", "-tags=embed", "-o", TARGET / "ts-go", "./cmd/tsc")
    return root, build


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, default=REFERENCE, help="Microsoft TypeScript Git clone")
    parser.add_argument("--go", default="go", help="Go 1.27 toolchain")
    args = parser.parse_args()
    go_compiler(args.reference, args.go)


if __name__ == "__main__":
    main()
