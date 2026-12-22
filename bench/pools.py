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


def meter(source, dest):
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


def summarize(report):
    counts = {}
    groups = {}
    slot_bytes = {}
    for row in report.read_text().splitlines():
        marker, name, n, size = row.split("\t")
        if marker != "POOL" or name in counts:
            raise ValueError(row)
        counts[name] = dict(count=int(n), item_bytes=int(size))
        kind = category(name)
        groups[kind] = groups.get(kind, 0) + int(n)
        slot_bytes[kind] = slot_bytes.get(kind, 0) + int(n) * int(size)
    if not counts:
        raise ValueError("No allocations reported")
    print(groups, sum(groups.values()), flush=True)
    return dict(totals=groups, slot_bytes=slot_bytes, types=counts)


def measure(exe, dest):
    # Use independent processes so the checker cannot affect frontend counts.
    for mode in ("frontend", "check"):
        report = dest / f"{mode}.tsv"
        sample(exe, mode, "host", report)
        print(mode, end=" ")
        results = summarize(report)
        (dest / f"{mode}.json").write_text(json.dumps(results, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", type=str, help="Unique directory suffix under target/")
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--rust", action="store_true", help="Build with rustc")
    args = parser.parse_args()
    if not re.fullmatch("[a-zA-Z0-9_-]+", args.name):
        parser.error("Invalid suffix")
    dest = ROOT / "target" / ("pools-" + args.name)
    dest.mkdir()
    meter(args.source, dest)
    env = dict(os.environ)
    env.setdefault("RATTLE", str(ROOT / ".tools/rattle-src/rattle/build/rattle"))
    script = "build-rust" if args.rust else "build"
    subprocess.run([dest / "scripts" / script, "--release"], env=env, cwd=dest, check=True)
    exe = dest / "target" / ("ts-rust" if args.rust else "ts-rattle")
    measure(exe, dest)


if __name__ == "__main__":
    main()
