"""Run projects from source through the CLI and compare every emitted byte."""

import argparse
from difflib import unified_diff
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
NUMBERS = (ROOT / "tests/cases/numeric.ts").read_text()
BASE = dict(
    target="es2022",
    module="commonjs",
    strict=True,
    skipLibCheck=True,
    lib=["es2022"],
    declaration=True,
    outDir="out",
)


def config(files, refs=(), **options):
    return json.dumps(
        dict(
            compilerOptions={**BASE, **options}, files=files, references=[dict(path=ref) for ref in refs]
        )
    )


def invoke(compiler, directory, *args, code=0):
    result = subprocess.run([compiler, *args], cwd=directory, capture_output=True, timeout=120)
    assert result.returncode == code, (args, result.returncode, result.stdout[:500], result.stderr[:500])
    return result.stdout, result.stderr


def emit(compiler, d):
    (d / "numeric.ts").write_text(NUMBERS)
    (d / "main.tsx").write_text("""import { big } from "./numeric";
declare function h(tag: string, props: unknown, ...children: unknown[]): unknown;
declare global { namespace JSX { interface IntrinsicElements { label: { title: string } } } }
export const el = <label title="α">💡 {big}</label>;
export const select = <T,>(o: { v?: T }, fallback: T) => o?.v ?? fallback;
// Equivalent template literal types can have distinct lists of text fragments.
type Labels = { left: "L", right: "R" };
declare const label: <K extends keyof Labels>(name: `${K}`) => Labels[K];
const again: <U extends keyof Labels>(name: `${U}`) => Labels[U] = label;
""")
    (d / "tsconfig.json").write_text(
        config(
            ["numeric.ts", "main.tsx"], sourceMap=True, declarationMap=True, jsx="react", jsxFactory="h"
        )
    )
    yield invoke(compiler, d, "--version")
    yield invoke(compiler, d, "--help")
    yield invoke(compiler, d, "--showConfig")
    yield invoke(compiler, d, "--pretty", "false", "-p", ".")
    assert len(list((d / "out").iterdir())) == 8
    assert b"59891398441363832831n;" in (d / "out/numeric.d.ts").read_bytes()
    (d / "numeric.ts").write_text(NUMBERS + 'const error: number = "text";\n')
    error = invoke(compiler, d, "--pretty", "false", "--noEmit", code=2)
    assert b"TS2322" in error[0]
    yield error


def mapped_members(compiler, d):
    # Members that are only read have no symbols, not even in a cycle.
    shutil.copy(ROOT / "tests/cases/mapped_members.ts", d)
    yield invoke(compiler, d, "--strict", "--noEmit", "--pretty", "false", "mapped_members.ts", code=2)


def removed_options(compiler, d):
    # The fixture harness rejects these directives before it can compile a
    # case. Exercise the public project parser on their original spellings.
    (d / "main.ts").write_text("export const x = 1;\n")
    options = dict(
        noEmit=True,
        skipLibCheck=True,
        lib=["es5"],
        noImplicitUseStrict=True,
        suppressExcessPropertyErrors=True,
        keyofStringsOnly=True,
        importsNotUsedAsValues="error",
        suppressImplicitAnyIndexErrors=True,
        noStrictGenericChecks=True,
        preserveValueImports=True,
        module="none",
    )
    config = dict(files=["main.ts"], compilerOptions=options)
    (d / "tsconfig.json").write_text(json.dumps(config, indent=2))
    output = invoke(compiler, d, "-p", ".", "--pretty", "false", code=2)
    assert output[0].count(b"TS5023") == 7 and output[0].count(b"TS6046") == 1
    yield output


def import_diagnostics(compiler, d):
    # Both emit resolvers can discover missing globals after the CLI has
    # collected diagnostics. The Go test harness wraps that late diagnostic.
    (d / "source.ts").write_text('import source a from "./a.wasm";\na;\nimport.source("./a.wasm");\n')
    (d / "loaded.ts").write_text("export const value = 1;\n")
    (d / "dynamic.ts").write_text('export const load = async () => import("./loaded");\n')
    for file, target, module, lib, diagnostic, name in [
        ("source", "esnext", "esnext", "es2020", b"TS2318", b"AbstractModuleSource"),
        ("dynamic", "es2015", "commonjs", "es5", b"TS2468", b"Promise"),
    ]:
        args = (file + ".ts", "--target", target, "--module", module, "--lib", lib, "--pretty", "false")
        output = invoke(compiler, d, *args, "--noCheck")
        assert output == (b"", b"") and (d / (file + ".js")).stat().st_size
        yield output
        error = invoke(compiler, d, *args, "--noEmit", code=2)
        assert diagnostic in error[0] and name in error[0]
        yield error


def project(compiler, d):
    (d / "lib").mkdir()
    (d / "app").mkdir()
    (d / "lib/index.ts").write_text("export const answer = 42;\n")
    (d / "lib/tsconfig.json").write_text(config(["index.ts"], composite=True))
    (d / "app/tsconfig.json").write_text(config(["index.ts"], ["../lib"], composite=True))
    (d / "app/index.ts").write_text(
        'import { answer } from "../lib"; export const twice = answer * 2;\n'
    )
    (d / "tsconfig.json").write_text(json.dumps(dict(files=[], references=[dict(path="app")])))
    yield invoke(compiler, d, "-b", "--pretty", "false")
    assert (d / "lib/out/index.d.ts").exists() and (d / "app/out/index.js").exists()
    assert len(list(d.rglob("*.tsbuildinfo"))) == 2
    yield invoke(compiler, d, "-b", "--pretty", "false")
    (d / "lib/index.ts").write_text("export const answer = 43;\n")
    yield invoke(compiler, d, "-b", "--pretty", "false")
    assert "43" in (d / "lib/out/index.d.ts").read_text()
    yield {str(f.relative_to(d)): f.read_bytes() for f in d.rglob("*") if f.is_file()}
    yield invoke(compiler, d, "-b", "--clean")
    assert not list(d.rglob("*.tsbuildinfo")) and not list(d.rglob("*.js"))


def effect(compiler, d):
    # The pinned Go compiler has no Effect extension. Exercise the BAML
    # project's positive globalDate fixture against one reused build-info file.
    (d / "src").mkdir(parents=True)
    source = d / "src/index.ts"
    date = "export const date = new Date();\n"
    source.write_text(date)

    def configure(severity):
        plugin = dict(name="@effect/language-service", diagnosticSeverity=dict(globalDate=severity))
        (d / "tsconfig.json").write_text(
            config(
                ["src/index.ts"],
                module="preserve",
                rootDir="src",
                incremental=True,
                tsBuildInfoFile="out/effect.tsbuildinfo",
                plugins=[plugin],
            )
        )

    def compile_step(code):
        out, err = invoke(compiler, d, "--pretty", "false", "-p", ".", code=code)
        assert not err, err
        assert (d / "out/effect.tsbuildinfo").is_file()
        return out

    configure("warning")
    diagnostic = compile_step(2)
    assert diagnostic.startswith(b"src/index.ts(1,21): warning TS377068: ") and b"globalDate" in diagnostic
    configure("off")
    assert compile_step(0) == b""
    configure("warning")
    assert compile_step(2) == diagnostic
    suppressed = "// @effect-diagnostics-next-line globalDate:off\n" + date
    source.write_text(suppressed)
    assert compile_step(0) == b""
    source.write_text(suppressed + "export const later = new Date();\n")
    assert compile_step(2) == diagnostic.replace(b"(1,21)", b"(3,22)")


def check(work, compiler, scenario):
    work.mkdir()
    results = list(scenario(compiler, work))
    results.append({str(f.relative_to(work)): f.read_bytes() for f in work.rglob("*") if f.is_file()})
    shutil.rmtree(work)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path, nargs="?", default=ROOT / "ts-rattle")
    parser.add_argument("--oracle", type=Path, default=ROOT / "target/ts-go")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root) / "test"
        for case in (emit, project, mapped_members, removed_options, import_diagnostics):
            expected = check(directory, args.oracle.resolve(), case)
            got = check(directory, args.compiler.resolve(), case)
            for n, (a, b) in enumerate(zip(expected, got, strict=True)):
                if a == b:
                    continue
                if isinstance(a, tuple):
                    a, b = dict(enumerate(a)), dict(enumerate(b))
                assert a.keys() == b.keys(), (a.keys(), b.keys())
                for name in a:
                    if a[name] != b[name]:
                        diff = unified_diff(
                            a[name].decode().splitlines(True), b[name].decode().splitlines(True)
                        )
                        raise AssertionError(
                            f"{case.__name__}, step {n}, {name}\n{''.join(diff)[:1200]}"
                        )
            print(f"{case.__name__} matched", flush=True)
        effect(args.compiler.resolve(), directory)
        print("Effect incremental diagnostics passed", flush=True)


if __name__ == "__main__":
    main()
