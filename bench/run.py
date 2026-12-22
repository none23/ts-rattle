"""Time one cold compiler process per run on identical inputs and one logical CPU."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import resource
import statistics
import subprocess
import sys
import time

from prepare import ROOT, WORK

FINGERPRINT = "1a91029785097e2f84f8c93413e06c6efa0b5c5e2e710531dd150af629726b9e"


def sample(binary, mode, transport, report=None):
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
    start = time.perf_counter()
    response = subprocess.run(args, cwd=WORK, env=env, capture_output=True, timeout=1200)
    wall = time.perf_counter() - start
    use = resource.getrusage(resource.RUSAGE_CHILDREN)
    if report is not None:
        if any(not row.startswith(b"POOL\t") for row in response.stderr.splitlines()):
            raise ValueError(response.stderr[:400])
        report.write_bytes(response.stderr)
    if response.returncode or (response.stderr and report is None):
        raise ValueError((response.returncode, response.stdout[:800], response.stderr[:800]))
    files = response.stdout.decode().splitlines()
    fingerprint = sha256()
    for path in files:
        name = Path(path).relative_to(WORK).as_posix()
        fingerprint.update(name.encode() + b"\0" + sha256(Path(path).read_bytes()).digest())
    if len(files) != 395 or fingerprint.hexdigest() != FINGERPRINT:
        raise ValueError(f"File list or content differs, {len(files)} files {fingerprint.hexdigest()}")
    return dict(
        mode=mode,
        wall_s=round(wall, 6),
        cpu_s=round(use.ru_utime + use.ru_stime, 6),
        max_rss_kib=use.ru_maxrss,
        files=len(files),
        fingerprint=fingerprint.hexdigest(),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host", action="append", default=[], metavar="NAME=BINARY", help="Use this repo's OS transport"
    )
    parser.add_argument(
        "--shared", action="append", default=[], metavar="NAME=BINARY",
        help="Use the same port with synchronized storage for one batch",
    )
    parser.add_argument(
        "--native", action="append", default=[], metavar="NAME=BINARY", help="Use a standalone CLI"
    )
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--cpu", type=int, default=min(os.sched_getaffinity(0)))
    parser.add_argument("--mode", choices=("frontend", "check", "both"), default="both")
    parser.add_argument("--output", type=Path, default=ROOT / "target/samples.jsonl")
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
    results = {(name, mode): [] for name in compilers for mode in modes}
    with args.output.open("w") as file:
        for n in range(-args.warmup, args.rounds):
            order = list(compilers)
            pos = n % len(order)
            for name in order[pos:] + order[:pos]:
                binary, transport, digest = compilers[name]
                for mode in modes if n % 2 == 0 else reversed(modes):
                    # Isolate getrusage's high water mark from earlier compilers.
                    row = json.loads(
                        subprocess.check_output(
                            [sys.executable, "-B", __file__, "sample", binary, mode, transport]
                        )
                    )
                    row.update(name=name, transport=transport, sha256=digest, cpu=args.cpu, round=n)
                    print(json.dumps(row), file=file, flush=True)
                    print(
                        f"{n:2} {name} {mode}  {row['wall_s']:.3f} s  {row['max_rss_kib']/1024:.1f} MiB",
                        flush=True,
                    )
                    if n >= 0:
                        results[name, mode].append(row)
    print("Medians for measured rounds")
    for (name, mode), rows in results.items():
        wall, cpu, rss = (
            statistics.median(r[k] for r in rows) for k in ("wall_s", "cpu_s", "max_rss_kib")
        )
        print(f"{name} {mode}  {wall:.3f} s wall  {cpu:.3f} s CPU  {rss/1024:.1f} MiB")


if __name__ == "__main__":
    if sys.argv[1:2] == ["sample"]:
        print(json.dumps(sample(*sys.argv[2:])))
    else:
        main()
