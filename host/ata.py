"""Physical npm subprocess facts; ATA decisions stay inside the Rattle session."""

from __future__ import annotations
import json, os, signal, subprocess, tempfile, threading
from pathlib import Path
from . import lsp_api as _base


class NpmProcess:
    def __init__(self, directory, args):
        self.stderr = tempfile.TemporaryFile()
        self.condition = threading.Condition()
        self.done = False
        self.output = b""
        self.error = None
        try:
            self.process = subprocess.Popen(
                [b"npm", *args], cwd=directory, stdout=subprocess.PIPE, stderr=self.stderr
            )
        except BaseException:
            self.stderr.close()
            raise
        self.reader = threading.Thread(target=self.collect, name="ts-rattle-npm-output", daemon=True)
        self.reader.start()

    def collect(self):
        try:
            output, _ = self.process.communicate()
            code = self.process.returncode
            error = (
                None
                if code == 0
                else (
                    "signal: " + signal.strsignal(-code).lower()
                    if code < 0
                    else "exit status " + str(code)
                )
            )
            with self.condition:
                self.output = output
                self.error = error
                self.done = True
                self.condition.notify_all()
        finally:
            self.stderr.close()

    def stop(self):
        with self.condition:
            if not self.done:
                try:
                    self.process.kill()
                except ProcessLookupError:
                    pass
        self.reader.join()


class Facts(_base.Facts):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.npm_lock = threading.Lock()
        self.npm_sequence = 0
        self.npm_processes = {}
        self.npm_stopped = False
        self.ata_cancelled = threading.Event()

    def request(self, request):
        op = request["op"]
        reply = self.reply()
        if op == "project_log_time":
            import time, datetime

            nanos = time.time_ns() if request["data"] == "" else int(request["data"])
            seconds = nanos // 1000000000
            local = time.localtime(seconds)
            offset = getattr(local, "tm_gmtoff", None)
            if offset is None:
                offset = int(
                    datetime.datetime.fromtimestamp(seconds).astimezone().utcoffset().total_seconds()
                )
            reply["now"] = str(nanos + 62135596800000000000)
            reply["data"] = str(offset)
            return reply
        if not op.startswith("ata_"):
            return super().request(request)
        try:
            if op == "ata_delay":
                import time

                self.ata_cancelled.wait(max(0, (int(request["deadline"]) - time.monotonic_ns()) / 1e9))
                return reply
            if op == "ata_cache_location":
                # os.UserCacheDir with the same temporary-directory fallback as osvfs.
                if os.name == "nt":
                    root = os.environ.get("LocalAppData") or tempfile.gettempdir()
                    path = os.path.join(root, "Microsoft", "TypeScript", "7.1")
                elif __import__("sys").platform == "darwin":
                    home = os.environ.get("HOME")
                    root = os.path.join(home, "Library", "Caches") if home else tempfile.gettempdir()
                    path = os.path.join(root, "typescript", "7.1")
                else:
                    root = os.environ.get("XDG_CACHE_HOME")
                    if root and not os.path.isabs(root):
                        root = tempfile.gettempdir()
                    elif not root:
                        home = os.environ.get("HOME")
                        root = os.path.join(home, ".cache") if home else tempfile.gettempdir()
                    path = os.path.join(root, "typescript", "7.1")
                reply["data"] = os.fsencode(path).hex()
                return reply
            if op == "ata_npm_start":
                args = [bytes.fromhex(value) for value in json.loads(request["data"])]
                with self.npm_lock:
                    if self.npm_stopped:
                        raise OSError("context canceled")
                    task = NpmProcess(bytes.fromhex(request["path"]), args)
                    self.npm_sequence += 1
                    handle = self.npm_sequence
                    self.npm_processes[handle] = task
                reply["value"] = handle
                return reply
            handle = int(request["handle"])
            with self.npm_lock:
                task = self.npm_processes.get(handle)
            if task is None:
                raise OSError("npm subprocess is closed")
            if op == "ata_npm_cancel":
                task.stop()
                return reply
            if op != "ata_npm_poll":
                raise ValueError("unknown ATA IO fact: " + op)
            with task.condition:
                if not task.done:
                    task.condition.wait(timeout=0.05)
                if task.done:
                    reply.update(present=True, data=task.output.hex(), error=task.error)
            if reply["present"]:
                with self.npm_lock:
                    self.npm_processes.pop(handle, None)
            return reply
        except (OSError, ValueError, TypeError) as error:
            reply.update(error=str(error), present=True)
            return reply

    def cancel(self):
        self.ata_cancelled.set()
        super().cancel()
        with self.npm_lock:
            self.npm_stopped = True
            tasks = list(self.npm_processes.values())
        for task in tasks:
            task.stop()

    def close(self):
        self.cancel()
        with self.npm_lock:
            self.npm_processes.clear()
        super().close()
