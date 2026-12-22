"""Reproduce structural measurements on both BAML snapshots and the public Rust snapshots."""

import argparse
from collections import Counter
from hashlib import blake2b, sha256
import json
import math
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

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


def module_hashes(folder):
    sources = json.loads((folder / "port/sources.json").read_text())
    # Four identity operations are inlined. All other sources get a module.
    del sources["ns_identity/reference.baml"]
    modules = {}
    for path in (folder / "src").glob("*/unit_*.rt"):
        data = path.read_bytes()
        source = data.split(b"\n", 1)[0].decode().removeprefix("// Ported from ")
        modules[source] = sources.pop(source), sha256(data).digest()
    if sources:
        raise ValueError(f"Untranslated source files in {folder}: {sorted(sources)}")
    return modules


def regeneration(before, after):
    old, new = map(module_hashes, (before, after))
    common = old.keys() & new.keys()
    same_source = {name for name in common if old[name][0] == new[name][0]}
    same_output = {name for name in common if old[name][1] == new[name][1]}
    return dict(
        shared_paths=len(common),
        unchanged_source=len(same_source),
        unchanged_both=len(same_source & same_output),
        changed_output_only=sorted(same_source - same_output),
        changed_source_only=sorted(same_output - same_source),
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


def unique_retention(original, dialect, plain):
    # Restrict each denominator to runs seen exactly once in that component.
    # One occurrence anywhere in the corresponding target component suffices.
    source, first, last = map(windows, (original, dialect, plain))
    unique = {key for key, n in source.items() if n == 1}
    unique_first = {key for key, n in first.items() if n == 1}
    if not unique or not unique_first or not last:
        raise ValueError("Missing component sources")
    return dict(
        original=len(unique),
        original_in_dialect=len(unique.intersection(first)),
        original_in_plain=len(unique.intersection(last)),
        dialect=len(unique_first),
        dialect_in_plain=len(unique_first.intersection(last)),
    )


def translated_sources():
    # Use the same five-line comparison on the two Rattle paths. Pin both
    # endpoints so later work on the compiler doesn't move these numbers.
    dialect = "f0178c65a63bf75e57137dc0c3b3eb3c2ddb24eb"
    plain = "1477befca0fe1acda6570890b6e5ba1b1167cd39"
    manifest = json.loads((ROOT / "port/sources.json").read_text())
    sources = [ROOT / ".tools/source/baml_src" / name for name in manifest]
    original = windows(sources)
    with tempfile.TemporaryDirectory() as tmp:
        snapshots = []
        for commit in (dialect, plain):
            dest = Path(tmp) / commit
            with subprocess.Popen(
                ["git", "-C", ROOT, "archive", commit, "src", "port/sources.json"],
                stdout=subprocess.PIPE,
            ) as proc:
                with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
                    archive.extractall(dest, filter="data")
                if proc.wait() or json.loads((dest / "port/sources.json").read_text()) != manifest:
                    raise ValueError(f"Missing or mismatched BAML sources at {commit}")
            snapshots.append(dest / "src")
        old, new = snapshots
        units = {p.relative_to(old) for p in old.glob("*/unit_*.rt")}
        if not units or units != {p.relative_to(new) for p in new.glob("*/unit_*.rt")}:
            raise ValueError("The two stages translated different compiler modules")
        first, last = (windows(folder.rglob("*.rt")) for folder in snapshots)
        return dict(
            dialect=dialect,
            plain=plain,
            units=len(units),
            unchanged_units=sum((old / p).read_bytes() == (new / p).read_bytes() for p in units),
            baml_to_dialect=retained(original, first),
            baml_to_plain=retained(original, last),
            dialect_to_plain=retained(first, last),
            baml_unique={
                component: unique_retention(
                    (path for path in sources if path.parent.name == "ns_" + component),
                    (old / component).rglob("*.rt"),
                    (new / component).rglob("*.rt"),
                )
                for component in ("checker", "parser")
            },
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, default=ROOT / "target/before")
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
    before, old = baml(args.before)
    after, new = baml(ROOT)
    results = dict(
        before=before,
        after=after,
        paired=paired(old, new),
        regeneration=regeneration(args.before, ROOT),
        rust_to_dialect=retained(rust, dialect),
        rust_to_native=retained(rust, native),
        dialect_to_native=retained(dialect, native),
        translated=translated_sources(),
        rust_unique={
            folder.name: unique_retention(
                (args.rust / "crates/ts_goport/src" / folder).rglob("*.rs"),
                (args.dialect / "crates/goport_core/src" / folder).rglob("*.rs"),
                (args.native / "crates/goport_core/src" / folder).rglob("*.rt"),
            )
            for folder in (Path("checker"), Path("frontend/parser"))
        },
    )
    print(json.dumps(results, indent=2))
