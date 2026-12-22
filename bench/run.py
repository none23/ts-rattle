"""Time one cold compiler process per run on identical inputs and one logical CPU."""

import argparse
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

from prepare import ROOT, WORK

FINGERPRINT = "1a91029785097e2f84f8c93413e06c6efa0b5c5e2e710531dd150af629726b9e"
PROBE_FINGERPRINT = "c3b401c96edf18049951c586422671f099497451523ded1973455ed98e63943e"
PROBE_DIAGNOSTIC = """src/projectClone.ts(113,14): error TS2322: Type '"queued"' is not assignable to type '"cancelled" | "done" | "failed" | "running"'."""


def enable_process_flag(flag):
    prctl = ctypes.CDLL(None, use_errno=True).prctl
    prctl.argtypes = [ctypes.c_int] + [ctypes.c_ulong] * 4
    if prctl(flag, 1, 0, 0, 0) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def use_base_pages():
    # Otherwise a compiler can switch page size between rounds according to
    # how fragmented free RAM happens to be. This is local to our process tree.
    PR_SET_THP_DISABLE = 41
    enable_process_flag(PR_SET_THP_DISABLE)
    return os.sysconf("SC_PAGE_SIZE")


def sample(binary, mode, transport, report=None, *, probe=None):
    work = probe or WORK
    env = dict(
        os.environ,
        GOMAXPROCS="1",
        RAYON_NUM_THREADS="1",
        DO_NOT_TRACK="1",
        BAML_TELEMETRY="off",
        TS_BAML_RECORDING="off",
    )
    cli = Path(binary)
    if transport in ("host", "shared"):
        env["TS_RATTLE_BIN"] = str(cli)
        cli = ROOT / "ts-rattle"
    args = [cli, "--singleThreaded", "--pretty", "false", "-p", "tsconfig.matched.json", "--listFiles"]
    # The driver reserves thread-safe pools before it parses a possible watch
    # command. Explicit false still performs one ordinary batch compilation.
    if transport == "shared":
        args.extend(["--watch", "false"])
    if mode == "frontend":
        args.append("--noCheck")
    # Rust 7.1 can exit after its worker writes the result but before the
    # worker exits. Adopt it so getrusage includes the actual compilation.
    timed = report is None and probe is None
    if timed:
        PR_SET_CHILD_SUBREAPER = 36
        enable_process_flag(PR_SET_CHILD_SUBREAPER)
    start = time.perf_counter()
    response = subprocess.run(args, cwd=work, env=env, capture_output=True, timeout=1200)
    wall = time.perf_counter() - start
    # Later compilers intentionally release their address space in a child.
    # Keep CLI latency distinct from the cost of waiting for that cleanup.
    adopted = 0
    if timed:
        while True:
            try:
                os.waitpid(-1, 0)
            except ChildProcessError:
                break
            adopted += 1
    tree_wall = time.perf_counter() - start
    use = resource.getrusage(resource.RUSAGE_CHILDREN)
    if report is not None:
        if any(not row.startswith(b"POOL\t") for row in response.stderr.splitlines()):
            raise ValueError(response.stderr[:400])
        report.write_bytes(response.stderr)
    invalid = probe is not None and mode == "check"
    if response.returncode != (2 if invalid else 0) or (response.stderr and report is None):
        raise ValueError((response.returncode, response.stdout[:800], response.stderr[:800]))
    files = response.stdout.decode().splitlines()
    if invalid:
        if files[:1] != [PROBE_DIAGNOSTIC]:
            raise ValueError(f"Unexpected type diagnostic from {binary}: {files[:1]}")
        files.pop(0)
    fingerprint = sha256()
    for path in files:
        name = Path(path).relative_to(work).as_posix()
        fingerprint.update(name.encode() + b"\0" + sha256(Path(path).read_bytes()).digest())
    expected = PROBE_FINGERPRINT if probe is not None else FINGERPRINT
    if len(files) != 395 or fingerprint.hexdigest() != expected:
        raise ValueError(f"File list or content differs, {len(files)} files {fingerprint.hexdigest()}")
    return dict(
        mode=mode,
        wall_s=round(wall, 6),
        tree_wall_s=round(tree_wall, 6),
        cpu_s=round(use.ru_utime + use.ru_stime, 6),
        max_rss_kib=use.ru_maxrss,
        adopted=adopted,
        files=len(files),
        fingerprint=fingerprint.hexdigest(),
    )


def probe_types(compilers):
    # The project's schema computes the set of accepted phases via Effect.
    # Both modes must read the same altered inputs. Only the checker rejects it.
    with tempfile.TemporaryDirectory() as directory:
        work = shutil.copytree(WORK, Path(directory).resolve() / "contracts")
        with (work / "src/projectClone.ts").open("ab") as f:
            f.write(b'\nexport const probe: ProjectClonePhase = "queued";\n')
        for name, (binary, transport, digest) in compilers.items():
            for mode in ("frontend", "check"):
                sample(binary, mode, transport, probe=work)
            record = dict(
                name=name, sha256=digest, transport=transport, frontend=[], check=[PROBE_DIAGNOSTIC]
            )
            print(json.dumps(record), flush=True)


def schedule(args, compilers, modes, page_bytes):
    # Pair each order with its reverse so one compiler doesn't always follow
    # the slowest participant. Keep the order reproducible after interruption.
    for n in range(-args.warmup, args.rounds):
        order = list(compilers)
        random.Random(f"ts-rattle:{n // 2}").shuffle(order)
        if n % 2:
            order.reverse()
        for name in order:
            _, transport, digest = compilers[name]
            for mode in modes if n % 2 == 0 else reversed(modes):
                yield dict(
                    name=name, mode=mode, transport=transport, sha256=digest,
                    cpu=args.cpu, round=n, page_bytes=page_bytes, subreaper=True,
                )


def recorded(path, plan):
    data = path.read_text()
    if data and not data.endswith("\n"):
        raise ValueError("Incomplete final row in sample file")
    rows = [json.loads(line) for line in data.splitlines()]
    if len(rows) > len(plan):
        raise ValueError("More measurements than scheduled")
    for row, task in zip(rows, plan):
        if row["fingerprint"] != FINGERPRINT or any(row.get(k) != v for k, v in task.items()):
            raise ValueError("Recorded compiler, CPU, input or schedule differs")
        if row.get("tree_wall_s", 0) < row["wall_s"] or row.get("adopted", -1) < 0:
            raise ValueError("Missing process tree accounting")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host", action="append", default=[], metavar="NAME=BINARY", help="Use this repo's OS transport"
    )
    parser.add_argument(
        "--shared",
        action="append",
        default=[],
        metavar="NAME=BINARY",
        help="Use the same port with synchronized storage for one batch",
    )
    parser.add_argument(
        "--native", action="append", default=[], metavar="NAME=BINARY", help="Use a standalone CLI"
    )
    parser.add_argument(
        "--probe", action="store_true", help="Verify inference and --noCheck in a temporary copy, then exit"
    )
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--cpu", type=int, default=min(os.sched_getaffinity(0)))
    parser.add_argument("--mode", choices=("frontend", "check", "both"), default="both")
    parser.add_argument("--output", type=Path, default=ROOT / "target/samples.jsonl")
    parser.add_argument("--resume", action="store_true", help="Continue a matching interrupted run")
    args = parser.parse_args()
    if not (args.host or args.shared or args.native) or args.rounds < 1 or args.warmup < 0:
        parser.error("Specify at least one compiler and one timed round")
    os.sched_setaffinity(0, {args.cpu})
    modes = ["frontend", "check"] if args.mode == "both" else [args.mode]
    compilers = {}
    for transport in ("host", "shared", "native"):
        for spec in getattr(args, transport):
            name, path = spec.split("=", 1)
            if name in compilers:
                parser.error(f"Duplicate name {name}")
            binary = Path(path).resolve(strict=True)
            compilers[name] = (str(binary), transport, sha256(binary.read_bytes()).hexdigest())
    if args.probe:
        return probe_types(compilers)
    plan = list(schedule(args, compilers, modes, use_base_pages()))
    samples = recorded(args.output, plan) if args.resume else []
    with args.output.open("a" if args.resume else "x") as file:
        for task in plan[len(samples) :]:
            n, name, mode = task["round"], task["name"], task["mode"]
            binary, transport, _ = compilers[name]
            # Isolate getrusage's high water mark from earlier compilers.
            row = json.loads(
                subprocess.check_output([sys.executable, "-B", __file__, "sample", binary, mode, transport])
            )
            row.update(task)
            samples.append(row)
            print(json.dumps(row), file=file, flush=True)
            print(
                f"{n:2} {name} {mode}  {row['wall_s']:.3f} s  {row['max_rss_kib']/1024:.1f} MiB",
                flush=True,
            )
    results = {(name, mode): [] for name in compilers for mode in modes}
    for row in samples:
        if row["round"] >= 0:
            results[row["name"], row["mode"]].append(row)
    print("Medians for measured rounds")
    for (name, mode), rows in results.items():
        wall, cpu, rss = (statistics.median(r[k] for r in rows) for k in ("wall_s", "cpu_s", "max_rss_kib"))
        print(f"{name} {mode}  {wall:.3f} s wall  {cpu:.3f} s CPU  {rss/1024:.1f} MiB")


if __name__ == "__main__":
    if sys.argv[1:2] == ["sample"]:
        print(json.dumps(sample(*sys.argv[2:])))
    else:
        main()
