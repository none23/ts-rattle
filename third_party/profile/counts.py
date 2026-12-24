#!/usr/bin/env python3
"""Reads a program that a counting compiler has made, and the files with its counts. See README.md.

counts.py where PROGRAM               prints the counters' addresses, as the variable COUNTERS takes them
counts.py calls PROGRAM COUNTS...     prints the calls that ran often, as lines of a profile
counts.py functions PROGRAM COUNTS... prints how often each function's blocks ran, as lines of a profile
counts.py sums PROGRAM COUNTS...      writes the sums of the files, as words of 8 bytes: one for each counter
counts.py for CRATE PROFILE           prints a profile of one program for another with the same code
"""
import array
import os
import struct
import sys

# The calls that get a line make up this share of all. The compiler inlines them if they cost less than 400.
# PERF: on one thread, cycles are 1.125 times the baseline's with 0.70 (870 calls), 1.120 with 0.85 (1,950), 1.095 with 0.93 (3,480)
# and 1.110 with 0.97 (5,380): the mean of TypeORM, Excalidraw and t3-shared, 22 runs of each in turns, error about 0.01.
HOT_CALLS = float(os.environ.get("HOT_CALLS", "0.93"))
MOST_CALLS = int(os.environ.get("MOST_CALLS", "20000"))
# The functions whose lines have marks, by which a changed function finds its counts again, make up this share of all runs.
MARKED = float(os.environ.get("MARKED", "0.999"))

PAGE = 4096
DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


class Program:
    def __init__(self, path):
        with open(path, "rb") as file:
            self.bytes = file.read()
        start, = struct.unpack_from("<Q", self.bytes, 0x28)
        size, count = struct.unpack_from("<HH", self.bytes, 0x3A)
        self.sections = [struct.unpack_from("<IIQQQQIIQQ", self.bytes, start + i * size) for i in range(count)]
        # Only what the counting compiler has made has a table.
        self.table, self.start, self.end = self.find(b"counters::TABLE", b"counters::START", b"counters::END")
        # The counters are 16 bytes apart. The room before them and after them is two pages each.
        self.first = self.start[0] + self.start[1]
        self.low = self.first // PAGE * PAGE
        self.high = -(-self.end[0] // PAGE) * PAGE
        self.count = (self.end[0] - self.first) // 16

    def find(self, *wanted):
        found = {}
        for _, kind, _, _, at, size, link, _, _, _ in self.sections:
            if kind != 2:
                continue
            names = self.sections[link][4]
            for name, _, _, _, value, length in struct.iter_unpack("<IBBHQQ", self.bytes[at:at + size]):
                begin = names + name
                if self.bytes.startswith(b"counters::", begin):
                    found[self.bytes[begin:self.bytes.index(b"\0", begin)]] = (value, length)
        return [found.get(it) for it in wanted]

    def lines(self):
        address, size = self.table
        for _, kind, _, begin, at, length, _, _, _, _ in self.sections:
            if kind == 1 and begin <= address < begin + length:
                at += address - begin
                return self.bytes[at:at + size].decode().splitlines()
        raise SystemExit("counts.py: the table is in no section")

    def counts(self, paths):
        """The sum of the files, one number for each counter."""
        sums = [0] * self.count
        for path in paths:
            words = array.array("Q")
            with open(path, "rb") as file:
                words.frombytes(file.read())
            begin = (self.first - self.low) // 8
            own = words[begin:begin + 2 * self.count:2]
            if len(own) != self.count:
                raise SystemExit(f"counts.py: {path} is from another program")
            sums = [a + b for a, b in zip(sums, own)]
        return sums


def functions(program, counts):
    """The functions that ran, the hottest first."""
    found, first = [], 0
    for line in program.lines():
        if line[0] != "f":
            continue
        _, number, shape, blocks, marks, name = line.split(" ", 5)
        own = counts[first:first + int(blocks)]
        first += int(blocks)
        while own and own[-1] == 0:
            own.pop()
        if own:
            found.append((sum(own), number, shape, own, marks, name.replace(" ", "_")))
    found.sort(key=lambda it: (-it[0], it[1]))

    everything, so_far = sum(it[0] for it in found), 0
    for runs, number, shape, own, marks, name in found:
        digits = "".join(DIGITS[min(it.bit_length(), 35)] for it in own)
        more = f" {name} {marks[:2 * len(own)]}" if so_far < everything * MARKED else ""
        so_far += runs
        print(f"f {number} {shape} {digits}{more}")


def calls(program, counts):
    """The calls that ran most often."""
    sums, caller = {}, None
    for line in program.lines():
        words = line.split(" ", 3)
        if words[0] == "f":
            caller = words[1]
        else:
            pair = (caller, words[1])
            sums[pair] = sums.get(pair, 0) + counts[int(words[2])]
    everything, so_far = sum(sums.values()), 0
    hottest = sorted(sums.items(), key=lambda it: (-it[1], it[0]))
    for taken, ((caller, callee), runs) in enumerate(hottest):
        if taken >= MOST_CALLS or so_far >= everything * HOT_CALLS or not runs:
            break
        so_far += runs
        print(f"c {caller} {callee}")


WORD = (1 << 64) - 1
MULTIPLIER = 0x9E3779B97F4A7C15


def crate_id(name):
    """ItemId::root, compiler/base/src/item.rt in Rattle."""
    number = 0xCBF29CE484222325
    for byte in name.encode() + b"\xff":
        number = (number ^ byte) * 0x100000001B3 & WORD
    return number


def mix(crate, copy):
    """The id of a copy of a function for some types, passes/optimize/src/terms/node.rt. It depends on the program's crate."""
    first = (((crate << 23 | crate >> 41) & WORD) ^ copy) * MULTIPLIER & WORD
    second = (first ^ first >> 32) * MULTIPLIER & WORD
    return second ^ second >> 29


def unmix(crate, number):
    second = number ^ number >> 29 ^ number >> 58
    first = second * pow(MULTIPLIER, -1, 1 << 64) & WORD
    first = (first ^ first >> 32) * pow(MULTIPLIER, -1, 1 << 64) & WORD
    return first ^ ((crate << 23 | crate >> 41) & WORD)


def translate(crate, path):
    """An id doesn't tell whether it is a copy's. So each line stays, and comes once more as if all its ids were."""
    with open(path) as file:
        kind, *words = file.readline().split()
    old, new = crate_id(words[0] if kind == "p" else "tsc_first"), crate_id(crate)

    def other(word):
        return word[:-16] + f"{mix(new, unmix(old, int(word[-16:], 16))):016x}"

    with open(path) as file:
        for line in file:
            kind, *words = line.rstrip("\n").split(" ")
            if kind == "p":
                continue
            print(line, end="")
            if kind == "c":
                caller, callee = words
                for pair in ((other(caller), callee), (caller, other(callee)), (other(caller), other(callee))):
                    print("c", *pair)
            else:
                print(kind, other(words[0]), *words[1:])


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("where", "calls", "functions", "sums", "for"):
        sys.exit(__doc__)
    if sys.argv[1] == "for":
        return translate(*sys.argv[2:])
    program = Program(sys.argv[2])
    if sys.argv[1] == "where":
        print(f"{program.low:x} {program.high:x}")
    elif sys.argv[1] == "sums":
        sys.stdout.buffer.write(array.array("Q", program.counts(sys.argv[3:])).tobytes())
    else:
        {"calls": calls, "functions": functions}[sys.argv[1]](program, program.counts(sys.argv[3:]))


if __name__ == "__main__":
    main()
