"""Compare public LSP responses to Go on the BAML editor fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile

from prepare import ROOT, SOURCE, TARGET
from services import Rpc, running, timeout

sys.path.insert(0, str(SOURCE / "tests/cli-smoke"))
import lsp_lifecycle


def fixture(name, filename="cases.json"):
    return SOURCE / "tests/compiler-api" / f"ns_lsp_{name}" / filename


def cases(name):
    return json.loads(fixture(name).read_text())


@contextmanager
def editor(cli, project, main, language="typescript", caps=None, **options):
    with running(project, "--lsp", "--stdio", compiler=cli) as process:
        client = Rpc(process)
        client.call(
            "initialize",
            dict(
                processId=os.getpid(),
                rootUri=project.as_uri(),
                capabilities=caps or {},
                initializationOptions=dict(disablePushDiagnostics=True, **options),
            ),
        )
        client.send(method="initialized", params={})
        doc = dict(uri=main.as_uri())
        client.send(
            method="textDocument/didOpen",
            params=dict(
                textDocument=dict(**doc, version=1, languageId=language, text=main.read_text())
            ),
        )
        yield client, doc
        client.call("shutdown")
        # The upstream server cancels its context on "exit". Both servers
        # accept EOF after the shutdown reply. services.py checks exit as well.


def project(directory, files, **options):
    for name, content in files.items():
        (directory / name).write_text(content)
    config = dict(compilerOptions=dict(strict=True, noEmit=True, **options), files=list(files))
    (directory / "tsconfig.json").write_text(json.dumps(config))


def hover(cli, directory):
    controls = runpy.run_path(str(fixture("hover", "native.py")))
    source = fixture("hover", "fixture.ts").read_text()
    project(directory, {"index.ts": source})
    caps = {"textDocument": {"hover": {"contentFormat": ["markdown"]}}}
    with editor(cli, directory, directory / "index.ts", caps=caps) as (client, doc):
        for label, needle, delta, expected in controls["CASES"]:
            pos = controls["position"](source, source.index(needle) + delta)
            result = client.call("textDocument/hover", dict(textDocument=doc, position=pos))
            assert expected in result["contents"]["value"], (label, result)
            yield label, result


def completion(cli, directory):
    controls = cases("completion")
    # The fixture expects tags in a trailing comment. Go returns null there.
    # Keep that request and also exercise the leading JSDoc form.
    trailing = next(case for case in controls if case["label"] == "jsdoc tag-name completion")
    controls.append(
        dict(trailing, text=trailing["text"].replace("; ", ";\n"), label="leading JSDoc tags")
    )
    trailing.pop("contains")
    trailing["null"] = True
    for index, case in enumerate(controls):
        work = directory / str(index)
        work.mkdir(exist_ok=True)
        prefix, suffix = case["text"].split("/*cursor*/")
        project(work, {"index.ts": prefix + suffix}, noLib=True)
        item = dict(documentationFormat=["markdown"])
        capabilities = dict(completionItem=item)
        if case.get("rich"):
            item.update(
                snippetSupport=True,
                commitCharactersSupport=True,
                labelDetailsSupport=True,
                insertReplaceSupport=True,
            )
            capabilities["completionList"] = dict(itemDefaults=["commitCharacters", "editRange"])
        caps = dict(textDocument=dict(completion=capabilities))
        with editor(
            cli, work, work / "index.ts", caps=caps, userPreferences=case.get("preferences", {})
        ) as (client, doc):
            pos = dict(
                line=prefix.count("\n"),
                character=len(prefix.rsplit("\n", 1)[-1].encode("utf-16-le")) // 2,
            )
            params = dict(textDocument=doc, position=pos)
            if "trigger" in case:
                params["context"] = dict(triggerKind=2, triggerCharacter=case["trigger"])
            result = client.call("textDocument/completion", params)
            items = result["items"] if isinstance(result, dict) else result or []
            labels = [item["label"] for item in items]
            assert not case.get("null") or result is None, case
            assert "contains" not in case or case["contains"] in labels, case
            assert case.get("excludes") not in labels, case
            yield case["label"], result
            if "resolve" in case:
                selected = items[labels.index(case["resolve"])]
                yield case["label"] + " resolve", client.call("completionItem/resolve", selected)


def mapper(name):
    # Consume the fixture process's readiness record, then forward its raw output.
    with subprocess.Popen(
        [TARGET / "oracle/mapper-driver", "mapper", name], stdout=subprocess.PIPE
    ) as child:
        assert json.loads(child.stdout.readline()) == {"error": ""}
        while data := child.stdout.read1(65536):
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        raise SystemExit(child.wait())


def display(cli, directory):
    for index, profile in enumerate(cases("display")):
        work = directory / str(index)
        work.mkdir(exist_ok=True)
        project(work, profile["files"], noLib=True, target="esnext", allowJs=True, checkJs=True)
        language, main = "typescript", "index.ts"
        if profile["mapper"]:
            language, main = "vue", "index.vue"
            config = work / "tsconfig.json"
            settings = json.loads(config.read_text())
            settings["contentMappers"] = [dict(package="mapper", extensions=[".vue"])]
            config.write_text(json.dumps(settings))
            package = work / "node_modules/mapper"
            package.mkdir(parents=True, exist_ok=True)
            command = [
                sys.executable,
                "-B",
                str(Path(__file__).resolve()),
                "--mapper",
                profile["mapper"],
            ]
            manifest = dict(
                name="mapper", version="1.0.0", typescript=dict(contentMapper=dict(exec=command))
            )
            (package / "package.json").write_text(json.dumps(manifest))
        caps = dict(
            general=dict(positionEncodings=[profile["encoding"]]),
            textDocument=dict(
                documentSymbol=dict(hierarchicalDocumentSymbolSupport=profile["hierarchical"]),
                semanticTokens=dict(
                    requests=dict(full=True, range=True),
                    tokenTypes=profile["types"],
                    tokenModifiers=profile["modifiers"],
                    formats=["relative"],
                ),
            ),
        )
        with editor(
            cli,
            work,
            work / main,
            language,
            caps,
            runExternalCode=True,
            userPreferences=profile["preferences"],
        ) as (client, doc):
            for case in profile["cases"]:
                result = client.call(case["method"], dict(textDocument=doc, **case["params"]))
                yield case["label"], result


def tags(cli, directory):
    controls = cases("auto_insert")
    for enabled in (True, False):
        project(directory, {"index.tsx": "const value=<div>"}, jsx="preserve", noLib=True)
        caps = dict(general=dict(positionEncodings=["utf-16"]))
        with editor(
            cli,
            directory,
            directory / "index.tsx",
            "typescriptreact",
            caps,
            userPreferences=dict(autoClosingTags=enabled),
        ) as (client, doc):
            for version, case in enumerate(controls if enabled else controls[:1], 2):
                client.send(
                    method="textDocument/didChange",
                    params=dict(
                        textDocument=dict(**doc, version=version),
                        contentChanges=[dict(text=case["text"])],
                    ),
                )
                params = dict(
                    _vs_textDocument=doc, _vs_position=case["position"], _vs_ch=case["character"]
                )
                yield case["label"] if enabled else "disabled", client.call(
                    "textDocument/_vs_onAutoInsert", params
                )


def fallback(cli, directory):
    (directory / "view.vue").write_text("<template><div/></template>\n")
    with editor(cli, directory, directory / "view.vue", "vue") as (client, doc):
        for case in cases("unknown_script_fallback"):
            name = Path(case["params"]["textDocument"]["uri"]).name
            params = dict(case["params"], textDocument=dict(uri=(directory / name).as_uri()))
            response = client.response(case["method"], params)
            if case["fallback"]:
                assert response["result"] == (
                    {"kind": "full", "items": []}
                    if case["method"] == "textDocument/diagnostic"
                    else None
                )
            else:
                assert response["error"]["code"] == -32603
            yield case["name"], response


def lifecycle(directory):
    # The original client selects a fixed launcher relative to its project root.
    (directory / "scripts").mkdir()
    (directory / "scripts/ts-baml").symlink_to(ROOT / "ts-rattle")
    lsp_lifecycle.ROOT = directory
    modes = (
        "graceful",
        "preinitialize",
        "ungraceful",
        "invalid-request",
        "configuration",
        "configuration-shutdown",
        "after-open",
    )
    for mode in modes:
        lsp_lifecycle.check(directory / mode, mode, 60)
    lsp_lifecycle.check(directory / "effect", "graceful", 60, effect=True)
    # Shutdown cancels the jobs that an opened file started. One of them could keep a mutex.
    with ThreadPoolExecutor(16) as pool:
        for check in [
            pool.submit(lsp_lifecycle.check, directory / f"busy{i}", "after-open", 60) for i in range(48)
        ]:
            check.result()
    print("All 56 LSP shutdown and exit checks passed", flush=True)


def sorted_items(value):
    # Go's map iteration changes raw completion order, including across fresh Go runs.
    # Keep duplicate candidates and all fields, including sortText and edit ranges.
    return dict(value, items=sorted(value["items"], key=lambda item: json.dumps(item, sort_keys=True)))


def main():
    signal.signal(signal.SIGALRM, timeout)
    suites = (hover, completion, display, tags, fallback, lifecycle)
    if set(sys.argv[1:]) - {suite.__name__ for suite in suites}:
        raise SystemExit("Expected one or more of " + ", ".join(s.__name__ for s in suites))
    for suite in suites:
        if len(sys.argv) > 1 and suite.__name__ not in sys.argv[1:]:
            continue
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp).resolve()
            if suite is lifecycle:
                lifecycle(directory)
                continue
            expected = list(suite(TARGET / "ts-go", directory))
            actual = list(suite(ROOT / "ts-rattle", directory))
            reordered = []
            for (label, reference), (name, result) in zip(expected, actual, strict=True):
                assert label == name, (label, name)
                if reference == result:
                    continue
                if suite is completion and isinstance(reference, dict) and "items" in reference:
                    assert sorted_items(reference) == sorted_items(result), label
                    reordered.append(label)
                else:
                    raise AssertionError((label, reference, result))
            print(
                f"{suite.__name__} matched {len(actual)} responses, {len(reordered)} reordered",
                *reordered,
                flush=True,
            )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--mapper"]:
        mapper(sys.argv[2])
    main()
