"""OS facts for the Rattle watch owner. No compiler or rebuild policy lives here."""

from __future__ import annotations

from collections import deque
import ctypes
import errno
import json
import os
import platform
from pathlib import Path
import select
import shutil
import stat
import struct
import sys
import threading
import time


# go-osstat v0.2.8 memory/memory_linux.go. This samples physical kernel
# memory, not this Python process, the Rust process, or cgroup memory usage.
def system_memory(data=None):
    if data is None:
        data = Path("/proc/meminfo").read_bytes()
    values = {b"MemTotal": 0, b"MemFree": 0, b"Buffers": 0, b"Cached": 0, b"MemAvailable": 0}
    available = False
    whitespace = "\t\n\v\f\r \u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
    for line in data.split(b"\n"):
        # bufio.ScanLines strips one CR; its default max token is 64KiB.
        if len(line) >= 65536:
            raise ValueError("/proc/meminfo scan token too long")
        if line.endswith(b"\r"):
            line = line[:-1]
        name, colon, raw = line.partition(b":")
        if not colon or name not in values:
            continue
        text = raw.decode("utf-8", errors="surrogateescape").rstrip("kB").strip(whitespace)
        if text and all("0" <= char <= "9" for char in text):
            significant = text.lstrip("0") or "0"
            value = int(significant) if len(significant) <= 20 else 0x10000000000000000
            if value <= 0xFFFFFFFFFFFFFFFF:
                values[name] = (value * 1024) & 0xFFFFFFFFFFFFFFFF
        if name == b"MemAvailable":
            available = True
    total = values[b"MemTotal"]
    used = total - (
        values[b"MemAvailable"]
        if available
        else values[b"MemFree"] + values[b"Buffers"] + values[b"Cached"]
    )
    return total, used & 0xFFFFFFFFFFFFFFFF


from .mapper import MapperProcesses
from . import callbacks as _callback_module

GO_EPOCH_NS = 62135596800000000000
INOTIFY_MASK = 0x100 | 0x200 | 0x400 | 2 | 0x800 | 0x40 | 0x80 | 0x02000000 | 0x01000000 | 0x04000000


class Timespec(ctypes.Structure):
    _fields_ = [("Sec", ctypes.c_long), ("Nsec", ctypes.c_long)]


class LinuxStat(ctypes.Structure):
    _fields_ = [
        ("Dev", ctypes.c_ulong),
        ("Ino", ctypes.c_ulong),
        ("Nlink", ctypes.c_ulong),
        ("Mode", ctypes.c_uint),
        ("Uid", ctypes.c_uint),
        ("Gid", ctypes.c_uint),
        ("X__pad0", ctypes.c_int),
        ("Rdev", ctypes.c_ulong),
        ("Size", ctypes.c_long),
        ("Blksize", ctypes.c_long),
        ("Blocks", ctypes.c_long),
        ("Atim", Timespec),
        ("Mtim", Timespec),
        ("Ctim", Timespec),
        ("X__unused", ctypes.c_long * 3),
    ]


def native_file_info(path):
    if b"\0" in path:
        raise OSError(errno.EINVAL, "invalid argument", path)
    if not sys.platform.startswith("linux") or platform.machine() not in ("x86_64", "amd64"):
        raise OSError(errno.ENOSYS, "Native Stat_t facts require Linux/amd64")
    library = ctypes.CDLL(None, use_errno=True)
    library.stat.argtypes = [ctypes.c_char_p, ctypes.POINTER(LinuxStat)]
    library.stat.restype = ctypes.c_int
    value = LinuxStat()
    if library.stat(path, ctypes.byref(value)) != 0:
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()), path)
    mode = value.Mode & 0o777
    for test, bit in [
        (stat.S_ISDIR, 1 << 31),
        (stat.S_ISLNK, 1 << 27),
        (stat.S_ISBLK, 1 << 26),
        (stat.S_ISFIFO, 1 << 25),
        (stat.S_ISSOCK, 1 << 24),
    ]:
        if test(value.Mode):
            mode |= bit
    if stat.S_ISCHR(value.Mode):
        mode |= (1 << 26) | (1 << 21)
    for native, bit in [(stat.S_ISUID, 1 << 23), (stat.S_ISGID, 1 << 22), (stat.S_ISVTX, 1 << 20)]:
        if value.Mode & native:
            mode |= bit
    if not any(
        test(value.Mode)
        for test in (
            stat.S_ISDIR,
            stat.S_ISLNK,
            stat.S_ISBLK,
            stat.S_ISCHR,
            stat.S_ISFIFO,
            stat.S_ISSOCK,
            stat.S_ISREG,
        )
    ):
        mode |= 1 << 19
    system = {}
    for name, _kind in LinuxStat._fields_:
        item = getattr(value, name)
        if isinstance(item, Timespec):
            system[name] = {"Sec": str(item.Sec), "Nsec": str(item.Nsec)}
        elif name == "X__unused":
            system[name] = [str(number) for number in item]
        else:
            system[name] = str(item)
    name = os.path.basename(path.rstrip(b"/")) if path.rstrip(b"/") else b"/"
    return {
        "name": name.hex(),
        "size": str(value.Size),
        "mode": mode,
        "modified": {"seconds": str(value.Mtim.Sec), "nanoseconds": value.Mtim.Nsec},
        "system": system,
    }


def write_ensuring_directory(path, data, append=False):
    def write():
        with open(path, "ab" if append else "wb") as output:
            output.write(data)

    try:
        write()
    except OSError:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write()


def change_times(path, access, modified):
    """Go Chtimes' atomic UTIME_OMIT semantics, including zero-time fields."""
    if not sys.platform.startswith("linux"):
        if access is None or modified is None:
            raise OSError(errno.ENOSYS, "atomic preserved file times require the platform host")
        os.utime(path, ns=(access, modified))
        return
    library = ctypes.CDLL(None, use_errno=True)
    library.utimensat.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.POINTER(Timespec), ctypes.c_int]
    library.utimensat.restype = ctypes.c_int
    values = (Timespec * 2)()
    for i, value in enumerate((access, modified)):
        if value is None:
            values[i].Sec, values[i].Nsec = 0, 1073741822
        else:
            values[i].Sec, values[i].Nsec = divmod(value, 1000000000)
    if library.utimensat(-100, path, values, 0) != 0:
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()), path)


def read_frame(stream):
    head = stream.read(4)
    if not head:
        return None
    while len(head) < 4:
        part = stream.read(4 - len(head))
        if not part:
            raise EOFError("truncated watch frame header")
        head += part
    (count,) = struct.unpack("<I", head)
    if count == 0 or count > 64 * 1024 * 1024:
        raise ValueError("invalid watch frame size")
    data = bytearray()
    while len(data) < count:
        part = stream.read(count - len(data))
        if not part:
            raise EOFError("truncated watch frame")
        data.extend(part)
    return json.loads(data)


def write_frame(stream, value):
    data = json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode()
    frame = memoryview(struct.pack("<I", len(data)) + data)
    while frame:
        written = stream.write(frame)
        if written is None or written <= 0:
            raise BrokenPipeError("watch facts frame write made no progress")
        frame = frame[written:]
    stream.flush()


class CheckerSemaphore:
    """A real counting permit. This never reads or drains watcher events."""

    def __init__(self, capacity):
        if capacity <= 0:
            raise ValueError("checker semaphore capacity must be positive")
        self.capacity = capacity
        self.available = capacity
        self.closed = False
        self.condition = threading.Condition()

    def acquire(self):
        with self.condition:
            while self.available == 0 and not self.closed:
                self.condition.wait()
            if self.closed:
                raise OSError(errno.EBADF, "checker semaphore host closed")
            self.available -= 1

    def release(self):
        with self.condition:
            if self.available == self.capacity:
                raise RuntimeError("checker semaphore released without a permit")
            self.available += 1
            self.condition.notify()

    def dispose(self):
        with self.condition:
            if self.available != self.capacity:
                raise RuntimeError("disposing checker semaphore with held permits")
            self.closed = True
            self.condition.notify_all()

    def abort_host(self):
        # Physical host teardown only. A single API disconnect must not call it.
        with self.condition:
            self.closed = True
            self.condition.notify_all()


class Facts:
    """Own kernel resources and expose their facts through request/reply RPC."""

    def __init__(self, console=None):
        self.console = console or sys.stdout.buffer
        self.libc = None
        self.fd = -1
        self.wake_read = self.wake_write = -1
        self.thread = None
        self.condition = threading.Condition()
        self.events = deque()
        self.sequence = 0
        self.closed = False
        self.cancelled = False
        self.next_handle = 0
        self.mutexes = {}
        self.checker_semaphores = {}
        self.channels = {}
        self.started = time.monotonic_ns()
        self.mapper_processes = MapperProcesses()
        self.reader_error = None
        self.rpc_output_lock = threading.Lock()
        self.allocation_lock = threading.Lock()
        self.workers = []

    def serve(self, source, sink, request_handler=None):
        """One frame reader; independent tokenized facts can finish out of order.

        The callback transport in Rattle owns matching and cancellation policy.
        This pump only unwraps opaque facts and restores the original token.
        Unwrapped sequential frames remain supported for legacy packed entries.
        """
        handler = self.request if request_handler is None else request_handler

        def perform(packet):
            try:
                request = json.loads(bytes.fromhex(packet["payload_hex"]))
                if request["op"] in ("mutex_new", "channel_new", "checker_semaphore_new"):
                    with self.allocation_lock:
                        reply = handler(request)
                else:
                    reply = handler(request)
            except Exception as error:
                reply = self.reply()
                reply["error"] = str(error)
            result = _callback_module.packet(
                "host_response",
                token=packet["token"],
                payload_hex=json.dumps(reply, ensure_ascii=True, separators=(",", ":")).encode().hex(),
            )
            try:
                # A complete frame, including short OS writes, owns this lock.
                with self.rpc_output_lock:
                    write_frame(sink, result)
            except (OSError, ValueError):
                self.cancel()

        tokenized = None
        while True:
            packet = read_frame(source)
            if packet is None:
                return
            wrapped = packet.get("op") == "host_call"
            if tokenized is None:
                tokenized = wrapped
            elif wrapped != tokenized:
                raise ValueError("mixed private facts framing modes")
            if not wrapped:
                write_frame(sink, handler(packet))
                continue
            with self.condition:
                if self.closed:
                    return
                self.workers = [worker for worker in self.workers if worker.is_alive()]
                worker = threading.Thread(
                    target=perform, args=(packet,), name="ts-rattle-host-fact", daemon=True
                )
                worker.start()
                self.workers.append(worker)

    def _ensure_watcher(self):
        if self.fd >= 0:
            return
        if not sys.platform.startswith("linux"):
            raise OSError(errno.ENOSYS, "watch host requires Linux inotify")
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.libc.inotify_init1.argtypes = [ctypes.c_int]
        self.libc.inotify_init1.restype = ctypes.c_int
        self.libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        self.libc.inotify_add_watch.restype = ctypes.c_int
        self.libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
        self.libc.inotify_rm_watch.restype = ctypes.c_int
        self.fd = self.libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify_init1")
        self.wake_read, self.wake_write = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self.thread = threading.Thread(target=self._read_events, name="ts-rattle-inotify", daemon=True)
        self.thread.start()

    def _read_events(self):
        try:
            while True:
                ready, _, _ = select.select([self.fd, self.wake_read], [], [])
                if self.wake_read in ready:
                    return
                records = []
                while True:
                    try:
                        raw = os.read(self.fd, 65536)
                    except BlockingIOError:
                        break
                    if not raw:
                        return
                    offset = 0
                    while offset < len(raw):
                        wd, mask, cookie, size = struct.unpack_from("iIII", raw, offset)
                        end = offset + 16 + size
                        if end > len(raw):
                            raise ValueError("truncated inotify event")
                        name = raw[offset + 16 : end].split(b"\0", 1)[0]
                        if len(records) >= 65536:
                            records.clear()
                            mask, wd, name, cookie = 0x4000, -1, b"", 0
                        records.append((wd, mask, cookie, name))
                        offset = end
                # One readiness drain is one raw kernel batch, including all
                # reads up to EAGAIN. Native notifies only after that boundary.
                stamp = time.monotonic_ns()
                with self.condition:
                    for wd, mask, cookie, name in records:
                        self.sequence = (self.sequence + 1) & 0xFFFFFFFFFFFFFFFF
                        # The cap is a transport resource limit. Missing raw
                        # facts become an explicit overflow, never silence.
                        if len(self.events) >= 65536:
                            self.events.clear()
                            mask, wd, name, cookie = 0x4000, -1, b"", 0
                        self.events.append(
                            {
                                "descriptor": wd,
                                "mask": mask,
                                "cookie": cookie,
                                "name": name.hex(),
                                "sequence": str(self.sequence),
                                "time": str(stamp),
                            }
                        )
                    self.condition.notify_all()
        except BaseException as error:
            with self.condition:
                self.reader_error = f"inotify read: {error}"
                self.condition.notify_all()

    def cancel(self):
        with self.condition:
            self.cancelled = True
            self.condition.notify_all()
        self.mapper_processes.close()

    def close(self):
        for permit in list(self.checker_semaphores.values()):
            permit.abort_host()
        with self.condition:
            if self.closed:
                return
            self.closed = True
            self.cancelled = True
            self.condition.notify_all()
        self.shutdown_watcher()
        self.mapper_processes.close()
        for worker in self.workers:
            if worker is not threading.current_thread():
                worker.join(timeout=5)
        if any(
            worker.is_alive() and worker is not threading.current_thread() for worker in self.workers
        ):
            raise RuntimeError("watch facts worker did not close")
        self.mutexes.clear()
        self.checker_semaphores.clear()
        self.channels.clear()

    def shutdown_watcher(self):
        """Release the backend when Rattle closes its last subscription."""
        if self.thread is not None:
            os.write(self.wake_write, b"x")
            self.thread.join(timeout=5)
            if self.thread.is_alive():
                raise RuntimeError("inotify reader did not close")
            for descriptor in [self.fd, self.wake_read, self.wake_write]:
                os.close(descriptor)
            self.thread = None
            self.fd = self.wake_read = self.wake_write = -1
        with self.condition:
            self.events.clear()
            self.reader_error = None

    def reply(self):
        return {
            "error": None,
            "data": "",
            "present": False,
            "value": 0,
            "flag": False,
            "is_file": False,
            "is_dir": False,
            "now": str(time.time_ns() + GO_EPOCH_NS),
            "monotonic": str(time.monotonic_ns()),
            "sequence": str(self.sequence),
            "cancelled": self.cancelled,
            "events": [],
            "entries": [],
        }

    def request(self, request):
        op = request["op"]
        path = bytes.fromhex(request.get("path", ""))
        response = self.reply()
        try:
            if op == "runtime_profile":
                if json.loads(request["data"])["op"] == "memory":
                    response["data"] = b"null".hex()
                else:
                    response["error"] = "VM profiling is unavailable in a native build."
                return response
            if op.startswith("mapper_"):
                return self.mapper_processes.request(request, response)
            if op == "stderr":
                sys.stderr.buffer.write(bytes.fromhex(request["data"]))
                sys.stderr.buffer.flush()
            elif op == "watch_add":
                if b"\0" in path:
                    raise OSError(errno.EINVAL, "invalid argument", path)
                self._ensure_watcher()
                result = self.libc.inotify_add_watch(self.fd, path, INOTIFY_MASK)
                if result < 0:
                    raise OSError(ctypes.get_errno(), "inotify_add_watch")
                response["value"] = result
            elif op == "watch_remove":
                if self.libc.inotify_rm_watch(self.fd, int(request["handle"])) < 0:
                    raise OSError(ctypes.get_errno(), "inotify_rm_watch")
            elif op == "watch_shutdown":
                self.shutdown_watcher()
            elif op in ("events", "wait"):
                deadline = int(request.get("deadline", "0"))
                channel = int(request.get("handle", 0))
                with self.condition:
                    while (
                        op == "wait"
                        and not self.events
                        and not self.cancelled
                        and not self.channels.get(channel, False)
                        and self.reader_error is None
                    ):
                        delay = None if deadline == 0 else max(0, (deadline - time.monotonic_ns()) / 1e9)
                        if delay == 0:
                            break
                        self.condition.wait(delay)
                    response["events"] = list(self.events)
                    self.events.clear()
                    response["error"] = self.reader_error
                    self.reader_error = None
                    response["flag"] = self.channels.get(channel, False)
                    response["cancelled"] = self.cancelled
                    response["sequence"] = str(self.sequence)
                    response["monotonic"] = str(time.monotonic_ns())
            elif op in ("mutex_new", "channel_new", "checker_semaphore_new"):
                self.next_handle += 1
                response["value"] = self.next_handle
                if op == "mutex_new":
                    self.mutexes[self.next_handle] = threading.Lock()
                elif op == "checker_semaphore_new":
                    self.checker_semaphores[self.next_handle] = CheckerSemaphore(int(request["data"]))
                else:
                    self.channels[self.next_handle] = False
            elif op == "checker_semaphore_acquire":
                self.checker_semaphores[int(request["handle"])].acquire()
            elif op == "checker_semaphore_release":
                self.checker_semaphores[int(request["handle"])].release()
            elif op == "checker_semaphore_free":
                value = self.checker_semaphores[int(request["handle"])]
                value.dispose()
                del self.checker_semaphores[int(request["handle"])]
            elif op == "mutex_lock":
                self.mutexes[int(request["handle"])].acquire()
            elif op == "mutex_unlock":
                self.mutexes[int(request["handle"])].release()
            elif op == "mutex_free":
                value = self.mutexes.pop(int(request["handle"]))
                if value.locked():
                    raise RuntimeError("disposing locked watch mutex")
            elif op == "channel_signal":
                with self.condition:
                    self.channels[int(request["handle"])] = True
                    self.condition.notify_all()
            elif op == "channel_take":
                with self.condition:
                    response["flag"] = self.channels[int(request["handle"])]
                    self.channels[int(request["handle"])] = False
            elif op == "channel_free":
                with self.condition:
                    del self.channels[int(request["handle"])]
            elif op == "stat":
                try:
                    value = os.stat(path)
                except FileNotFoundError:
                    pass
                else:
                    response.update(
                        present=True,
                        is_file=stat.S_ISREG(value.st_mode),
                        is_dir=stat.S_ISDIR(value.st_mode),
                        data=str(value.st_mtime_ns + GO_EPOCH_NS),
                    )
            elif op == "read":
                try:
                    with open(path, "rb") as source:
                        response.update(data=source.read().hex(), present=True)
                except (FileNotFoundError, IsADirectoryError):
                    pass
            elif op == "file_info":
                try:
                    response.update(
                        data=json.dumps(native_file_info(path), separators=(",", ":")), present=True
                    )
                except FileNotFoundError:
                    pass
            elif op == "entries":
                try:
                    with os.scandir(path) as entries:
                        response["entries"] = [
                            {
                                "name": entry.name.hex(),
                                "file": entry.is_file(),
                                "directory": entry.is_dir(),
                                "symlink": entry.is_symlink(),
                            }
                            for entry in entries
                        ]
                    response["entries"].sort(key=lambda x: x["name"])
                except (FileNotFoundError, NotADirectoryError):
                    pass
            elif op == "realpath":
                try:
                    response["data"] = os.path.realpath(path, strict=True).hex()
                except OSError:
                    response["data"] = path.hex()
            elif op in ("write", "append"):
                write_ensuring_directory(path, bytes.fromhex(request["data"]), append=op == "append")
            elif op == "remove":
                os.remove(path)
            elif op == "remove_recursive":
                try:
                    value = os.lstat(path)
                except FileNotFoundError:
                    pass
                else:
                    if stat.S_ISDIR(value.st_mode):
                        shutil.rmtree(path)
                    else:
                        os.unlink(path)
            elif op == "set_mtime":
                target = int(request["data"])
                change_times(path, None, None if target == 0 else target - GO_EPOCH_NS)
            elif op == "chtimes":
                times = json.loads(request["data"])
                access, modified = times["access"], times["modified"]
                change_times(
                    path,
                    None if access is None else int(access),
                    None if modified is None else int(modified),
                )
            elif op == "environment":
                name = bytes.fromhex(request["path"])
                value = os.environb.get(name)
                if value is not None:
                    response.update(present=True, data=value.hex())
            elif op == "console":
                self.console.write(bytes.fromhex(request["data"]))
                self.console.flush()
            elif op == "tty":
                response["flag"] = self.console.isatty()
            elif op == "columns":
                try:
                    response["value"] = os.get_terminal_size(self.console.fileno()).columns
                except (OSError, AttributeError):
                    response["value"] = 0
            elif op == "system_memory":
                # Native silently omits system measurements if osmemory.Get fails.
                try:
                    total, used = system_memory()
                except (OSError, ValueError):
                    pass
                else:
                    response["present"] = True
                    response["data"] = (
                        json.dumps({"total": str(total), "used": str(used)}, separators=(",", ":"))
                        .encode()
                        .hex()
                    )
            elif op == "clock":
                response["data"] = time.strftime("%I:%M:%S %p").encode().hex()
                response["value"] = time.monotonic_ns() - self.started
            elif op == "cancelled":
                pass
            elif op == "close":
                self.cancel()
            else:
                raise ValueError(f"unknown watch host operation: {op}")
        except OSError as error:
            response["error"] = f"{op} {os.fsdecode(path)}: {os.strerror(error.errno).lower()}"
        except ValueError as error:
            response["error"] = f"{op}: {error}"
        response["now"] = str(time.time_ns() + GO_EPOCH_NS)
        response["cancelled"] = self.cancelled
        return response
