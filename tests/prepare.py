"""Build the TypeScript CLI and the native corpus oracle from pinned Git objects."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "port"))
from source import REVISION, SOURCE

TS = json.loads((ROOT / "UPSTREAM.json").read_text())["typescript_reference"]
TARGET = ROOT / "target"


def extract(repo, revision, out, *paths):
    with subprocess.Popen(
        ["git", "-C", repo, "archive", revision, *paths], stdout=subprocess.PIPE
    ) as process:
        with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
            archive.extractall(out, filter="data")
    if process.returncode:
        raise RuntimeError(f"Missing {revision} in {repo}")


def stage_port(dest):
    for pattern in (
        "port/*.py",
        "port/changes.patch",
        "scripts/*.py",
        "scripts/build",
        "src/host.c",
        "src/driver.rt",
        "src/native.rt",
        "src/runtime.rt",
        "src/runtime/*.rt",
    ):
        for path in ROOT.glob(pattern):
            out = dest / path.relative_to(ROOT)
            out.parent.mkdir(exist_ok=True, parents=True)
            shutil.copy(path, out)
    # A release starts from a heap that holds the library files.
    if not (dest / "lib").exists():
        (dest / "lib").symlink_to(ROOT / "lib", target_is_directory=True)


def go_environment(cache):
    env = dict(
        os.environ,
        GOENV="off",
        GOWORK="off",
        GOTOOLCHAIN="local",
        GOMAXPROCS="2",
        GOFLAGS="-mod=readonly",
        GOCACHE=str(ROOT / ".tools/go-cache"),
        GOMODCACHE=str(TARGET / "oracle/mod-cache"),
    )
    if (cache / "go-mod-cache/cache/download").is_dir():
        env.setdefault(
            "GOPROXY", (cache / "go-mod-cache/cache/download").as_uri() + ",https://proxy.golang.org"
        )
    return env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baml", type=Path, default=ROOT.parent / "ts-baml")
    parser.add_argument("--reference", type=Path, help="Microsoft TypeScript Git clone")
    parser.add_argument("--go", type=Path, help="Go 1.27 toolchain")
    args = parser.parse_args()
    cache = args.baml.resolve() / ".tools"
    reference = args.reference or cache / "typescript-reference"
    go = args.go or cache / "go-1.27.1/bin/go"
    if not go.is_file():
        parser.error("Supply --go /path/to/go or install the sibling ts-baml project's Go toolchain")
    go = go.resolve()
    print(subprocess.check_output([go, "version"], text=True).strip(), flush=True)
    extract(
        args.baml,
        REVISION,
        SOURCE,
        "UPSTREAM.json",
        "baml_src/ns_ast/kinds_generated.baml",
        "scripts/ts-baml-api-protocol.py",
        "tests/compiler-suite",
        "tests/cli-smoke/lsp_lifecycle.py",
        "tests/compiler-api/native_api_replay.py",
        "tests/compiler-api/ns_native_api_compiler_acceptance/native.py",
        "tests/compiler-api/ns_native_api_session/native.py",
        "tests/compiler-api/ns_native_api_source_methods/native.py",
        "tests/compiler-api/ns_lsp_server/native.py",
        "tests/compiler-api/ns_lsp_hover/native.py",
        "tests/compiler-api/ns_lsp_hover/fixture.ts",
        *(
            f"tests/compiler-api/ns_lsp_{name}/cases.json"
            for name in ("display", "auto_insert", "unknown_script_fallback", "completion")
        ),
    )
    suite = SOURCE / "tests/compiler-suite"
    if json.loads((suite / "corpus.json").read_text())["upstream_commit"] != TS["commit"]:
        raise ValueError("Wrong TypeScript pin in corpus")
    out = TARGET / "oracle"
    out.mkdir(exist_ok=True, parents=True)
    env = go_environment(cache)

    # The test harness calls runtime.Caller to locate its own go.mod and test
    # data at startup. Keep the pinned source at the path recorded by Go.
    root = out / ("typescript-" + TS["commit"])
    if not root.exists():
        with tempfile.TemporaryDirectory(dir=out) as directory:
            extract(reference, TS["commit"], directory, "tsc")
            (Path(directory) / "tsc").rename(root)

    def build(*args):
        print("Building", args[-1], flush=True)
        subprocess.run([go, *args], cwd=root, check=True, env=env)

    # Build the ordinary CLI before adding the upstream harness's test-only bridges.
    build("build", "-tags=embed", "-o", TARGET / "ts-go", "./cmd/tsc")
    native = suite / "native"
    shutil.copytree(
        native / "mapper-driver", root / "cmd/compiler-suite-mapper-driver", dirs_exist_ok=True
    )
    for filename, dest in [
        ("adapter_test.go", "testrunner/compiler_suite_adapter_test.go"),
        ("harness_bridge.go", "testutil/harnessutil/compiler_suite_bridge.go"),
        ("type_symbol_bridge.go", "testutil/tsbaseline/compiler_suite_type_symbols.go"),
    ]:
        shutil.copyfile(native / filename, root / "internal" / dest)
    flags = [
        f"-gcflags=github.com/microsoft/TypeScript/tsc/internal/{name}=-N -l"
        for name in ("ast", "checker")
    ]
    build("test", *flags, "-c", "-o", out / "harness.test", "./internal/testrunner")
    build("build", *flags, "-o", out / "mapper-driver", "./cmd/compiler-suite-mapper-driver")
    subprocess.run([out / "harness.test", "-test.run=^$"], check=True)
    (out / "upstream-commit").write_text(TS["commit"] + "\n")


if __name__ == "__main__":
    main()
