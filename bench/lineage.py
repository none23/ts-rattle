"""Reproduce structural measurements on both BAML snapshots and the public Rust snapshots."""

import argparse
from collections import Counter
from hashlib import blake2b, sha256
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "port"))
from syntax import parse


def branches(node):
    if not isinstance(node, (tuple, list)):
        return 0
    total = 0
    if isinstance(node, tuple):
        if node[0] in ("if", "loop", "for"):
            total = 1
        elif node[0] in ("match", "catch"):
            total = max(0, len(node[2 if node[0] == "match" else 3]) - 1)
        elif node[0] == "binary" and node[1] in ("&&", "||", "??"):
            total = 1
    return total + sum(branches(element) for element in node)


def baml(folder):
    manifest = json.loads((folder / "port/sources.json").read_text())
    sizes = []
    counts = Counter(files=len(manifest))
    for name, expected in manifest.items():
        data = (folder / ".tools/source/baml_src" / name).read_bytes()
        if sha256(data).hexdigest() != expected:
            raise ValueError(name)
        counts["lines"] += len(data.splitlines())
        for item in parse(name, data.decode()):
            counts[item.kind] += 1
            if item.kind == "class" and item.name.endswith("Frame"):
                counts["frame_classes"] += 1
            counts["methods"] += len(item.methods)
            for fn in [item.data] if item.kind == "function" else item.methods:
                if fn.body is not None:
                    sizes.append(branches(fn.body))
    sizes.sort()
    return dict(
        **counts,
        bodies=len(sizes),
        decisions=sum(sizes),
        p95=sizes[math.ceil(0.95 * len(sizes)) - 1],
        p99=sizes[math.ceil(0.99 * len(sizes)) - 1],
        largest=max(sizes),
        above_25=sum(n > 25 for n in sizes),
    )


def windows(paths):
    # A multiset keeps duplicate runs from matching one window more than once.
    found = Counter()
    for path in paths:
        lines = [line.strip() for line in path.read_bytes().splitlines()]
        lines = [line for line in lines if line and not line.startswith(b"//")]
        for i in range(len(lines) - 4):
            span = b"\n".join(lines[i : i + 5])
            found[blake2b(span, digest_size=16).digest()] += 1
    return found


def port_windows(root, extension):
    areas = ("goport*", "ts_goport", "tsgo")
    return windows(
        path for area in areas for path in root.glob(f"crates/{area}/src/**/*.{extension}")
    )


def retained(old, new):
    if not old or not new:
        raise ValueError("Expected populated compiler sources in both trees")
    return dict(source_windows=old.total(), target_windows=new.total(), matched=(old & new).total())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rust", type=Path, default=ROOT / ".tools/base-ts-rust")
    parser.add_argument("--dialect", type=Path, default=ROOT / ".tools/theo-dialect")
    parser.add_argument("--native", type=Path, default=ROOT / ".tools/theo")
    args = parser.parse_args()
    rust = windows(
        [
            *args.rust.glob("crates/ts_goport/src/**/*.rs"),
            *args.rust.glob("crates/ts_goport/parts/*/src/**/*.rs"),
        ]
    )
    dialect = port_windows(args.dialect, "rs")
    native = port_windows(args.native, "rt")
    results = dict(
        before=baml(ROOT / "target/before"),
        after=baml(ROOT),
        rust_to_dialect=retained(rust, dialect),
        rust_to_native=retained(rust, native),
        dialect_to_native=retained(dialect, native),
    )
    print(json.dumps(results, indent=2))
