"""Connect a Rattle command to Microsoft's virtual filesystem and build observations."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".tools/source/tests/compiler-suite"))
from host.command import connect
from host.facts import Facts
from host.process import start_parent_bound
from upstream_build import command_arguments, TESTING_OPS, MAPPER_OPS

# Only the TestSys operations go to the fixture. Locks, channels and the request
# multiplexer still use the production host, even for simultaneous watch sessions.
FIXTURE_OPS = (
    TESTING_OPS
    | MAPPER_OPS
    | set(
        "stat read entries realpath write append remove remove_recursive file_info "
        "chtimes set_mtime clock environment console tty columns".split()
    )
)


def execute(args, socket_file, facts, output):
    lock = threading.Lock()
    errors = []

    def request(message):
        if message["op"] not in FIXTURE_OPS:
            return facts.request(message)
        with lock:
            try:
                socket_file.write(json.dumps(message).encode() + b"\n")
                socket_file.flush()
                result = json.loads(socket_file.readline())
                if "unsupported upstream TestSys fact" in (result.get("error") or ""):
                    raise ValueError(result["error"])
                return result
            except Exception as exc:
                errors.append(exc)
                raise

    requests, responses = (args.runtime_dir / name for name in ("requests", "responses"))
    for path in (requests, responses):
        os.mkfifo(path, 0o600)
    params = dict(
        request_fifo=str(requests),
        response_fifo=str(responses),
        current=args.cwd,
        library=args.library,
        args=command_arguments(args.argv_json),
    )
    command = [args.compiler, args.entry, "--json-args", json.dumps(params)]
    process = start_parent_bound(command, stdout=output)
    try:
        with connect(requests, responses, process) as (source, sink):
            facts.serve(source, sink, request_handler=request)
        if process.wait():
            raise subprocess.CalledProcessError(process.returncode, command)
        if errors:
            raise errors[0]
        output.seek(0)
        status = json.load(output)
        if type(status) is not int or not 0 <= status <= 5:
            raise ValueError(f"Invalid CLI status {status}")
        print(json.dumps(dict(guest_exit=process.returncode, status=status, native_semantic_calls=0)))
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        requests.unlink()
        responses.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("compiler", "entry", "host-socket", "cwd", "library", "argv-json"):
        parser.add_argument("--" + arg, required=True)
    parser.add_argument("--runtime-dir", type=Path, required=True)
    args = parser.parse_args()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.connect(args.host_socket)
        with connection.makefile("rwb") as stream, closing(
            Facts()
        ) as facts, tempfile.TemporaryFile() as out:
            execute(args, stream, facts, out)


if __name__ == "__main__":
    main()
