"""Serve the OS requests from a compiler, a watch command or a language server."""

from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import signal
import tempfile
import time

from .process import start_parent_bound


@contextmanager
def connect(requests, responses, process):
    # The guest opens its write end first. A failed guest must not strand the
    # host in an open() on the reply pipe.
    read = os.open(requests, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(read, "rb", buffering=0) as source:
        stop = time.monotonic() + 120
        while True:
            if process.poll() is not None:
                raise RuntimeError(f"compiler exited before connection ({process.returncode})")
            if time.monotonic() >= stop:
                raise TimeoutError("compiler failed to connect")
            try:
                write = os.open(responses, os.O_WRONLY | os.O_NONBLOCK)
                break
            except OSError as e:
                if e.errno != errno.ENXIO:
                    raise
                time.sleep(0.001)
        with os.fdopen(write, "wb", buffering=0) as sink:
            os.set_blocking(read, True)
            os.set_blocking(write, True)
            yield source, sink


def serve(compiler, library, args, lsp=False):
    if lsp:
        from .ata import Facts
    else:
        from .facts import Facts
    entry = "language_server_serve" if lsp else "command_serve"
    with tempfile.TemporaryDirectory(
        prefix="ts-rattle-"
    ) as directory, tempfile.TemporaryFile() as output:
        requests = Path(directory) / "requests"
        responses = Path(directory) / "responses"
        os.mkfifo(requests, 0o600)
        os.mkfifo(responses, 0o600)
        params = dict(
            request_fifo=str(requests),
            response_fifo=str(responses),
            current=os.getcwd(),
            library=library,
            args=args,
            bundled_libraries=os.environ.get("TS_RATTLE_BUNDLED_LIBRARIES") != "0",
        )
        facts = Facts()
        previous = {
            sig: signal.signal(sig, lambda *_: facts.cancel()) for sig in (signal.SIGINT, signal.SIGTERM)
        }
        process = None
        try:
            process = start_parent_bound(
                [str(compiler), entry, "--json-args", json.dumps(params)], stdout=output
            )
            with connect(requests, responses, process) as (source, sink):
                facts.serve(source, sink)
            code = process.wait()
            if code:
                return code
            output.seek(0)
            status = json.load(output)
            if type(status) is not int:
                raise RuntimeError("compiler returned an invalid status")
            return status
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            try:
                facts.close()
            finally:
                if process is not None and process.poll() is None:
                    process.kill()
                    process.wait()
