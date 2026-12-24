"""Do the work of a Rattle program's start once, while building it.

Before `main`, a Rattle program makes a table for each specialized function that a pointer may
lead to. We have a thousand, and they took two million cycles of every run. A table depends on
nothing but the code, and is never changed or freed. So this puts the tables of one run into the
program, and lets its start jump over the calls that make them. Theo's ts-rattle does this too, in
tools/prestart.py.
"""

import ctypes
import os
from pathlib import Path
import re
import signal
import struct
import subprocess

PAGE = 4096
# The start of the runtime's own memory, which each run writes. The tables are behind it.
SETTINGS = 128
# lea slots(%rip),%rsi; lea recipe(%rip),%rdi; call _table_0
CALLS = re.compile(rb"(?:\x48\x8d\x35.{4}\x48\x8d\x3d.{4}\xe8.{4}){2,}", re.S)
# From linux/ptrace.h
TRACE_ME, CONTINUE, SET_OPTIONS, TRACE_EXIT, EVENT_EXIT = 0, 7, 0x4200, 0x40, 6


class Program:
    def __init__(self, path):
        self.bytes = bytearray(path.read_bytes())
        self.segments_at, sections_at = struct.unpack_from("<QQ", self.bytes, 32)
        count, _, sections, names = struct.unpack_from("<HHHH", self.bytes, 56)
        # type, flags, offset, address, physical address, size in the file, size, alignment
        self.segments = [struct.unpack_from("<IIQQQQQQ", self.bytes, self.segments_at + 56 * i) for i in range(count)]
        # name, type, flags, address, offset, size
        found = [struct.unpack_from("<IIQQQQ", self.bytes, sections_at + 64 * i) for i in range(sections)]
        self.sections = {self.text(found[names][4] + it[0]): it[3:] for it in found}
        self.symbols = {}
        _, at, size = self.sections[".symtab"]
        _, texts, _ = self.sections[".strtab"]
        text, _, length = self.sections[".rattle.text"]
        for name, _, _, _, value, _ in struct.iter_unpack("<IBBHQQ", self.bytes[at : at + size]):
            if self.bytes[texts + name] == ord("_"):
                name = self.text(texts + name)
                # The C runtime has a _start too.
                if name == "_settings" or name in ("_start", "_table_0") and text <= value < text + length:
                    self.symbols[name] = value

    def text(self, at):
        return self.bytes[at : self.bytes.index(0, at)].decode()


def memory_at_exit(command, ranges):
    """Run the program, and read its memory when it ends."""
    ptrace = ctypes.CDLL(None, use_errno=True).ptrace
    ptrace.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p]
    child = os.fork()
    if not child:
        try:
            os.dup2(os.open(os.devnull, os.O_RDWR), 1)
            ptrace(TRACE_ME, 0, None, None)
            os.execv(command[0], command)
        finally:
            os._exit(127)
    _, status = os.waitpid(child, 0)
    found = None
    if os.WIFSTOPPED(status):
        ptrace(SET_OPTIONS, child, None, TRACE_EXIT)
    while os.WIFSTOPPED(status):
        event, number = status >> 16, os.WSTOPSIG(status)
        if event == EVENT_EXIT:
            with open(f"/proc/{child}/mem", "rb") as memory:
                found = []
                for start, end in ranges:
                    memory.seek(start)
                    found.append(memory.read(end - start))
        ptrace(CONTINUE, child, None, None if number == signal.SIGTRAP else number)
        _, status = os.waitpid(child, 0)
    if status or not found:
        raise SystemExit(f"start_tables.py: {command} has status {status}, or cannot be traced")
    return found


def pages(size):
    return (size + PAGE - 1) // PAGE * PAGE


def add_start_tables(path: Path):
    program = Program(path)
    out, segments = program.bytes, program.segments
    text, text_at, _ = program.sections[".rattle.text"]
    slots, _, slots_size = program.sections[".rattle.bss.tables"]
    tables = program.symbols["_settings"] + SETTINGS
    first = tables // PAGE * PAGE

    start = program.symbols["_start"] - text + text_at
    calls = CALLS.search(out, start)
    callee = text + calls.end() - text_at + struct.unpack_from("<i", out, calls.end() - 4)[0]
    index = next(i for i, it in enumerate(segments) if it[0] == 1 and it[3] <= first < it[3] + it[6])
    _, access, offset, address, _, size, room, _ = segments[index]
    # Nothing that has contents may be in the way, and the list of segments has a page of its own.
    more = 2 * 56
    list_end = program.segments_at + 56 * len(segments)
    if callee != program.symbols["_table_0"] or slots % PAGE or address + size > first or any(out[list_end : list_end + more]):
        raise SystemExit("start_tables.py: the program is not laid out as expected")

    command = [str(path), "--version"]
    ranges = [(tables, tables + (4 << 20)), (slots, slots + slots_size)]
    found = memory_at_exit(command, ranges)
    made = found[0].rstrip(b"\0")
    if len(made) == len(found[0]):
        raise SystemExit("start_tables.py: there are too many tables")
    version = subprocess.run(command, check=True, capture_output=True).stdout

    # The rest of the program's zeros stays out of the file.
    parts = [(address, None, first), (first, bytes(tables - first) + made, slots), (slots, found[1], address + room)]
    new = []
    for at, part, end in parts:
        if part is None:
            new.append((1, access, offset, at, at, size, end - at, PAGE))
            continue
        out += bytes(-len(out) % PAGE)
        new.append((1, access, len(out), at, at, pages(len(part)), end - at, PAGE))
        out += part.ljust(pages(len(part)), b"\0")
    segments[index : index + 1] = new
    for i, it in enumerate(segments):
        if it[2] == program.segments_at:
            it = (*it[:5], it[5] + more, it[6] + more, it[7])
        struct.pack_into("<IIQQQQQQ", out, program.segments_at + 56 * i, *it)
    struct.pack_into("<H", out, 56, len(segments))
    # jmp
    out[calls.start() : calls.start() + 5] = b"\xe9" + struct.pack("<i", calls.end() - calls.start() - 5)

    path.write_bytes(out)
    if memory_at_exit(command, ranges) != found or subprocess.run(command, capture_output=True).stdout != version:
        raise SystemExit("start_tables.py: the program with tables does not run like the one without")
