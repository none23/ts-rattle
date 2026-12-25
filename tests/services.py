"""Send real client frames through the native API and stdio language server."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host import protocol

COMPILER = Path(__file__).resolve().parents[1] / "ts-rattle"


def timeout(*_):
    raise TimeoutError("server response timed out")


@contextmanager
def running(workdir, *flags, compiler=None):
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        [compiler or COMPILER, *flags],
        cwd=workdir,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=errors,
        start_new_session=True,
    ) as p:
        try:
            yield p
            p.stdin.close()
            status = p.wait(timeout=10)
            # A pipe worker can fail during teardown while the server exits cleanly.
            errors.seek(0)
            stderr = errors.read()
            if compiler:
                # Under load, Go is late to log its last requests and has no client left to send them to.
                stderr = re.sub(rb"handled method '.*' .*\n", b"", stderr)
            assert status == 0 and not stderr, (status, stderr)
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)


class Rpc:
    def __init__(self, p):
        self.p = p
        self.id = 0

    def send(self, **fields):
        data = json.dumps(dict(jsonrpc="2.0", **fields)).encode()
        self.p.stdin.write(f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
        self.p.stdin.flush()

    def call(self, method, params=None):
        reply = self.response(method, params)
        assert "result" in reply, reply
        return reply["result"]

    def response(self, method, params=None):
        self.id += 1
        self.send(id=self.id, method=method, **({} if params is None else {"params": params}))
        signal.alarm(45)
        while True:
            headers = {}
            while True:
                line = self.p.stdout.readline()
                if not line:
                    raise EOFError(f"server closed while calling {method}")
                if line == b"\r\n":
                    break
                key, value = line.split(b":", 1)
                headers[key.lower()] = value
            reply = json.loads(self.p.stdout.read(int(headers[b"content-length"])))
            if "method" in reply:
                if "id" in reply:
                    self.send(id=reply["id"], result=None)
                continue
            assert reply["id"] == self.id, reply
            signal.alarm(0)
            return reply


class Sync:
    def __init__(self, proc):
        self.proc = proc

    def call(self, method, params):
        signal.alarm(45)
        protocol.write_tuple(self.proc.stdin, 1, method, json.dumps(params).encode())
        kind, name, body = protocol.read_tuple(self.proc.stdout)
        signal.alarm(0)
        assert kind == 4 and name == method, (name, kind, body[:500])
        return json.loads(body)


def snapshots(client):
    snapshot = client.call(
        "createSnapshot",
        {
            "createPrograms": [
                {"rootFiles": ["x.ts"], "compilerOptions": {"strict": True, "noLib": True}}
            ],
            "fileSystem": {"kind": "full", "files": {"/api/x.ts": "export const x: number = 'text';\n"}},
        },
    )
    project = snapshot["operation"]["createdPrograms"][0]

    def codes(view):
        result = client.call(
            "getSemanticDiagnostics",
            {"snapshot": view["snapshot"], "project": project, "files": ["x.ts"]},
        )
        return [diagnostic["code"] for diagnostic in result]

    def exported(view, expected):
        context = {"snapshot": view["snapshot"], "project": project}
        module = client.call(
            "getSymbolOfSourceFile", {**context, "file": {"uri": "file:///api/x.ts"}}
        )["reference"]
        file = module["file"]
        assert file["fileName"] == "/api/x.ts" and len(file["contentHash"]) == 32
        [symbol] = client.call("getExportsOfModule", {**context, "symbol": module})
        assert symbol["name"] == "x"
        typed = client.call("getTypeOfSymbol", {**context, "symbol": symbol["reference"]})
        assert client.call("typeToString", {**context, "type": typed["id"]}) == expected
        return file, symbol

    assert codes(snapshot) == [2322]
    file, symbol = exported(snapshot, "number")
    # A lease keeps the old declaration alive after both snapshots are released.
    lease = client.call("retainSourceFile", {"file": file})["lease"]
    updated = client.call(
        "updateSnapshot",
        {
            "snapshot": snapshot["snapshot"],
            "changes": {
                "fileSystem": {"kind": "layer", "files": {"/api/x.ts": "export const x: string = 'text';\n"}},
                "ensurePrograms": True,
            },
        },
    )
    assert codes(updated) == [] and codes(snapshot) == [2322]
    new_file, _ = exported(updated, "string")
    assert new_file["contentHash"] != file["contentHash"]
    assert exported(snapshot, "number") == (file, symbol)
    for view in (updated, snapshot):
        assert client.call("release", {"snapshot": view["snapshot"]}) is True
    declaration = int(symbol["declarations"][0].split(".", 1)[0])
    assert client.call("getSymbolOfDeclaration", {"file": file, "index": declaration}) == symbol
    assert client.call("releaseSourceFile", {"lease": lease}) is True
    print(f"{type(client).__name__} API preserved diagnostics and leased symbols across edits", flush=True)


def sync(work):
    with running(work, "--api", "--cwd", "/api") as proc:
        snapshots(Sync(proc))


def api(work):
    with running(work, "--api", "--async", "--cwd", "/api") as proc:
        client = Rpc(proc)
        init = client.call("initialize", {})
        assert init["currentDirectory"] == "/api", init
        print("API initialized", flush=True)
        snapshots(client)


def lsp(work):
    with running(work, "--lsp", "--stdio") as proc:
        client = Rpc(proc)
        init = client.call(
            "initialize", {"processId": os.getpid(), "rootUri": work.as_uri(), "capabilities": {}}
        )
        assert init["capabilities"]["hoverProvider"], init
        print("LSP initialized", flush=True)
        client.send(method="initialized", params={})
        doc = {"uri": (work / "x.ts").as_uri()}
        source = "const value = 42;\nvalue;\n"
        client.send(
            method="textDocument/didOpen",
            params={"textDocument": {**doc, "version": 1, "languageId": "typescript", "text": source}},
        )
        hover = client.call(
            "textDocument/hover", {"textDocument": doc, "position": {"line": 1, "character": 2}}
        )
        assert "42" in json.dumps(hover), hover
        print("LSP returned an inferred literal type", flush=True)
        client.send(
            method="textDocument/didChange",
            params={
                "textDocument": {**doc, "version": 2},
                "contentChanges": [{"text": "const value = { alpha: 1, beta: 2 };\nvalue.\n"}],
            },
        )
        completed = client.call(
            "textDocument/completion", {"textDocument": doc, "position": {"line": 1, "character": 6}}
        )
        items = completed["items"] if isinstance(completed, dict) else completed
        assert {"alpha", "beta"}.issubset({item["label"] for item in items}), items
        print("LSP completed both properties after an edit", flush=True)
        client.call("shutdown")
        client.send(method="exit")


def watch(work):
    (work / "tsconfig.json").write_text(
        json.dumps(
            {
                "compilerOptions": {
                    "strict": True,
                    "lib": ["es5"],
                    "skipLibCheck": True,
                    "noEmit": True,
                },
                "files": ["x.ts"],
            }
        )
    )
    # Exercise both expansion and context-sensitive casing across checker lifetimes.
    mapping = 'type Answer = `${Uppercase<"straße">} ${Lowercase<"ΟΣ">}`;\n'
    (work / "x.ts").write_text(mapping + 'const answer: Answer = "bad";\n')
    with running(work, "--watch", "--pretty", "false", "--preserveWatchOutput") as proc:

        def wait_for(message):
            signal.alarm(75)
            lines = []
            while True:
                line = proc.stdout.readline()
                if not line:
                    raise EOFError(f"watch exited before {message!r} after {lines}")
                lines.append(line)
                if message in line:
                    signal.alarm(0)
                    return b"".join(lines)

        output = wait_for(b"Found 1 error.")
        assert b"TS2322" in output and "STRASSE ος".encode() in output, output
        (work / "x.ts").write_text(mapping + 'const answer: Answer = "STRASSE ος";\n')
        assert b"TS2322" not in wait_for(b"Found 0 errors.")
        print("Watch detected a corrected type error", flush=True)
        proc.send_signal(signal.SIGINT)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        COMPILER = Path(sys.argv[1]).resolve()
    signal.signal(signal.SIGALRM, timeout)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "tsconfig.json").write_text('{"compilerOptions":{"noLib":true},"files":["x.ts"]}')
        (work / "x.ts").write_text("const value = 42;\nvalue;\n")
        for test in (api, sync, lsp, watch):
            if len(sys.argv) < 3 or sys.argv[2] == test.__name__:
                test(work)
