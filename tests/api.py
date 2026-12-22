"""Capture compiler API answers from Go and replay them on both public transports."""

from contextlib import contextmanager
from pathlib import Path
import runpy
import signal
import tempfile

from prepare import ROOT, SOURCE, TARGET
from services import timeout

FIXTURES = SOURCE / "tests/compiler-api"
ACCEPTANCE = runpy.run_path(FIXTURES / "ns_native_api_compiler_acceptance/native.py")
REPLAY = runpy.run_path(FIXTURES / "native_api_replay.py")
SOURCE_METHODS = REPLAY["source"]


@contextmanager
def session(folder, compiler, asynchronous=False):
    folder.mkdir()
    command = [str(compiler), "--api", "--cwd", "/api"]
    client = SOURCE_METHODS.Client(command, folder, asynchronous)
    signal.alarm(60)
    try:
        yield client
    finally:
        signal.alarm(0)
        client.close()
    errors = Path(client.stderr.name).read_text()
    assert not errors, errors


def compare(work):
    go, port = TARGET / "ts-go", ROOT / "ts-rattle"
    for scenario, count in (("program", 47), ("syntax", 3)):
        capture = work / (scenario + "-go")
        with session(capture, go) as client:
            if scenario == "program":
                result = ACCEPTANCE["scenario"](client, SOURCE_METHODS, capture)
            else:
                result = ACCEPTANCE["syntactic_scenario"](client, capture)
        rows = REPLAY["load_rows"](capture / "rows.json")
        assert len(rows) == result["calls"] == count
        for mode in ("sync", "async"):
            with session(work / (scenario + "-" + mode), port, mode == "async") as client:
                replay = REPLAY["RetainedReplay"](rows, capture_root=capture)
                replay.run(client)
                replay.finish()
            print(scenario, mode, len(rows), "responses matched")

    with session(work / "leases-go", go, True) as client:
        expected = SOURCE_METHODS.concurrency_calls(client)
    with session(work / "leases-rattle", port, True) as client:
        actual = SOURCE_METHODS.concurrency_calls(client, expected)
    assert actual["requests"] == expected["requests"] == 22
    print("22 pipelined source requests preserved leases, errors and AST bytes")


if __name__ == "__main__":
    signal.signal(signal.SIGALRM, timeout)
    with tempfile.TemporaryDirectory() as directory:
        compare(Path(directory))
