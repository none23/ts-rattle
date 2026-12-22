"""Serve the pinned TS7 API protocol through one retained Rattle session."""

from __future__ import annotations

from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time

from . import callbacks, facts as os_facts, frontdoor, protocol as wire
from .process import start_parent_bound


@contextmanager
def connected_pipes(request_fifo, response_fifo, process):
    """A failed guest must not leave the launcher blocked opening a FIFO."""
    deadline = time.monotonic() + 120
    while True:
        if process.poll() is not None:
            raise RuntimeError(f"Rattle API guest exited before connection: {process.returncode}")
        if time.monotonic() >= deadline:
            raise TimeoutError("Rattle API guest did not connect in 120 seconds")
        try:
            descriptor = os.open(request_fifo, os.O_WRONLY | os.O_NONBLOCK)
            break
        except OSError as error:
            if error.errno != errno.ENXIO:
                raise
            time.sleep(0.02)
    os.set_blocking(descriptor, True)
    with os.fdopen(descriptor, "wb", buffering=0) as requests:
        descriptor = os.open(response_fifo, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb", buffering=0) as responses:
            while not select.select([responses], [], [], 0.1)[0]:
                if process.poll() is not None:
                    raise RuntimeError(f"Rattle API guest exited before readiness: {process.returncode}")
                if time.monotonic() >= deadline:
                    raise TimeoutError("Rattle API guest did not become ready in 120 seconds")
            os.set_blocking(descriptor, True)
            yield requests, responses


def serve(compiler, library, arguments):
    startup = frontdoor.parse_startup(compiler, arguments, os.getcwd())
    if startup["exit"]:
        sys.stderr.buffer.write(bytes.fromhex(startup["stderr_hex"]))
        return startup["exit"]
    public_path = bytes.fromhex(startup["pipe_hex"])
    try:
        public_transport = frontdoor.PublicTransport(public_path)
    except OSError as error:
        sys.stderr.buffer.write(os.fsencode("failed to create pipe transport: " + str(error)) + b"\n")
        sys.stderr.buffer.flush()
        return 1
    with public_transport, tempfile.TemporaryDirectory(prefix="ts-rattle-api-") as directory:
        owned = Path(directory)
        request_fifo, response_fifo = owned / "requests", owned / "responses"
        os.mkfifo(request_fifo, 0o600)
        os.mkfifo(response_fifo, 0o600)
        asynchronous = startup["asynchronous"]
        params = {
            "request_fifo": str(request_fifo),
            "response_fifo": str(response_fifo),
            "current": ".",
            "library": library,
            "current_hex": startup["current_hex"],
            "sensitive": startup["sensitive"],
            "use_binary_responses": not asynchronous,
            "callbacks_hex": startup["callbacks_hex"],
            "collect_timing": startup["timing"],
            "run_external_code": startup["run_external_code"],
            "bundled_libraries": os.environ.get("TS_RATTLE_BUNDLED_LIBRARIES") != "0",
        }
        with (owned / "guest-stdout").open("wb") as guest_out:
            facts = os_facts.Facts(console=sys.stderr.buffer)
            process = None
            try:
                process = start_parent_bound(
                    [str(compiler), "native_api_command_serve", "--json-args", json.dumps(params)],
                    stdout=guest_out,
                )
                with connected_pipes(request_fifo, response_fifo, process) as (requests, responses):
                    ready = wire.private_response(requests, responses, facts)
                    if not ready or not ready.get("ready"):
                        raise RuntimeError("Rattle API session did not become ready")
                    try:
                        with public_transport.accept() as (public_input, public_output):
                            callbacks.Bridge(public_input, public_output, asynchronous).run(
                                requests, responses, facts
                            )
                    except OSError as error:
                        sys.stderr.buffer.write(
                            os.fsencode("failed to accept connection: " + str(error)) + b"\n"
                        )
                        sys.stderr.buffer.flush()
                        return 1
                status = process.wait(timeout=30)
                if status == 0:
                    guest_out.flush()
                    result = json.loads((owned / "guest-stdout").read_bytes())
                    if result["error"] is not None:
                        print(result["error"], file=sys.stderr)
                    return result["exit"]
                return status
            finally:
                facts.close()
                if process is not None and process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
