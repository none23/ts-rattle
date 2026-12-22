"""Apply this exact lowering and runtime to the BAML source before the December refactor."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PINS = json.loads((ROOT / "UPSTREAM.json").read_text())
BEFORE = PINS["port_source"]["before_refactor"]


def add_baselines(repo, folder):
    # The old renderer calls the removed printer.append_bytes helper. Use the
    # refactored renderer but keep the walker at the revision of its compiler.
    path = folder / "port/sources.json"
    sources = json.loads(path.read_text())
    namespace = "ns_compiler_baselines"
    dest = folder / ".tools/source/baml_src" / namespace
    dest.mkdir()
    for name in ("capture.baml", "render.baml", "walker.baml"):
        key = namespace + "/" + name
        revision = PINS["port_source"]["commit"] if name == "render.baml" else BEFORE
        data = subprocess.check_output(["git", "-C", repo, "show", revision + ":tests/compiler-suite/" + key])
        if name == "render.baml":
            # Keep the old renderer's whitespace check. text.trim_space came later.
            data = data.replace(b"root.text.trim_space(text)", b"root.options.trim_option_value(text, true)")
        (dest / name).write_bytes(data)
        sources[key] = sha256(data).hexdigest()
    path.write_text(json.dumps(sources, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path, nargs="?", default=ROOT.parent / "ts-baml")
    parser.add_argument("--rust", action="store_true", help="Use rustc for the control build")
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument("--types", action="store_true", help="Build the test walker in target/before-types")
    args = parser.parse_args()
    reference = json.loads(
        subprocess.check_output(["git", "-C", args.repo, "show", BEFORE + ":UPSTREAM.json"])
    )
    assert reference["typescript_reference"] == PINS["typescript_reference"]
    folder = ROOT / "target" / ("before-types" if args.types else "before")
    if args.types:
        folder.mkdir(parents=True)
    for name in ["src/runtime", "scripts", "port", "target"]:
        (folder / name).mkdir(parents=True, exist_ok=True)
    for pattern in [
        "src/driver.rt",
        "src/host.c",
        "src/runtime.rt",
        "src/runtime/*.rt",
        "port/*.py",
        "scripts/build*",
    ]:
        for path in ROOT.glob(pattern):
            shutil.copy2(path, folder / path.relative_to(ROOT))
    subprocess.run(
        [sys.executable, "-B", "port/source.py", args.repo.resolve(), "--revision", BEFORE],
        cwd=folder,
        check=True,
    )
    generate = [sys.executable, "-B", "port/generate.py"]
    if args.types:
        add_baselines(args.repo, folder)
        generate += ["--no-format", "--entry", "compiler_baselines.capture_request"]
    subprocess.run(generate, cwd=folder, check=True)
    if not args.generate_only:
        compiler = "build-rust" if args.rust else "build"
        os.environ.setdefault("RATTLE", str(ROOT / ".tools/rattle-src/rattle/build/rattle"))
        subprocess.run([folder / "scripts" / compiler, "--release"], cwd=folder, check=True)


if __name__ == "__main__":
    main()
