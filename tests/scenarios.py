"""Run Microsoft's CLI, build and watch scenarios with Rattle behind the upstream test system."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from prepare import ROOT, SOURCE, TARGET, TS, extract, go_environment, stage_port

SUITE = SOURCE / "tests/compiler-suite"
DEST = TARGET / "scenarios"
PROJECT = DEST / "tsc"
BRIDGE = DEST / "bridge"
BINARY = DEST / "target/ts-rattle"
SELECTIONS = ("finite-cli-build", "watch", "watch-direct")
sys.path.insert(0, str(SUITE))


def generate():
    stage_port(DEST)
    manifest = json.loads((ROOT / "port/sources.json").read_text())
    source = DEST / ".tools/source/baml_src"
    for name in manifest:
        dest = source / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SOURCE / "baml_src" / name, dest)
    entries = []
    for module in ("upstream_build", "upstream_watch"):
        name = f"ns_{module}/observer.baml"
        dest = source / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SUITE / f"{module}.baml", dest)
        manifest[name] = sha256(dest.read_bytes()).hexdigest()
        entries.extend(["--entry", f"{module}.{module}_serve"])
    (DEST / "port/sources.json").write_text(json.dumps(manifest, indent=2))
    # Give the test watcher the same shared storage as production watch sessions.
    driver = DEST / "src/driver.rt"
    driver.write_text(
        driver.read_text().replace('"watch_serve"', '"watch_serve" | "upstream_watch_serve"')
    )
    subprocess.run(
        [sys.executable, "-B", "port/generate.py", "--no-format", *entries], cwd=DEST, check=True
    )


def bridge(args):
    import upstream_build

    cache = args.baml.resolve() / ".tools"
    reference = (args.reference or cache / "typescript-reference").resolve()
    go = (args.go or cache / "go-1.27.1/bin/go").resolve(strict=True)
    if upstream_build.PIN != TS["commit"]:
        raise ValueError("Unexpected TypeScript revision in test adapter")
    upstream_build.ROOT = ROOT
    upstream_build.REFERENCE = reference
    if not (BRIDGE / "overlay.json").exists():
        # The harness discovers tests relative to its own compiled source paths.
        # Never let baseline writes reach the original checkout or the corpus oracle.
        extract(
            reference,
            TS["commit"],
            DEST,
            "tsc/go.mod",
            "tsc/go.sum",
            "tsc/internal",
            "tsc/cmd",
            *(
                f"tsc/testdata/baselines/reference/{suite}"
                for suite in ("tsc", "tsbuild", "tscWatch", "tsbuildWatch")
            ),
        )
        upstream_build.prepare_watch(BRIDGE, PROJECT)
    recipe = json.loads((BRIDGE / "ready.json").read_text())
    subprocess.run(
        [go, *recipe["compile_command"][1:]], env=go_environment(cache), cwd=PROJECT, check=True
    )


def family(group, directory):
    import upstream_suite as native

    directory.mkdir()
    commands = directory / "commands"
    commands.mkdir()
    tracking = directory / "baseline-tracking"
    tracking.mkdir()
    category = group["category"]
    entry = native.CATEGORY_ENTRIES[category]
    observer = [
        sys.executable,
        "-I",
        "-B",
        str(ROOT / "tests/observer.py"),
        "--compiler",
        str(BINARY),
        "--entry",
        entry,
    ]
    # "baml" is the adapter's external compiler mode. A missing command is a
    # hard failure in this mode, so the test cannot silently fall back to Go.
    env = dict(
        PATH=os.environ["PATH"],
        DO_NOT_TRACK="1",
        GOMAXPROCS="1",
        GOWORK="off",
        GOENV="off",
        TS_TEST_PROGRAM_SINGLE_THREADED="true",
        TSGO_BASELINE_TRACKING_DIR=str(tracking),
        TS_BAML_UPSTREAM_BUILD_BACKEND="baml",
        TS_BAML_UPSTREAM_BUILD_OUTPUT=str(commands),
        TS_BAML_UPSTREAM_BUILD_COMMAND=json.dumps(observer),
        TS_BAML_UPSTREAM_WATCH_TIMEOUT_SECONDS="1800",
    )
    cmd = [
        BRIDGE / "native-bridge.test",
        "-test.run",
        native.scenario_selector(group),
        "-test.parallel",
        "1",
        "-test.timeout",
        "3600s",
        "-test.v",
    ]
    test = subprocess.run(cmd, env=env, cwd=PROJECT, capture_output=True)
    (directory / "stdout").write_bytes(test.stdout)
    (directory / "stderr").write_bytes(test.stderr)
    cases = native.outcomes(test.stdout.decode(), (category,))
    receipts = native.command_receipts(list(commands.glob("command-*/adapter.stdout")))
    ok = (
        test.returncode == 0
        and cases == dict.fromkeys(group["scenarios"], "PASS")
        and len(receipts) == group["expected_commands"]
        and all(
            r.get("guest_exit") == 0
            and r.get("native_semantic_calls") == 0
            and type(r.get("status")) is int
            and 0 <= r["status"] <= 5
            for r in receipts
        )
    )
    result = dict(ok=ok, exit=test.returncode, cases=cases, commands=len(receipts))
    native.save(directory / "result.json", result)
    return result


def run(args):
    import upstream_suite as native

    selection = SUITE / (args.suite + ".json")
    groups, _ = native.invocation_groups(
        argparse.Namespace(selection=selection, expected_commands=None, expected_scenarios=None)
    )
    if args.family:
        groups = [g for g in groups if g["function"] in args.family]
        if {g["function"] for g in groups} != set(args.family):
            raise ValueError("Unknown test family")
    output = (args.output or DEST / args.suite).resolve()
    output.mkdir(parents=True)
    runs = {}
    for group in groups:
        key = group["function"] + "-" + group["category"]
        row = runs[key] = family(group, output / key)
        status = "PASS" if row["ok"] else "FAIL"
        print(f"{status} {key}   {len(row['cases'])} scenarios, {row['commands']} commands", flush=True)
    summary = dict(
        revision=TS["commit"],
        suite=args.suite,
        compiler=native.digest(BINARY),
        bridge=native.digest(BRIDGE / "native-bridge.test"),
        selection=native.digest(selection),
        scenarios=sum(len(r["cases"]) for r in runs.values()),
        commands=sum(r["commands"] for r in runs.values()),
        failed=[k for k, r in runs.items() if not r["ok"]],
    )
    native.save(output / "summary.json", summary)
    print(json.dumps(summary))
    if summary["failed"]:
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("generate", "bridge", "run"))
    parser.add_argument("--suite", choices=SELECTIONS, default=SELECTIONS[0])
    parser.add_argument("--family", action="append")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--baml", type=Path, default=ROOT.parent / "ts-baml")
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--go", type=Path)
    args = parser.parse_args()
    DEST.mkdir(exist_ok=True, parents=True)
    if args.action == "generate":
        generate()
    elif args.action == "bridge":
        bridge(args)
    else:
        run(args)


if __name__ == "__main__":
    main()
