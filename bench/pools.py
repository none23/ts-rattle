"""Count what the compiler stores while checking the matched project, outside timing runs."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from prepare import ROOT
from run import sample

# Keep the observation out of production builds. An invocation has a fresh heap
# and no deletion, so the final length of each pool counts its allocations.
REPORT = """
fn count<T: Stored>(h: &Heap, name: &str) {
    let pool = T::pool(h).access();
    if pool.len() != 0 {
        eprintln!("POOL\\t{}\\t{}\\t{}", name, pool.len(), std::mem::size_of::<T>());
    }
}
"""


def trace_sites(dest):
    # Propagate the caller through the collection constructors so the line
    # number refers to the generated code that asked for the allocation.
    path = dest / "src/runtime.rt"
    text = path.read_text()
    alloc = "pub fn alloc<T: Stored>"
    begin = "    let mut data = T::pool(h).access();"
    if text.count(alloc) != 1 or text.count(begin) != 1:
        raise ValueError("Cannot locate the typed pool allocator")
    text = text.replace(alloc, "#[track_caller]\n" + alloc)
    text = text.replace(begin, """    if T::TAG == <Vec<Id<crate::checker::Type>> as Stored>::TAG {
        record_site("type_lists");
    } else if T::TAG == <Vec<u8> as Stored>::TAG {
        record_site("byte_buffers");
    }
""" + begin)
    path.write_text(text + (ROOT / "bench/sites.rt").read_text())
    pattern = (
        r"(?m)^( *)(pub fn (?:new_list|list|from_array|from_hex|bytes|buffer|slice|"
        r"suffix|concat|zeroes|to_utf8|map_items|convert)\b)"
    )
    for name in ("strings", "collections"):
        path = dest / f"src/runtime/{name}.rt"
        path.write_text(re.sub(pattern, r"\1#[track_caller]\n\1\2", path.read_text()))


def enable_locations(dest):
    # A confined Rattle crate reports an empty Location even with track_caller.
    # An .rs root opts in to locations for the whole crate while keeping each
    # .rt child in plain Rattle. Only the instrumented copy uses this entry.
    main = dest / "src/main.rt"
    main.with_suffix(".rs").write_text(main.read_text().replace("#[unconfined]\n", ""))
    build = dest / "scripts/build"
    build.write_text(build.read_text().replace("src/main.rt", "src/main.rs"))


def meter(source, dest, sites=False):
    shutil.copytree(source / "src", dest / "src")
    shutil.copytree(source / "scripts", dest / "scripts")
    heap = (dest / "src/heap.rt").read_text()
    names = re.findall(r"^impl Stored for (.+?) \{", heap, re.M)
    if not names:
        raise ValueError("No typed pools")
    code = [REPORT]
    calls = []
    for start in range(0, len(names), 64):
        fn = f"report_{start}"
        code.append(f"fn {fn}(h: &Heap) {{")
        for name in names[start : start + 64]:
            code.append(f'count::<{name}>(h, "{name}");')
        calls.append(f"{fn}(&h);")
        code.append("}")
    driver = dest / "src/driver.rt"
    text = driver.read_text()
    marker = "    match result {"
    if text.count(marker) != 1:
        raise ValueError("Cannot locate the end of the request")
    if sites:
        trace_sites(dest)
        calls.append("    report_sites();")
    driver.write_text(text.replace(marker, "\n".join([*calls, marker])) + "\n".join(code))


def category(name):
    if name == "Vec<u8>":
        return "byte_buffers"
    if name.startswith("Vec<"):
        return "lists"
    if name.startswith("Table<"):
        return "maps"
    if name.endswith("Frame"):
        return "frames"
    return "other"


def summarize(report, sites=False):
    counts = {}
    locations = {}
    groups = {}
    slot_bytes = {}
    for row in report.read_text().splitlines():
        marker, name, n, size = row.split("\t")
        if marker != "POOL" or name in counts:
            raise ValueError(row)
        if sites and name.startswith("@"):
            group, path = name[1:].split("|", 1)
            key = path.rsplit("/src/", 1)[-1]
            if not key:
                raise ValueError("Compiler omitted the allocation site")
            locations.setdefault(group, {})[key] = int(n)
            continue
        counts[name] = dict(count=int(n), item_bytes=int(size))
        kind = category(name)
        groups[kind] = groups.get(kind, 0) + int(n)
        slot_bytes[kind] = slot_bytes.get(kind, 0) + int(n) * int(size)
    if not counts:
        raise ValueError("No allocations reported")
    if sites:
        for group, name in (("byte_buffers", "Vec<u8>"), ("type_lists", "Vec<Id<checker::Type>>")):
            if sum(locations[group].values()) != counts[name]["count"]:
                raise ValueError(f"Call sites do not add up for {name}")
        out = report.with_name(f"{report.stem}-sites.json")
        out.write_text(json.dumps(locations, indent=2, sort_keys=True) + "\n")
    print(groups, sum(groups.values()), flush=True)
    return dict(totals=groups, slot_bytes=slot_bytes, types=counts)


def measure(exe, dest, sites=False):
    # Use independent processes so the checker cannot affect frontend counts.
    for mode in ("frontend", "check"):
        report = dest / f"{mode}.tsv"
        sample(exe, mode, "host", report)
        print(mode, end=" ")
        results = summarize(report, sites)
        (dest / f"{mode}.json").write_text(json.dumps(results, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", type=str, help="Unique directory suffix under target/")
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--rust", action="store_true", help="Build with rustc")
    parser.add_argument("--sites", action="store_true", help="Trace byte buffers and checker type lists")
    args = parser.parse_args()
    if not re.fullmatch("[a-zA-Z0-9_-]+", args.name):
        parser.error("Invalid suffix")
    dest = ROOT / "target" / ("pools-" + args.name)
    dest.mkdir()
    meter(args.source, dest, args.sites)
    if args.sites and not args.rust:
        enable_locations(dest)
    env = dict(os.environ)
    env.setdefault("RATTLE", str(ROOT / ".tools/rattle-src/rattle/build/rattle"))
    script = "build-rust" if args.rust else "build"
    subprocess.run([dest / "scripts" / script, "--release"], env=env, cwd=dest, check=True)
    exe = dest / "target" / ("ts-rust" if args.rust else "ts-rattle")
    measure(exe, dest, args.sites)


if __name__ == "__main__":
    main()
