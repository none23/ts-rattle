"""Check real project emit, including which outputs survive declaration errors."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from prepare import ROOT, WORK


def compile_project(work, cli, flags):
    output = work / "dist"
    if output.exists():
        raise ValueError("The fixture must start with an empty output directory")
    result = subprocess.run(
        [
            cli,
            "--singleThreaded",
            "--pretty",
            "false",
            "-p",
            "tsconfig.matched.json",
            "--noEmit",
            "false",
            "--sourceMap",
            "--outDir",
            "./dist",
            *flags,
        ],
        cwd=work,
        env=dict(os.environ, GOMAXPROCS="1", BAML_TELEMETRY="off", TS_BAML_RECORDING="off"),
        capture_output=True,
        timeout=1200,
    )
    files = {
        path.relative_to(output).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in sorted(output.rglob("*"))
        if path.is_file()
    }
    if output.exists():
        shutil.rmtree(output)
    return (result.returncode, result.stdout, result.stderr), files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT / "target/ts-rattle")
    args = parser.parse_args()
    binary = args.compiler.resolve(strict=True)
    modes = {
        "js": ["--rootDir", "src"],
        "declarations": ["--declaration", "--declarationMap"],
    }
    with tempfile.TemporaryDirectory() as tmp:
        work = shutil.copytree(WORK, Path(tmp) / "contracts")
        for mode, flags in modes.items():
            expected, files = compile_project(work, ROOT / "target/ts-go", flags)
            status, stdout, stderr = expected
            codes = re.findall(r"error (TS\d+):", stdout.decode())
            if not files or stderr or (mode == "js" and (status or stdout)):
                raise ValueError(f"Unexpected reference result for {mode}: {expected}")
            if mode == "declarations" and (status != 1 or codes != ["TS7056"] * 5 + ["TS5011"]):
                raise ValueError(f"Unexpected reference diagnostics: {expected}")
            actual, outputs = compile_project(work, binary, flags)
            if actual != expected:
                raise ValueError(f"{mode}: expected {expected}, got {actual}")
            if outputs != files:
                keys = files.keys() | outputs.keys()
                raise ValueError(sorted(k for k in keys if files.get(k) != outputs.get(k)))
            digest = sha256(json.dumps(files).encode()).hexdigest()
            print(
                json.dumps(
                    dict(mode=mode, exit=status, diagnostics=codes, files=len(files), sha256=digest)
                ),
                flush=True,
            )


if __name__ == "__main__":
    main()
