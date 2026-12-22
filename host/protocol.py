"""TypeScript 7 API wire framing only. Compiler state and answers stay in Rattle."""

from __future__ import annotations

import json
import struct
from typing import BinaryIO

MAX_FRAME = 0xFFFFFFFF


class JSONRPCMessage(dict):
    """Parsed routing fields plus the original JSON for request parameters."""

    def __init__(self, values: dict, params_json: str, id_json: str):
        super().__init__(values)
        self.params_json = params_json
        self.id_json = id_json


def raw_json_members(text: str) -> dict[str, str]:
    decoder = json.JSONDecoder()
    values = {}
    index = len(text) - len(text.lstrip())
    if index >= len(text) or text[index] != "{":
        raise ValueError("JSON-RPC message must be an object")
    index += 1
    while True:
        while text[index].isspace():
            index += 1
        if text[index] == "}":
            return values
        key, index = decoder.raw_decode(text, index)
        while text[index].isspace():
            index += 1
        if text[index] != ":":
            raise ValueError("invalid JSON-RPC member")
        index += 1
        while text[index].isspace():
            index += 1
        start = index
        _, index = decoder.raw_decode(text, index)
        values[key] = text[start:index]
        while text[index].isspace():
            index += 1
        if text[index] == "}":
            return values
        if text[index] != ",":
            raise ValueError("invalid JSON-RPC member separator")
        index += 1


def exact(stream: BinaryIO, count: int, *, eof: bool = False) -> bytes | None:
    result = bytearray()
    while len(result) < count:
        piece = stream.read(count - len(result))
        if not piece:
            if eof and not result:
                return None
            raise EOFError("truncated TypeScript API frame")
        result.extend(piece)
    return bytes(result)


def read_binary(stream: BinaryIO) -> bytes:
    marker = exact(stream, 1)
    width = {b"\xc4": 1, b"\xc5": 2, b"\xc6": 4}.get(marker)
    if width is None:
        raise ValueError("api: invalid request: expected binary data")
    size = int.from_bytes(exact(stream, width), "big")
    if size > MAX_FRAME:
        raise ValueError("API transport frame exceeds uint32 length")
    return exact(stream, size)


def binary(data: bytes) -> bytes:
    size = len(data)
    if size > MAX_FRAME:
        raise ValueError("API transport frame exceeds uint32 length")
    if size <= 255:
        return b"\xc4" + bytes([size]) + data
    if size <= 65535:
        return b"\xc5" + struct.pack(">H", size) + data
    return b"\xc6" + struct.pack(">I", size) + data


def read_tuple(stream: BinaryIO) -> tuple[int, str, bytes] | None:
    marker = exact(stream, 1, eof=True)
    if marker is None:
        return None
    if marker != b"\x93":
        raise ValueError("api: invalid request: expected fixed 3-element array")
    kind = exact(stream, 1)[0]
    if kind == 0xCC:
        kind = exact(stream, 1)[0]
    elif kind > 0x7F:
        raise ValueError("api: invalid request: expected positive integer message type")
    return kind, read_binary(stream).decode("utf-8"), read_binary(stream)


def write_tuple(stream: BinaryIO, kind: int, method: str, payload: bytes) -> None:
    if not 0 <= kind <= 127:
        raise ValueError("invalid API message type")
    stream.write(b"\x93" + bytes([kind]) + binary(method.encode()) + binary(payload))
    stream.flush()


def read_jsonrpc(stream: BinaryIO) -> JSONRPCMessage | None:
    headers = {}
    while True:
        line = stream.readline()
        if not line:
            if not headers:
                return None
            raise EOFError("truncated JSON-RPC headers")
        if line in (b"\r\n", b"\n"):
            break
        key, value = line.decode("ascii").split(":", 1)
        headers[key.lower()] = value.strip()
    size = int(headers["content-length"])
    if not 0 <= size <= MAX_FRAME:
        raise ValueError("API transport frame exceeds uint32 length")
    text = exact(stream, size).decode("utf-8")
    message = json.loads(text)
    members = raw_json_members(text)
    return JSONRPCMessage(message, members.get("params", "{}"), members.get("id", "null"))


def write_jsonrpc(stream: BinaryIO, message: dict) -> None:
    body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8", "backslashreplace"
    )
    stream.write(f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
    stream.flush()


def write_jsonrpc_response(
    stream: BinaryIO, request: JSONRPCMessage, payload: str | None, error: str | None
) -> None:
    prefix = '{"jsonrpc":"2.0","id":' + request.id_json
    if error is None:
        body = prefix + ',"result":' + payload + "}"
    else:
        body = (
            prefix
            + ',"error":'
            + json.dumps({"code": -32603, "message": error}, ensure_ascii=False, separators=(",", ":"))
            + "}"
        )
    encoded = body.encode("utf-8", "backslashreplace")
    stream.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode() + encoded)
    stream.flush()


def private_write(stream: BinaryIO, message: dict) -> None:
    body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode()
    if len(body) > MAX_FRAME:
        raise ValueError("API private frame exceeds uint32 length")
    stream.write(struct.pack("<I", len(body)) + body)
    stream.flush()


def private_read(stream: BinaryIO) -> dict | None:
    header = exact(stream, 4, eof=True)
    if header is None:
        return None
    size = struct.unpack("<I", header)[0]
    if size > MAX_FRAME:
        raise ValueError("API private frame exceeds uint32 length")
    return json.loads(exact(stream, size))


def private_response(requests: BinaryIO, responses: BinaryIO, facts) -> dict | None:
    while True:
        message = private_read(responses)
        if message is None or "op" not in message:
            return message
        if message["op"] == "host_call":
            reply = facts.request(json.loads(bytes.fromhex(message["payload_hex"])))
            private_write(
                requests,
                {
                    "op": "host_response",
                    "token": message["token"],
                    "payload_hex": json.dumps(reply, ensure_ascii=False, separators=(",", ":"))
                    .encode()
                    .hex(),
                    "kind": 0,
                    "method": "",
                    "method_hex": "",
                    "raw_json": "",
                    "receipt": "",
                    "error": None,
                },
            )
        else:
            private_write(requests, facts.request(message))


def response_payload(message: dict) -> bytes:
    data = message.get("binary")
    return bytes.fromhex(data) if data is not None else message["payload"].encode()
