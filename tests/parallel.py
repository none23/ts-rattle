"""Compare several checker processes to one, and to Go, on the benchmark project."""

import argparse
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import tempfile
import time

from prepare import ROOT, TARGET

WORK = TARGET / "bench/packages/contracts"
EMIT = "--noEmit false --rewriteRelativeImportExtensions --declaration --sourceMap --rootDir src"
ERRORS = "--lib es5 --skipLibCheck false"
# The production settings load TypeScript's own libraries, whose files the checkers share.
CASES = {
    "check": ("matched", ""),
    "library files": ("production", "--skipLibCheck false"),
    "errors in many files": ("production", ERRORS),
    "no check": ("matched", "--noCheck"),
    "declaration errors without emit": ("matched", "--declaration"),
    "emit": ("matched", EMIT),
    "emit without a check": ("matched", EMIT + " --noCheck"),
    "emit with errors": ("production", f"{EMIT} {ERRORS}"),
    "no emit on error": ("production", f"{EMIT} {ERRORS} --noEmitOnError"),
}


def command(compiler, config, flags, out):
    return [compiler, "-p", f"tsconfig.{config}.json", "--pretty", "false", "--outDir", out, *flags.split()]


def files(directory):
    return {str(p.relative_to(directory)): p.read_bytes() for p in Path(directory).rglob("*") if p.is_file()}


def descendants(pid):
    found = []
    try:
        for children in Path(f"/proc/{pid}/task").glob("*/children"):
            for child in children.read_text().split():
                found += [int(child), *descendants(child)]
    except OSError:
        pass  # It has ended.
    return found


def compile_project(compiler, config, flags, kill=None):
    """Return everything a run produced. `kill` ends one of its processes after that many seconds."""
    with tempfile.TemporaryDirectory() as out:
        process = subprocess.Popen(
            command(compiler, config, flags, out), cwd=WORK, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        killed = False
        if kill is not None:
            time.sleep(kill)
            workers = descendants(process.pid)
            if workers:
                try:
                    os.kill(random.choice(workers), signal.SIGKILL)
                    killed = True
                except ProcessLookupError:
                    pass
        try:
            stdout, stderr = process.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            process.kill()
            raise
        return (process.returncode, stdout.replace(out.encode(), b"OUT"), stderr, files(out)), killed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", nargs="?", type=Path, default=TARGET / "ts-rattle")
    parser.add_argument("--reference", type=Path, default=TARGET / "ts-go")
    parser.add_argument("--kills", type=int, default=40, help="Runs in which one process is killed")
    args = parser.parse_args()
    if not WORK.is_dir():
        parser.error("Run bench/prepare.py first")
    compiler, reference = args.compiler.resolve(strict=True), args.reference.resolve(strict=True)
    failed = 0
    for name, (config, flags) in CASES.items():
        expected, _ = compile_project(reference, config, flags)
        several, _ = compile_project(compiler, config, flags)
        one, _ = compile_project(compiler, config, flags + " --singleThreaded")
        bad = [n for n, got in (("several processes", several), ("one process", one)) if got != expected]
        failed += len(bad)
        print(f"{'differs with ' + ' and '.join(bad) if bad else 'same':8} {name}: exit {expected[0]}, "
              f"{expected[1].count(b'\n')} lines, {len(expected[3])} files", flush=True)
    # The first process does the work of one that died.
    config, flags = CASES["emit with errors"]
    start = time.perf_counter()
    expected, _ = compile_project(compiler, config, flags)
    length = time.perf_counter() - start
    killed = different = 0
    for _ in range(args.kills):
        got, hit = compile_project(compiler, config, flags, kill=random.uniform(0, length))
        killed += hit
        different += got != expected
    print(f"{different} of {args.kills} runs differ, {killed} of them lost a process")
    return int(bool(failed or different or args.kills and not killed))


if __name__ == "__main__":
    sys.exit(main())
