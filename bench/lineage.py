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


def branches(node, syntax):
    if not isinstance(node, (tuple, list)):
        return 0
    total = 0
    if isinstance(node, tuple):
        kind = node[0]
        if kind in ("if", "loop", "for") and len(node) >= 4:
            total = 1
        elif kind in ("match", "catch") and len(node) >= 3:
            arms = node[2 if kind == "match" else 3]
            guards = sum(guard is not None for _, guard, _ in arms)
            syntax["arm_guards"] += guards
            total = max(0, len(arms) - 1) + guards
        elif kind == "binary" and node[1] in ("&&", "||", "??"):
            total = 1
        elif kind == "field" and len(node) == 4 and node[3]:
            # A single ?. can guard several fields. Charge each guarded field.
            syntax["guarded_fields"] += 1
            total = 1
        elif kind == "let" and len(node) == 5 and node[4] is not None:
            syntax["let_else"] += 1
            total = 1
        elif kind == "new" and len(node) == 3:
            syntax["record_spreads"] += sum(name is None for name, _ in node[2])
    return total + sum(branches(element, syntax) for element in node)


def baml(folder):
    manifest = json.loads((folder / "port/sources.json").read_text())
    functions = {}
    counts = Counter(files=len(manifest), const=0)
    syntax = Counter(guarded_fields=0, let_else=0, arm_guards=0, record_spreads=0)
    for name, expected in manifest.items():
        data = (folder / ".tools/source/baml_src" / name).read_bytes()
        if sha256(data).hexdigest() != expected:
            raise ValueError(name)
        namespace = name.partition("/")[0]
        counts["lines"] += len(data.splitlines())
        for item in parse(name, data.decode()):
            counts[item.kind] += 1
            if item.kind == "class" and item.name.endswith("Frame"):
                counts["frame_classes"] += 1
            counts["methods"] += len(item.methods)
            for fn in [item.data] if item.kind == "function" else item.methods:
                if fn.body is not None:
                    receiver = item.data if item.kind == "implement" else None
                    key = namespace, item.kind, item.name, receiver, fn.name
                    if key in functions:
                        raise ValueError(f"Ambiguous function {key}")
                    body = sha256(json.dumps(fn.body).encode()).digest()
                    syntax["generic_functions"] += bool(fn.generic)
                    syntax["with_callback"] += any("->" in ty for _, ty, _ in fn.params)
                    functions[key] = branches(fn.body, syntax), body
    return dict(**counts, syntax=syntax, **distribution(functions.values())), functions


def distribution(values):
    sizes = sorted(n for n, _ in values)
    return dict(
        bodies=len(sizes),
        decisions=sum(sizes),
        p95=sizes[math.ceil(0.95 * len(sizes)) - 1],
        p99=sizes[math.ceil(0.99 * len(sizes)) - 1],
        largest=max(sizes),
        above_25=sum(n > 25 for n in sizes),
    )


def paired(old, new):
    # Exclude additions and removals, including renames. A function can move
    # files within a namespace and keep its name.
    common = old.keys() & new.keys()
    return dict(
        before=distribution(old[key] for key in common),
        after=distribution(new[key] for key in common),
        same_body=sum(old[key][1] == new[key][1] for key in common),
        fewer_branches=sum(old[key][0] > new[key][0] for key in common),
        more_branches=sum(old[key][0] < new[key][0] for key in common),
        only_before=len(old) - len(common),
        only_after=len(new) - len(common),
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
    before, old = baml(ROOT / "target/before")
    after, new = baml(ROOT)
    results = dict(
        before=before,
        after=after,
        paired=paired(old, new),
        rust_to_dialect=retained(rust, dialect),
        rust_to_native=retained(rust, native),
        dialect_to_native=retained(dialect, native),
    )
    print(json.dumps(results, indent=2))
