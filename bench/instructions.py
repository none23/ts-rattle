"""Count user-space instructions in the compiler itself on the timed project."""

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import shlex
import tempfile

from run import sample, use_base_pages


def counters(path):
    counts = {}
    for line in path.read_text().splitlines():
        event = json.loads(line)
        # Hybrid CPUs report the other core type too, with no time scheduled.
        if event["event-runtime"] == 0:
            continue
        name = event["event"].removesuffix(":u").removesuffix("/u").split("/")[-1]
        if name in counts or event["pcnt-running"] != 100:
            raise ValueError(f"Ambiguous or multiplexed counter: {event}")
        counts[name] = int(float(event["counter-value"]))
    if counts.keys() != {"instructions", "cycles"} or not all(counts.values()):
        raise ValueError(f"Expected two active user-space counters: {counts}")
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("compiler", type=Path)
    parser.add_argument("--transport", choices=("native", "host", "shared"), default="native")
    parser.add_argument("--cpu", type=int, default=min(os.sched_getaffinity(0)))
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("At least one round is required")
    os.sched_setaffinity(0, {args.cpu})
    exe = args.compiler.resolve(strict=True)
    with exe.open("rb") as program:
        digest = file_digest(program, "sha256").hexdigest()
    meta = dict(
        name=args.name, sha256=digest, cpu=args.cpu, page_bytes=use_base_pages(), transport=args.transport
    )
    with tempfile.TemporaryDirectory() as tmp:
        # For hosted builds, put perf behind the Python transport. Both paths
        # use the same argument list and input verification as a timed run.
        wrapper = Path(tmp).resolve() / "compiler"
        path = wrapper.with_suffix(".jsonl")
        command = shlex.join([
            "perf", "stat", "--json", "--no-big-num", "-e", "instructions:u,cycles:u",
            "--output", str(path), "--", str(exe),
        ])
        wrapper.write_text("#!/bin/sh\nexec " + command + ' "$@"\n')
        wrapper.chmod(0o700)
        modes = ["frontend", "check"]
        for n in range(args.rounds):
            for mode in modes:
                row = sample(wrapper, mode, args.transport)
                result = dict(meta, round=n, mode=mode, files=row["files"], fingerprint=row["fingerprint"])
                print(json.dumps(dict(result, **counters(path))), flush=True)
                path.unlink()
            modes.reverse()


if __name__ == "__main__":
    main()
