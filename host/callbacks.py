"""Raw public/private API frame routing. Rattle owns callback matching and policy."""

from __future__ import annotations
import json, re, struct, threading
from pathlib import Path
from . import protocol as wire


def packet(op, **values):
    return {
        "op": op,
        "kind": 0,
        "method": "",
        "method_hex": "",
        "payload_hex": "",
        "raw_json": "",
        "token": "",
        "receipt": "",
        "error": None,
        **values,
    }


def _exact(stream, count):
    data = bytearray()
    while len(data) < count:
        piece = stream.read(count - len(data))
        if not piece:
            raise EOFError("unexpected EOF" if data else "EOF")
        data.extend(piece)
    return bytes(data)


def _go_quote(value):
    # The public framing errors quote byte headers, never interpret API JSON.
    output = '"'
    for byte in value:
        if byte in (34, 92):
            output += "\\" + chr(byte)
        elif byte in (7, 8, 9, 10, 11, 12, 13):
            output += "\\" + {7: "a", 8: "b", 9: "t", 10: "n", 11: "v", 12: "f", 13: "r"}[byte]
        elif 32 <= byte < 127:
            output += chr(byte)
        else:
            output += "\\x" + format(byte, "02x")
    return output + '"'


def read_sync(stream):
    marker = stream.read(1)
    if not marker:
        return None
    if marker != b"\x93":
        raise ValueError(
            f"api: invalid request: expected fixed 3-element array (0x93), received: 0x{marker[0]:02x}"
        )
    marker = _exact(stream, 1)[0]
    if marker <= 0x7F:
        kind = marker
    elif marker == 0xCC:
        kind = _exact(stream, 1)[0]
    else:
        raise ValueError(
            f"api: invalid request: expected positive fixint or uint8 marker, received: 0x{marker:02x}"
        )
    if not 1 <= kind <= 6:
        raise ValueError(f"api: invalid request: unknown message type: {kind}")

    def binary():
        marker = _exact(stream, 1)[0]
        width = {0xC4: 1, 0xC5: 2, 0xC6: 4}.get(marker)
        if width is None:
            raise ValueError(
                f"api: invalid request: expected binary data (0xc4-0xc6), received: 0x{marker:02x}"
            )
        return _exact(stream, int.from_bytes(_exact(stream, width), "big"))

    method = binary()
    payload = binary()
    return packet(
        "public",
        kind=kind,
        method=method.decode("utf-8", "replace"),
        method_hex=method.hex(),
        payload_hex=payload.hex(),
    )


class FramingError(ValueError):
    def __init__(self, category, raw, reason=""):
        self.category = category
        self.raw = raw
        self.reason = reason
        super().__init__(category + ": " + _go_quote(raw) + (": " + reason if reason else ""))

    def frame(self):
        return packet("disconnect", method=self.category, payload_hex=self.raw.hex(), token=self.reason)


def read_async(stream):
    length = 0
    while True:
        line = stream.readline()
        # Native ReadBytes discards a final partial header at EOF.
        if not line or not line.endswith(b"\n"):
            return None
        if line == b"\r\n":
            break
        if b":" not in line:
            raise FramingError("invalid_header", line)
        name, value = line.split(b":", 1)
        if name == b"Content-Length":
            trim = "\t\n\v\f\r \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
            value = (
                value.decode("utf-8", "surrogateescape").strip(trim).encode("utf-8", "surrogateescape")
            )
            reason = None
            if not re.fullmatch(rb"[+-]?[0-9]+", value):
                reason = "invalid syntax"
            else:
                length = int(value)
                if not -(1 << 63) <= length < (1 << 63):
                    reason = "value out of range"
            if reason:
                raise FramingError("invalid_content_length", value, reason)
            if length < 0:
                raise ValueError(f"jsonrpc: invalid content length: negative value {length}")
    if length <= 0:
        raise ValueError("jsonrpc: no content length")
    try:
        raw = _exact(stream, length)
    except EOFError as error:
        raise EOFError("jsonrpc: read content: " + str(error)) from error
    return packet("public", raw_json=raw.hex())


class Bridge:
    """Multiplex raw public frames and opaque OS-fact replies onto one private pipe."""

    def __init__(self, public_input, public_output, asynchronous=False):
        self.public_input = public_input
        self.public_output = public_output
        self.asynchronous = asynchronous
        self._private_lock = threading.Lock()
        self._public_lock = threading.Lock()
        self._reader = None
        self._workers = []
        self._allocation_lock = threading.Lock()

    def _write_private(self, stream, value):
        with self._private_lock:
            wire.private_write(stream, value)

    def _receive(self, requests):
        try:
            while True:
                frame = (read_async if self.asynchronous else read_sync)(self.public_input)
                if frame is None:
                    break
                self._write_private(requests, frame)
            self._write_private(requests, packet("disconnect", error="EOF"))
        except FramingError as error:
            try:
                self._write_private(requests, error.frame())
            except (BrokenPipeError, OSError):
                pass
        except (EOFError, ValueError, OSError) as error:
            try:
                self._write_private(requests, packet("disconnect", error=str(error)))
            except (BrokenPipeError, OSError):
                pass

    def send(self, frame):
        kind = frame["kind"]
        method = frame["method"]
        id_json = frame["token"]
        raw = bytes.fromhex(frame["payload_hex"])
        with self._public_lock:
            if not self.asynchronous:
                method_bytes = (
                    bytes.fromhex(frame["method_hex"]) if frame["method_hex"] else method.encode("utf-8")
                )
                self.public_output.write(
                    b"\x93" + bytes([kind]) + wire.binary(method_bytes) + wire.binary(raw)
                )
                self.public_output.flush()
                return
            if kind == 6:
                body = (
                    '{"jsonrpc":"2.0",'
                    + (('"id":' + id_json + ",") if id_json != "null" else "")
                    + '"method":'
                    + json.dumps(method, ensure_ascii=False, separators=(",", ":"))
                )
                if raw:
                    body += ',"params":' + raw.decode("utf-8")
                body += "}"
            else:
                body = '{"jsonrpc":"2.0","id":' + id_json
                if kind == 5:
                    body += ',"error":' + raw.decode("utf-8")
                else:
                    body += ',"result":' + raw.decode("utf-8")
                body += "}"
            encoded = body.encode("utf-8", "backslashreplace")
            self.public_output.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode() + encoded)
            self.public_output.flush()

    def run(self, requests, responses, facts):
        self._reader = threading.Thread(target=self._receive, args=(requests,), daemon=True)
        self._reader.start()
        while True:
            value = wire.private_read(responses)
            if value is None:
                cancel = getattr(facts, "cancel", None)
                if cancel is not None:
                    cancel()
                for worker in self._workers:
                    worker.join(timeout=5)
                return
            op = value.get("op")
            if op == "client_send":
                # Acknowledgement reports the real public write result. Holding
                # this lock also prevents a fast client reply overtaking it.
                with self._private_lock:
                    cause = None
                    try:
                        self.send(value)
                    except OSError as error:
                        cause = str(error)
                    try:
                        wire.private_write(
                            requests, packet("client_written", receipt=value["receipt"], error=cause)
                        )
                    except (BrokenPipeError, OSError):
                        return
            elif op == "host_call":

                def perform(frame=value):
                    request = json.loads(bytes.fromhex(frame["payload_hex"]))
                    if request.get("op") in ("mutex_new", "channel_new", "checker_semaphore_new"):
                        with self._allocation_lock:
                            reply = facts.request(request)
                    else:
                        reply = facts.request(request)
                    try:
                        self._write_private(
                            requests,
                            packet(
                                "host_response",
                                token=frame["token"],
                                payload_hex=json.dumps(reply, ensure_ascii=False, separators=(",", ":"))
                                .encode()
                                .hex(),
                            ),
                        )
                    except (BrokenPipeError, OSError):
                        pass

                # Kernel waits and mutex acquisition must not block delivery of
                # another raw fact operation that wakes or unlocks them.
                self._workers = [worker for worker in self._workers if worker.is_alive()]
                worker = threading.Thread(target=perform, daemon=True)
                self._workers.append(worker)
                worker.start()
            elif value.get("ready"):
                continue
            else:
                raise ValueError("unknown private callback transport operation: " + str(op))
