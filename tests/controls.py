"""Lower the original BAML compiler assertions to a separate test binary and check their ordered labels."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys

from prepare import extract, ROOT, REVISION, stage_port

DEST = ROOT / "target/controls"
INPUT = DEST / "input"
API = INPUT / "tests/compiler-api"
TOOLS = DEST / ".tools"
CASES = TOOLS / "source"
# Suites that inspect structures which the port replaced, so they have nothing to check here.
LEFT_OUT = {
    "flow_cache_keys",  # 128-bit reference keys; strings now
    "generated_name_identity",  # registering each node with a naming context; records on nodes now
    "indexed_instantiation_reentry",  # resumable instantiation frames; plain recursion now
    "nodebuilder_factory_seed",  # counted node numbers; addresses now
    "runtime_profiling",  # trace blocks of the BAML runtime
    "structured_member_sorting",  # precomputed source file order
    "symbol_identity_links",  # identity memos on symbols
    "union_property_identity_set",  # the same memos
}


def order_acquisition_callbacks():
    file = API / "ns_native_api_acquisition/assertions.baml"
    source = file.read_text()
    marker = '        require(method == "cache/paused", "real module callback");'
    if source.count(marker) != 1:
        raise ValueError("Unknown acquisition fixture")
    helper = (ROOT / "tests/cases/acquisition_order.baml").read_text()
    file.write_text(source.replace(marker, "        await_candidate(self, raw);\n" + marker) + "\n" + helper)


def prepare(repo, original_order):
    extract(
        repo,
        REVISION,
        INPUT,
        "baml.toml",
        "baml_src",
        "tests/compiler-api",
        "tests/compiler-suite/ns_compiler_baselines",
        "scripts",
    )
    # Two stale test inputs in the Git snapshot have
    # fixes here. Only repair test setup, leaving all expected labels untouched.
    shutil.copyfile(ROOT / "tests/cases/custom_markup.baml", API / "ns_lsp_hover/custom_markup.baml")
    file = API / "ns_declaration_functions/assertions.baml"
    file.write_text(
        file.read_text().replace(
            "PrinterEmitContext { emit_helpers:",
            "PrinterEmitContext { snippet_elements: {}, emit_helpers:",
        )
    )
    # The rest of the assertions read the checker's structures by their current names.
    subprocess.run(["git", "apply", f"--directory={INPUT.relative_to(ROOT)}", ROOT / "tests/cases/controls.patch"], cwd=ROOT, check=True)
    if not original_order:
        order_acquisition_callbacks()
    api = runpy.run_path(str(API / "run.py"))
    names = [name for name in api["EXPRESSION_NAMES"] if name not in LEFT_OUT]
    calls = {name: api["namespace_invocations"](name) for name in names}
    # These helper namespaces are shared between suites in the pinned runner.
    fixtures = (
        "native_api_projections",
        "declaration_name_visibility",
        "structured_types",
        "es_class_fields",
        "structured_relations",
        "type_declaration_checks",
        "type_references",
        "anonymous_types",
        "nodebuilder_types",
        "declaration_functions",
    )
    entries = [
        source for ns in (*names, *fixtures) for source in sorted((API / ("ns_" + ns)).glob("*.baml"))
    ]
    entries.extend(
        [
            API / "ns_project_manager/fixtures.baml",
            API / "ns_class_private_fields/fixtures.baml",
            INPUT / "baml_src/ns_checker/checker_symbol_merging_test.baml",
        ]
    )
    # Include the complete production image in the same type-checked program.
    entries.extend(
        INPUT / "baml_src" / path for path in json.loads((ROOT / "port/sources.json").read_text())
    )
    entries.extend(sorted((INPUT / "tests/compiler-suite/ns_compiler_baselines").glob("*.baml")))
    project, _ = api["stage_project"](entries)
    libs = TOOLS / "typescript-reference/tsc/internal/bundled/libs"
    libs.parent.mkdir(exist_ok=True, parents=True)
    if not libs.exists():
        libs.symlink_to(ROOT / "lib", target_is_directory=True)
    # Two suites resolve the bundled lib directory from Git's common directory.
    if not (DEST / ".git").is_dir():
        subprocess.run(["git", "init", "-q", DEST], check=True)
    api["stage_expression_inputs"](project, TOOLS, names)
    batch = project / "baml_src/ns_cli/run_control.baml"
    batch.write_text(api["expression_control_dispatcher"](calls))
    if CASES.is_symlink():
        CASES.unlink()
    CASES.symlink_to(project, target_is_directory=True)
    (DEST / "port").mkdir(exist_ok=True)
    manifest = {
        str(p.relative_to(project / "baml_src")): sha256(p.read_bytes()).hexdigest()
        for p in sorted((project / "baml_src").rglob("*.baml"))
    }
    (DEST / "port/sources.json").write_text(json.dumps(manifest, indent=2))
    (DEST / "calls.json").write_text(json.dumps(calls, indent=2))
    print(
        f"{len(names)} suites, {sum(map(len, calls.values()))} requests, {len(manifest)} BAML sources",
        flush=True,
    )


def generate():
    stage_port(DEST)
    shutil.copyfile(ROOT / "tests/support.rt", DEST / "src/support.rt")
    subprocess.run(
        [
            sys.executable,
            "-B",
            "port/generate.py",
            "--no-format",
            "--entry",
            "cli.run_control",
            "--entry",
            "compiler_baselines.capture_request",
        ],
        cwd=DEST,
        check=True,
    )

    with (DEST / "src/main.rt").open("a") as root:
        root.write("\nmod support;\npub use support::*;\n")


def test(compiler, selected):
    calls = json.loads((DEST / "calls.json").read_text())
    if set(selected) - calls.keys():
        raise ValueError("Unknown suites")
    env = dict(
        os.environ,
        TS_BAML_PROJECT_ROOT=str(INPUT),
        TS_BAML_LIB_DIR=str(ROOT / "lib"),
        TS_BAML_MAPPER_DRIVER=str(ROOT / "target/oracle/mapper-driver"),
        PYTHONDONTWRITEBYTECODE="1",
    )
    results = {}
    with (DEST / "results.jsonl").open("w") as fp:
        for name in selected or calls:
            labels = []
            completed = 0
            expected = json.loads((API / ("ns_" + name) / "expected-labels.json").read_text())
            for target, argv in calls[name]:
                params = dict(target=target)
                if argv:
                    params.update(json.loads(argv[-1]))
                try:
                    value = subprocess.run(
                        [compiler, "run_control", "--json-args", json.dumps(params)],
                        env=env,
                        cwd=CASES.resolve(),
                        capture_output=True,
                        timeout=120,
                    )
                    if value.returncode:
                        raise ValueError((params, value.returncode, value.stderr[-800:]))
                    labels.extend(json.loads(value.stdout))
                    completed += 1
                except (ValueError, subprocess.TimeoutExpired) as exc:
                    print(name, exc, flush=True)
                    break
            results[name] = completed == len(calls[name]) and labels == expected
            row = dict(name=name, match=results[name], labels=len(labels), calls=completed)
            if not results[name]:
                row.update(got=labels, expected=expected)
                print(f"{name} differs, {len(labels)}/{len(expected)} labels", flush=True)
            print(json.dumps(row), file=fp, flush=True)
            if len(results) % 25 == 0 or len(results) == len(selected or calls):
                print(f"{sum(results.values())}/{len(results)} suites match", flush=True)
    return int(not all(results.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "generate", "test"))
    parser.add_argument("--source", type=Path, help="Git checkout of the BAML source and its tests")
    parser.add_argument("--compiler", type=Path, default=DEST / "target/ts-rattle")
    parser.add_argument("--suite", action="append", default=[])
    parser.add_argument(
        "--original-order", action="store_true", help="Prepare the unsynchronized API acquisition fixture"
    )
    args = parser.parse_args()
    if args.action == "prepare":
        if not args.source:
            parser.error("Supply --source")
        prepare(args.source.resolve(), args.original_order)
    elif args.action == "generate":
        generate()
    else:
        return test(args.compiler.resolve(strict=True), args.suite)


if __name__ == "__main__":
    sys.exit(main())
