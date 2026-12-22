"""Stdio framing and cancellation facts for the Rattle language-server owner."""

from __future__ import annotations

from collections import deque
import ctypes
import json
import os
from pathlib import Path
import select
import re
import sys
import threading
import time

from . import facts as watch, callbacks as callback_frames


class Frames:
    """Incremental Native ReadBytes/Content-Length transport, without JSON policy."""

    def __init__(self):
        self.buffer = bytearray()
        self.length = None
        self.header_length = 0

    def feed(self, data):
        self.buffer.extend(data)
        while True:
            if self.length is None:
                at = self.buffer.find(b"\n")
                if at < 0:
                    break
                line = bytes(self.buffer[: at + 1])
                del self.buffer[: at + 1]
                if line == b"\r\n":
                    if self.header_length <= 0:
                        raise ValueError("jsonrpc: no content length")
                    self.length = self.header_length
                    self.header_length = 0
                else:
                    if b":" not in line:
                        raise callback_frames.FramingError("invalid_header", line)
                    key, value = line.split(b":", 1)
                    if key == b"Content-Length":
                        whitespace = "\t\n\v\f\r \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
                        value = (
                            value.decode("utf-8", "surrogateescape")
                            .strip(whitespace)
                            .encode("utf-8", "surrogateescape")
                        )
                        negative = value.startswith(b"-")
                        digits = value[1:] if value[:1] in (b"-", b"+") else value
                        count = 0
                        if not digits:
                            raise callback_frames.FramingError(
                                "invalid_content_length", value, "invalid syntax"
                            )
                        for digit in digits:
                            if digit < 48 or digit > 57:
                                raise callback_frames.FramingError(
                                    "invalid_content_length", value, "invalid syntax"
                                )
                            if count >= 1844674407370955162:
                                raise callback_frames.FramingError(
                                    "invalid_content_length", value, "value out of range"
                                )
                            count = count * 10 + digit - 48
                            if count > 18446744073709551615:
                                raise callback_frames.FramingError(
                                    "invalid_content_length", value, "value out of range"
                                )
                        if negative:
                            count = -count
                        if not -(1 << 63) <= count < (1 << 63):
                            raise callback_frames.FramingError(
                                "invalid_content_length", value, "value out of range"
                            )
                        if count < 0:
                            raise ValueError(f"jsonrpc: invalid content length: negative value {count}")
                        self.header_length = count
                    continue
            if len(self.buffer) < self.length:
                break
            payload = bytes(self.buffer[: self.length])
            del self.buffer[: self.length]
            self.length = None
            yield payload

    def eof(self):
        if self.length is not None:
            raise EOFError("jsonrpc: read content: " + ("unexpected EOF" if self.buffer else "EOF"))
        # Native discards a partial final header line or header block at EOF.


class Facts(watch.Facts):
    def __init__(self, console=None, incoming=None, outgoing=None):
        super().__init__(console=console or sys.stderr.buffer)
        self.incoming = incoming or sys.stdin.buffer
        self.outgoing = outgoing or sys.stdout.buffer
        self.messages = deque()
        self.message_bytes = 0
        self.input_thread = None
        self.input_wake_read = self.input_wake_write = -1
        self.disconnected = False
        self.input_error = None
        self.background_wake = False

    def start_input(self):
        if self.input_thread is not None or self.disconnected:
            return
        self.input_wake_read, self.input_wake_write = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self.input_thread = threading.Thread(
            target=self.read_input, name="ts-rattle-lsp-stdio", daemon=True
        )
        self.input_thread.start()

    def read_input(self):
        frames = Frames()
        try:
            descriptor = self.incoming.fileno()
            while True:
                ready, _, _ = select.select([descriptor, self.input_wake_read], [], [])
                if self.input_wake_read in ready:
                    return
                data = os.read(descriptor, 65536)
                if not data:
                    frames.eof()
                    with self.condition:
                        self.disconnected = True
                        self.condition.notify_all()
                    self.mapper_processes.close()
                    return
                for payload in frames.feed(data):
                    with self.condition:
                        self.messages.append((payload, time.monotonic_ns()))
                        self.message_bytes += len(payload)
                        self.condition.notify_all()
        except BaseException as error:
            with self.condition:
                self.input_error = (
                    "@jsonrpc:" + json.dumps(error.frame(), separators=(",", ":"))
                    if isinstance(error, callback_frames.FramingError)
                    else str(error)
                )
                self.condition.notify_all()

    def request(self, request):
        op = request["op"]
        if op == "lsp_read":
            self.start_input()
            deadline = int(request.get("deadline", "0"))
            with self.condition:
                while (
                    not self.messages
                    and not self.disconnected
                    and not self.cancelled
                    and self.input_error is None
                    and not self.background_wake
                ):
                    delay = None if deadline == 0 else max(0, (deadline - time.monotonic_ns()) / 1e9)
                    if delay == 0:
                        break
                    self.condition.wait(delay)
                reply = self.reply()
                if self.messages:
                    payload, received = self.messages.popleft()
                    self.message_bytes -= len(payload)
                    reply.update(
                        present=True,
                        data=json.dumps(
                            {"payload": payload.hex(), "received": str(received)}, separators=(",", ":")
                        ),
                    )
                elif self.input_error is not None:
                    reply["error"] = self.input_error
                elif not self.disconnected and not self.cancelled:
                    reply["flag"] = True  # deadline or background work, no fabricated message
                    self.background_wake = False
                return reply
        if op == "lsp_wake":
            with self.condition:
                self.background_wake = True
                self.condition.notify_all()
            return self.reply()
        if op == "lsp_write":
            data = bytes.fromhex(request["data"])
            self.outgoing.write(f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
            self.outgoing.flush()
            return self.reply()
        if op == "lsp_reader_stop":
            with self.condition:
                self.disconnected = True
                self.condition.notify_all()
            if self.input_wake_write >= 0:
                try:
                    os.write(self.input_wake_write, b"x")
                except OSError:
                    pass
            if self.input_thread is not None:
                self.input_thread.join()
            return self.reply()
        if op == "lsp_process_alive":
            reply = self.reply()
            try:
                os.kill(ctypes.c_int(int(request["data"] or request["handle"])).value, 0)
                reply["flag"] = True
            except ProcessLookupError:
                pass
            except PermissionError:
                reply["flag"] = True
            return reply
        return super().request(request)

    def close(self):
        if self.input_thread is not None:
            os.write(self.input_wake_write, b"x")
            self.input_thread.join(timeout=5)
            if self.input_thread.is_alive():
                raise RuntimeError("LSP reader did not close")
            os.close(self.input_wake_read)
            os.close(self.input_wake_write)
            self.input_thread = None
        super().close()
