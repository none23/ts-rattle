"""Apply this exact lowering and runtime to the BAML source before the December refactor."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BEFORE = "04d0f4229375b6191a22f3da93fa3d39163a7ea6"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path, nargs="?", default=ROOT.parent / "ts-baml")
    parser.add_argument("--rust", action="store_true", help="Use rustc for the control build")
    parser.add_argument("--generate-only", action="store_true")
    args = parser.parse_args()
    reference = json.loads(
        subprocess.check_output(["git", "-C", args.repo, "show", BEFORE + ":UPSTREAM.json"])
    )
    assert (
        reference["typescript_reference"]
        == json.loads((ROOT / "UPSTREAM.json").read_text())["typescript_reference"]
    )
    folder = ROOT / "target/before"
    for name in ["src/runtime", "scripts", "port", "target"]:
        (folder / name).mkdir(parents=True, exist_ok=True)
    for pattern in [
        "src/driver.rt",
        "src/host.c",
        "src/runtime.rt",
        "src/runtime/*.rt",
        "port/*.py",
        "scripts/build*",
    ]:
        for path in ROOT.glob(pattern):
            shutil.copy2(path, folder / path.relative_to(ROOT))
    subprocess.run(
        [sys.executable, "-B", "port/source.py", args.repo.resolve(), "--revision", BEFORE],
        cwd=folder,
        check=True,
    )
    subprocess.run([sys.executable, "-B", "port/generate.py"], cwd=folder, check=True)
    if not args.generate_only:
        compiler = "build-rust" if args.rust else "build"
        os.environ.setdefault("RATTLE", str(ROOT / ".tools/rattle-src/rattle/build/rattle"))
        subprocess.run([folder / "scripts" / compiler, "--release"], cwd=folder, check=True)


if __name__ == "__main__":
    main()
