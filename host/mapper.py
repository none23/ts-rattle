"""Physical child-process facts for content mappers. Protocol policy is Rattle."""

from collections import deque
import os
import errno
import stat
import re
import json
import subprocess
import threading
import time

GO_SPACE = "\t\n\v\f\r \u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"


def quote(value):
    # strconv.Quote preserves valid printable UTF-8 and escapes invalid bytes.
    result = '"'
    for character in value.decode("utf-8", errors="surrogateescape"):
        code = ord(character)
        if code >= 0xDC80 and code <= 0xDCFF:
            result += "\\x%02x" % (code - 0xDC00)
        elif character in {'"', "\\"}:
            result += "\\" + character
        elif code in {7, 8, 9, 10, 11, 12, 13}:
            result += "\\" + {7: "a", 8: "b", 9: "t", 10: "n", 11: "v", 12: "f", 13: "r"}[code]
        elif code < 32 or code == 127:
            result += "\\x%02x" % code
        elif not character.isprintable():
            result += ("\\u%04x" if code <= 65535 else "\\U%08x") % code
        else:
            result += character
    return result + '"'


class Process:
    def __init__(self, argv, cwd):
        executable = argv[0]
        if b"/" not in executable:
            denied = False
            resolved = None
            for directory in (
                os.environb.get(b"PATH", b"").split(b":") if os.environb.get(b"PATH") else []
            ):
                candidate = os.path.join(directory or b".", executable)
                try:
                    info = os.stat(candidate)
                    if stat.S_ISDIR(info.st_mode) or not os.access(
                        candidate, os.X_OK, effective_ids=True
                    ):
                        denied = True
                        continue
                except OSError as error:
                    if error.errno not in (errno.ENOENT, errno.ENOTDIR):
                        denied = True
                    continue
                if not os.path.isabs(candidate) and "execerrdot=0" not in os.environ.get("GODEBUG", ""):
                    raise OSError(
                        errno.EACCES,
                        "cannot run executable found relative to current directory",
                        executable,
                    )
                resolved = candidate
                break
            if resolved is None:
                detail = "permission denied" if denied else "executable file not found in $PATH"
                raise FileNotFoundError(errno.ENOENT, detail, executable)
            executable = resolved
        self.process = subprocess.Popen(
            argv,
            executable=executable,
            cwd=cwd or None,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        self.condition = threading.Condition()
        self.messages = deque()
        self.lines = deque()
        self.error = None
        self.closed = False
        self.write_lock = threading.Lock()
        self.close_lock = threading.Lock()
        self.reader = threading.Thread(target=self.read, name="mapper-stdout", daemon=True)
        self.stderr_reader = threading.Thread(target=self.read_stderr, name="mapper-stderr", daemon=True)
        self.reader.start()
        self.stderr_reader.start()

    def read(self):
        try:
            source = self.process.stdout
            while True:
                count = None
                while True:
                    line = source.readline()
                    if not line or not line.endswith(b"\n"):
                        raise EOFError("EOF")
                    if line == b"\r\n":
                        break
                    if b":" not in line:
                        raise ValueError("jsonrpc: invalid header: " + quote(line))
                    key, value = line.split(b":", 1)
                    if key == b"Content-Length":
                        value = (
                            value.decode("utf-8", errors="surrogateescape")
                            .strip(GO_SPACE)
                            .encode("utf-8", errors="surrogateescape")
                        )
                        if re.fullmatch(rb"[+-]?[0-9]+", value) is None:
                            raise ValueError(
                                "jsonrpc: invalid content length: parse error: strconv.ParseInt: "
                                + quote(value)
                                + ": invalid syntax"
                            )
                        count = int(value)
                        if count < -(1 << 63) or count >= 1 << 63:
                            raise ValueError(
                                "jsonrpc: invalid content length: parse error: strconv.ParseInt: "
                                + quote(value)
                                + ": value out of range"
                            )
                        if count < 0:
                            raise ValueError(f"jsonrpc: invalid content length: negative value {count}")
                if count is None or count == 0:
                    raise ValueError("jsonrpc: no content length")
                body = bytearray()
                while len(body) < count:
                    part = source.read(count - len(body))
                    if not part:
                        raise EOFError("jsonrpc: read content: " + ("unexpected EOF" if body else "EOF"))
                    body.extend(part)
                with self.condition:
                    self.messages.append(bytes(body))
                    self.condition.notify_all()
        except BaseException as error:
            with self.condition:
                self.error = str(error)
                self.condition.notify_all()

    def read_stderr(self):
        source = self.process.stderr
        while True:
            line = source.readline()
            if not line:
                return
            if line.endswith(b"\n"):
                line = line[:-1]
            if line.endswith(b"\r"):
                line = line[:-1]
            with self.condition:
                self.lines.append(line)

    def write(self, data):
        with self.write_lock:
            self.process.stdin.write(b"Content-Length: " + str(len(data)).encode() + b"\r\n\r\n")
            self.process.stdin.write(data)
            self.process.stdin.flush()

    def read_message(self, deadline):
        with self.condition:
            while not self.messages and self.error is None and not self.closed:
                wait = None if not deadline else max(0, (deadline - time.monotonic_ns()) / 1e9)
                if wait == 0:
                    return None, True
                self.condition.wait(wait)
            if self.messages:
                return self.messages.popleft(), False
            raise EOFError(self.error or "content mapper process is closed")

    def close(self):
        with self.close_lock:
            with self.condition:
                if self.closed:
                    return
                self.closed = True
                self.condition.notify_all()
            # Closing the Native spawner kills the child rather than sending a
            # protocol shutdown notification. Reap before releasing the handle.
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait()
            self.process.stdin.close()
            # Drain buffered replies and diagnostics before closing the read ends.
            self.reader.join(timeout=5)
            self.stderr_reader.join(timeout=5)
            self.process.stdout.close()
            self.process.stderr.close()
            if self.reader.is_alive() or self.stderr_reader.is_alive():
                raise RuntimeError("content mapper pipe reader did not close")

    def facts(self, response):
        status = self.process.poll()
        response["present"] = status is not None
        response["value"] = 0 if status is None else (-1 if status < 0 else status)
        with self.condition:
            response["entries"] = [
                {"name": line.hex(), "file": False, "directory": False, "symlink": False}
                for line in self.lines
            ]
            self.lines.clear()


class MapperProcesses:
    def __init__(self):
        self.next_handle = 0
        self.processes = {}

    def request(self, request, response):
        import json

        op = request["op"]
        if op == "mapper_spawn":
            value = json.loads(request["data"])
            argv = [bytes.fromhex(arg) for arg in value["argv"]]
            cwd = bytes.fromhex(value["cwd"])
            try:
                process = Process(argv, cwd)
            except OSError as error:
                # Raw operation and errno facts; Rattle formats the Go exec error.
                kind = "exec" if error.filename == argv[0] and b"/" not in argv[0] else "fork/exec"
                if cwd and error.filename == cwd:
                    kind = "chdir"
                detail = error.strerror or os.strerror(error.errno)
                response.update(
                    error=detail[:1].lower() + detail[1:],
                    data=json.dumps(
                        {"kind": kind, "path": (error.filename or argv[0]).hex()}, separators=(",", ":")
                    )
                    .encode()
                    .hex(),
                )
                return response
            self.next_handle += 1
            self.processes[self.next_handle] = process
            response["value"] = self.next_handle
            return response
        process = self.processes.get(int(request["handle"]))
        if process is None:
            if op != "mapper_close":
                response["error"] = "content mapper process is closed"
            return response
        try:
            if op == "mapper_write":
                process.write(bytes.fromhex(request["data"]))
            elif op == "mapper_read":
                value, timed_out = process.read_message(int(request["deadline"]))
                response["flag"] = timed_out
                if timed_out:
                    response["error"] = "context deadline exceeded"
                else:
                    response["data"] = value.hex()
            elif op == "mapper_close":
                process.close()
                self.processes.pop(int(request["handle"]), None)
            else:
                raise ValueError("unknown mapper process operation " + op)
        except (OSError, ValueError, EOFError) as error:
            response["error"] = str(error)
        finally:
            process.facts(response)
        return response

    def close(self):
        errors = []
        for process in list(self.processes.values()):
            try:
                process.close()
            except BaseException as error:
                errors.append(error)
        self.processes.clear()
        if errors:
            raise errors[0]
