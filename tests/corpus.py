"""Compare the packed compiler protocol against the pinned upstream test runner.

The BAML checkout supplies only test adapters. The executable under test reads
source files and options, never a reference compiler's outputs.
"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def alarm(*_):
    raise TimeoutError("compiler variant timed out")


def compare(args, suite, case, content, request, adapter):
    request.write_text(
        json.dumps(
            dict(
                version=1,
                case=case,
                lane=args.lane,
                upstream_commit=suite["upstream_commit"],
                source_hex=content.hex(),
            )
        )
    )
    oracle = args.oracle / "harness.test"
    try:
        prepared = adapter.harness(request, oracle, prepare=True)
        expected = adapter.harness(request, oracle)["variants"]
    except adapter.AdapterError as exc:
        # A few old directive tests are rejected by the pinned Go harness itself.
        yield dict(case=case, oracle_error=str(exc))
        return
    if not expected or len(expected) != len(prepared["fixtures"]):
        raise ValueError("Mismatched number of native fixtures and results")
    for fixture, reference in zip(prepared["fixtures"], expected, strict=True):
        row = dict(case=case, variant=fixture["name"])
        signal.alarm(args.timeout)
        try:
            got = adapter.compile_variant(
                args.compiler,
                fixture,
                prepared["libraries"],
                args.lane,
                packed=True,
                published_runtime=True,
                mapper_driver=args.oracle / "mapper-driver",
            )
            if got == reference:
                row["match"] = True
            else:
                row["match"] = False
                row["fields"] = [
                    key
                    for key in sorted(reference["result"].keys() | got["result"].keys())
                    if got["result"].get(key) != reference["result"].get(key)
                ]
                key = sha256(json.dumps(row).encode()).hexdigest()[:16]
                (args.output / (key + ".json")).write_text(
                    json.dumps(dict(row=row, expected=reference, actual=got), indent=2)
                )
        except (adapter.AdapterError, OSError, ValueError, KeyError, TypeError) as exc:
            row.update(match=False, error=str(exc))
        finally:
            signal.alarm(0)
        yield row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument(
        "--lane",
        choices=("emit", "emit-no-check", "types"),
        default="emit",
        help="The types lane requires the separate compiler built by tests/controls.py",
    )
    parser.add_argument("--adapters", type=Path, default=ROOT / ".tools/source/tests/compiler-suite")
    parser.add_argument("--oracle", type=Path, default=ROOT / "target/oracle")
    parser.add_argument(
        "--reference", type=Path, default=ROOT.parent / "ts-baml/.tools/typescript-reference"
    )
    parser.add_argument("--output", type=Path, default=ROOT / "target/corpus")
    parser.add_argument(
        "--limit", type=int, default=100, help="Number of cases, or zero for the full corpus"
    )
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--case", action="append", help="Exact case path within the pinned corpus")
    parser.add_argument("--timeout", type=int, default=90, help="Seconds per compiler variant")
    args = parser.parse_args()
    if args.limit < 0 or args.offset < 0 or args.timeout < 1:
        parser.error("Negative case ranges and nonpositive timeouts are invalid")
    args.compiler = args.compiler.resolve(strict=True)
    args.oracle = args.oracle.resolve()
    sys.path.insert(0, str(args.adapters.resolve()))
    import baml_adapter

    suite = json.loads((args.adapters / "corpus.json").read_text())
    if (args.oracle / "upstream-commit").read_text().strip() != suite["upstream_commit"]:
        raise ValueError("Native harness revision differs from corpus")
    (args.oracle / "mapper-driver").resolve(strict=True)
    os.environ["TS_BAML_LIB_DIR"] = str(ROOT / "lib")
    cases = sorted(suite["cases"], key=lambda name: sha256(name.encode()).digest())[args.offset :]
    if args.case:
        cases = args.case
        if not set(cases).issubset(suite["cases"]):
            parser.error("Unknown case")
    elif args.limit:
        cases = cases[: args.limit]
    if not cases:
        parser.error("Empty selection")
    signal.signal(signal.SIGALRM, alarm)
    args.output.mkdir(parents=True, exist_ok=True)
    matches = total = oracle_errors = 0
    with tempfile.TemporaryDirectory() as tmp, (args.output / "results.jsonl").open("w") as out:
        for i, case in enumerate(cases, 1):
            data = subprocess.check_output(
                [
                    "git",
                    "-C",
                    args.reference,
                    "show",
                    suite["upstream_commit"] + ":" + suite["source_prefix"] + case,
                ]
            )
            for result in compare(args, suite, case, data, Path(tmp) / "request.json", baml_adapter):
                print(json.dumps(dict(result, lane=args.lane)), file=out, flush=True)
                if "oracle_error" in result:
                    oracle_errors += 1
                    print(result, flush=True)
                    continue
                total += 1
                matches += result["match"]
                if not result["match"]:
                    print(result, flush=True)
            if i % 25 == 0 or i == len(cases):
                print(f"{i}/{len(cases)} cases, {matches}/{total} exact variants", flush=True)
    if oracle_errors:
        print(f"Native harness could not prepare or compile {oracle_errors} cases", flush=True)
    return 1 if matches != total else 2 if oracle_errors else 0


if __name__ == "__main__":
    sys.exit(main())
