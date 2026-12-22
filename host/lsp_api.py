"""Socket and concurrent IO facts for API clients in the existing Rattle LSP engine."""

from __future__ import annotations
from collections import deque
import json, os, secrets, socket, tempfile, threading, time
from pathlib import Path

from . import lsp, frontdoor, callbacks


class SocketScope:
    def __init__(self, path, console):
        self.transport = frontdoor.PublicTransport(path)
        self.path = path
        self.listener_closed = False
        self.facts = lsp.watch.Facts(console=console)
        self.condition = threading.Condition()
        self.allocation_lock = threading.Lock()
        self.packets = deque()
        self.connection = None
        self.accepted_context = None
        self.reader = None
        self.stopped = False

    def close_listener(self):
        with self.condition:
            if self.listener_closed:
                return
            self.listener_closed = True
        listener = self.transport.listener
        if listener is not None:
            try:
                listener.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.transport.close()

    def accept(self):
        context = self.transport.accept()
        try:
            stream, _ = context.__enter__()
        except (OSError, AttributeError):
            if self.listener_closed:
                raise OSError("use of closed network connection") from None
            raise
        with self.condition:
            if self.stopped:
                context.__exit__(None, None, None)
                return False
            self.connection = stream
            self.accepted_context = context
            self.reader = threading.Thread(target=self._read, name="ts-rattle-api-socket", daemon=True)
            self.reader.start()
        self.close_listener()
        return True

    def _publish(self, packet):
        with self.condition:
            self.packets.append(packet)
            self.condition.notify_all()

    def _read(self):
        try:
            while True:
                packet = callbacks.read_async(self.connection)
                if packet is None:
                    break
                self._publish(packet)
            self._publish(callbacks.packet("disconnect", error="EOF"))
        except callbacks.FramingError as error:
            self._publish(error.frame())
        except (EOFError, ValueError, OSError) as error:
            self._publish(callbacks.packet("disconnect", error=str(error)))

    def read(self):
        with self.condition:
            while not self.packets and not self.stopped:
                self.condition.wait()
            if self.packets:
                return self.packets.popleft()
            return callbacks.packet("disconnect", error="context canceled")

    def write(self, packet):
        if packet["op"] == "host_call":
            request = json.loads(bytes.fromhex(packet["payload_hex"]))
            reply = self.call(request)
            self._publish(
                callbacks.packet(
                    "host_response",
                    token=packet["token"],
                    payload_hex=json.dumps(reply, separators=(",", ":")).encode().hex(),
                )
            )
            return
        if packet["op"] != "client_send":
            raise ValueError("unexpected socket transport operation: " + packet["op"])
        # Hold the same queue lock through the physical flush and acknowledgement so
        # a fast callback reply cannot overtake the actual write receipt.
        with self.condition:
            error = None
            try:
                if self.connection is None or self.stopped:
                    raise BrokenPipeError("use of closed network connection")
                callbacks.Bridge(self.connection, self.connection, True).send(packet)
            except OSError as cause:
                error = str(cause)
            self.packets.append(
                callbacks.packet("client_written", receipt=packet["receipt"], error=error)
            )
            self.condition.notify_all()

    def call(self, request):
        if request["op"] in ("mutex_new", "channel_new", "checker_semaphore_new"):
            with self.allocation_lock:
                return self.facts.request(request)
        return self.facts.request(request)

    def stop(self):
        with self.condition:
            self.stopped = True
            self.condition.notify_all()
            stream = self.connection
        self.close_listener()
        self.facts.cancel()
        if stream is not None:
            # shutdown wakes a blocking ReadFile/socket read before stream ownership is
            # released by the accept context below.
            try:
                descriptor = stream.fileno()
                connection = socket.socket(fileno=descriptor)
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                finally:
                    connection.detach()
            except (OSError, ValueError):
                pass

    def dispose(self):
        self.stop()
        reader = self.reader
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=5)
            if reader.is_alive():
                raise RuntimeError("API socket reader did not close")
        context = self.accepted_context
        self.accepted_context = None
        self.connection = None
        if context is not None:
            context.__exit__(None, None, None)
        self.facts.close()


class Facts(lsp.Facts):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.api_scopes = {}
        self.api_lock = threading.Lock()
        self.api_sequence = 0
        self.output_lock = threading.Lock()

    def request(self, request):
        op = request["op"]
        reply = self.reply()
        try:
            if op == "api_pipe_seed":
                reply.update(
                    data=os.fsencode(tempfile.gettempdir()).hex(),
                    now=str(time.time_ns()),
                    sequence=str(secrets.randbits(64)),
                    flag=os.name == "nt",
                )
                return reply
            if op == "api_listen":
                scope = SocketScope(bytes.fromhex(request["path"]), self.console)
                with self.api_lock:
                    self.api_sequence += 1
                    handle = self.api_sequence
                    self.api_scopes[handle] = scope
                reply.update(value=handle, present=True)
                return reply
            if op.startswith("api_"):
                with self.api_lock:
                    scope = self.api_scopes.get(int(request["handle"]))
                if scope is None:
                    raise OSError("API transport is closed")
                if op == "api_accept":
                    reply["flag"] = scope.accept()
                elif op == "api_read":
                    reply["data"] = json.dumps(scope.read(), separators=(",", ":"))
                elif op == "api_send":
                    scope.write(json.loads(bytes.fromhex(request["data"])))
                elif op == "api_scope":
                    return scope.call(json.loads(bytes.fromhex(request["data"])))
                elif op == "api_stop":
                    scope.stop()
                elif op == "api_dispose":
                    scope.dispose()
                    with self.api_lock:
                        self.api_scopes.pop(int(request["handle"]), None)
                else:
                    raise ValueError("unknown API socket fact: " + op)
                return reply
            if op == "lsp_write":
                with self.output_lock:
                    return super().request(request)
            return super().request(request)
        except (OSError, ValueError) as error:
            reply["error"] = str(error)
            return reply

    def serve(self, source, sink, request_handler=None):
        # The shared physical pump retains the same token and worker lifetime for
        # ordinary watch/build, LSP and API-socket facts. Profiling can intercept the
        # unwrapped request without replacing this concurrent reader.
        return super().serve(source, sink, request_handler=request_handler)

    def cancel(self):
        super().cancel()
        with self.api_lock:
            scopes = list(self.api_scopes.values())
        for scope in scopes:
            scope.stop()

    def close(self):
        self.cancel()
        with self.api_lock:
            scopes = list(self.api_scopes.values())
            self.api_scopes.clear()
        for scope in scopes:
            scope.dispose()
        super().close()
