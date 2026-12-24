"""Time type checks of eleven projects the way a user runs them, with every core available."""

import argparse
import json
import os
from pathlib import Path
import random
import runpy
import statistics
import time

from prepare import EFFECT, ROOT, WORK, archive, unpack
from run import enable_process_flag

PACKAGES = ROOT / "target/profile/packages"
MODES = {"default": [], "one thread": ["--singleThreaded"], "--noCheck": ["--noCheck"]}


def effect():
    """Effect's own source, unpacked by itself and with TypeScript's own libraries."""
    folder = ROOT / "target/bench-effect"
    config = folder / "tsconfig.bench.json"
    if not config.exists():
        with archive(
            "effect.tgz",
            f"https://registry.npmjs.org/effect/-/effect-{EFFECT}.tgz",
            "918962c7ec5ddcc493747b894593736819226ec71e92446b1c030fce1588a09c",
        ) as tar:
            unpack(tar, folder, lambda name: name == "package.json" or name.startswith("src/"))
        options = dict(
            strict=True, module="nodenext", target="esnext", noEmit=True, exactOptionalPropertyTypes=True,
            noUnusedLocals=True, noImplicitOverride=True, declaration=True, skipLibCheck=False,
        )
        config.write_text(json.dumps(dict(compilerOptions=options, include=["src"])))
    return config


def projects():
    if not PACKAGES.is_dir():
        runpy.run_path(str(ROOT / "scripts/profile"))["packages"]()
    found = {"contracts": WORK / "tsconfig.matched.json", "effect": effect()}
    return found | {p.name: p / "train.json" for p in sorted(PACKAGES.iterdir())}


def sample(command):
    start = time.perf_counter()
    pid = os.posix_spawn(
        command[0], command, os.environ, file_actions=[(os.POSIX_SPAWN_OPEN, 1, "/dev/null", os.O_WRONLY, 0)]
    )
    os.waitpid(pid, 0)
    wall = time.perf_counter() - start
    # A compiler may leave a child behind that releases its memory. Don't time the next one beside it.
    while True:
        try:
            os.waitpid(-1, 0)
        except ChildProcessError:
            return wall * 1e3


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", nargs="+", metavar="NAME=BINARY")
    parser.add_argument("--rounds", type=int, default=24)
    parser.add_argument("--cpus", help="Restrict every compiler to these logical CPUs, for example 0-11")
    args = parser.parse_args()
    compilers = {name: str(Path(p).resolve(strict=True)) for name, p in (c.split("=", 1) for c in args.compiler)}
    if args.cpus:
        first, last = map(int, args.cpus.split("-"))
        os.sched_setaffinity(0, range(first, last + 1))
    PR_SET_CHILD_SUBREAPER = 36
    enable_process_flag(PR_SET_CHILD_SUBREAPER)
    configs = projects()
    columns = [(mode, name) for mode in MODES for name in compilers]
    times = {(project, *column): [] for project in configs for column in columns}
    for n in range(-1, args.rounds):
        for project, config in configs.items():
            for mode, name in random.sample(columns, len(columns)):
                flags = ["--noEmit", *MODES[mode], "--pretty", "false", "-p", str(config)]
                wall = sample([compilers[name], *flags])
                if n >= 0:
                    times[project, mode, name].append(wall)
    print("Median ms".ljust(14) + "".join(f"{mode + ' ' + name:>20}" for mode, name in columns))
    for project in configs:
        print(project.ljust(14) + "".join(f"{statistics.median(times[project, *c]):20.1f}" for c in columns))


if __name__ == "__main__":
    main()
