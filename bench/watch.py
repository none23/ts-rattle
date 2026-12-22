"""Measure live compiler memory after each completed edit on Linux."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile

from prepare import ROOT
from run import use_base_pages


def memory(pid):
    # The Rattle launcher and its compiler are separate processes. Exclude
    # mapped code, whose proportional share can change as other jobs finish.
    proc = Path("/proc") / str(pid)
    children = set()
    for path in (proc / "task").glob("*/children"):
        try:
            children.update(path.read_text().split())
        except FileNotFoundError:
            # Host threads can finish between listing tasks and reading children.
            continue
    rows = (proc / "smaps_rollup").read_text().splitlines()
    own = sum(int(r.split()[1]) for r in rows if r.startswith(("Pss_Anon:", "SwapPss:")))
    return own + sum(memory(child) for child in children)


def edit(work, n):
    # Truncating first can trigger a separate rebuild of an empty file.
    # Pad the valid literals so successive writes never shrink the source.
    value = f" {n} " if n % 2 else f'"{n}"'
    data = f"let answer: number = {value};\n".encode()
    with (work / "x.ts").open("r+b" if n else "wb", buffering=0) as source:
        if source.write(data) != len(data):
            raise OSError("Short write to the watched source")


def observe(work, process, steps):
    for n in range(steps + 1):
        if n:
            edit(work, n)
        signal.alarm(90)
        output = b""
        while True:
            line = process.stdout.readline()
            if not line:
                raise RuntimeError(f"Watcher exited at edit {n}: {output[-500:]!r}")
            output += line
            if b"Found " in line:
                break
        signal.alarm(0)
        expected = b"Found 0 errors." if n % 2 else b"Found 1 error."
        if expected not in line or output.count(b"TS2322") != 1 - n % 2:
            raise ValueError(f"Unexpected diagnostics at edit {n}: {output[-500:]!r}")
        yield memory(process.pid)


def timeout(*_):
    raise TimeoutError("Watcher did not report a completed cycle")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("compiler", type=Path)
    parser.add_argument("--host", action="store_true", help="Use this repo's OS transport")
    parser.add_argument("--steps", type=int, default=50)
    args = parser.parse_args()
    binary = args.compiler.resolve(strict=True)
    page_bytes = use_base_pages()
    signal.signal(signal.SIGALRM, timeout)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        libs = ["lib.es5.d.ts", "lib.decorators.d.ts", "lib.decorators.legacy.d.ts"]
        for lib in libs:
            shutil.copyfile(ROOT / "lib" / lib, work / lib)
        opts = dict(strict=True, noLib=True, skipLibCheck=True, noEmit=True)
        config = dict(compilerOptions=opts, files=[*libs, "x.ts"])
        (work / "tsconfig.json").write_text(json.dumps(config))
        edit(work, 0)
        env = dict(
            os.environ,
            GOMAXPROCS="1",
            RAYON_NUM_THREADS="1",
            DO_NOT_TRACK="1",
            BAML_TELEMETRY="off",
            TS_BAML_RECORDING="off",
        )
        if args.host:
            env["TS_RATTLE_BIN"] = str(binary)
        exe = ROOT / "ts-rattle" if args.host else binary
        cmd = [exe, "--watch", "--pretty", "false", "--preserveWatchOutput"]
        with subprocess.Popen(
            cmd, cwd=work, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True
        ) as process:
            try:
                values = list(observe(work, process, args.steps))
            finally:
                signal.alarm(0)
                process.send_signal(signal.SIGINT)
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    raise
        if process.returncode not in (0, -signal.SIGINT, 130):
            raise ValueError(process.returncode)
    digest = sha256(binary.read_bytes()).hexdigest()
    print(json.dumps(dict(name=args.name, sha256=digest, page_bytes=page_bytes, kib=values)))


if __name__ == "__main__":
    main()
