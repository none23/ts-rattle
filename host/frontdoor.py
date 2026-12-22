"""API startup/socket facts. Rattle owns flags, callbacks, protocol and timing."""

from __future__ import annotations
from contextlib import contextmanager
import ctypes
import io
import json
import os
import socket
import subprocess
import sys


def parse_startup(compiler, arguments, current, sensitive=None):
    automatic = sensitive is None
    if automatic:
        sensitive = os.name != "nt"
    params = {
        "args_hex": [os.fsencode(value).hex() for value in arguments],
        "current_hex": os.fsencode(current).hex(),
        "sensitive": sensitive,
        "executable_hex": (
            os.fsencode(os.path.realpath(compiler)).hex() if automatic and os.name != "nt" else ""
        ),
    }

    def parse():
        command = [os.fspath(compiler), "native_api_flags"]

        command += ["--json-args", json.dumps(params)]
        completed = subprocess.run(command, stdout=subprocess.PIPE, check=True)
        return json.loads(completed.stdout)

    result = parse()
    if automatic and os.name != "nt":
        swapped = bytes.fromhex(result["case_probe_hex"])
        try:
            os.stat(swapped)
        except FileNotFoundError:
            actual = True
        except OSError as error:
            raise OSError(f"vfs: failed to stat {os.fsdecode(swapped)!r}: {error}") from error
        else:
            actual = False
        if actual != params["sensitive"]:
            params["sensitive"] = actual
            result = parse()
    return result


def _unix_error(operation, path, error):
    # Physical net.Listen errors use the same syscall name/cause as Go's Unix listener.
    cause = os.strerror(error.errno).lower() if error.errno is not None else "invalid argument"
    return OSError(f"{operation} unix {os.fsdecode(path)}: bind: {cause}")


class PublicTransport:
    """Bind before Session initialization; accept only after it is ready."""

    def __init__(self, pipe_path, stdin=None, stdout=None):
        self.path = pipe_path
        self.stdin = stdin or sys.stdin.buffer
        self.stdout = stdout or sys.stdout.buffer
        self.listener = None
        self.windows = None
        self.abstract = (
            bool(pipe_path) and sys.platform == "linux" and os.fsencode(pipe_path).startswith(b"@")
        )
        if not pipe_path:
            return
        if os.name == "nt":
            self.windows = WindowsPipeListener(pipe_path)
            return
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            if not self.abstract:
                try:
                    os.remove(pipe_path)
                except OSError:
                    try:
                        os.rmdir(pipe_path)
                    except OSError:
                        pass
            address = b"\0" + os.fsencode(pipe_path)[1:] if self.abstract else pipe_path
            try:
                listener.bind(address)
                listener.listen(socket.SOMAXCONN)
            except OSError as error:
                raise _unix_error("listen", pipe_path, error) from error
        except BaseException:
            listener.close()
            if not self.abstract:
                try:
                    os.remove(pipe_path)
                except OSError:
                    pass
            raise
        self.listener = listener

    @contextmanager
    def accept(self):
        if not self.path:
            yield self.stdin, self.stdout
            return
        if self.windows is not None:
            with self.windows.accept() as stream:
                yield stream, stream
            return
        connection, _ = self.listener.accept()
        with connection:
            with connection.makefile("rwb", buffering=0) as stream:
                yield stream, stream

    def close(self):
        if self.windows is not None:
            self.windows.close()
            self.windows = None
        if self.listener is not None:
            self.listener.close()
            self.listener = None
            if not self.abstract:
                try:
                    os.remove(self.path)
                except OSError:
                    pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


@contextmanager
def public_streams(pipe_path, stdin=None, stdout=None):
    with PublicTransport(pipe_path, stdin, stdout) as transport:
        with transport.accept() as streams:
            yield streams


class WindowsPipeStream(io.RawIOBase):
    """Byte-mode Win32 pipe; no multiprocessing/authentication/framing layer."""

    def __init__(self, kernel, handle):
        super().__init__()
        self.kernel = kernel
        self.handle = handle

    def readable(self):
        return True

    def writable(self):
        return True

    def read(self, count=-1):
        if count < 0:
            count = 65536
        if count == 0:
            return b""
        buffer = ctypes.create_string_buffer(count)
        actual = ctypes.c_ulong()
        if not self.kernel.ReadFile(self.handle, buffer, count, ctypes.byref(actual), None):
            code = ctypes.get_last_error()
            if code in (109, 232):
                return b""  # ERROR_BROKEN_PIPE / ERROR_NO_DATA.
            raise ctypes.WinError(code)
        return buffer.raw[: actual.value]

    def readinto(self, buffer):
        data = self.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)

    def write(self, data):
        view = memoryview(data)
        written = 0
        while written < len(view):
            chunk = bytes(view[written : written + 0xFFFFFFFF])
            buffer = ctypes.create_string_buffer(chunk)
            actual = ctypes.c_ulong()
            if not self.kernel.WriteFile(self.handle, buffer, len(chunk), ctypes.byref(actual), None):
                raise ctypes.WinError(ctypes.get_last_error())
            if not actual.value:
                raise BrokenPipeError("zero-byte pipe write")
            written += actual.value
        return written

    def flush(self):
        pass  # The byte stream is unbuffered; WriteFile publishes its own bytes.

    def close(self):
        if not self.closed:
            self.kernel.CloseHandle(self.handle)
        super().close()


class WindowsPipeListener:
    """Raw byte-mode Win32 named pipe; no extra public framing."""

    def __init__(self, path):
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateNamedPipeW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
        ]
        kernel.CreateNamedPipeW.restype = wintypes.HANDLE
        kernel.ConnectNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
        kernel.ConnectNamedPipe.restype = wintypes.BOOL
        kernel.ReadFile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]
        kernel.ReadFile.restype = wintypes.BOOL
        kernel.WriteFile.argtypes = kernel.ReadFile.argtypes
        kernel.WriteFile.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.CreateNamedPipeW(os.fsdecode(path), 3 | 0x00080000, 0, 255, 0, 0, 0, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        self.kernel = kernel
        self.stream = WindowsPipeStream(kernel, handle)

    @contextmanager
    def accept(self):
        if not self.kernel.ConnectNamedPipe(self.stream.handle, None) and ctypes.get_last_error() != 535:
            raise ctypes.WinError(ctypes.get_last_error())
        with io.BufferedRWPair(self.stream, self.stream) as buffered:
            yield buffered

    def close(self):
        self.stream.close()
