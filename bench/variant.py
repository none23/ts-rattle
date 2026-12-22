"""Restore one or both older modules in a disposable copy of the refactored compiler."""

import argparse
import os
import shutil
import subprocess

from prepare import ROOT

MODULES = {
    "references": "parser/unit_references.rt",
    "recursion": "checker/unit_recursion_identity.rt",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant", choices=[*MODULES, "both"])
    args = parser.parse_args()
    before = ROOT / "target/before"
    names = list(MODULES) if args.variant == "both" else [args.variant]
    if not all((before / "src" / MODULES[k]).is_file() for k in names):
        parser.error("Run bench/before.py first")

    folder = ROOT / "target" / ("restore-" + args.variant)
    folder.mkdir()
    for tree in ("src", "scripts"):
        shutil.copytree(ROOT / tree, folder / tree)
    for name in names:
        path = "src/" + MODULES[name]
        shutil.copy2(before / path, folder / path)

    env = dict(os.environ)
    env.setdefault("RATTLE", str(ROOT / ".tools/rattle-src/rattle/build/rattle"))
    subprocess.run([folder / "scripts/build", "--release"], cwd=folder, env=env, check=True)


if __name__ == "__main__":
    main()
