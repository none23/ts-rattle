"""Compare Effect projects to the Rust CLI pinned by the BAML checkout."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from prepare import ROOT, SOURCE, TARGET

sys.path.insert(0, str(SOURCE / "tests/compiler-suite"))
import effect_cases as fixtures


def compile_project(binary, prepared, case, single_threaded):
    with tempfile.TemporaryDirectory() as temp:
        workspace = shutil.copytree(
            prepared / "projects" / case["identity"], Path(temp) / "project", symlinks=True
        )
        cwd = workspace / fixtures.relative(case["cwd"])
        cwd.mkdir(exist_ok=True, parents=True)
        modules = prepared / "modules" / case["suite"] / "node_modules" if case["links"] else None
        before = fixtures.inventory(workspace)
        command = [binary, "-p", case["config"], "--pretty", "false"]
        if single_threaded:
            command.append("--singleThreaded")
        result = subprocess.run(command, cwd=cwd, capture_output=True, timeout=600)
        after = fixtures.inventory(workspace)
        return dict(
            exit=result.returncode,
            stdout=fixtures.normalize(result.stdout, workspace, cwd, modules),
            stderr=fixtures.normalize(result.stderr, workspace, cwd, modules),
            outputs={
                k: after.get(k) for k in before.keys() | after.keys() if before.get(k) != after.get(k)
            },
        )


def compare(args, case):
    key = case["identity"]
    try:
        expected = compile_project(args.reference, args.prepared, case, args.single_threaded)
        got = compile_project(ROOT / "ts-rattle", args.prepared, case, args.single_threaded)
    except subprocess.TimeoutExpired as err:
        return dict(case=key, match=False, timeout=str(err.cmd[0]))
    match = got == expected and got["exit"] in (0, 1, 2)
    # The historical Go-generated expectations are independent of the pinned Rust CLI.
    findings = fixtures.expectations(case["expected"], got)
    if not match or findings:
        path = args.output / f"{key}.json"
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(json.dumps(dict(reference=expected, actual=got, findings=findings), indent=2))
    return dict(case=key, match=match, expectation=not findings, exit=got["exit"])


def verify_inputs(prepared, data):
    current = fixtures.inventory(prepared)
    current.pop("manifest.json")
    if current != data["prepared_files"]:
        raise ValueError("Prepared inputs changed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepared", type=Path, default=TARGET / "effect-prepared")
    parser.add_argument("--reference", type=Path, default=TARGET / "ts-rust71/release/tsgo")
    parser.add_argument("--compiler", type=Path, default=TARGET / "ts-rattle")
    parser.add_argument(
        "--single-threaded", action="store_true", help="Pass --singleThreaded to both CLIs"
    )
    parser.add_argument("--output", type=Path, default=TARGET / "effect-results")
    parser.add_argument("--suite", choices=(*fixtures.SUITES, "focused"))
    parser.add_argument("--case", action="append")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    args.reference = args.reference.resolve(strict=True)
    args.compiler = args.compiler.resolve(strict=True)
    args.prepared = args.prepared.resolve(strict=True)
    manifest = args.prepared / "manifest.json"
    data = json.loads(manifest.read_text())
    if data["reference_revision"] != fixtures.RUST_REVISION:
        parser.error("Wrong Effect fixture revision")
    cases = [c for c in data["cases"] if not args.suite or c["identity"].startswith(args.suite + "/")]
    if args.case:
        cases = [c for c in cases if c["identity"] in args.case]
        if len(cases) != len(set(args.case)):
            parser.error("Unknown fixture")
    if not cases or not all(c.get("available", True) for c in cases):
        parser.error("Missing fixture or Effect package")
    os.environ.update(DO_NOT_TRACK="1", GOMAXPROCS="1", RAYON_NUM_THREADS="1")
    os.environ["TS_RATTLE_BIN"] = str(args.compiler)
    verify_inputs(args.prepared, data)
    versions = [
        subprocess.check_output([cli, "--version"], text=True).strip()
        for cli in (args.reference, ROOT / "ts-rattle")
    ]
    if versions != ["Version 7.1.0-dev"] * 2:
        parser.error(f"Wrong compiler versions {versions}")
    inputs = dict(manifest=manifest, reference=args.reference, compiler=args.compiler)
    run = dict(
        **{key: fixtures.digest(path) for key, path in inputs.items()},
        single_threaded=args.single_threaded,
        suite=args.suite,
        selection=args.case,
    )
    identity = args.output / "run.json"
    log = args.output / "results.jsonl"
    rows = []
    if args.resume:
        if json.loads(identity.read_text()) != run:
            parser.error("Run inputs changed")
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        if [r["case"] for r in rows] != [c["identity"] for c in cases[: len(rows)]]:
            parser.error("Fixture order changed")
    else:
        args.output.mkdir(parents=True)
        identity.write_text(json.dumps(run, indent=2) + "\n")
    with log.open("a") as stream:
        for case in cases[len(rows) :]:
            row = compare(args, case)
            rows.append(row)
            print(json.dumps(row), file=stream, flush=True)
            if not row["match"] or len(rows) % 10 == 0:
                print(f"{len(rows)}/{len(cases)}", row, flush=True)
    verify_inputs(args.prepared, data)
    if any(fixtures.digest(path) != run[key] for key, path in inputs.items()):
        raise ValueError("Run inputs changed")
    summary = dict(
        **run,
        cases=len(rows),
        matched=sum(r["match"] for r in rows),
        expectations=sum(bool(r.get("expectation")) for r in rows),
        results=fixtures.digest(log),
    )
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(summary)
    if summary["matched"] != len(rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
